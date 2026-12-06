import { workEngine } from '../Strategy/workEngine';
import { TweenNumber, useMotionAllowed } from '../components/LivingMotion';
import LivePricePanel from '../components/LivePricePanel';
import DualPrice, { PrimaryPrice } from '../components/DualPrice';
import { useEffect, useMemo, useRef, useState, useSyncExternalStore, type ComponentType } from 'react';
import { fetchWorkers, fetchActivity, fetchOutbox, WORKER_STATUS_LABELS,
  type WorkersResult, type ActivityResult, type OutboxResult } from '../services/agentWorkers';
import { fetchTeamSnapshot, COLLEAGUE_STATUS, type TeamSnapshot } from '../services/agentTeam';
import { fetchAutoStatus, fetchDecisions, STAGE_LABELS, type AutoStatus, type AutoDecision } from '../services/auto';
import { fetchPaperAccount, fetchPending, type PaperAccount, type PendingSignal } from '../services/manual';
import type { DataSource } from '../services/api';
import '../theme-nightdesk.css';

// Vite expands these to imports from ../components/AgentNetwork and EquityCurve
// when present; an absent component produces an empty map, never a broken import.
interface MeshProps {
  agents: { key: string; name: string; color: string; status: string }[];
  events: { agentKey: string; kind: string; ts: string | number }[];
  onSelect?: (key: string) => void;
  motion?: boolean;
}
interface CurveProps { points: { ts: number | string; equity: number }[]; height?: number; live?: boolean }
const meshModules = import.meta.glob<{ default: ComponentType<MeshProps> }>('../components/AgentNetwork.tsx', { eager: true });
const curveModules = import.meta.glob<{ default: ComponentType<CurveProps> }>('../components/EquityCurve.tsx', { eager: true });
const AgentNetwork = meshModules['../components/AgentNetwork.tsx']?.default;
const EquityCurve = curveModules['../components/EquityCurve.tsx']?.default;
const ALIASES: Record<string, string> = {
  sentinel: 'sentinel', risk: 'risk_officer', manager: 'strategy_manager', hunter: 'strategy_hunter',
  news: 'news_officer', macro: 'macro_economist', structure: 'structure_analyst',
  sentiment: 'sentiment_analyst', volatility: 'volatility_analyst', liquidity: 'liquidity_analyst',
  quality: 'data_qa', positions: 'position_manager', portfolio: 'correlation_analyst', review: 'review_learner',
};
const canonical = (key: string) => ALIASES[key] || key;
const COLORS = ['#a06bff', '#43d9ff', '#ff5ea8', '#c9a227'];
const money = (n: number) => n.toLocaleString('en-US', { minimumFractionDigits: 2, maximumFractionDigits: 2 });
const epoch = (value: string) => Number.isFinite(Date.parse(value)) ? Date.parse(value) : 0;
const time = (value: string | number) => {
  const date = new Date(value);
  return Number.isFinite(date.getTime()) ? date.toISOString().slice(11, 19) : '—';
};
interface LogRow { id: string; key: string; name: string; ts: string; text: string; kind: string; source: DataSource }
interface DeskAgent { key: string; name: string; role: string; status: string; label: string; output: string | null; lastRun: string | null; source: DataSource }
interface Approval { id: string; title: string; text: string; owner: string; source: DataSource }
interface Snapshot {
  workers: WorkersResult; activity: ActivityResult; outbox: OutboxResult; team: TeamSnapshot;
  auto: AutoStatus; decisions: AutoDecision[]; paper: PaperAccount;
  pending: { pending: PendingSignal[]; source: DataSource }; at: number;
}
interface EquitySession { source: DataSource; base: number; points: { ts: number; equity: number }[] }
function Source({ source }: { source?: DataSource | null }) {
  return <span className={`nd-source ${source === 'MOCK' ? 'nd-source-mock' : ''}`}>{source === 'MOCK' ? 'MOCK' : source === 'api' ? 'API' : '连接中'}</span>;
}
function MiniCurve({ points }: CurveProps) {
  if (!points.length) return <p className="nd-empty">等待模拟盘净值快照</p>;
  const values = points.map(p => p.equity);
  const low = Math.min(...values), spread = Math.max(...values) - low;
  const coords = values.map((v, i) => `${12 + (i / Math.max(1, values.length - 1)) * 456},${110 - (spread ? (v - low) / spread : 0.5) * 86}`).join(' ');
  const last = coords.split(' ').pop()!.split(',');
  return <svg className="nd-sparkline" viewBox="0 0 480 130" role="img" aria-label={`模拟盘净值，本页采样 ${points.length} 点，最新 ${money(values[values.length - 1])}`}>
    {[24, 67, 110].map(y => <line key={y} x1="12" x2="468" y1={y} y2={y} stroke="currentColor" opacity=".12" />)}
    <polyline points={coords} fill="none" stroke="#c9a227" strokeWidth="2" vectorEffect="non-scaling-stroke" />
    <circle cx={last[0]} cy={last[1]} r="3" fill="#c9a227" />
  </svg>;
}

export default function NightDesk() {
  const motion = useMotionAllowed();
  const crew = useSyncExternalStore(workEngine.subscribe, workEngine.getSnapshot, workEngine.getSnapshot);
  const [snapshot, setSnapshot] = useState<Snapshot | null>(null);
  const [live, setLive] = useState(true);
  const [refresh, setRefresh] = useState(0);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');
  const [selected, setSelected] = useState('commander');
  const [session, setSession] = useState<EquitySession | null>(null);
  const [scans, setScans] = useState<{ source: DataSource; cycles: string[] } | null>(null);
  const logRef = useRef<HTMLDivElement>(null);
  const followRef = useRef(true);

  useEffect(() => {
    let disposed = false;
    let busy = false;
    const load = async () => {
      if (busy || disposed || document.hidden) return;
      busy = true;
      setLoading(true);
      try {
        const [workers, activity, outbox, team, auto, decisions, paper, pending] = await Promise.all([
          fetchWorkers().catch(() => fetchWorkers('MOCK')),
          fetchActivity().catch(() => fetchActivity('MOCK')),
          fetchOutbox().catch(() => fetchOutbox('MOCK')),
          fetchTeamSnapshot(), fetchAutoStatus(), fetchDecisions(100), fetchPaperAccount(), fetchPending(),
        ]);
        if (disposed || document.hidden) return;
        const at = Date.now();
        const accountSource: DataSource = paper.mock ? 'MOCK' : paper.source;
        if (!Number.isFinite(paper.equity)) throw new Error('模拟盘净值无效');
        setSnapshot({ workers, activity, outbox, team, auto, decisions, paper: { ...paper, source: accountSource }, pending, at });
        setSession(previous => {
          const point = { ts: at, equity: paper.equity };
          // A provenance change or currency change starts a fresh baseline; never splice demo into API equity.
          if (!previous || previous.source !== accountSource) return { source: accountSource, base: paper.equity, points: [point] };
          return { ...previous, points: [...previous.points.slice(-179), point] };
        });
        setScans(previous => {
          const cycles = previous?.source === auto.source ? previous.cycles : [];
          return { source: auto.source, cycles: auto.last_cycle_at && !cycles.includes(auto.last_cycle_at)
            ? [...cycles.slice(-9999), auto.last_cycle_at] : cycles };
        });
        setError('');
      } catch (cause) {
        if (!disposed) setError(`刷新失败，当前保留上一快照：${cause instanceof Error ? cause.message : '未知错误'}`);
      } finally {
        busy = false;
        if (!disposed) setLoading(false);
      }
    };
    const resume = () => { if (!document.hidden && live) void load(); };
    document.addEventListener('visibilitychange', resume);
    void load();
    const interval = live ? window.setInterval(() => { void load(); }, 5000) : undefined;
    return () => { disposed = true; document.removeEventListener('visibilitychange', resume); if (interval !== undefined) window.clearInterval(interval); };
  }, [live, refresh]);

  const logs = useMemo<LogRow[]>(() => {
    if (!snapshot) return [];
    const rows: LogRow[] = [
      ...snapshot.team.messages.map(m => ({ id: `team:${m.id}`, key: canonical(m.from),
        name: snapshot.team.profiles.find(p => p.id === m.from)?.name || m.from,
        ts: m.created_at, text: m.text, kind: m.kind, source: snapshot.team.source })),
      ...snapshot.activity.activity.map(a => ({ id: `worker:${a.id}`, key: canonical(a.worker_key),
        name: a.worker_name, ts: a.timestamp, text: a.message,
        kind: a.level === 'warning' ? 'alert' : 'report', source: snapshot.activity.source })),
    ];
    return [...new Map(rows.map(row => [row.id, row])).values()]
      .sort((a, b) => epoch(a.ts) - epoch(b.ts) || a.id.localeCompare(b.id)).slice(-200);
  }, [snapshot]);

  const agents = useMemo<DeskAgent[]>(() => {
    if (!snapshot) return [];
    const result = new Map<string, DeskAgent>();
    for (const w of snapshot.workers.workers) result.set(canonical(w.key), {
      key: canonical(w.key), name: w.name, role: w.job, status: w.status,
      label: WORKER_STATUS_LABELS[w.status], output: w.last_result, lastRun: w.last_run, source: snapshot.workers.source,
    });
    for (const p of snapshot.team.profiles) {
      const key = canonical(p.id), worker = result.get(key);
      // Keep differently sourced service records separate rather than hiding live workers behind demo profiles.
      if (worker && worker.source !== snapshot.team.source) continue;
      result.set(key, { key, name: p.name, role: p.role, status: p.status,
        label: COLLEAGUE_STATUS[p.status], output: worker?.output || null,
        lastRun: worker?.lastRun || null, source: snapshot.team.source });
    }
    return [...result.values()];
  }, [snapshot]);
  const chosen = agents.find(a => a.key === selected);
  const lastLog = [...logs].reverse().find(l => l.key === selected && l.source === chosen?.source);
  const lastOutput = lastLog && (!chosen?.lastRun || epoch(lastLog.ts) >= epoch(chosen.lastRun))
    ? lastLog.text : chosen?.output || lastLog?.text;
  const crewRoles: Record<string, string> = { strategy_hunter: 'scout', structure_analyst: 'analyst', position_manager: 'manager', strategy_manager: 'manager' };
  const meshAgents = agents.map((a, i) => ({ key: a.key, name: a.name, status: a.status,
    hasTask: !crew.paused && crew.running.some(task => task.role === (crewRoles[a.key] || a.key)), color: COLORS[i % COLORS.length] }));
  const meshEvents = logs.map(l => ({ agentKey: l.key, kind: l.kind === 'question' ? 'proposal' : l.kind, ts: l.ts }));
  const sources = snapshot ? [snapshot.workers.source, snapshot.activity.source, snapshot.outbox.source, snapshot.team.source,
    snapshot.auto.source, snapshot.paper.source, snapshot.pending.source, ...snapshot.decisions.map(d => d.source)] : [];
  const hasMock = sources.includes('MOCK');
  const pnl = session && snapshot ? snapshot.paper.equity - session.base : null;
  const approvals: Approval[] = snapshot ? [
    ...snapshot.pending.pending.filter(p => epoch(p.expires_at) > snapshot.at).map(p => ({ id: `signal:${p.id}`,
      title: `${p.symbol} · ${p.action.toUpperCase()} · ${p.lot} LOT`, text: p.reason,
      owner: p.strategy_name || p.strategy, source: p.source === 'MOCK' ? p.source : snapshot.pending.source })),
    ...snapshot.outbox.outbox.filter(p => p.status === 'pending').map(p => ({ id: `proposal:${p.id}`,
      title: p.title, text: p.summary, owner: p.worker_name, source: snapshot.outbox.source })),
    ...snapshot.team.permissions.filter(p => p.status === 'pending').map(p => ({ id: `permission:${p.id}`,
      title: '团队权限申请', text: p.rule,
      owner: snapshot.team.profiles.find(a => a.id === p.agent_id)?.name || p.agent_id, source: snapshot.team.source })),
  ] : [];
  const blocks = useMemo(() => {
    const groups = new Map<string, { stage: string; reason: string; count: number; source: DataSource }>();
    for (const d of snapshot?.decisions || []) {
      if (d.outcome !== 'block') continue;
      const key = `${d.source}:${d.stage}:${d.reason}`;
      const previous = groups.get(key);
      groups.set(key, { stage: STAGE_LABELS[d.stage], reason: d.reason, count: (previous?.count || 0) + 1, source: d.source });
    }
    return [...groups.values()].sort((a, b) => b.count - a.count);
  }, [snapshot]);
  const maxBlocks = Math.max(1, ...blocks.map(b => b.count));
  const councilCount = snapshot?.decisions.filter(d => d.stage === 'ai' && /议会|council/i.test(d.reason)).length;
  const decisionsSource: DataSource | null = snapshot?.decisions.some(d => d.source === 'MOCK') ? 'MOCK' : snapshot ? 'api' : null;
  const scrollSignature = logs.map(l => `${l.id}:${l.ts}`).join('|');
  useEffect(() => {
    if (followRef.current && logRef.current) logRef.current.scrollTop = logRef.current.scrollHeight;
  }, [scrollSignature]);

  return <main className="gq-nightdesk ld-desk" data-motion={motion && live} data-feed-live={live && !!snapshot && !error} aria-label="夜盘台智能体作战中心">
    <header className="nd-topbar" data-agent-anchor="risk">
      <div className="nd-brand"><span className="nd-brand-icon" aria-hidden="true">✦</span><div>
        <p className="nd-label">GROKBOT / OPERATIONS CENTER</p><h1>GOLD / <span>#night-desk</span></h1>
      </div></div>
      <div className="nd-controls nd-mono">
        <span className={`nd-dot ${live ? 'is-working' : 'is-idle'}`} aria-hidden="true" />
        <span>{live ? 'LIVE FEED / 5s' : 'FEED PAUSED'}</span>
        <span className={`nd-source ${hasMock ? 'nd-source-mock' : ''}`}>{snapshot ? hasMock ? 'MOCK · 含演示数据' : 'API · 已连接' : '连接中'}</span>
        <button type="button" onClick={() => setLive(v => !v)} aria-pressed={live}>{live ? '暂停刷新' : '恢复刷新'}</button>
        <button type="button" disabled={loading} onClick={() => setRefresh(v => v + 1)}>{loading ? '同步中…' : '刷新'}</button>
      </div>
    </header>
    <div className="nd-ticker" aria-label="夜盘台实时计数" style={{ gridTemplateColumns: 'minmax(170px, 1.4fr) repeat(5, minmax(90px, 1fr)) minmax(185px, 1.6fr) minmax(125px, 1.1fr)' }}>
      <div className="nd-metric"><PrimaryPrice /></div>
      {[
        { label: '扫描K线', value: scans?.cycles.length || '—', note: '本页观察到的不同闭合K线轮次；服务未提供累计扫描数', source: snapshot?.auto.source },
        { label: '信号', value: snapshot?.auto.counters.signals ?? '—', note: '闭环服务累计信号数', source: snapshot?.auto.source },
        { label: '议会裁决', value: councilCount ?? '—', note: '最近100条决策中明确标记议会的AI阶段记录数', source: decisionsSource },
        { label: '风控拦截', value: snapshot?.auto.counters.risk_blocks ?? '—', note: '闭环服务累计硬风控拦截数', source: snapshot?.auto.source },
        { label: '待确认', value: snapshot ? approvals.length : '—', note: '未过期交易信号 + worker提案 + 团队权限申请；仅展示', source: hasMock ? 'MOCK' as const : snapshot ? 'api' as const : null },
      ].map(item => <div className="nd-metric" data-agent-anchor={item.label === '信号' ? 'signals' : undefined} key={item.label} title={item.note}><span className="nd-label">{item.label} <Source source={item.source} /></span><strong className="nd-mono">{typeof item.value === 'number' ? <TweenNumber value={item.value} active={live} /> : item.value}</strong></div>)}
      <div className="nd-metric nd-equity-metric"><span className="nd-label">PAPER 净值 <Source source={snapshot?.paper.source} /></span>
        <strong className="nd-mono">{snapshot ? <TweenNumber value={snapshot.paper.equity} digits={2} active={live} /> : '—'} <small>{snapshot?.paper.currency || 'USD'}</small></strong></div>
      <div className="nd-metric" title="以本页首次收到的同来源模拟盘净值为基准，包含浮动盈亏；切换来源时重置">
        <span className="nd-label">SESSION PnL</span><strong className={`nd-mono ${pnl !== null && pnl < 0 ? 'nd-negative' : ''}`}>{pnl === null ? '—' : <TweenNumber value={pnl} digits={2} signed active={live} />}</strong>
      </div>
    </div>
    <DualPrice spotAnchor="chart" />
    <LivePricePanel />
    {hasMock && <p className="nd-provenance" role="status">MOCK / 部分服务使用演示回退，各区与条目标明来源；演示活动不代表真实任务或交易。</p>}
    {error && <p className="nd-error" role="alert">{error}</p>}
    <div className="nd-workspace">
      <section className="nd-panel nd-log-panel" aria-labelledby="nd-log-title">
        <div className="nd-panel-head"><h2 id="nd-log-title">团队频道</h2><span className="nd-label">{logs.length} EVENTS</span></div>
        <div className="nd-log nd-mono" ref={logRef} role="log" aria-label="团队消息与活动，最新在底部" aria-live="off"
          onScroll={() => { const el = logRef.current; if (el) followRef.current = el.scrollHeight - el.scrollTop - el.clientHeight < 48; }}>
          {!logs.length && <p className="nd-empty">{loading ? '连接团队频道…' : '频道安静，等待下一次汇报'}</p>}
          {logs.map(row => <div className={`nd-log-row ${row.kind === 'alert' ? 'nd-log-alert' : ''}`} key={row.id}>
            <div className="nd-log-meta"><time dateTime={row.ts}>{time(row.ts)}</time><button type="button" onClick={() => setSelected(row.key)}>{row.name}</button><Source source={row.source} /></div>
            <p>{row.text}</p>
          </div>)}
        </div>
        <div className="nd-panel-foot nd-label">MESSAGES + ACTIVITY / UTC / 最新在底部</div>
      </section>
      <section className="nd-panel nd-network-panel" data-agent-anchor="log" aria-labelledby="nd-network-title">
        <div className="nd-panel-head"><div><span className="nd-label">AGENT ORCHESTRATION</span><h2 id="nd-network-title">协作神经网 <span className="nd-caption">/ GOLD INTELLIGENCE</span></h2></div><span className="nd-label">{agents.length} NODES</span></div>
        <div className="nd-network-stage">{AgentNetwork ? <AgentNetwork motion={live && !error} agents={meshAgents} events={meshEvents} onSelect={setSelected} /> : <div className="nd-network-placeholder"><span aria-hidden="true">◎</span><p>网络图组件接入中</p><small className="nd-label">AGENT NETWORK / PENDING INTEGRATION</small></div>}</div>
        <div className="nd-network-legend nd-label"><span><i className="nd-dot is-working" />工作中</span><span><i className="nd-dot is-idle" />待命</span><span><i className="nd-dot is-awaiting_approval" />待批复</span><span><i className="nd-dot is-abstain" />弃权</span></div>
      </section>
      <section className="nd-panel nd-roster-panel" aria-labelledby="nd-roster-title">
        <div className="nd-panel-head"><h2 id="nd-roster-title">智能体名册</h2><span className="nd-label">{agents.filter(a => a.status === 'working').length} ACTIVE</span></div>
        <div className="nd-roster">{!agents.length && <p className="nd-empty">{loading ? '读取名册…' : '暂无已登记智能体'}</p>}
          {agents.map(agent => <button type="button" className={`nd-agent ${selected === agent.key ? 'is-selected' : ''}`} key={agent.key} onClick={() => setSelected(agent.key)} aria-pressed={selected === agent.key} title={agent.role}>
            <span className={`nd-dot is-${agent.status}`} aria-hidden="true" /><span className="nd-agent-name">{agent.name}<small>{agent.role}</small></span>
            <span className="nd-agent-state nd-mono">{agent.label}<Source source={agent.source} /></span>
          </button>)}
        </div><div className="nd-panel-foot nd-label">SELECT AN AGENT / 查看最近输出</div>
      </section>
    </div>
    <section className="nd-detail" aria-label="选中智能体的最近输出" aria-live="polite">
      <span className="nd-label">LAST OUTPUT</span><strong>{chosen?.name || '选择智能体'}</strong><Source source={chosen?.source} />
      <p>{lastOutput || (chosen ? '该智能体暂无输出，等待下一次汇报。' : '点击网络节点或右侧名册，查看智能体最近一次输出。')}</p>
    </section>
    <div className="nd-bottom">
      <section className="nd-panel" data-agent-anchor="positions" aria-labelledby="nd-equity-title">
        <div className="nd-panel-head"><h2 id="nd-equity-title">净值 <span className="nd-caption">/ PAPER EQUITY</span></h2><Source source={session?.source} /></div>
        <div className="nd-curve">{EquityCurve ? <EquityCurve points={session?.points || []} height={140} live={live && !error} /> : <MiniCurve points={session?.points || []} />}</div>
        <div className="nd-panel-foot nd-label">本页采样 · 最多180点 · {session?.points.length || 0} POINTS · 不含历史回填</div>
      </section>
      <section className="nd-panel" aria-labelledby="nd-block-title">
        <div className="nd-panel-head"><h2 id="nd-block-title">风控拦截原因</h2><span className="nd-label">LAST 100 DECISIONS</span></div>
        <div className="nd-bars">{!blocks.length && <p className="nd-empty">{snapshot ? '当前决策窗口暂无拦截' : '等待决策流水…'}</p>}
          {blocks.map((b, index) => <div className="nd-bar-row" key={`${b.source}:${b.stage}:${b.reason}`} title={b.reason}>
            <div className="nd-bar-label"><span>{b.stage} / {b.reason}</span><Source source={b.source} /><strong className="nd-mono"><TweenNumber value={b.count} active={live} /></strong></div>
            <div className="nd-bar-track"><span className="ld-fill" style={{ width: '100%', transform: `scaleX(${b.count / maxBlocks})`, background: COLORS[index % COLORS.length] }} /></div>
          </div>)}
        </div><div className="nd-panel-foot nd-label">按阶段 / 原因聚合 · 含新闻与AI确认门</div>
      </section>
      <section className="nd-panel nd-queue-panel" aria-labelledby="nd-queue-title">
        <div className="nd-panel-head"><h2 id="nd-queue-title">待确认队列</h2><strong className="nd-queue-count nd-mono">{snapshot ? <TweenNumber value={approvals.length} active={live} /> : '—'}</strong></div>
        <div className="nd-queue">{!approvals.length && <p className="nd-empty">{snapshot ? '队列已清空，无待确认事项' : '读取待确认事项…'}</p>}
          {approvals.map(item => <article className="nd-approval" key={item.id}>
            <div className="nd-approval-head"><span className="nd-label">{item.owner}</span><Source source={item.source} /></div><h3>{item.title}</h3><p>{item.text}</p>
          </article>)}
        </div><div className="nd-panel-foot nd-label">只读监控 · 请在原交易 / 团队页面核验与处理</div>
      </section>
    </div>
    <footer className="nd-footer nd-mono"><span>{snapshot ? `SYNC ${time(snapshot.at)} UTC` : 'AWAITING SERVICES'}{error ? ' · STALE' : ''} · {live ? '5s POLLING' : 'PAUSED'}</span>
      <span>扫描K线＝本页观察轮次 · 议会＝最近100条流水 · PAPER PnL＝本页净值变化</span>
      <span>{snapshot?.auto.source === 'api' ? `执行器 ${snapshot.auto.executor.toUpperCase()} / ${snapshot.auto.halted ? '已熔断' : snapshot.auto.running ? '运行中' : '已停止'}` : '执行器状态未核实'} / READ ONLY</span></footer>
  </main>;
}
