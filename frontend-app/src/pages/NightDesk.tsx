import { useEffect, useMemo, useRef, useState, useSyncExternalStore, type CSSProperties } from 'react';
import DualPrice, { useDualQuotes } from '../components/DualPrice';
import { useMotionAllowed } from '../components/LivingMotion';
import { retainSample } from '../components/livingSamples';
import { workEngine, CREW_ROLES, type CrewRole } from '../Strategy/workEngine';
import { MODULES } from '../Strategy/dispatch/accounts';
import { getLiveSnapshot, subscribeLive, strategyStats, resetLivePaper, SPOT_LABEL, BROKER_LABEL } from '../Strategy/liveRuntime';
import { paperTrader } from '../Strategy/paperTrader';
import { signalBus } from '../Strategy/signalBus';
import SimStatus from '../components/SimStatus';
import { MARQUEE_LOOP_SECONDS } from './marketTape';
import { riskEngine } from '../Risk/riskEngine';
import { isAgentEvent, type AgentEvent } from '../types/events';
import { createMockTeam, fetchTeamSnapshot, type TeamSnapshot } from '../services/agentTeam';
import { getQuotes, subscribe, type QuoteSnapshot } from '../services/quotes';
import { buildTerminalLog, exposure, notionalPct } from './nightDeskModel';

const fmt = (n: number | null | undefined, digits = 2) => n == null || !Number.isFinite(n) ? '—' : n.toLocaleString('en-US', { minimumFractionDigits: digits, maximumFractionDigits: digits });
const signed = (n: number | null | undefined, suffix = '') => n == null ? '—' : `${n >= 0 ? '+' : ''}${fmt(n)}${suffix}`;
const time = (ts: number | string) => new Date(ts).toISOString().slice(11, 19);
const today = (ts: number) => new Date(ts).toISOString().slice(0, 10);
const SYMBOLS = ['XAUUSD', 'XAGUSD', 'EURUSD', 'GBPUSD', 'USDJPY', 'US30', 'NAS100'];
// Eight pipeline views of the existing roster, not eight new trading agents.
const ROLES: { role: string; id: string; crew?: CrewRole; color: string; icon: string; anchor?: string }[] = [
  { role: 'SCANNER', id: 'sentinel', crew: 'scout', color: '#e6db69', icon: '⌕', anchor: 'chart' },
  { role: 'VOLATILITY', id: 'volatility', color: '#6caaff', icon: '◈' },
  { role: 'PRICER', id: 'analyst', crew: 'analyst', color: '#b894ff', icon: '▣', anchor: 'signals' },
  { role: 'RANKER', id: 'strategist', crew: 'analyst', color: '#f19bdf', icon: '▰' },
  { role: 'SKEPTIC', id: 'risk', crew: 'risk_officer', color: '#ff5289', icon: '△', anchor: 'risk' },
  { role: 'RISK', id: 'portfolio', crew: 'manager', color: '#bba0f4', icon: '◇' },
  { role: 'EXECUTOR', id: 'executor', crew: 'executor', color: '#51efba', icon: '↗', anchor: 'positions' },
  { role: 'LOGGER', id: 'review', crew: 'sentinel', color: '#48dfdc', icon: '▤', anchor: 'log' },
];
const funnelDots = Array.from({ length: 7 }, (_, row) => Array.from({ length: 23 - row * 2 }, (_, col) => ({ x: 28 + row * 8 + col * 8, y: 9 + row * 9, row }))).flat();

function MarketTape({ quotes }: { quotes: QuoteSnapshot }) {
  return <div className="gt-ticker" role="marquee" aria-label="市场行情带，百分比为首个实时 tick 以来变化">
    <div className="gt-tape-track" style={{animationDuration:`${MARQUEE_LOOP_SECONDS}s`}}>{[0, 1].map(copy => <div className="gt-tape-copy" key={copy} aria-hidden={copy === 1 || undefined}>
      {SYMBOLS.map(symbol => { const q = quotes.find(q => q.symbol === symbol+'.s'); return <span className="gt-tick" key={symbol}>
        <b>{symbol}.s</b><span>{q ? fmt(q.mid, symbol==='USDJPY'?3: symbol==='EURUSD'||symbol==='GBPUSD'?5:2) : '—'}</span><span className={q && q.change_pct < 0 ? 'gt-down' : 'gt-up'}>{q ? signed(q.change_pct, '%') : '—'}</span>
      </span>; })}
    </div>)}</div><span className="gt-tape-status">行情 · {quotes.length ? quotes.some(q=>q.stale) ? 'STALE' : quotes[0].status : '离线 · 无实时报价'}</span>
  </div>;
}

export default function NightDesk({onChart}: {onChart?:()=>void} = {}) {
  const crew = useSyncExternalStore(workEngine.subscribe, workEngine.getSnapshot, workEngine.getSnapshot);
  const dual = useDualQuotes();
  const live = useSyncExternalStore(subscribeLive, getLiveSnapshot, getLiveSnapshot);
  const motion = useMotionAllowed();
  const [paper, setPaper] = useState(() => paperTrader.getState());
  const [quotes, setQuotes] = useState<QuoteSnapshot>(getQuotes);
  const [team, setTeam] = useState<TeamSnapshot>(() => createMockTeam());
  const [teamError, setTeamError] = useState('');
  const [busLog, setBusLog] = useState(() => signalBus.getLog());
  const [signal, setSignal] = useState<AgentEvent | null>(null);
  const [alert, setAlert] = useState<AgentEvent | null>(null);
  const [now, setNow] = useState(Date.now);
  const [visible, setVisible] = useState(() => !document.hidden);
  const started = useRef(Date.now());
  const logRef = useRef<HTMLDivElement>(null);
  const following = useRef(true);
  const [follow, setFollow] = useState(true);
  const primary = {...dual.broker,price:dual.broker.bid!==null&&dual.broker.ask!==null?(dual.broker.bid+dual.broker.ask)/2:null};
  const price = primary.price;
  const source = `${dual.primarySource}:${primary.status}`;
  const [series, setSeries] = useState<{ source: string; points: { ts: number; value: number }[] }>({ source, points: [] });

  useEffect(() => {
    const unsubscribePaper = paperTrader.subscribe(() => setPaper(paperTrader.getState()));
    const unsubscribeQuotes = subscribe(setQuotes);
    const unsubscribeBus = signalBus.subscribe(event => {
      if (isAgentEvent(event)) {
        if (event.type === 'RISK_ALERT') setAlert(event);
        else setSignal(event);
      }
      setBusLog(signalBus.getLog());
    }, -500);
    return () => { unsubscribePaper(); unsubscribeQuotes(); unsubscribeBus(); };
  }, []);
  useEffect(() => {
    let timer: ReturnType<typeof setInterval> | undefined;
    const tick = () => {
      setNow(Date.now());
      const entries = signalBus.getLog();
      setBusLog(previous => {
        const a = previous[previous.length - 1], b = entries[entries.length - 1];
        return previous.length === entries.length && a?.ts === b?.ts && a?.summary === b?.summary ? previous : entries;
      });
    };
    const visibility = () => {
      setVisible(!document.hidden);
      if (timer) clearInterval(timer);
      if (!document.hidden) { tick(); timer = setInterval(tick, 1000); }
    };
    visibility();
    document.addEventListener('visibilitychange', visibility);
    return () => { if (timer) clearInterval(timer); document.removeEventListener('visibilitychange', visibility); };
  }, []);
  useEffect(() => {
    let disposed = false, busy = false;
    const load = async () => {
      if (disposed || busy || document.hidden) return;
      busy = true;
      try {
        const result = await fetchTeamSnapshot();
        if (!disposed) { setTeam(result); setTeamError(result.source === 'MOCK' ? 'ROSTER 本地静态名册 · 本地工作状态单独观测' : ''); }
      } catch { if (!disposed) setTeamError('ROSTER STALE · 保留最近名册'); }
      finally { busy = false; }
    };
    const resume = () => { if (!document.hidden) void load(); };
    void load();
    const timer = setInterval(() => void load(), 15000);
    document.addEventListener('visibilitychange', resume);
    return () => { disposed = true; clearInterval(timer); document.removeEventListener('visibilitychange', resume); };
  }, []);
  useEffect(() => {
    if (document.hidden) return;
    setSeries(previous => retainSample(previous, source,
      price !== null && primary.ts !== null && !primary.stale && primary.status !== 'disconnected'
        ? { ts: primary.ts, value: price } : null, 180));
  }, [source, price, primary.ts, primary.stale, primary.status]);

  const rows = useMemo(() => buildTerminalLog(crew.log, busLog, paper), [crew.log, busLog, paper]);
  const logSignature = `${rows.length}:${rows[rows.length - 1]?.id}:${rows[rows.length - 1]?.reason}`;
  useEffect(() => { if (following.current && logRef.current) logRef.current.scrollTop = logRef.current.scrollHeight; }, [logSignature, visible]);
  const day = today(now), risk = riskEngine.getDailyStats(), used = exposure(paper);
  const recentRisk = [...busLog].reverse().find(e => e.kind === 'risk-alert');
  const riskBlocked = riskEngine.emergencyStopped || paper.atrPercentile === null || paper.atrPercentile > riskEngine.config.maxAtrPercentile
    || paper.consecutiveLosses >= riskEngine.config.maxConsecutiveLosses
    || paper.dailyHalted || paper.dayStartEquity - paper.account.equity >= 30
    || paper.positions.length >= riskEngine.config.maxPositions;
  const closed = paper.closedTrades[paper.closedTrades.length - 1];
  const trade = paper.positions[paper.positions.length - 1] ?? closed;
  const tradeClosed = !!trade && 'exit_price' in trade;
  const latest = rows[rows.length - 1];
  const latestTask = [...crew.running, ...crew.queued][0];
  const statusText = latest && (!latestTask || latest.ts >= (latestTask.startedAt ?? latestTask.queuedAt))
    ? `${latest.tag === 'ENTER' ? 'EXECUTOR · ENTERED' : latest.tag === 'EXIT' ? 'EXECUTOR · EXITED' : latest.tag} ${latest.symbol} · ${latest.reason}`
    : latestTask ? `${latestTask.role.toUpperCase()} · ${latestTask.title} · ${latestTask.detail}` : 'CREW · 等待行情与本地任务';
  const elapsed = Math.floor((now - started.current) / 1000);
  const sessionClock = `${String(Math.floor(elapsed / 3600)).padStart(2, '0')}:${String(Math.floor(elapsed / 60) % 60).padStart(2, '0')}:${String(elapsed % 60).padStart(2, '0')}`;
  const hour = new Date(now).getUTCHours(), weekDay = new Date(now).getUTCDay();
  const sessionName = weekDay === 0 || weekDay === 6 ? 'WEEKEND' : hour < 7 ? 'ASIA' : hour < 13 ? 'LONDON' : hour < 17 ? 'LONDON / NY' : hour < 22 ? 'NEW YORK' : 'ROLLOVER';
  const dayPnl = paper.dayKey === day ? paper.account.equity - paper.dayStartEquity : null;
  const points = series.source === source ? series.points : [];
  const sampleChange = points.length > 1 ? (points[points.length - 1].value / points[0].value - 1) * 100 : null;
  const low = Math.min(...points.map(p => p.value)), high = Math.max(...points.map(p => p.value));
  const path = points.map((p, i) => `${8 + i / Math.max(1, points.length - 1) * 384},${88 - (high === low ? .5 : (p.value - low) / (high - low)) * 68}`).join(' ');
  const scanSymbols = quotes.filter(q => q.source === 'live' && !q.stale).map(q => q.symbol);
  if (primary.status !== 'disconnected' && !primary.stale && !scanSymbols.includes('XAUUSD')) scanSymbols.unshift('XAUUSD');
  const allTrades = paper.account.closed_trades ?? 0;
  const passCount = risk.passed;

  function agentState(config: typeof ROLES[number]) {
    const task = config.crew ? crew.running.find(t => t.role === config.crew) : undefined;
    const queued = config.crew ? crew.queued.find(t => t.role === config.crew) : undefined;
    const result = config.crew ? [...crew.log].reverse().find(t => t.role === config.crew) : undefined;
    const remote = team.source === 'api' ? team.tasks.find(t => t.agent_id === config.id && t.state !== 'done') : undefined;
    if (crew.paused) return { chip: 'PAUSED', text: task?.detail ?? '页面隐藏 · 本地工作引擎暂停', scope: 'LOCAL' };
    if (config.role === 'EXECUTOR' && paper.positions.length) return { chip: 'LIVE', text: `${paper.positions.length} PAPER open · ${trade?.symbol} ${trade?.action === 'buy' ? 'LONG' : 'SHORT'} · ${fmt(trade?.lot)} lots`, scope: 'PAPER SIM' };
    if (config.role === 'SKEPTIC' && riskEngine.emergencyStopped) return { chip: 'VETO', text: 'Emergency stop active · 禁止入场', scope: 'LOCAL RISK' };
    if (task) return { chip: task.status === 'travelling' ? 'EN ROUTE' : config.role === 'SCANNER' ? 'SCAN' : config.role === 'LOGGER' ? 'WRITE' : 'WORK', text: task.detail, scope: `CREW · ${CREW_ROLES[task.role].name}` };
    if (queued) return { chip: 'QUEUED', text: queued.detail, scope: 'LOCAL CREW' };
    if (remote) return { chip: remote.state === 'blocked' ? 'VETO' : remote.state === 'working' ? 'WORK' : remote.state === 'awaiting_approval' ? 'WAIT' : 'QUEUED', text: remote.text, scope: 'ROSTER API' };
    const profile = team.source === 'api' ? team.profiles.find(p => p.id === config.id) : undefined;
    if (profile && profile.status !== 'idle' && !['SKEPTIC', 'EXECUTOR'].includes(config.role)) {
      return { chip: profile.status === 'awaiting_approval' ? 'WAIT' : 'WORK',
        text: profile.status === 'awaiting_approval' ? '同事服务：等待审批 · 未提供当前任务内容' : '同事服务：工作中 · 未提供当前任务内容', scope: 'ROSTER API' };
    }
    switch (config.role) {
      case 'SCANNER': return { chip: scanSymbols.length ? 'WATCH' : 'IDLE', text: scanSymbols.length ? `观察 ${scanSymbols.join(' · ')} · 不生成交易` : '等待有效行情 · 不使用静态参考扫描', scope: 'FEED' };
      case 'VOLATILITY': return { chip: paper.atrPercentile === null ? 'UNKNOWN' : 'WATCH', text: `ATR percentile ${fmt(paper.atrPercentile, 1)} / cap ${riskEngine.config.maxAtrPercentile} · 缺失时禁止入场`, scope: 'PAPER RISK' };
      case 'PRICER': return { chip: price !== null && !primary.stale ? 'WATCH' : 'IDLE', text: `XAUUSD ${fmt(price)} · ${dual.primarySource.toUpperCase()} ${primary.stale ? 'STALE' : primary.status.toUpperCase()}`, scope: 'QUOTE · 非估值模型' };
      case 'RANKER': return { chip: signal ? 'WATCH' : 'IDLE', text: signal ? `${signal.strategyKey} · confidence ${fmt(signal.confidence * 100, 1)}% · ${signal.reason}` : '等待 signalBus 候选 · 尚无排名输出', scope: 'SIGNAL BUS' };
      case 'SKEPTIC': return { chip: riskBlocked ? 'VETO' : recentRisk ? 'WATCH' : 'IDLE', text: riskBlocked ? `入场闸门未满足 · ATR ${fmt(paper.atrPercentile, 1)} · losses ${paper.consecutiveLosses}/${riskEngine.config.maxConsecutiveLosses}` : alert?.reason ?? recentRisk?.summary ?? '等待候选核验 · 当前状态不等于放行', scope: 'LOCAL RISK' };
      case 'RISK': return { chip: paper.positions.length ? 'WATCH' : 'IDLE', text: `止损风险 ${fmt(used.stopRiskPct)}% eq · lot cap ${fmt(riskEngine.config.hardMaxLot)} · 连亏 ${paper.consecutiveLosses}`, scope: 'PAPER EXPOSURE' };
      case 'EXECUTOR': return { chip: 'FLAT', text: result?.detail ?? '无 PAPER 持仓 · 等待风控通过的信号', scope: 'PAPER SIM' };
      default: return { chip: 'IDLE', text: result?.detail ?? `${crew.log.length} 条本地任务结果 · 等待归档`, scope: 'WORK LOG' };
    }
  }

  return <main className="gold-terminal" data-motion={motion && visible} aria-label="GOLD TERMINAL 交易工作台">
    <MarketTape quotes={quotes} />
    {onChart && <button className="owner-chart-link" onClick={onChart}>XAUUSD.s <span>打开图表 ↗</span></button>}
    <header className="gt-header">
      <div className="gt-brand"><div className="gt-mark" aria-hidden="true">Au<span>79</span></div><div><p className="gt-eyebrow">PRECISION OVER PREDICTION</p><h1><span>GOLD</span> TERMINAL</h1><div className="gt-running"><i className={crew.paused ? '' : 'gt-live-dot'} />{crew.paused ? 'paused' : 'running'} <time>{sessionClock}</time><span className="gt-badge">PAPER / SIM</span></div></div></div>
      <div className="gt-account" data-agent-exclude="true"><span className="gt-eyebrow">BALANCE · {paper.account.currency}</span><strong>${fmt(paper.account.balance)}</strong><small>PAPER EQUITY ${fmt(paper.account.equity)}</small><button type="button" onClick={resetLivePaper}>重置模拟盘</button><div className="gt-record"><span><b>{allTrades}</b> trades</span><span className="gt-up"><b>{paper.wins}</b> wins</span><span className="gt-down"><b>{paper.losses}</b> losses</span></div></div>
      <div className="gt-status" role="status"><span className="gt-status-label">DESK /</span><span>{statusText}</span></div>
    </header>

    <DualPrice spotAnchor="chart" />
    <p className="gt-provenance">{SPOT_LABEL} · {live.status}<br />{BROKER_LABEL}<br />M5 {live.bars.length}/500 · {live.seedLabel} · live {live.bars.filter(b => b.provenance === 'live').length} 根 · {live.armed ? '双策略已就绪 / ARMED（等待闭合 M5）' : '策略暖机中'}</p>
    <div className="gt-provenance"><span>{day} UTC · 浏览器 PAPER SIM · 初始 $2000 · 原双策略日损 $30 / 新模块各 $15</span><span>{teamError || (team.source === 'api' ? 'ROSTER API' : 'ROSTER 本地静态名册')} · 静态参考无日期</span></div>

    <div className="gt-workspace">
      <section className="gt-agents" aria-labelledby="gt-agents-title">
        <div className="gt-zone-head"><h2 id="gt-agents-title">AGENTS</h2><span>8 PIPELINE VIEWS</span><span>CREW {crew.running.length}/6</span></div>
        <div className="gt-agent-list">{ROLES.map(config => {
          const profile = team.profiles.find(p => p.id === config.id), state = agentState(config);
          return <article key={config.role} className="gt-agent" data-agent-anchor={config.anchor} style={{ '--agent-color': config.color } as CSSProperties} data-state={state.chip}>
            <div className="gt-agent-head"><span className="gt-agent-icon" aria-hidden="true">{config.icon}</span><h3>{config.role}<small>{profile?.name ?? config.id}</small></h3><span className="gt-chip">{state.chip}</span></div>
            <p title={state.text}>{state.text}</p><div className="gt-agent-foot"><span>{config.id} · {team.source === 'MOCK' ? '本地静态名册' : '名册 API'}</span><span>{state.scope}</span></div>
          </article>;
        })}</div>
      </section>

      <div className="gt-desk-main">
        <section className="gt-panel gt-funnel" data-agent-anchor="signals" aria-labelledby="gt-funnel-title">
          <div className="gt-panel-head"><h2 id="gt-funnel-title">BOT DESK <span>SCAN → PRICE → RANK → KILL → EXEC → LOG</span></h2><span>checked <b>{risk.checked}</b></span></div>
          <div className="gt-scan-row"><span className="gt-eyebrow">OBSERVING</span>{scanSymbols.length ? scanSymbols.map(symbol => <span className="gt-symbol" key={symbol}>{symbol}<i className="gt-live-dot" /></span>) : <span className="gt-muted">NO FRESH FEED · 等待源行情</span>}{primary.status === 'demo' && <span className="gt-badge">无行情</span>}</div>
          <div className="gt-funnel-body">
            <div className="gt-node gt-kill" data-agent-anchor="risk"><div className="gt-node-orbit"><span aria-hidden="true">△</span></div><strong>SKEPTIC</strong><span>{riskBlocked ? 'GATE CLOSED' : 'AWAIT CHECK'}</span><b>{risk.killed} KILLED</b></div>
            <div className="gt-flow"><div className="gt-price-input">XAUUSD <strong>{fmt(price)}</strong><small>{dual.primarySource.toUpperCase()} · {primary.stale ? 'STALE' : primary.status.toUpperCase()}</small></div><div className="gt-flow-line"><i /><i /><i /><i /><i /><i /><i /></div><p>pass → size → enter</p><svg viewBox="0 0 240 74" aria-hidden="true" className="gt-dot-funnel">{funnelDots.map((d, i) => <rect key={i} x={d.x} y={d.y} width="4" height="4" rx=".5" fill={d.row < 2 ? '#48dfb5' : d.row < 4 ? '#a78bfa' : '#ff5289'} opacity={crew.running.length ? .65 : .24} />)}</svg><div className="gt-flow-counts"><span>{passCount} pass</span><span>{trade ? `${fmt(trade.lot)} lot` : '— size'}</span><span>{paper.positions.length} open</span></div></div>
            <div className="gt-node gt-exec" data-agent-anchor="positions"><div className="gt-node-orbit"><span aria-hidden="true">↗</span></div><strong>EXECUTOR</strong><span>{paper.positions.length ? 'LIVE · PAPER' : 'FLAT'}</span><b>{paper.positions.length} OPEN</b></div>
          </div>
          <div className="gt-funnel-stats"><div><span>▤ LOGGER</span><strong>line #{crew.log.length}</strong><small>保留最近 200 任务</small></div><div><span>◇ RISK · EXPOSURE / EQ</span><strong>{fmt(used.notionalPct)}<em>%</em></strong><small>notional · stops {fmt(used.stopRiskPct)}% eq</small></div><div><span>• EQUITY · TODAY</span><strong className={dayPnl !== null && dayPnl < 0 ? 'gt-down' : 'gt-up'}>{signed(dayPnl)}</strong><small>{signed(dayPnl === null ? null : dayPnl / paper.dayStartEquity * 100, '%')} · USD{dayPnl === null ? ' · WAIT DAY ROLL' : ''}</small></div></div>
          <p className="gt-panel-note">UTC TODAY · checked / pass＝入场风控核验次数（含复核）；KILLED＝去重否决信号数。点阵为流程示意。</p>
        </section>

        <div className="gt-trade-grid">
          <section className="gt-panel gt-strategy-summary" aria-label="四模块模拟盘">{MODULES.map(s => {
            const stats = strategyStats(s.key);
            const position = paper.positions.find(p => p.magic === s.magic);
            const last = [...paper.closedTrades].reverse().find(p => p.magic === s.magic);
            return <article key={s.magic}><h3>{s.magic} · {s.name} · 运行中 (SIM)</h3><p>子权益 ${fmt(stats.equity)} · PnL {signed(stats.pnl + stats.floating)} · 胜率 {stats.winRate === null ? '—' : fmt(stats.winRate,1)+'%'} ({stats.trades} 笔)</p><p>{position ? `${position.action} ${position.lot} lot @ ${fmt(position.entry_price)} · SL ${fmt(position.sl)} · TP ${fmt(position.tp)}` : (s.magic>=52005?'空仓 · 等待闭合 H1 信号':'空仓 · 等待闭合 M5 信号')}{last ? ` · 最近 ${last.action} @ ${fmt(last.exit_price)} PnL ${signed(last.profit)}` : ' · 暂无已平仓'}</p></article>;
          })}</section>
          <section className="gt-panel gt-trade" data-agent-anchor="positions" aria-labelledby="gt-trade-title"><div className="gt-panel-head"><h2 id="gt-trade-title">TRADE <span>ENTRY vs EXIT</span></h2><span className="gt-up">{trade ? tradeClosed ? 'LAST CLOSED' : 'OPEN · PAPER' : 'FLAT'}</span></div>
            {trade ? <><div className="gt-trade-symbol"><strong>{trade.symbol}</strong><span className={`gt-badge ${trade.action === 'buy' ? 'gt-up' : 'gt-down'}`}>{trade.action === 'buy' ? 'LONG' : 'SHORT'}</span><b className={trade.profit < 0 ? 'gt-down' : 'gt-up'}>{signed(trade.profit)} USD</b></div>
              <dl className="gt-trade-data"><dt>entry</dt><dd>{fmt(trade.entry_price)}</dd><dt>exit</dt><dd>{tradeClosed ? fmt(closed.exit_price) : 'open'}</dd><dt>lot</dt><dd>{fmt(trade.lot)} lots</dd><dt>size</dt><dd>{fmt(notionalPct(trade))}% notional / entry eq</dd><dt>hard SL / TP</dt><dd>{fmt(trade.sl)} / {fmt(trade.tp)}</dd><dt>strategy</dt><dd>{trade.strategyKey}</dd><dt>reason</dt><dd>{trade.entryReason}</dd><dt>exit reason</dt><dd>{tradeClosed ? closed.exitReason : '—'}</dd></dl></> : <div className="gt-empty"><span>⌁</span><strong>WAITING FOR A FILL</strong><p>尚无本地 PAPER 交易。收到通过风控的信号后显示真实回执。</p></div>}
          </section>
          <div className="gt-results-column">
            <section className="gt-panel gt-result" aria-labelledby="gt-result-title"><div className="gt-panel-head"><h2 id="gt-result-title">RESULT</h2><span>PAPER SIM</span></div><dl><dt>START</dt><dd>${fmt(paper.initialBalance)}</dd><dt>NOW</dt><dd>${fmt(paper.account.balance)}</dd><dt>EQUITY</dt><dd>${fmt(paper.account.equity)}</dd></dl><div className="gt-result-record"><span><b className="gt-up">{paper.wins} W</b> / <b className="gt-down">{paper.losses} L</b></span><span>{allTrades ? `${fmt(paper.wins / allTrades * 100, 1)}%` : '—'} win rate</span></div></section>
            <section className="gt-panel gt-chart" aria-labelledby="gt-chart-title"><div className="gt-panel-head"><h2 id="gt-chart-title">XAUUSD <span>{dual.primarySource.toUpperCase()}</span></h2><span className={sampleChange !== null && sampleChange < 0 ? 'gt-down' : 'gt-up'}>{signed(sampleChange, '%')}</span></div>
              <svg viewBox="0 0 400 100" role="img" aria-label={`XAUUSD 当前来源 ${points.length} 个采样点；首个采样以来变化 ${signed(sampleChange, '%')}`}><path d="M8 24H392 M8 55H392 M8 88H392" stroke="#222735" fill="none" strokeDasharray="2 5" />{points.length > 0 && <polyline points={path} stroke={sampleChange !== null && sampleChange < 0 ? '#ff5289' : '#43d9ff'} strokeWidth="2" fill="none" vectorEffect="non-scaling-stroke" />}{points.length < 2 && <text x="200" y="51" textAnchor="middle" fill="#8b95aa" fontSize="12">等待连续源报价</text>}</svg><div className="gt-chart-note"><span>{primary.status === 'demo' ? '演示 · ' : ''}{points.length} TICKS · SINCE FIRST SAMPLE</span><span>24H — 未提供</span></div>
            </section>
          </div>
        </div>

        <SimStatus />
        <section className="gt-network" aria-label="行情网络状态"><strong><i className={!dual.spot.stale && dual.spot.status === 'live' ? 'gt-live-dot' : ''} />NETWORK</strong><span>SPOT <b>{fmt(dual.spot.price)}</b> <small>{dual.spot.status.toUpperCase()}{dual.spot.stale ? ' / STALE' : ''}</small></span><span>SPREAD <b>{fmt(dual.broker.spread)} USD</b></span><span>SESSION <b>{sessionName}</b></span><span className={primary.stale ? 'gt-down' : 'gt-up'}>{primary.status.toUpperCase()} {primary.stale ? 'STALE' : 'FEED'} · {time(now)} UTC</span></section>

        <section className="gt-panel gt-log-panel" data-agent-anchor="log" aria-labelledby="gt-log-title"><div className="gt-panel-head"><h2 id="gt-log-title">LOG <span>WORK ENGINE + PAPER TRADER + SIGNAL BUS</span></h2><span>{rows.length} LINES</span><button type="button" className="gt-follow" onClick={() => { following.current = true; setFollow(true); if (logRef.current) logRef.current.scrollTop = logRef.current.scrollHeight; }}>{follow ? '↓ FOLLOWING' : '↓ LATEST'}</button></div>
          <div className="gt-log" role="log" aria-label="任务与 PAPER 交易日志，最新在底部" aria-live="off" ref={logRef} onScroll={() => { const el = logRef.current; if (el) { following.current = el.scrollHeight - el.scrollTop - el.clientHeight < 48; setFollow(following.current); } }}>
            {!rows.length && <div className="gt-log-empty"><span>等待本地任务结果 / PAPER 交易事件…</span><small>事件不会通过演示计时器伪造</small></div>}
            {rows.map(row => <div key={row.id} className={`gt-log-row gt-log-${row.tag.toLowerCase()}`}><time dateTime={new Date(row.ts).toISOString()}>{time(row.ts)}</time><span className="gt-log-tag">{row.tag}</span><strong>{row.symbol}</strong><span className="gt-log-reason">{row.reason}{row.tag === 'VETO' || row.tag === 'FILTERED' ? <em> · not traded</em> : null}</span><span className="gt-log-size">{row.lot !== undefined ? `${fmt(row.lot)} lot · ${fmt(row.sizePct)}% eq*` : ''}</span>{row.pnl !== undefined && <b className={row.pnl < 0 ? 'gt-down' : 'gt-up'}>{signed(row.pnl)}</b>}</div>)}
          </div><div className="gt-log-foot"><span>UTC · LOCAL OBSERVATIONS / PAPER SIM · *notional ÷ entry equity</span><span>最新在底部 · bounded 300 lines</span></div>
        </section>
      </div>
    </div>
    <footer className="gt-footer"><span>GOLD TERMINAL / PAPER OBSERVATORY</span><span>行情观察 ≠ 下单授权 · 每单硬止损 · MAX {fmt(riskEngine.config.hardMaxLot)} LOT</span><span>{day} · {visible ? 'FOREGROUND' : 'HIDDEN / MOTION PAUSED'}</span></footer>
  </main>;
}
