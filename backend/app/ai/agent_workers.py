"""Deterministic, proposal-only crew for a single symbol's closed-bar stream.

No threads, orders, provider calls or scheduler are started on import. The host
must call tick(), on_bar_close() or emit_event(); interval jobs run on tick.
Inject context/providers for replay and tests. Missing inputs are visible work
results, never fabricated market facts. Outbox consumers must revalidate price,
position state, risk and trading-mode approval before applying a proposal.
"""
from __future__ import annotations

import copy
import hashlib
import importlib
import json
import math
import os
import threading
from collections import Counter, deque
from datetime import datetime, timezone
from itertools import islice
from pathlib import Path
from types import MethodType
from typing import Any

_ROOT = Path(__file__).resolve().parents[3]


def _module(name):
    # Support both app.* and backend.app.* without loading two singleton sets.
    package = __package__.rsplit('.ai', 1)[0] if __package__ else 'app'
    try:
        return importlib.import_module(f'{package}.{name}')
    except Exception:
        return None


def _time(value=None):
    if value is None:
        return datetime.now(timezone.utc)
    if isinstance(value, (int, float)):
        return datetime.fromtimestamp(value, timezone.utc)
    if not isinstance(value, datetime):
        value = datetime.fromisoformat(str(value).replace('Z', '+00:00'))
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)


def _number(value):
    try:
        value = float(value)
        return value if math.isfinite(value) else None
    except (ValueError, TypeError, OverflowError):
        return None


def _safe(value):
    if value is None or isinstance(value, (str, bool, int)):
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, dict):
        return {str(k): _safe(v) for k, v in value.items()}
    if isinstance(value, (list, tuple, deque)):
        return [_safe(v) for v in value]
    if isinstance(value, datetime):
        return value.isoformat()
    if hasattr(value, 'item'):
        return _safe(value.item())
    return str(value)


def _result(summary, detail=None, kind='work', proposals=None):
    result = {'kind': kind, 'summary': summary, 'detail': detail or {}}
    if proposals:
        result['proposals'] = proposals
    return result


def _missing(what):
    return _result(f'无数据 / not wired: {what}', kind='no_data')


# Keys match agents.ROLES + agents_extra.SUPPORT_AGENTS, including coordinator.
_ROSTER = [
    ('market_analyst', '市场分析师', 'on_bar_close', 0, 'brief'),
    ('strategist', '策略师', 'on_bar_close', 0, 'brief'),
    ('news_officer', '新闻官', 'interval_s', 60, 'news'),
    ('risk_officer', '风控官', 'on_event', 0, 'brief'),
    ('execution_officer', '执行官', 'on_event', 0, 'brief'),
    ('coordinator', '总指挥', 'on_bar_close', 0, 'brief'),
    ('macro_economist', '宏观经济智能体', 'interval_s', 900, 'brief'),
    ('structure_analyst', '技术结构智能体', 'on_bar_close', 0, 'structure'),
    ('sentiment_analyst', '市场情绪智能体', 'interval_s', 300, 'brief'),
    ('volatility_analyst', '波动率智能体', 'on_bar_close', 0, 'volatility'),
    ('session_strategist', '时段流动性智能体', 'interval_s', 60, 'session'),
    ('data_quality', '数据质检智能体', 'on_bar_close', 0, 'quality'),
    ('position_manager', '持仓管理智能体', 'interval_s', 30, 'positions'),
    ('portfolio_analyst', '组合相关性智能体', 'interval_s', 60, 'portfolio'),
    ('trade_reviewer', '复盘学习智能体', 'interval_s', 300, 'review'),
    ('strategy_miner', '策略挖掘智能体', 'interval_s', 600, 'miner'),
    ('strategy_manager', '策略总管', 'interval_s', 300, 'manager'),
    ('strategy_hunter', '策略猎手', 'interval_s', 300, 'hunter'),
]


class WorkerRuntime:
    """In-memory bounded crew; injectable sources can be values or callables.

    context: bars (DataFrame or records, closed bars only), symbol, tick,
    positions, journal, bar_interval_s, spread_points, max_spread_points,
    macro, sentiment, signal, risk, account, prices_by_symbol,
    returns_by_symbol. Default bars are NOT synthetic or implicitly fetched.
    Providers are evaluated once per cycle; their exceptions become error work.
    """

    def __init__(self, context=None, *, bars_provider=None, journal_provider=None,
                 paper_account=None, manager=None, hunter=None, reports_dir=None,
                 calendar_path=None, activity_limit=500, outbox_limit=500):
        if activity_limit < 1 or outbox_limit < 1:
            raise ValueError('log limits must be positive')
        self.context = dict(context or {})
        self.bars_provider = bars_provider
        self.journal_provider = journal_provider
        self.paper_account = paper_account
        self.manager = manager
        self.hunter = hunter
        self.reports_dir = Path(reports_dir) if reports_dir else _ROOT / 'reports'
        self.calendar_path = calendar_path or os.getenv('GOLDQUANT_NEWS_JSON')
        self.activity = deque(maxlen=activity_limit)
        self.outbox = []  # explicit queue; never silently discard proposals
        self.outbox_limit = outbox_limit
        self._lock = threading.RLock()
        self._bar_seen = {}
        self._events = deque(maxlen=100)
        self._sequence = 0
        self.registry = {}
        for key, name, trigger, interval, job in _ROSTER:
            self.registry[key] = dict(key=key, name_cn=name, trigger=trigger,
                                      interval_s=interval, job=getattr(self, '_job_' + job),
                                      last_run=None, last_result=None, status='idle')

    def roster(self):
        with self._lock:
            return copy.deepcopy([{k: v for k, v in w.items() if k != 'job'}
                                  for w in self.registry.values()])

    def activity_snapshot(self, limit=100):
        with self._lock:
            return copy.deepcopy(list(self.activity)[-max(1, min(int(limit), 500)):])

    def outbox_snapshot(self):
        with self._lock:
            return copy.deepcopy(self.outbox)

    def drain_outbox(self, limit=None):
        """Host-only acknowledgement: removes returned proposals, executes nothing."""
        with self._lock:
            n = len(self.outbox) if limit is None else max(0, int(limit))
            batch = copy.deepcopy(self.outbox[:n])
            del self.outbox[:n]
            return batch

    def emit_event(self, name, detail=None):
        with self._lock:
            self._events.append({'name': str(name), 'detail': _safe(detail)})

    def on_bar_close(self, symbol, bars, tick=None, now=None):
        with self._lock:
            self.context.update(symbol=symbol, bars=bars, tick=tick)
            return self.tick(now)

    def _context(self):
        ctx = dict(self.context)
        if self.bars_provider is not None:
            ctx['bars'] = self.bars_provider()
        if self.journal_provider is not None:
            ctx['journal'] = self.journal_provider()
        return ctx

    @staticmethod
    def _records(ctx):
        raw = ctx.get('bars')
        if raw is None:
            return []
        if hasattr(raw, 'to_dict'):
            frame = raw.tail(1000)
            if 'time' not in frame.columns:
                frame = frame.reset_index().rename(columns={frame.index.name or 'index': 'time'})
            return frame.to_dict('records')
        return list(raw)[-1000:]

    def _paper(self):
        if self.paper_account is not None:
            return self.paper_account
        module = _module('core.paper_account')
        getter = getattr(module, 'get_paper_account', None)
        return getter() if getter else None

    def _positions(self, ctx):
        if 'positions' in ctx:
            return copy.deepcopy(ctx['positions'])
        account = self._paper()
        return account.get_positions() if account else None

    def _journal(self, ctx):
        if 'journal' in ctx:
            return copy.deepcopy(ctx['journal'])
        account = self._paper()
        return account.get_trades() if account else None

    def tick(self, now=None):
        """Run intervals, unseen closed bars and queued events once per tick."""
        with self._lock:
            moment = _time(now)
            try:
                ctx = self._context()
                rows = self._records(ctx)
                bar = (ctx.get('symbol', 'XAUUSD'), str(rows[-1].get('time'))) if rows else None
                if rows and rows[-1].get('time') is None:
                    bar = None
            except Exception as exc:
                return [self._record_source_error(moment, exc)]
            events = list(self._events)
            self._events.clear()
            ctx['events'] = events
            results = []
            for key, worker in self.registry.items():
                trigger = worker['trigger']
                due = ((trigger == 'on_bar_close' and bar is not None and self._bar_seen.get(key) != bar)
                       or (trigger == 'on_event' and bool(events))
                       or (trigger == 'interval_s' and (worker['last_run'] is None or
                           (moment - _time(worker['last_run'])).total_seconds() >= worker['interval_s'])))
                if due:
                    results.append(self._run(key, ctx, moment))
                    if trigger == 'on_bar_close':
                        self._bar_seen[key] = bar
            return results

    def _record_source_error(self, now, exc):
        entry = dict(ts=now.isoformat(), agent='runtime', kind='error',
                     summary=f'context source failed ({type(exc).__name__})', detail={})
        self.activity.append(entry)
        return copy.deepcopy(entry)

    def run(self, key=None, now=None):
        """Force a named job; no key runs only workers currently due."""
        if key is None:
            return self.tick(now)
        with self._lock:
            if key not in self.registry:
                raise ValueError(f'unknown worker: {key}')
            moment = _time(now)
            try:
                ctx = self._context()
            except Exception as exc:
                return self._run(key, {}, moment, source_error=exc)
            return self._run(key, ctx, moment)

    def _run(self, key, ctx, now, source_error=None):
        worker = self.registry[key]
        worker['status'] = 'running'
        try:
            if source_error is not None:
                raise source_error
            result = _safe(worker['job'](ctx, now, key))
            proposals = result.pop('proposals', [])
            pending = {p['fingerprint'] for p in self.outbox}
            additions = []
            for proposal in proposals:
                fingerprint = hashlib.sha256(json.dumps(proposal, sort_keys=True).encode()).hexdigest()
                if fingerprint in pending:
                    continue
                pending.add(fingerprint)
                self._sequence += 1
                additions.append(dict(id=f'worker-{self._sequence}', ts=now.isoformat(),
                                      agent=key, kind='proposal', status='proposed',
                                      requires_mode_gate=True, fingerprint=fingerprint,
                                      action=proposal))
            if len(self.outbox) + len(additions) > self.outbox_limit:
                result['kind'] = 'blocked'
                result['summary'] += '; outbox full: proposals not queued'
                result['detail']['unqueued_proposals'] = proposals
            else:
                self.outbox.extend(additions)
                if proposals:
                    result['detail']['proposals'] = proposals
                    result['detail']['queued'] = len(additions)
        except Exception as exc:
            result = _result(f'worker failed ({type(exc).__name__})', kind='error')
        entry = dict(ts=now.isoformat(), agent=key, **result)
        worker.update(last_run=now.isoformat(), last_result=copy.deepcopy(entry), status=result['kind'])
        self.activity.append(copy.deepcopy(entry))
        return copy.deepcopy(entry)

    def _frame(self, ctx, minimum=1):
        rows = self._records(ctx)
        if len(rows) < minimum:
            return None
        try:
            pandas = importlib.import_module('pandas')
        except ImportError:
            return None
        frame = pandas.DataFrame(rows)
        for column in ('open', 'high', 'low', 'close'):
            frame[column] = pandas.to_numeric(frame[column], errors='coerce')
        prices = frame[['open', 'high', 'low', 'close']]
        if prices.isna().any().any() or prices.isin([math.inf, -math.inf]).any().any():
            raise ValueError('invalid OHLC data')
        return frame

    def _job_quality(self, ctx, now, key):
        rows = self._records(ctx)
        if not rows:
            return _missing('recent closed bars')
        interval = float(ctx.get('bar_interval_s', 300))
        if not math.isfinite(interval) or interval <= 0:
            raise ValueError('bar_interval_s must be positive')
        times, invalid, flat, repeats = [], 0, 0, 0
        previous = None
        for row in rows:
            try:
                times.append(_time(row.get('time')) if row.get('time') is not None else None)
            except (ValueError, TypeError, OverflowError):
                times.append(None)
            values = [_number(row.get(k)) for k in ('open', 'high', 'low', 'close')]
            valid = (all(v is not None and v > 0 for v in values)
                     and values[2] <= min(values[0], values[3]) <= max(values[0], values[3]) <= values[1])
            invalid += not valid
            flat += valid and values[1] == values[2]
            repeats += previous == values
            previous = values
        gaps = sum(a is not None and b is not None and (b-a).total_seconds() > interval * 1.5
                   for a, b in zip(times, times[1:]))
        disorder = sum(a is not None and b is not None and b <= a for a, b in zip(times, times[1:]))
        age = (now-times[-1]).total_seconds() if times[-1] else None
        spread = _number(ctx.get('spread_points'))
        flags = []
        if invalid: flags.append('invalid_ohlc')
        if any(t is None for t in times): flags.append('missing_time')
        if disorder: flags.append('non_monotonic_time')
        if age is not None and age > interval*3: flags.append('stale_feed')
        if age is not None and age < 0: flags.append('future_bar')
        if gaps: flags.append('data_gap')
        if flat or repeats: flags.append('flat_bars')
        if spread is None: flags.append('no_spread_data')
        elif spread < 0 or spread > float(ctx.get('max_spread_points', 50)): flags.append('spread_spike')
        severe = bool(invalid or disorder or 'stale_feed' in flags or 'future_bar' in flags
                      or gaps >= max(3, len(rows)*.1)
                      or flat >= max(3, len(rows)*.2) or repeats >= max(3, len(rows)*.2))
        verdict = 'data_unreliable' if severe else ('data_degraded' if flags else 'data_ok')
        return _result(f'{verdict}: {len(rows)} bars, {gaps} gaps',
                       dict(verdict=verdict, flags=flags, bars=len(rows), age_s=age,
                            gaps=gaps, flat_bars=flat, repeated_bars=repeats,
                            invalid_bars=invalid, spread_points=spread))

    def _job_volatility(self, ctx, now, key):
        frame = self._frame(ctx, 30)
        library = _module('indicators.library')
        if frame is None or library is None:
            return _missing('at least 30 bars and indicator library for ATR(14)')
        atr = library.atr(frame, period=14).dropna().tail(250)
        if len(atr) < 2:
            return _missing('ATR history')
        latest = float(atr.iloc[-1])
        percentile = float((atr < latest).sum() + .5*(atr == latest).sum()) / len(atr) * 100
        posture = '等待：极端波动，避免追价' if percentile >= 95 else (
            '等待：低波动压缩' if percentile <= 5 else '观察：按风控预算评估仓位')
        return _result(f'ATR(14)={latest:.4f}, percentile={percentile:.1f}; {posture}',
                       dict(atr=latest, percentile=percentile, samples=len(atr), posture=posture))

    def _job_session(self, ctx, now, key):
        from zoneinfo import ZoneInfo
        london = now.astimezone(ZoneInfo('Europe/London'))
        ny = now.astimezone(ZoneInfo('America/New_York'))
        sessions = []
        if now.weekday() < 5:
            if 0 <= now.hour < 9: sessions.append('Asia')
            if 8 <= london.hour < 17: sessions.append('London')
            if 8 <= ny.hour < 17: sessions.append('New York')
        overlap = 'London' in sessions and 'New York' in sessions
        note = '伦敦/纽约重叠窗口' if overlap else '非伦敦/纽约重叠窗口'
        return _result(f'{", ".join(sessions) or "off-session/weekend"}; {note}',
                       dict(sessions=sessions, overlap=overlap, utc=now.isoformat(),
                            note='Clock windows only; actual liquidity/holidays not measured'))

    def _job_structure(self, ctx, now, key):
        frame = self._frame(ctx, 50)
        library, combos = _module('indicators.library'), _module('indicators.combos')
        if frame is None or library is None or combos is None:
            return _missing('50 bars, indicator/combo modules')
        last = frame.iloc[-1]
        combo = combos.get_combo('trend_combo')['signal'](frame).iloc[-1]
        facts = dict(close=float(last['close']), high_20=float(frame.high.tail(20).max()),
                     low_20=float(frame.low.tail(20).min()),
                     ema_20=float(library.ema(frame, 20).iloc[-1]),
                     ema_50=float(library.ema(frame, 50).iloc[-1]),
                     rsi_14=float(library.rsi(frame, 14).iloc[-1]),
                     trend_combo=_safe(combo.to_dict()),
                     as_of=self._records(ctx)[-1].get('time'))
        return _result(f"结构事实: close={facts['close']}, 20-bar range={facts['low_20']}..{facts['high_20']}", facts)

    def _job_positions(self, ctx, now, key):
        positions = self._positions(ctx)
        module = _module('core.orchestrator')
        if positions is None or module is None:
            return _missing('paper positions/orchestrator')
        if len(positions) > 500:
            return _result('持仓扫描阻塞：超过 500 上限，不能评估不完整篮子',
                           dict(positions=len(positions), scanned=0, limit=500), kind='blocked')
        proposals, missing_quotes = [], []
        # Basket rules must see all positions of this symbol together.
        groups = {}
        for position in positions:
            groups.setdefault(position.get('symbol', ctx.get('symbol', 'XAUUSD')), []).append(position)
        for symbol, group in groups.items():
            quote = ctx.get('prices_by_symbol', {}).get(symbol)
            if quote is None and symbol == ctx.get('symbol', 'XAUUSD'):
                quote = ctx.get('tick')
            # An empty/NaN/nonpositive quote is not evidence for a hold.
            # Refuse the entire symbol group if its basket cannot be priced.
            if quote is None or any(
                    (module._exit_price(p, quote) or 0) <= 0 for p in group):
                missing_quotes.extend(p.get('ticket') for p in group)
                continue
            actions = module.orchestrate(group, quote, configs=ctx.get('orchestrator_config'), now=now)
            proposals.extend(actions)
            acted = {a.get('ticket') for a in actions}
            proposals.extend(dict(type='hold', ticket=p.get('ticket'), symbol=symbol,
                                  reason='No orchestrator rule triggered; revalidate before acting')
                             for p in module._valid_positions(group)
                             if p.get('ticket') is not None and p.get('ticket') not in acted)
        return _result(f'持仓扫描 {len(positions)}; {len(proposals)} PROPOSALS; 缺报价 {len(missing_quotes)}',
                       dict(positions=len(positions), missing_quotes=missing_quotes,
                            scanned=min(len(positions), 500)),
                       kind='proposal' if proposals else ('no_data' if missing_quotes else 'work'),
                       proposals=proposals)

    def _job_review(self, ctx, now, key):
        trades = self._journal(ctx)
        module = _module('core.trade_journal')
        if not trades or module is None:
            return _missing('closed trade journal')
        summary = module.summarize(trades[-2000:])
        mistakes = Counter()
        for trade in trades[-2000:]:
            tags = trade.get('mistakes', trade.get('mistake_tags', [])) or []
            if isinstance(tags, str): tags = [tags]
            mistakes.update(set(str(tag) for tag in tags))
        patterns = [dict(pattern=tag, count=count, evidence='explicit journal mistake tag')
                    for tag, count in mistakes.most_common() if count >= 2]
        for reason, stats in summary.get('per_exit_reason', {}).items():
            if stats['losing_trades'] >= 2:
                patterns.append(dict(pattern=reason, count=stats['losing_trades'],
                                     evidence='repeated losing exit; not proof of a mistake'))
        return _result(f"复盘 {summary['total_trades']} trades; repeated patterns={len(patterns)}",
                       dict(summary=summary, patterns=patterns,
                            note='Only explicit tags establish mistakes; losses alone do not'))

    def _job_miner(self, ctx, now, key):
        if not self.reports_dir.is_dir():
            return _missing('backtest reports directory')
        candidates, errors, scanned = [], [], 0
        for path in islice(self.reports_dir.rglob('*.json'), 100):
            if path.stat().st_size > 5_000_000:
                errors.append(dict(report=str(path), reason='file exceeds 5MB scan limit'))
                continue
            try:
                data = json.loads(path.read_text(encoding='utf-8'))
                scanned += 1
                if not isinstance(data, dict): continue
                rows = data.get('strategies', [])
                if isinstance(rows, dict): rows = list(rows.values())
                mining = data.get('mining', {})
                if isinstance(mining, dict):
                    for name, block in mining.items():
                        if isinstance(block, dict):
                            rows = list(rows) + [dict(row, key=name) for row in block.get('top_results', []) if isinstance(row, dict)]
                for row in rows:
                    if not isinstance(row, dict): continue
                    recommendation = row.get('recommendation') or row.get('label')
                    label = recommendation.get('label') if isinstance(recommendation, dict) else recommendation
                    metrics = row.get('metrics')
                    if label == 'OBSERVE' and isinstance(metrics, dict) and any(_number(v) is not None for v in metrics.values()):
                        candidates.append(dict(key=row.get('key', row.get('name')), metrics=metrics,
                                               recommendation='OBSERVE', report=str(path), params=row.get('params')))
            except (ValueError, TypeError, OSError) as exc:
                errors.append(dict(report=str(path), reason=type(exc).__name__))
        return _result(f'报告扫描 {scanned}; OBSERVE candidates={len(candidates)}',
                       dict(candidates=candidates[:100], scanned_reports=scanned, errors=errors,
                            note='Historical report evidence only; no adoption or deployment'),
                       kind='work' if scanned else 'no_data')

    def _job_portfolio(self, ctx, now, key):
        positions = self._positions(ctx)
        if positions is None:
            return _missing('open positions')
        exposure = {}
        for position in positions[:500]:
            symbol = position.get('symbol', 'unknown')
            row = exposure.setdefault(symbol, dict(gross_lots=0., net_lots=0., positions=0))
            volume = _number(position.get('volume', position.get('lot')))
            side = position.get('action', position.get('side'))
            direction = 1 if side in (1, 'buy', 'long') else (-1 if side in (-1, 'sell', 'short') else None)
            row['positions'] += 1
            if volume is not None:
                row['gross_lots'] += abs(volume)
                if direction is not None: row['net_lots'] += direction*volume
        returns = ctx.get('returns_by_symbol')
        correlation = None
        if returns:
            try:
                pandas = importlib.import_module('pandas')
            except ImportError:
                return _result('组合敞口已计算；相关性模块不可用',
                               dict(exposure=exposure, correlation=None,
                                    correlation_note='pandas not available'))
            # Timestamp-indexed returns align by timestamp, never by guessed order.
            frame = pandas.DataFrame({symbol: values for symbol, values in returns.items()
                                      if symbol in exposure and isinstance(values, dict)})
            if len(frame) >= 20:
                correlation = frame.corr(min_periods=20).to_dict()
        return _result(f'组合敞口: {len(positions)} positions, {len(exposure)} symbols',
                       dict(exposure=exposure, correlation=correlation,
                            correlation_note='Timestamp-aligned returns required (20+ samples)' if correlation is None else 'Pearson returns correlation',
                            units='Lots per symbol; cross-symbol notional risk is not comparable'))

    def _job_hunter(self, ctx, now, key):
        hunter = self.hunter
        if hunter is None:
            module = _module('ai.strategy_hunter')
            # Avoid creating a registry/lock file when the pipeline isn't wired.
            path = _ROOT / 'backend/data/strategy_candidates.json'
            if module is None or not path.exists():
                return _missing('strategy hunter candidate registry')
            data = json.loads(path.read_text(encoding='utf-8'))
            candidates = data.get('candidates', [])
        else:
            candidates = hunter.list_candidates()
        stages = Counter(c.get('stage', 'unknown') for c in candidates)
        awaiting = [dict(id=c.get('id'), title=c.get('title'), stage=c.get('stage'),
                         needs='spec' if c.get('stage') == 'discovered' else 'backtest')
                    for c in candidates if c.get('stage') in ('discovered', 'specced', 'pending_code')]
        return _result(f'猎手 pipeline: {len(candidates)} candidates; awaiting={len(awaiting)}',
                       dict(by_stage=dict(stages), awaiting=awaiting[:100],
                            candidates=[{k: c.get(k) for k in ('id', 'title', 'stage')} for c in candidates[:100]]))

    def _job_manager(self, ctx, now, key):
        module = _module('ai.strategy_manager')
        if module is None:
            return _missing('strategy manager module')
        original = self.manager or module.get_manager()
        if not isinstance(original, module.StrategyManagerAgent):
            return _missing('proposal-safe StrategyManagerAgent adapter')
        # Its normal review auto-pauses in paper mode. A detached view keeps
        # paper trade attribution but refuses every lifecycle write.
        with original._lock:
            view = copy.copy(original)
            view._state = copy.deepcopy(original._state)
            view.config = copy.copy(original.config)
        view._lock = threading.RLock()
        view._last_review = {}
        view.set_state = MethodType(lambda self, *args, **kwargs: {'ok': False, 'proposal_only': True}, view)
        trades = self._journal(ctx)
        if trades is None:
            return _missing('strategy review journal')
        review = view.review(trades=trades, with_ai=False)
        proposals = [dict(type='strategy_lifecycle', **rec) for rec in review.get('recommendations', [])
                     if rec.get('action') != 'keep']
        return _result(f"策略评审: {len(review.get('scorecards', []))} scorecards; {len(proposals)} proposals",
                       dict(review=review, proposal_only=True), proposals=proposals)

    def _job_news(self, ctx, now, key):
        path = ctx.get('calendar_path') or self.calendar_path
        module = _module('core.news_filter')
        if not path or not Path(path).is_file() or module is None:
            return _missing('owner-supplied calendar file; blackout state unknown')
        events = module.load_events(path)
        blocked, event = module.is_blocked(now, events)
        return _result(f'新闻 blackout={blocked}; calendar events={len(events)}',
                       dict(blocked=blocked, event=event.to_dict() if event else None,
                            events=len(events), source=str(path),
                            note='Calendar file only; completeness/freshness not guaranteed'))

    def _job_brief(self, ctx, now, key):
        fields = {
            'macro_economist': ('macro',), 'sentiment_analyst': ('sentiment',),
            'market_analyst': ('signal', 'indicators_snapshot'),
            'strategist': ('signal', 'strategy_context'),
            'execution_officer': ('tick', 'spread_points', 'signal'),
            'risk_officer': ('risk', 'account', 'signal'),
            'coordinator': ('signal', 'council_result'),
        }[key]
        brief = {field: _safe(ctx[field]) for field in fields if ctx.get(field) is not None}
        if not brief and key == 'market_analyst':
            rows = self._records(ctx)
            if rows:
                brief = dict(latest_closed_bar=rows[-1], bars=len(rows))
        if not brief:
            return _missing(f'{key}: {", ".join(fields)}; abstain')
        # Limit untrusted/context-heavy inputs without an external model call.
        encoded = json.dumps(brief, ensure_ascii=False, allow_nan=False)
        detail = dict(context=brief) if len(encoded) <= 6000 else dict(context_excerpt=encoded[:6000], truncated=True)
        detail.update(stance='abstain', note='Context brief only; no approval or execution authority',
                      events=ctx.get('events', [])[-5:])
        return _result(f'{key}: context brief ({", ".join(brief)}); awaiting decision gate', detail)


__all__ = ['WorkerRuntime']
