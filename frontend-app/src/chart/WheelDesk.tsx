import { useEffect, useMemo, useRef, useSyncExternalStore, type CSSProperties } from 'react';
import { workEngine, CREW_ROLES } from '../Strategy/workEngine';
import { paperTrader } from '../Strategy/paperTrader';
import { signalBus } from '../Strategy/signalBus';
import { riskEngine } from '../Risk/riskEngine';
import { useMotionAllowed } from '../components/LivingMotion';
import { buildTerminalLog } from '../pages/nightDeskModel';
import { WheelDeskObserver, taskNode, paperPerformance, type WheelNode, type DeskSnapshot } from './wheelDeskModel';

const desk = new WheelDeskObserver(workEngine, signalBus, paperTrader, riskEngine);
if (import.meta.hot) import.meta.hot.dispose(() => desk.dispose());
const crewCount = Object.keys(CREW_ROLES).length;
const useDesk = () => useSyncExternalStore(desk.subscribe, desk.getSnapshot, desk.getSnapshot);
const number = (value: number | null | undefined, digits = 2) => value == null || !Number.isFinite(value) ? '—' : value.toLocaleString('en-US', { minimumFractionDigits: digits, maximumFractionDigits: digits });
const signed = (value: number | null) => value === null ? '—' : `${value >= 0 ? '+' : '−'}${number(Math.abs(value))}`;
const tone = (value: number) => value < 0 ? 'dw-negative' : 'dw-positive';
const NODES: { id: WheelNode; icon: string; color: string; description: string }[] = [
  { id: 'SCANNER', icon: '⌕', color: '#b98516', description: 'Scout · local signal observations' },
  { id: 'VOLATILITY', icon: '∿', color: '#0899c9', description: 'ATR percentile · paper risk input' },
  { id: 'PRICER', icon: '◈', color: '#7652c9', description: 'Analyst · price observations' },
  { id: 'RANKER', icon: '≋', color: '#bb509c', description: 'Analyst · signal confidence' },
  { id: 'SKEPTIC', icon: '◇', color: '#d34b74', description: 'Manager · position and exposure review' },
  { id: 'RISK', icon: '⬡', color: '#8252be', description: 'Risk officer · local entry checks' },
  { id: 'EXECUTOR', icon: '↗', color: '#0c9c6c', description: 'Executor · paper fill confirmation' },
  { id: 'LOGGER', icon: '▤', color: '#198e9e', description: 'Sentinel · task archive' },
  ...(CREW_ROLES.sentinel ? [{ id: 'SENTINEL' as const, icon: '◎', color: '#6370a5', description: 'Sentinel · local log observation; no news feed' }] : []),
];

function activeObservation(state: DeskSnapshot) {
  const task = [...state.crew.running].sort((a, b) => Number(b.status === 'working') - Number(a.status === 'working') || (b.startedAt ?? 0) - (a.startedAt ?? 0))[0];
  const event = state.latestEvent;
  const safetyEvent = event?.type === 'RISK_ALERT' || event?.type === 'EMERGENCY_STOP';
  if (safetyEvent && (!task || event.ts >= (task.startedAt ?? task.queuedAt))) return {
    node: 'RISK' as WheelNode, action: event.type === 'EMERGENCY_STOP' ? 'Emergency stop' : 'Entry vetoed',
    detail: state.reason, status: 'VETO', role: 'LOCAL RISK',
  };
  if (task) return { node: taskNode(task), action: task.title, detail: task.detail,
    status: state.crew.paused ? 'PAUSED' : task.status === 'travelling' ? 'EN ROUTE' : 'WORKING', role: CREW_ROLES[task.role].name };
  if (event && (event.type === 'SIGNAL_LONG' || event.type === 'SIGNAL_SHORT' || event.type === 'CLOSE')) return {
    node: (event.type === 'CLOSE' ? 'EXECUTOR' : 'RANKER') as WheelNode,
    action: event.type === 'CLOSE' ? 'Paper close observed' : `${event.strategyKey} · ${state.verdict}`,
    detail: state.reason, status: 'OBSERVED', role: 'SIGNAL BUS',
  };
  return { node: null, action: 'Waiting for the next observation', detail: '监听 workEngine / signalBus；仅展示真实本地任务，不生成交易。', status: 'IDLE', role: 'LOCAL CREW' };
}

function AgentWheel({ state }: { state: DeskSnapshot }) {
  const active = activeObservation(state);
  return <div className="dw-wheel" aria-label={`Pipeline agent wheel · ${active.node ?? 'idle'}`}>
    <svg viewBox="0 0 480 480" role="img" aria-label={`${NODES.length} pipeline views of the existing ${crewCount} crew roles`}>
      <circle cx="240" cy="240" r="219" className="dw-ticks" />
      <circle cx="240" cy="240" r="177" className="dw-orbit" />
      <circle cx="240" cy="240" r="108" className="dw-inner-orbit" />
      <g className="dw-rotor">
        {NODES.map((node, i) => {
          const angle = (i / NODES.length * 360 - 90) * Math.PI / 180;
          const x = 240 + Math.cos(angle) * 177, y = 240 + Math.sin(angle) * 177;
          const on = active.node === node.id;
          return <g key={node.id} style={{ '--node-color': node.color } as CSSProperties} data-active={on}>
            <title>{`${node.id} · ${node.description} · ${on ? active.status : 'STANDBY'}`}</title>
            <line x1="240" y1="240" x2={x} y2={y} className={`dw-connector${on ? ' is-active' : ''}`} />
            <g transform={`translate(${x} ${y})`}><g className="dw-counter-rotor"><g className={`dw-agent${on ? ' is-active' : ''}`}>
              <circle r="27" className="dw-agent-halo" />
              <circle r="22" className="dw-agent-disc" />
              <text textAnchor="middle" dominantBaseline="central" className="dw-node-icon">{node.icon}</text>
              <circle cx="17" cy="-16" r="4" className="dw-node-dot" />
              <text textAnchor="middle" y="39" className="dw-node-label">{node.id}</text>
              <text textAnchor="middle" y="51" className="dw-node-state">{on ? active.status : 'STANDBY'}</text>
            </g></g></g>
          </g>;
        })}
      </g>
    </svg>
    <div className="dw-hub"><span className="dw-core-mark" aria-hidden="true">◇</span><strong>GOLD</strong><small>CORE / PAPER</small></div>
  </div>;
}

export default function WheelDesk() {
  const state = useDesk();
  const motion = useMotionAllowed();
  useEffect(() => {
    let timer: ReturnType<typeof setInterval> | undefined;
    const visibility = () => {
      if (timer) clearInterval(timer);
      if (!document.hidden) { desk.refresh(); timer = setInterval(desk.refresh, 1000); }
    };
    visibility();
    document.addEventListener('visibilitychange', visibility);
    return () => { if (timer) clearInterval(timer); document.removeEventListener('visibilitychange', visibility); };
  }, []);
  const active = activeObservation(state);
  const color = NODES.find(node => node.id === active.node)?.color ?? '#68718c';
  const stats = paperPerformance(state.paper);
  const paper = state.paper;
  return <>
    <header className="dw-masthead">
      <div className="dw-brand"><span className="dw-brand-mark" aria-hidden="true">◇</span><div><div className="dw-eyebrow">GOLD QUANT / TRADING DESK</div><h1>Every signal. <em>In motion.</em></h1><p>XAUUSD · Agent pipeline · Professional chart terminal</p></div></div>
      <div className="dw-equity"><span className="dw-eyebrow">PAPER EQUITY <b className="dw-mock">MOCK</b></span><strong>${number(paper.account.equity)}</strong><small className={tone(stats.growth)}>{signed(stats.growth)}% <span>from ${number(paper.initialBalance)} · {paper.account.closed_trades ?? 0} closed</span></small></div>
    </header>
    <section className="dw-overview" data-motion={motion && !state.crew.paused} aria-label="Agent wheel trading desk">
      <article className="dw-card dw-wheel-panel">
        <div className="dw-card-head"><h2>THE WHEEL <span>/ {NODES.length} PIPELINE VIEWS</span><span>CREW {state.crew.running.length}/6</span></h2><span className="dw-wheel-status"><i />{state.crew.paused ? 'paused' : active.node ? 'observing' : 'listening'}</span></div>
        <div className="dw-wheel-layout">
          <dl className="dw-counters" aria-label="本轮观测计数">
            {(['scanned', 'signals', 'passed', 'blocked', 'considered'] as const).map(key => <div key={key} title={key === 'scanned' ? '本轮完成的 scan / signal_found 观测任务' : key === 'signals' ? '本轮 signalBus 已交付方向信号' : '本轮风控服务核验次数；包含 relay 复核，BLOCKED 为去重否决数'}><dt>{key.toUpperCase()}</dt><dd className={key === 'passed' ? 'dw-positive' : key === 'blocked' ? 'dw-negative' : ''}>{number(state.counters[key], 0)}</dd></div>)}
            <small>本轮 · local session<br />风控含复核次数</small>
          </dl>
          <AgentWheel state={state} />
          <div className="dw-transaction" data-agent-anchor="signals" style={{ '--node-color': color } as CSSProperties}>
            <div className="dw-eyebrow">TRANSACTION <span>{active.status}</span></div><h3>{active.node ?? 'CREW'} <small>{active.role}</small></h3><strong>{active.action}</strong><p>{active.detail}</p>
          </div>
        </div>
        <footer className="dw-wheel-footer"><span><i /> {state.crew.running.length} running · {state.crew.queued.length} queued</span><span>{crewCount} crew roles · read-only observation · PAPER MOCK</span></footer>
      </article>
      <aside className="dw-side-stack">
        <article className={`dw-card dw-verdict dw-verdict-${state.verdict.toLowerCase()}`} data-agent-anchor="risk">
          <div className="dw-card-head"><h2>VERDICT</h2><span className="dw-eyebrow">LOCAL / PAPER</span></div>
          <div className="dw-call">{state.verdict}<span>{state.verdict === 'BUY' ? '↗' : state.verdict === 'SELL' ? '↘' : '—'}</span></div>
          <p>{state.reason}</p><small>{state.signal ? `${state.signal.strategyKey} · ${number(state.signal.confidence * 100, 1)}% confidence` : 'Waiting for a directional signal'}</small>
        </article>
        <article className="dw-card dw-position" data-agent-anchor="positions">
          <div className="dw-card-head"><h2>POSITION</h2><b className="dw-mock">PAPER MOCK</b></div>
          {!paper.positions.length ? <div className="dw-flat"><span>◎</span><strong>Flat / waiting</strong><p>No open paper position</p></div> : paper.positions.map(p => <div className="dw-open-position" key={p.ticket}>
            <div><strong>XAUUSD <small>#{p.ticket}</small></strong><b className={p.action === 'buy' ? 'dw-positive' : 'dw-negative'}>{p.action.toUpperCase()}</b></div>
            <dl><div><dt>SIZE</dt><dd>{number(p.lot)} lots</dd></div><div><dt>ENTRY</dt><dd>{number(p.entry_price)}</dd></div><div><dt>SL / TP</dt><dd>{number(p.sl)} / {number(p.tp)}</dd></div><div><dt>FLOATING P&L</dt><dd className={tone(p.profit)}>{signed(p.profit)} USD</dd></div></dl>
          </div>)}
          <dl className="dw-performance"><div><dt>Win rate</dt><dd>{number(stats.winRate, 1)}{stats.winRate === null ? '' : '%'}</dd></div><div><dt title="Best result in the paper service’s retained history (up to 300 trades)">Best trade <small>(retained)</small></dt><dd className={stats.bestTrade === null ? '' : tone(stats.bestTrade)}>{signed(stats.bestTrade)}{stats.bestTrade === null ? '' : ' USD'}</dd></div><div><dt>Growth <small>(equity)</small></dt><dd className={tone(stats.growth)}>{signed(stats.growth)}%</dd></div></dl>
        </article>
      </aside>
    </section>
  </>;
}

export function WheelDeskLog() {
  const state = useDesk();
  const log = useRef<HTMLDivElement>(null);
  const following = useRef(true);
  const rows = useMemo(() => buildTerminalLog(state.crew.log, state.busLog, state.paper), [state.crew.log, state.busLog, state.paper]);
  const signature = `${rows.length}:${rows[rows.length - 1]?.id}:${rows[rows.length - 1]?.reason}`;
  useEffect(() => { if (following.current && log.current) log.current.scrollTop = log.current.scrollHeight; }, [signature]);
  return <section className="dw-card dw-log" data-agent-anchor="log" aria-label="Desk event log">
    <div className="dw-card-head"><h2><span className="dw-terminal-dollar">$</span> tail -f desk.log</h2><span className="dw-eyebrow">{rows.length} lines · PAPER MOCK</span></div>
    <div className="dw-log-columns" aria-hidden="true"><span>TIME / UTC</span><span>EVENT</span><span>SYMBOL / DETAIL</span><span>SIZE / P&L</span></div>
    <div className="dw-log-scroll" ref={log} role="log" aria-label="Streaming workEngine and paperTrader events" onScroll={event => { const el = event.currentTarget; following.current = el.scrollHeight - el.scrollTop - el.clientHeight < 32; }}>
      {!rows.length && <p className="dw-log-empty">Listening to workEngine + paperTrader. Waiting for the first event<span>_</span></p>}
      {rows.map(row => <div key={row.id} className={`dw-log-row dw-log-${row.tag.toLowerCase()}`}>
        <time dateTime={new Date(row.ts).toISOString()}>{new Date(row.ts).toISOString().slice(11, 19)}</time><span className="dw-log-tag">{row.tag}</span><div><strong>{row.symbol}</strong><p>{row.reason}</p></div><div className="dw-log-money"><span>{row.lot === undefined ? '—' : `${number(row.lot)} lots`}</span>{row.pnl !== undefined && <b className={tone(row.pnl)}>{signed(row.pnl)} USD</b>}</div>
      </div>)}
    </div>
    <footer className="dw-log-footer"><span><i /> Streaming local observations</span><span>Risk-gated paper account · no live execution</span></footer>
  </section>;
}
