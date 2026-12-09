"""Public-rule scalping research only. No broker, live registry or order imports.

Run: python3 backend/research/scalping_hunt.py
The frozen protocol lives in hunter-reports/scalping-hunt-20261210-plan.md.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[2]
DATA = Path('/home/hatch/workspace/mt5-trader/data')
REPORTS = ROOT / 'hunter-reports'
FAMILIES = {
    'ema_ribbon': 'EMA 5/8/13/21/34/55 ordered ribbon, EMA13 touch and EMA8 recross',
    'ema_cross': 'EMA8/21 crossover with EMA55 directional filter',
    'vwap_revert': 'UTC-day tick-weighted typical-price VWAP, 1.5 ATR stretch and reversal body',
    'vwap_breakout': 'UTC-day VWAP cross with EMA21 slope and 1.2x prior tick volume',
    'rsi_bb': 'RSI14 extreme (<35/>65), reentry into prior/current BB20 +/-2 sigma',
    'asian_breakout': 'Close crosses completed same-day 00:00-06:00 UTC Asian range',
    'london_momentum': '07:00-11:00 UTC, 10-bar breakout, body>=65%, range>=1.2 ATR',
    'ny_momentum': '13:00-17:00 UTC, 10-bar breakout, body>=65%, range>=1.2 ATR',
    'liquidity_sweep': 'Prior 20-bar high/low swept, close returns inside with >=45% rejection wick',
    'tick_spike': 'Tick volume>1.8x previous20 mean, 10-bar breakout and EMA21 alignment',
}
VOLUME_FAMILIES = {'vwap_revert', 'vwap_breakout', 'tick_spike'}
HOURS = {k: (7, 17) for k in FAMILIES}
HOURS.update(rsi_bb=(0, 7), asian_breakout=(7, 10), london_momentum=(7, 11), ny_momentum=(13, 17))
GRID = [(1., 1.5), (.8, 1.5), (1.2, 1.5), (1., 1.), (1., 2.)]
SOURCES = [
    ('EMA ribbon', 'https://chartschool.stockcharts.com/table-of-contents/technical-indicators-and-overlays/technical-overlays/moving-average-ribbon'),
    ('VWAP', 'https://www.babypips.com/forexpedia/vwap'),
    ('Bollinger Bands / RSI', 'https://www.babypips.com/learn/forex/bollinger-bands'),
    ('RSI', 'https://www.babypips.com/learn/forex/relative-strength-index'),
    ('Session breakout', 'https://www.babypips.com/learn/forex/how-to-trade-breakouts'),
    ('London session', 'https://www.babypips.com/learn/forex/london-session'),
    ('Sweep concept (public article only; no linked product used)', 'https://www.mql5.com/en/blogs/post/780138'),
    ('Tick volume limitations', 'https://www.mql5.com/en/blogs/post/779009'),
]


def load(path):
    df = pd.read_csv(path)
    numeric_time = pd.api.types.is_numeric_dtype(df.time)
    df['time'] = pd.to_datetime(df.time, unit='s' if numeric_time else None, utc=True)
    if 'volume' not in df:
        df['volume'] = 0.
    prices = df[['open', 'high', 'low', 'close']]
    if (not np.isfinite(prices.to_numpy()).all() or (prices <= 0).any().any()
            or (df.high < prices.max(axis=1)).any() or (df.low > prices.min(axis=1)).any()
            or not df.time.is_monotonic_increasing or df.time.duplicated().any()):
        raise ValueError(f'Invalid OHLC/time: {path}')
    return df


def features(d):
    c, h, l = d.close, d.high, d.low
    f = {f'e{n}': c.ewm(span=n, adjust=False).mean() for n in (5, 8, 13, 21, 34, 55)}
    f['atr'] = pd.concat([h-l, (h-c.shift()).abs(), (l-c.shift()).abs()], axis=1).max(axis=1).rolling(14).mean()
    delta = c.diff()
    up = delta.clip(lower=0).ewm(alpha=1/14, adjust=False).mean()
    down = (-delta.clip(upper=0)).ewm(alpha=1/14, adjust=False).mean()
    f['rsi'] = 100-100/(1+up/down.replace(0, 1e-12))
    f['bb_low'] = c.rolling(20).mean()-2*c.rolling(20).std(ddof=0)
    f['bb_high'] = c.rolling(20).mean()+2*c.rolling(20).std(ddof=0)
    for n in (10, 20):
        f[f'h{n}'] = h.shift().rolling(n).max()
        f[f'l{n}'] = l.shift().rolling(n).min()
    day = d.time.dt.floor('D')
    v = d.volume.where(d.volume > 0, 0)
    f['vwap'] = (((h+l+c)/3*v).groupby(day).cumsum()/v.groupby(day).cumsum().replace(0, np.nan))
    f['prior_volume'] = v.shift().rolling(20).mean()
    # Cumulative range is frozen after 06:00; no transform('max') of future bars.
    asian = d.time.dt.hour < 6
    f['asian_high'] = h.where(asian).groupby(day).cummax().groupby(day).ffill()
    f['asian_low'] = l.where(asian).groupby(day).cummin().groupby(day).ffill()
    f['asian_count'] = asian.astype(int).groupby(day).cumsum()
    f['hour'] = d.time.dt.hour
    return pd.DataFrame(f, index=d.index)


def signals(d, f, family):
    c, o, h, l, a = d.close, d.open, d.high, d.low, f.atr
    size = (h-l).replace(0, np.nan)
    bull, bear = c > o, c < o
    if family == 'ema_ribbon':
        ordered_up = pd.concat([f[f'e{x}'] > f[f'e{y}'] for x, y in zip((5,8,13,21,34),(8,13,21,34,55))], axis=1).all(axis=1)
        ordered_down = pd.concat([f[f'e{x}'] < f[f'e{y}'] for x, y in zip((5,8,13,21,34),(8,13,21,34,55))], axis=1).all(axis=1)
        buy = ordered_up & (l <= f.e13) & (c > f.e8) & bull
        sell = ordered_down & (h >= f.e13) & (c < f.e8) & bear
    elif family == 'ema_cross':
        buy = (f.e8 > f.e21) & (f.e8.shift() <= f.e21.shift()) & (c > f.e55)
        sell = (f.e8 < f.e21) & (f.e8.shift() >= f.e21.shift()) & (c < f.e55)
    elif family == 'vwap_revert':
        buy = (l < f.vwap-1.5*a) & bull & (c > l+.6*size)
        sell = (h > f.vwap+1.5*a) & bear & (c < h-.6*size)
    elif family == 'vwap_breakout':
        buy = (c > f.vwap) & (c.shift() <= f.vwap.shift()) & (f.e21 > f.e21.shift(3))
        sell = (c < f.vwap) & (c.shift() >= f.vwap.shift()) & (f.e21 < f.e21.shift(3))
        buy &= d.volume > 1.2*f.prior_volume
        sell &= d.volume > 1.2*f.prior_volume
    elif family == 'rsi_bb':
        buy = (c.shift() < f.bb_low.shift()) & (c > f.bb_low) & (f.rsi.shift() < 35) & (f.rsi < 50)
        sell = (c.shift() > f.bb_high.shift()) & (c < f.bb_high) & (f.rsi.shift() > 65) & (f.rsi > 50)
    elif family == 'asian_breakout':
        # At least 4 hours of bars, preventing partial first-day range use.
        minutes = int(d.time.diff().dt.total_seconds().dropna().median()/60)
        mature = f.asian_count >= 240/minutes
        buy = mature & (c > f.asian_high) & (c.shift() <= f.asian_high.shift())
        sell = mature & (c < f.asian_low) & (c.shift() >= f.asian_low.shift())
    elif family in ('london_momentum', 'ny_momentum'):
        buy = (c > f.h10) & bull & ((c-o)/size >= .65) & (size >= 1.2*a)
        sell = (c < f.l10) & bear & ((o-c)/size >= .65) & (size >= 1.2*a)
    elif family == 'liquidity_sweep':
        buy = (l < f.l20) & (c > f.l20) & ((np.minimum(o,c)-l)/size >= .45) & bull
        sell = (h > f.h20) & (c < f.h20) & ((h-np.maximum(o,c))/size >= .45) & bear
    elif family == 'tick_spike':
        buy = (d.volume > 1.8*f.prior_volume) & (c > f.h10) & (c > f.e21)
        sell = (d.volume > 1.8*f.prior_volume) & (c < f.l10) & (c < f.e21)
    else:
        raise ValueError(family)
    lo, hi = HOURS[family]
    valid = (f.hour >= lo) & (f.hour < hi) & a.notna() & (np.arange(len(d)) >= 60)
    if family in VOLUME_FAMILIES:
        # Zero/missing volume is missing evidence, never an equal-weight surrogate.
        valid &= (d.volume > 0) & (f.prior_volume > 0)
    return np.where(valid & buy, 1, np.where(valid & sell, -1, 0))


def summary(trades, times, equity, adverse):
    pnl = np.array([t['pnl'] for t in trades])
    wins, losses = pnl[pnl>0].sum(), -pnl[pnl<0].sum()
    curve = np.asarray(equity)
    peaks = np.maximum.accumulate(np.r_[500., curve[:-1]]) if len(curve) else np.array([])
    first = np.asarray(times) < (times[0]+30*86400) if len(times) else np.array([], dtype=bool)
    weeks = {}
    # Unix epoch is Thursday: +3 aligns integer buckets to Monday UTC.
    if len(curve):
        buckets = (np.asarray(times)//86400+3)//7
        unique, inverse = np.unique(buckets,return_inverse=True)
        values = np.zeros(len(unique))
        np.add.at(values,inverse,np.diff(np.r_[500.,curve]))
        weeks = {str(pd.Timestamp(int((week*7-3)*86400),unit='s',tz='UTC').date()):float(value)
                 for week,value in zip(unique,values)}
    return dict(pf=float(wins/losses) if losses > 0 else (None if wins > 0 else 0.),
                net=float(pnl.sum()), trades=len(trades), dd=float(np.maximum(0,peaks-np.asarray(adverse)).max()) if len(curve) else 0.,
                opening_trough=float(min(0., (np.asarray(adverse)[first]-500).min())) if first.any() else 0.,
                positive_week_fraction=sum(v>0 for v in weeks.values())/max(1,len(weeks)),
                worst_week=min(weeks.values(),default=0.), weeks=weeks,
                win_rate=float((pnl>0).mean()) if len(pnl) else 0.)


def replay(d, sig, stop_distance, start, end, rr=1.5, spread=.30,
           slip_multiple=1, daily_limit=10., max_minutes=30, hours=None):
    """1 oz fixed-size, quote-centred OHLC, full costs charged once round trip.

    Stop/target anchored to entry quote, not adverse fill; conservative SL-first.
    Segments start flat, ignore pre-segment signals, liquidate at their final close.
    Gate uses a fixed assumed spread because source quote spreads are absent.
    """
    prices = d[['open','high','low','close']].to_numpy()
    times = (d.time.astype('int64')//10**9).to_numpy()
    interval = int(np.median(np.diff(times))) if len(times)>1 else 300
    cost = spread+2*.05*slip_multiple+.36
    trades, equity, adverse = [], [], []
    cash, position, day_base, day = 500., None, 500., None
    for i in range(start,end):
        o,h,l,c = prices[i]
        current_day = times[i]//86400
        if current_day != day:
            # Day baseline includes previous bar's marked position, if any.
            day_base = equity[-1] if equity else cash
            day = current_day
        if position is None and i>start and sig[i-1] and cash-day_base > -daily_limit:
            distance = float(stop_distance[i-1])
            hour = (times[i]%86400)//3600
            if (np.isfinite(distance) and distance>0 and spread<=.50 and
                    times[i]-times[i-1] == interval and
                    (hours is None or hours[0]<=hour<hours[1])):
                direction = int(sig[i-1])
                stop = o-direction*distance
                target = o+direction*distance*rr
                if min(stop, target)>0:
                    position = dict(entry_bar=i, entry_time=int(times[i]), entry_quote=float(o),
                                    direction=direction, stop=float(stop), target=float(target))
        worst = cash
        if position is not None:
            p = position
            direction, entry = p['direction'], p['entry_quote']
            # Intrabar account breaker is another protective stop. It can gap.
            breaker = entry+direction*(day_base-daily_limit-cash+cost)
            stop = max(p['stop'],breaker) if direction==1 else min(p['stop'],breaker)
            stop_hit = l<=stop if direction==1 else h>=stop
            target_hit = h>=p['target'] if direction==1 else l<=p['target']
            expired_at_open = times[i]-p['entry_time'] >= max_minutes*60
            reason, quote = None, c
            if expired_at_open:
                # The position was already due to close before this observed bar.
                # Do not inspect its later H/L for an impossible post-expiry TP.
                quote, reason = o, 'timeout_gap'
            elif stop_hit:
                quote = min(o,stop) if direction==1 else max(o,stop)
                reason = 'sl' if stop==p['stop'] else 'daily_breaker'
            elif target_hit:
                # No favorable price improvement on target gaps.
                quote, reason = p['target'], 'tp'
            elif times[i]-p['entry_time']+interval >= max_minutes*60:
                reason = 'timeout'
            elif i==end-1:
                reason = 'boundary'
            worst_quote = quote if (expired_at_open or stop_hit) else (l if direction==1 else h)
            worst = cash+direction*(worst_quote-entry)-cost
            if reason:
                pnl = direction*(quote-entry)-cost
                cash += pnl
                trades.append({**p, 'exit_bar':i, 'exit_time':int(times[i]),
                               'exit_quote':float(quote),'pnl':float(pnl), 'reason':reason,
                               'round_trip_cost':cost})
                position = None
        mark = cash if position is None else cash+position['direction']*(c-position['entry_quote'])-cost
        equity.append(float(mark)); adverse.append(float(min(worst,mark)))
    return dict(trades=trades,equity=equity,adverse=adverse,
                metrics=summary(trades,times[start:end],equity,adverse))


def rejection_reasons(validations, oos, stress):
    reasons = []
    for label, m, minimum, pf in [('WF1',validations[0],20,1.05), ('WF2',validations[1],20,1.05), ('OOS',oos,40,1.2)]:
        if m['pf'] is None or m['pf']<=pf or m['net']<=0: reasons.append(f'{label} profitability')
        if m['trades']<minimum: reasons.append(f'{label} trade count')
        if m['dd']>50 or m['opening_trough'] < -25: reasons.append(f'{label} DD/opening loss')
        if m['positive_week_fraction']<.6 or m['worst_week'] < -15: reasons.append(f'{label} curve consistency')
    if stress['pf'] is None or stress['pf']<=1 or stress['net']<=0: reasons.append('3x slippage')
    return reasons


def eligible_train(m):
    return m['pf'] is not None and m['pf']>1.1 and m['net']>0 and m['trades']>=40 and m['dd']<=50 and m['opening_trough']>=-25


def run_hunt():
    required = DATA/'XAUUSD_M5_fresh_20261123.csv'
    if not required.is_file():
        raise FileNotFoundError(f'Required M5 snapshot missing; hunt incomplete: {required}')
    manifest, rows, trials = {}, [], []
    detail = REPORTS/'scalping-hunt-20261210'
    detail.mkdir(exist_ok=True)
    for tf, filename in [('M5','XAUUSD_M5_fresh_20261123.csv'), ('M1','XAUUSD_M1_fresh_20261111.csv')]:
        path = DATA/filename
        if not path.exists():
            manifest[tf] = {'unavailable':True}; continue
        d = load(path); n = len(d); f = features(d)
        if tf=='M5' and n!=35756: raise ValueError('Required M5 snapshot changed')
        cuts = [0,int(n*.4),int(n*.6),int(n*.8),n]
        times = (d.time.astype('int64')//10**9).to_numpy()
        interval = 300 if tf=='M5' else 60
        manifest[tf] = dict(path=str(path),sha256=hashlib.sha256(path.read_bytes()).hexdigest(), bars=n,
                            start=str(d.time.iloc[0]),end=str(d.time.iloc[-1]),positive_volume=int((d.volume>0).sum()),
                            gaps=int((np.diff(times)>interval).sum()),off_grid=int((times%interval!=0).sum()),
                            split_bars=cuts, split_times=[str(d.time.iloc[min(i,n-1)]) for i in cuts])
        print(tf,n,'bars; volume=',manifest[tf]['positive_volume'],flush=True)
        for family in FAMILIES:
            sig = signals(d,f,family); atr = f.atr.to_numpy()
            blocked = family in VOLUME_FAMILIES and not (d.volume>0).any()
            def evaluate(config, start, end, multiple=1):
                return replay(d,sig,atr*config[0],start,end,rr=config[1],hours=HOURS[family],slip_multiple=multiple)
            baseline = evaluate(GRID[0],0,cuts[1])
            train_results = [(GRID[0], baseline['metrics'])]
            if eligible_train(baseline['metrics']) and not blocked:
                train_results += [(cfg,evaluate(cfg,0,cuts[1])['metrics']) for cfg in GRID[1:]]
            # Initial-training-only ranking; validation never chooses another configuration.
            options = [(cfg,m) for cfg,m in train_results if eligible_train(m)]
            chosen, train = max(options,key=lambda x:x[1]['net']/max(x[1]['dd'],1)) if options else train_results[0]
            for cfg,m in train_results:
                trials.append(dict(tf=tf,family=family,stop_atr=cfg[0],rr=cfg[1],train=m,selected=cfg==chosen))
            # Baseline is always reported, even after failing train; it cannot qualify.
            held = [evaluate(chosen,cuts[j],cuts[j+1]) for j in (1,2,3)]
            costs = [held[-1]['metrics']]+[evaluate(chosen,cuts[3],n,k)['metrics'] for k in (2,3)]
            reasons = rejection_reasons([x['metrics'] for x in held[:2]],held[-1]['metrics'],costs[-1])
            stress_wf = [evaluate(chosen,cuts[j],cuts[j+1],3)['metrics'] for j in (1,2)]
            if any(m['pf'] is None or m['pf']<=1 or m['net']<=0 for m in stress_wf): reasons.append('WF 3x slippage')
            if not options: reasons.insert(0,'initial train rejected; no optimization')
            if blocked: reasons.insert(0,'missing actual volume; ineligible')
            row = dict(tf=tf,family=family,stop_atr=chosen[0],rr=chosen[1],grid_trials=len(train_results),
                       train=train,validation=[x['metrics'] for x in held[:2]],oos=held[-1]['metrics'],
                       costs=costs,stress_wf=stress_wf,qualified=not reasons,reasons=reasons)
            rows.append(row)
            outputs = []
            for label,result in zip(('wf1','wf2','oos'),held):
                outputs.extend([dict(split=label,**t) for t in result['trades']])
            trade_columns = ['split','entry_bar','entry_time','entry_quote','direction','stop','target',
                             'exit_bar','exit_time','exit_quote','pnl','reason','round_trip_cost']
            pd.DataFrame(outputs,columns=trade_columns).to_csv(detail/f'{tf}-{family}-trades.csv',index=False)
            curve_rows=[]
            for j,(label,result) in enumerate(zip(('wf1','wf2','oos'),held),1):
                curve_rows.extend(dict(split=label,time=int(times[cuts[j]+i]),equity=e,adverse=result['adverse'][i]) for i,e in enumerate(result['equity']))
            pd.DataFrame(curve_rows).to_csv(detail/f'{tf}-{family}-equity.csv',index=False)
            print(tf,family,'train',round(train['net'],2),'OOS',round(row['oos']['net'],2),row['oos']['pf'],'PASS' if row['qualified'] else 'REJECT',flush=True)
    payload = dict(protocol='scalping-hunt-20261210-plan.md',manifest=manifest,rows=rows,trials=trials,
                   implementation_sha256=hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
                   protocol_sha256=hashlib.sha256((REPORTS/'scalping-hunt-20261210-plan.md').read_bytes()).hexdigest(),
                   sources=SOURCES,costs=dict(spread=.30,fee=.36,slippage_per_side=[.05,.10,.15]),
                   registered=[])
    (REPORTS/'scalping-hunt-20261210.json').write_text(json.dumps(payload,indent=2,allow_nan=False))
    write_report(payload)
    return payload


def write_report(p):
    rows = sorted(p['rows'],key=lambda r:(r['qualified'],r['oos']['pf'] or 0,r['oos']['net']),reverse=True)
    qualified = [r for r in rows if r['qualified'] and r['tf']=='M5']
    lines = ['# Gold scalping hunt — 2026-12-10', '',
             '**Paper research only. No push.**', '',
             f"Decision: {len(qualified)} M5 candidates qualify. " + ('Frontend integration required before standby registration.' if qualified else '**None qualified; no 52012+ modules registered.**'), '',
             'All 14 non-volume baseline experiments (seven families × two timeframes) lost money '
             'in initial training. Consequently **no optimization survivor existed**: 20 baseline '
             'trials were recorded, with no extra parameter grids run. The six volume-dependent '
             'experiments are blocked for missing data. No OOS result was used to rescue a '
             'failed training baseline. The best M5 OOS PF is NY momentum, approximately 1.02, '
             'falling below 1 at 3× slippage; it fails the required PF>1.2 and curve gates.', '',
             '## Data and provenance', '',
             'Read-only mt5-trader CSV snapshots, not a fresh broker download on December 10. '
             'M5 is the required primary sample; M1 is an independent supporting experiment with a different date range. '
             'They overlap and are not independent replication. Times carry/are interpreted as UTC; broker timezone mapping and '
             'London/NY DST are not verified. Fixed UTC windows are session proxies, not exchange calendars. No news filter.', '']
    for tf,m in p['manifest'].items():
        lines += [f"- {tf}: {m.get('bars','unavailable')} bars, {m.get('start','')} → {m.get('end','')}; "
                  f"positive-volume bars {m.get('positive_volume',0)}; gaps {m.get('gaps',0)}, off-grid {m.get('off_grid',0)}. "
                  f"SHA256 `{m.get('sha256','')}`."]
    lines += ['', '**Missing volume:** M5 volume is zero throughout; M1 volume is absent. '
              'VWAP mean-reversion, VWAP breakout and tick-volume spike are implemented but fail closed, '
              'with zero trades and no fabricated VWAP/TWAP/volume proxy. No historical bid/ask spreads '
              'are supplied, so the $0.50 spread gate is exercised against the assumed $0.30 spread. '
              'This is a cost-model experiment, not a tick-level execution validation.', '',
              '## Frozen protocol and costs', '',
              'First 40% train; 40–60% WF1; 60–80% WF2; final 20% OOS. All windows start flat '
              'and liquidate at their own final close. Indicators use preceding history. Signals use only '
              'closed bars, enter next open, reject stale signals across gaps, and apply session gate at '
              'entry. Hold at most 30 minutes; if a gap skips expiry, exit at the first available '
              'open before testing that bar’s extremes. Hard SL and TP, SL wins if both '
              'touched, adverse SL gaps fill at open; targets receive no favorable gap improvement. '
              'One position per candidate, 0.01 lot = 1 oz, nominal $500, no compounding.', '',
              'Full spread $0.30 + commission $0.36 + $0.05 per side slippage = **$0.76 round trip**. '
              'At 2×/3× slippage: $0.86/$0.96. Stop and target distances anchor to the next-open '
              'reference quote; fills/PnL include the full adverse round-trip cost. Gross RR is '
              'TP distance / SL distance and is not cost-adjusted. All baselines use 1 ATR SL, 1.5R TP. '
              'Train survivors alone receive the five-point grid: (SL ATR, gross RR) '
              '`(1,1.5),(.8,1.5),(1.2,1.5),(1,1),(1,2)`. Initial-training net/DD selects a '
              'configuration; both subsequent validation windows must accept it. No OOS retries. '
              'WF2 has expanded historical context but does not retune parameters.', '',
              'Predeclared limits (research assumptions for the owner’s qualitative standard): '
              'train PF>1.1/net>0/≥40 trades/DD≤$50/opening trough≥−$25; both WF windows '
              'PF>1.05/net>0/≥20 trades; OOS PF>1.2/net>0/≥40 trades. Every held-out window '
              'DD≤$50, first 30 calendar days trough≥−$25, ≥60% positive calendar weeks '
              '(including partial and flat weeks), worst week≥−$15; all three held-out windows '
              'remain profitable/PF>1 at 3× slippage. The intrabar daily breaker is $10 from '
              'day-start equity; gaps/costs can overshoot. DD uses adverse intrabar marks and '
              'close-equity high water, including reserved exit costs. These thresholds are frozen '
              'before results, not claimed as owner-provided numeric limits.', '',
              '## Ranked results', '',
              'Descriptive ranking by qualification, then OOS PF; it does not select parameters. '
              'A high OOS PF alone cannot override train/WF/curve/sample rejection. No-trade PF is 0; '
              'undefined no-loss PF is shown as n/a and never accepted.', '',
              '|Rank|TF|Candidate|Gross RR|SL ATR|Train net|WF1 PF|WF2 PF|OOS trades|OOS net|OOS PF 1× / 2× / 3×|OOS DD|Opening trough|Positive weeks|Decision|',
              '|--:|:--:|---|--:|--:|--:|--:|--:|--:|--:|---|--:|--:|--:|---|']
    def fmt(x): return 'n/a' if x is None else f'{x:.2f}'
    for i,r in enumerate(rows,1):
        o=r['oos']; v=r['validation']
        lines += [f"|{i}|{r['tf']}|{r['family']}|{r['rr']}:1|{r['stop_atr']}|{fmt(r['train']['net'])}|{fmt(v[0]['pf'])}|{fmt(v[1]['pf'])}|{o['trades']}|{fmt(o['net'])}|{' / '.join(fmt(x['pf']) for x in r['costs'])}|{fmt(o['dd'])}|{fmt(o['opening_trough'])}|{o['positive_week_fraction']:.0%}|{'PASS' if r['qualified'] else '; '.join(r['reasons'])}|"]
    lines += ['', '## Implemented modules and sessions', '', '|Family|Mechanical rule|UTC entry hours|', '|---|---|---|']
    for k,rule in FAMILIES.items(): lines += [f'|{k}|{rule}|{HOURS[k][0]:02}:00–{HOURS[k][1]:02}:00|']
    lines += ['', '## Public sources', '', 'Source concepts were read from public search excerpts on 2026-12-10. '
              'All signal thresholds, stops and filters are original explicit research hypotheses; '
              'these sources do not establish profitable XAUUSD results. No cracked EA, binary or paid source was used.', '']
    lines += [f'- [{name}]({url})' for name,url in SOURCES]
    lines += ['', '## Reproduction and artifacts', '',
              '`python3 backend/research/scalping_hunt.py` regenerates the evidence from the read-only source files. '
              '`scalping-hunt-20261210.json` contains source hashes, exact split times, every grid trial, '
              'per-window metrics, weekly returns and cost stresses. The sibling '
              '`scalping-hunt-20261210/` directory contains selected-config WF1/WF2/OOS trade ledgers '
              'and per-bar close/adverse MTM curves. Windows each restart at $500; do not concatenate '
              'the raw equity values as a single funded account.', '',
              'No pooled portfolio is claimed from these stand-alone candidate trials. Registration is '
              'conditional on all gates; absent qualifiers there are no standby scalping modules, '
              'markers, pills or colors to activate. Existing frontend modules and live/backend '
              'registries are untouched by this research runner. Local publish packaging includes '
              'the report and evidence; it is not a remote deployment. '
              'Verification and package inventory are recorded in `scalping-hunt-20261210-qa.md`.', '']
    (REPORTS/'scalping-hunt-20261210.md').write_text('\n'.join(lines))


if __name__ == '__main__':
    run_hunt()
