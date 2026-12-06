import { TweenNumber, useMotionAllowed } from '../components/LivingMotion';
/**
 * 动态分析 / 只读模拟盘分析台。
 * App.tsx 接线（由总装完成，本任务不修改 App）：
 * import DeskAnalytics from './pages/DeskAnalytics';
 * TabKey 加入 'analytics'；TABS 加入 { key: 'analytics', label: '动态分析', icon: ... }；
 * <main> 中加入 {tab === 'analytics' && <DeskAnalytics />}。
 */
import { useEffect, useMemo, useState, type CSSProperties, type ReactNode } from 'react';
import EquityCurve from '../components/EquityCurve';
import PipelineFunnel from '../components/PipelineFunnel';
import { fetchDeskAnalytics, getMockDeskAnalytics, type DeskAnalyticsData, type EquityStats } from '../services/equity';

const C = { cyan: '#43d9ff', violet: '#a06bff', magenta: '#ff5ea8', up: '#2ee6a8', down: '#ff5e7a', muted: '#8d9cb2' };
const MONO = 'ui-monospace, SFMono-Regular, Menlo, Consolas, monospace';
const numeric: CSSProperties = { fontFamily: MONO, fontVariantNumeric: 'tabular-nums' };
const clamp = (n: number) => Math.max(0, Math.min(100, n));
const format = (n: number | null | undefined, digits = 2) => n == null || !Number.isFinite(n) ? '—'
  : n.toLocaleString('zh-CN', { minimumFractionDigits: digits, maximumFractionDigits: digits });
const signed = (n: number) => `${n > 0 ? '+' : ''}${format(n)}`;
const pnlColor = (n: number) => n > 0 ? C.up : n < 0 ? C.down : C.muted;

function Badge({ mock }: { mock: boolean }) {
  return <span style={{ ...numeric, fontSize: 10, letterSpacing: 1, border: `1px solid ${mock ? C.magenta : C.cyan}55`,
    padding: '3px 7px', borderRadius: 4, color: mock ? C.magenta : C.cyan, whiteSpace: 'nowrap' }}>{mock ? 'MOCK' : 'API · 模拟盘'}</span>;
}
function Panel({ title, subtitle, mock, children, className = '' }: {
  title: string; subtitle?: string; mock?: boolean; children: ReactNode; className?: string;
}) {
  return <section className={`da-panel ${className}`}>
    <div className="da-panel-heading"><div><h2>{title}</h2>{subtitle && <p>{subtitle}</p>}</div>{mock !== undefined && <Badge mock={mock} />}</div>
    {children}
  </section>;
}
function Empty({ children = '接口暂未提供此项数据' }: { children?: ReactNode }) {
  return <div style={{ color: C.muted, fontSize: 12, padding: '24px 0', textAlign: 'center' }}>{children}</div>;
}

function Outcomes({ stats }: { stats: EquityStats }) {
  const entries = [{ label: '盈利', value: stats.wins, color: C.up }, { label: '亏损', value: stats.losses, color: C.down },
    { label: '持平', value: stats.breakeven, color: C.violet }];
  const complete = stats.wins !== null && stats.losses !== null;
  const outcomes = entries.slice(0, 2);
  const total = outcomes.reduce((sum, entry) => sum + (entry.value ?? 0), 0);
  let offset = 0;
  const circumference = 2 * Math.PI * 48;
  const winRate = complete && total > 0 ? (stats.wins ?? 0) / total * 100 : null;
  return <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'center', gap: 24, flexWrap: 'wrap' }}>
    <svg viewBox="0 0 128 128" width="172" height="172" role="img"
      aria-label={complete ? `盈利 ${stats.wins}，亏损 ${stats.losses}，持平 ${format(stats.breakeven, 0)}，胜率 ${format(winRate, 1)}%` : '胜负统计不完整'}>
      <circle cx="64" cy="64" r="48" fill="none" stroke="#182334" strokeWidth="13" />
      {complete && total > 0 && outcomes.map(entry => {
        const length = (entry.value ?? 0) / total * circumference;
        const currentOffset = offset;
        offset += length;
        return <circle key={entry.label} cx="64" cy="64" r="48" fill="none" stroke={entry.color} strokeWidth="13"
          className="ld-donut" strokeDasharray={`${length} ${circumference - length}`} style={{ transition: 'stroke-dasharray 650ms ease, stroke-dashoffset 650ms ease' }} strokeDashoffset={-currentOffset} transform="rotate(-90 64 64)" />;
      })}
      <text x="64" y="62" textAnchor="middle" fill="#edf6ff" fontFamily={MONO} fontSize="22">{winRate === null ? '—' : `${format(winRate, 1)}%`}</text>
      <text x="64" y="82" textAnchor="middle" fill={C.muted} fontSize="11">{complete && total === 0 ? '暂无成交' : '胜率 / 不含持平'}</text>
    </svg>
    <div style={{ minWidth: 110, display: 'grid', gap: 14 }}>{entries.map(entry => <div key={entry.label} style={{ display: 'flex', alignItems: 'center', gap: 8, fontSize: 12 }}>
      <span style={{ width: 7, height: 7, borderRadius: '50%', background: entry.color }} /><span style={{ color: C.muted }}>{entry.label}</span>
      <strong style={{ ...numeric, marginLeft: 'auto', color: entry.color }}>{entry.value === null ? '—' : <TweenNumber value={entry.value} />}</strong>
    </div>)}</div>
  </div>;
}

export default function DeskAnalytics() {
  const motion = useMotionAllowed();
  const [mode, setMode] = useState<'live' | 'mock'>('live');
  const [data, setData] = useState<DeskAnalyticsData | null>(null);
  const [busy, setBusy] = useState(false);
  const [checkedAt, setCheckedAt] = useState<string | null>(null);
  const [retry, setRetry] = useState(0);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let active = true;
    let timer: ReturnType<typeof setTimeout> | undefined;
    const controller = new AbortController();
    setData(null);
    setCheckedAt(null);
    setError(null);
    if (mode === 'mock') {
      setData(getMockDeskAnalytics());
      setBusy(false);
      return () => { active = false; controller.abort(); };
    }
    let inFlight = false;
    const refresh = async () => {
      if (!active || document.hidden || inFlight) return;
      inFlight = true;
      setBusy(true);
      try {
        const next = await fetchDeskAnalytics(controller.signal);
        if (active && !document.hidden) {
          setData(next);
          setCheckedAt(new Date().toLocaleTimeString('zh-CN', { hour12: false }));
          setError(null);
        }
      } catch (err) {
        if (active && !controller.signal.aborted) setError(err instanceof Error ? err.message : '刷新失败');
      } finally {
        inFlight = false;
        if (active) {
          setBusy(false);
          // 单次结束后再计时，慢请求不会堆叠；MOCK 兜底也定时重试真实接口。
          timer = setTimeout(() => { void refresh(); }, 10000);
        }
      }
    };
    const resume = () => { if (!document.hidden) { if (timer) clearTimeout(timer); void refresh(); } };
    document.addEventListener('visibilitychange', resume);
    void refresh();
    return () => { document.removeEventListener('visibilitychange', resume); active = false; controller.abort(); if (timer) clearTimeout(timer); };
  }, [mode, retry]);

  const curve = useMemo(() => {
    const points = data?.history.points ?? [];
    let peak = -Infinity;
    const drawdown = points.map(point => {
      peak = Math.max(peak, point.equity);
      return { ts: point.ts, pct: peak > 0 ? Math.max(0, (peak - point.equity) / peak * 100) : null };
    });
    const known = drawdown.flatMap(point => point.pct === null ? [] : [point.pct]);
    const max = known.length ? Math.max(...known) : null;
    const first = points[0]?.equity;
    const last = points[points.length - 1]?.equity;
    return { points, drawdown, max, change: first !== undefined && last !== undefined ? last - first : null };
  }, [data?.history.points]);
  const stats = data?.stats;
  const historyMock = data?.history.source === 'MOCK';
  const statsMock = stats?.source === 'MOCK';
  const hasMock = historyMock || statsMock;
  const exposures = stats?.exposures;
  const lots = exposures?.reduce((sum, item) => sum + item.lots, 0) ?? 0;
  const maxPnl = Math.max(1, ...(stats?.strategies?.map(item => Math.abs(item.pnl)) ?? []));
  const marginPct = stats?.equity != null && stats.equity > 0 && stats.marginUsed != null && stats.marginUsed >= 0
    ? stats.marginUsed / stats.equity * 100 : null;
  const maxActivity = Math.max(1, ...(stats?.activity?.map(hour => hour.count ?? 0) ?? []));
  const firstTime = curve.points[0]?.ts ?? 0;
  const duration = (curve.points[curve.points.length - 1]?.ts ?? firstTime) - firstTime;
  const ddMax = Math.max(curve.max ?? 0, 0.1);
  // 与 EquityCurve 相同的采样时刻，独立回撤百分比轴，避免与货币净值混用。
  const ddCoordinates = curve.drawdown.filter(point => point.pct !== null).map(point =>
    `${12 + (duration > 0 ? (point.ts - firstTime) / duration : 0.5) * 976},${8 + (point.pct ?? 0) / ddMax * 48}`);
  const totalTrades = stats?.wins != null && stats.losses != null && stats.breakeven != null
    ? stats.wins + stats.losses + stats.breakeven : null;

  return <div className="desk-analytics ld-desk" data-motion={motion} data-feed-live={mode === 'live' && !!data && !hasMock && !error} aria-busy={busy}>
    <style>{`
      .desk-analytics { --gq-bg:#05080e; --gq-bg-deep:#05080e; --gq-surface:#090f19; --gq-surface-2:#101b2b;
        --gq-muted:#8d9cb2; --gq-text:#edf6ff; --gq-gold:#43d9ff; --gq-gold-bright:#43d9ff; --gq-gold-dim:rgba(67,217,255,.22);
        --gq-up:#2ee6a8; --gq-down:#ff5e7a; --gq-border-strong:#25384e;
        --fx-glow-gold:rgba(67,217,255,.3); --fx-glow-gold-soft:rgba(67,217,255,.12);
        --gq-border:#1b2a3d; --gq-accent:#43d9ff; --gq-glow:rgba(67,217,255,.15);
        color:#edf6ff; background:#05080e; padding:24px; border-radius:14px; min-width:0;
        font-family:Inter,-apple-system,BlinkMacSystemFont,'Segoe UI','Microsoft YaHei',sans-serif; color-scheme:dark; }
      .desk-analytics * { box-sizing:border-box; }
      .desk-analytics h1 { color:#edf6ff; margin:0; font-size:25px; letter-spacing:1px; }
      .desk-analytics h2 { color:#edf6ff; margin:0; font-size:14px; font-weight:650; }
      .desk-analytics p { margin:5px 0 0; color:#8d9cb2; font-size:11px; line-height:1.7; }
      .desk-analytics .da-header { display:flex; justify-content:space-between; align-items:center; flex-wrap:wrap; gap:16px; margin-bottom:18px; }
      .desk-analytics .da-controls { display:flex; align-items:center; flex-wrap:wrap; gap:8px; }
      .desk-analytics button { background:#101b2b; color:#b8cadf; border:1px solid #25384e; padding:8px 12px; border-radius:6px; cursor:pointer; font-size:12px; box-shadow:none; }
      .desk-analytics button[aria-pressed=true] { color:#43d9ff; border-color:#43d9ff; background:#0b202c; }
      .desk-analytics button:focus-visible { outline:2px solid #a06bff; outline-offset:3px; }
      .desk-analytics button:disabled { opacity:.45; cursor:default; }
      .desk-analytics .da-panel { background:linear-gradient(135deg,#0c1421,#090e18); border:1px solid #1b2a3d; border-radius:12px; padding:20px; min-width:0; }
      .desk-analytics .da-panel-heading { display:flex; justify-content:space-between; align-items:flex-start; gap:12px; margin-bottom:20px; }
      .desk-analytics .da-kpis { display:grid; grid-template-columns:repeat(4,minmax(0,1fr)); gap:12px; margin:16px 0; }
      .desk-analytics .da-kpi { border:1px solid #1b2a3d; background:#0b121e; border-radius:8px; padding:15px; min-width:0; }
      .desk-analytics .da-kpi strong { display:block; margin-top:8px; font-size:clamp(17px,2.2vw,25px); overflow-wrap:anywhere; }
      .desk-analytics .da-main { display:grid; grid-template-columns:minmax(0,2fr) minmax(280px,1fr); gap:16px; align-items:start; }
      .desk-analytics .da-stack { display:grid; gap:16px; min-width:0; }
      .desk-analytics .da-pair { display:grid; grid-template-columns:repeat(2,minmax(0,1fr)); gap:16px; }
      .desk-analytics .da-bar { height:9px; background:#162131; border-radius:3px; overflow:hidden; }
      .desk-analytics .da-bar > div { height:100%; transition:transform 600ms ease; transform-origin:left; }
      .desk-analytics .da-curve canvas { filter:hue-rotate(145deg) saturate(1.65); }
      .desk-analytics .da-curve > div > div:first-child span:last-child { color:#43d9ff !important; }
      .desk-analytics .da-heat { display:grid; grid-template-columns:repeat(24,minmax(0,1fr)); gap:4px; }
      @media(max-width:1000px) { .desk-analytics .da-main { grid-template-columns:minmax(0,1fr); } }
      @media(max-width:600px) { .desk-analytics { padding:14px; } .desk-analytics .da-panel { padding:14px; }
        .desk-analytics .da-kpis,.desk-analytics .da-pair { grid-template-columns:repeat(2,minmax(0,1fr)); }
        .desk-analytics .da-pair { grid-template-columns:minmax(0,1fr); } .desk-analytics .da-heat { gap:2px; } }
      @media(prefers-reduced-motion:reduce) { .desk-analytics .da-bar > div { transition:none; } }
    `}</style>
    <header className="da-header"><div><p style={{ ...numeric, color: C.cyan, letterSpacing: 3, margin: '0 0 7px' }}>DESK / ANALYTICS</p>
      <h1>动态分析</h1><p>模拟盘表现 · 信号到执行 · 账户风险透视</p></div>
      <div className="da-controls" aria-label="数据模式">
        <button type="button" aria-pressed={mode === 'live'} onClick={() => setMode('live')}>实时接口 · 10 秒</button>
        <button type="button" aria-pressed={mode === 'mock'} onClick={() => setMode('mock')}>MOCK 静态演示</button>
        <button type="button" disabled={mode === 'mock' || busy} onClick={() => setRetry(n => n + 1)}>{busy ? '同步中…' : '立即刷新'}</button>
      </div>
    </header>
    <div role="status" style={{ color: hasMock ? C.magenta : C.cyan, fontSize: 12, minHeight: 18 }}>
      {!data ? '正在读取模拟盘分析数据…' : mode === 'mock' ? 'MOCK 静态演示 · 自动刷新已暂停'
        : hasMock ? `包含 MOCK 静态兜底 · 每 10 秒重试接口 · 最近请求 ${checkedAt ?? '—'}`
          : `模拟盘 API · 每 10 秒刷新 · 最近同步 ${checkedAt ?? '—'}`}
    </div>
    {(data?.history.error || stats?.error || error) && <div style={{ marginTop: 10, padding: '10px 12px', background: '#1d1122', border: '1px solid #ff5ea833', borderRadius: 6, color: '#e7add2', fontSize: 11 }}>
      {error ?? `接口暂不可用，演示数据不代表真实交易。${data?.history.error ? ` 净值：${data.history.error}。` : ''}${stats?.error ? ` 统计：${stats.error}。` : ''}`}
    </div>}
    <div className="da-kpis">{[
      { label: `账户净值 · ${stats?.currency ?? '—'}`, value: stats?.equity ?? null, color: C.cyan, mock: statsMock },
      { label: '区间净值变化', value: curve.change, color: pnlColor(curve.change ?? 0), mock: historyMock },
      { label: '最大回撤', value: curve.max, color: C.magenta, mock: historyMock },
      { label: '已平仓交易', value: totalTrades, color: C.violet, mock: statsMock },
    ].map(item => <div className="da-kpi" key={item.label}><div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 5 }}>
      <span style={{ fontSize: 11, color: C.muted }}>{item.label}</span>{data && <Badge mock={item.mock} />}</div>
      <strong style={{ ...numeric, color: item.color }}>{item.value === null ? '—' : <TweenNumber value={item.value} digits={item.label === '已平仓交易' ? 0 : 2} signed={item.label === '区间净值变化'} />}{item.label === '最大回撤' && item.value !== null ? '%' : ''}</strong></div>)}</div>
    <div className="da-main"><div className="da-stack">
      <Panel title="净值与回撤" subtitle="上：净值（账户货币） / 下：相对历史峰值回撤（%）" mock={data ? historyMock : undefined}>
        <div className="da-curve"><EquityCurve points={curve.points} height={230} live={mode === 'live' && !historyMock && !error} /></div>
        {curve.points.length > 0 && <>
          <div style={{ display: 'flex', justifyContent: 'space-between', marginTop: 12, color: C.magenta, fontSize: 11 }}>
            <span>回撤幅度</span><span style={numeric}>0 — {format(curve.max)}%</span></div>
          {ddCoordinates.length ? <svg viewBox="0 0 1000 64" preserveAspectRatio="none" role="img" aria-label={`回撤曲线，最大回撤 ${format(curve.max)}%`}
            style={{ display: 'block', width: '100%', height: 66 }}>
            <path d="M12 8 H988" stroke="#243044" strokeDasharray="4 5" />
            <polygon points={`${ddCoordinates[0].split(',')[0]},8 ${ddCoordinates.join(' ')} ${ddCoordinates[ddCoordinates.length - 1].split(',')[0]},8`}
              fill="#ff5ea822" />
            <polyline points={ddCoordinates.join(' ')} fill="none" stroke={C.magenta} strokeWidth="1.5" vectorEffect="non-scaling-stroke" />
          </svg> : <Empty>历史峰值非正，回撤百分比不适用</Empty>}
          <div style={{ ...numeric, display: 'flex', justifyContent: 'space-between', color: C.muted, fontSize: 10, marginTop: 6, gap: 10 }}>
            {[curve.points[0], curve.points[curve.points.length - 1]].map((point, i) => <span key={i}>{new Date(point.ts).toISOString().slice(5, 16).replace('T', ' ')} UTC</span>)}
          </div>
        </>}
      </Panel>
      <div className="da-pair">
        <Panel title="策略盈亏" subtitle={`已实现盈亏 · ${stats?.currency ?? '—'}`} mock={stats ? statsMock : undefined}>
          {stats?.strategies?.length ? <div style={{ display: 'grid', gap: 18 }}>{stats.strategies.map((item, i) => <div key={`${item.strategy}-${i}`}>
            <div style={{ display: 'flex', justifyContent: 'space-between', gap: 12, fontSize: 12, marginBottom: 8 }}>
              <span style={{ overflowWrap: 'anywhere' }}>{item.strategy}</span><strong style={{ ...numeric, whiteSpace: 'nowrap', color: pnlColor(item.pnl) }}><TweenNumber value={item.pnl} digits={2} signed /></strong></div>
            <div role="img" aria-label={`${item.strategy}：${signed(item.pnl)}`} style={{ height: 10, position: 'relative', background: '#162131', borderRadius: 3 }}>
              <div style={{ position: 'absolute', left: '50%', top: -3, height: 16, width: 1, background: '#53647c' }} />
              <div className="ld-fill" style={{ position: 'absolute', height: '100%', left: '50%',
                transformOrigin: 'left', transform: `scaleX(${(item.pnl < 0 ? -1 : 1) * Math.abs(item.pnl) / maxPnl})`, width: '50%', background: pnlColor(item.pnl), borderRadius: 2 }} />
            </div></div>)}</div> : <Empty>{stats?.strategies ? '暂无已平仓策略交易' : undefined}</Empty>}
        </Panel>
        <Panel title="胜负分布" subtitle="按已平仓笔数 · 胜率不含持平交易" mock={stats ? statsMock : undefined}>
          {stats ? <Outcomes stats={stats} /> : <Empty>正在加载…</Empty>}
        </Panel>
      </div>
      <Panel title="24 小时活动热力条" subtitle="连续 24 小时桶 · 颜色越亮，活动越密集；斜纹表示未知" mock={stats ? statsMock : undefined}>
        {stats?.activity ? <>
          <div className="da-heat">{stats.activity.map((hour) => <div className={hour.count ? 'ld-heat' : undefined} key={`${hour.hour}:${hour.count}`} role="img" tabIndex={0}
            aria-label={`${hour.hour}：${hour.count === null ? '未知' : `${hour.count} 次活动`}`}
            title={`${hour.hour} · ${hour.count === null ? '未知' : `${hour.count} 次活动`}`}
            style={{ height: 36, borderRadius: 3, border: '1px solid #26384e',
              background: hour.count === null ? 'repeating-linear-gradient(45deg,#172031,#172031 3px,#090e18 3px,#090e18 6px)'
                : `rgba(67,217,255,${hour.count === 0 ? 0.04 : 0.14 + hour.count / maxActivity * 0.86})` }} />)}</div>
          <div style={{ ...numeric, display: 'flex', justifyContent: 'space-between', color: C.muted, fontSize: 10, marginTop: 8 }}>
            {[0, 6, 12, 18, 23].map(i => <span key={i}>{stats.activity?.[i].hour}</span>)}
          </div>
          <p>时间按接口小时标签展示；MOCK 为固定演示日 UTC 00–23 时。</p>
        </> : <Empty />}
      </Panel>
    </div><aside className="da-stack">
      <Panel title="信号转化漏斗" subtitle="七阶段累计计数 / 相邻阶段转化 %" mock={stats ? statsMock : undefined}>
        <PipelineFunnel counts={stats?.pipeline} />
      </Panel>
      <Panel title="持仓敞口" subtitle="按持仓手数分配 · 非名义金额敞口" mock={stats ? statsMock : undefined}>
        {exposures?.length ? <div style={{ display: 'grid', gap: 16 }}>{exposures.map((item, i) => {
          const percent = lots > 0 ? item.lots / lots * 100 : 0;
          return <div key={`${item.symbol}-${item.side}-${i}`}><div style={{ display: 'flex', justifyContent: 'space-between', gap: 8, fontSize: 11, marginBottom: 6 }}>
            <span>{item.symbol} <span style={{ color: item.side === 'BUY' ? C.up : item.side === 'SELL' ? C.down : C.muted }}>{item.side === 'BUY' ? '多' : item.side === 'SELL' ? '空' : '未知'}</span></span>
            <span style={numeric}>{format(item.lots)} 手 / {format(percent, 1)}%</span></div>
            <div className="da-bar"><div className="ld-fill" style={{ width: '100%', transform: `scaleX(${clamp(percent) / 100})`, background: item.side === 'BUY' ? C.cyan : C.violet }} /></div>
          </div>;
        })}</div> : <Empty>{exposures ? '当前无持仓' : undefined}</Empty>}
        <div style={{ borderTop: '1px solid #1b2a3d', paddingTop: 16, marginTop: 20 }}>
          <div style={{ display: 'flex', justifyContent: 'space-between', fontSize: 12, marginBottom: 10 }}><span>保证金占用率</span>
            <strong style={{ ...numeric, color: marginPct !== null && marginPct >= 70 ? C.down : C.cyan }}>{marginPct === null ? '—' : `${format(marginPct, 1)}%`}</strong></div>
          <div className="da-bar" role="meter" aria-label="保证金占用率" aria-valuemin={0} aria-valuemax={100}
            aria-valuenow={marginPct === null ? undefined : clamp(marginPct)} aria-valuetext={marginPct === null ? '暂无数据' : `${format(marginPct, 1)}%`}>
            <div className="ld-fill" style={{ width: '100%', transform: `scaleX(${clamp(marginPct ?? 0) / 100})`, background: marginPct !== null && marginPct >= 70 ? C.down : `linear-gradient(90deg,${C.cyan},${C.violet})` }} />
          </div><p>已用保证金 {format(stats?.marginUsed)} / 净值 {format(stats?.equity)} {stats?.currency ?? ''}。进度条上限 100%。</p>
        </div>
      </Panel>
    </aside></div>
    <footer style={{ color: C.muted, fontSize: 10, marginTop: 18, lineHeight: 1.8 }}>
      统计快照：<span style={numeric}>{stats?.asOf ?? '接口未提供时间'}</span> · 净值与统计来源分别标注 · 缺失项显示 — · 本页仅展示数据
    </footer>
  </div>;
}
