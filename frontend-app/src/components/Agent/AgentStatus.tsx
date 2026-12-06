import { useEffect, useLayoutEffect, useMemo, useRef, useState, type CSSProperties } from 'react';
import { createPortal } from 'react-dom';
import { AGENT_SKINS, useAgent, type AgentSkin, type ViewMode } from '../../context/AgentContext';
import { riskEngine } from '../../Risk/riskEngine';
import { paperTrader } from '../../Strategy/paperTrader';
import { exportBehaviourLog, signalBus } from '../../Strategy/signalBus';
import type { CREW_ROLES, CrewRole, CrewSnapshot } from '../../Strategy/workEngine';

const SKIN_LABELS: Record<AgentSkin, string> = {
  daodun: '刀盾狗', 'banana-cat': '香蕉猫', nailong: '奶龙', waibi: '歪比巴卜', bababoyi: '巴巴博一', baga: '八嘎狗',
};

const STRATEGY_KEYS = ['trend-follow', 'mean-revert', 'breakout', 'risk-guard'];

interface AgentStatusProps {
  crew?: {
    members: typeof CREW_ROLES;
    selected: CrewRole;
    onSelect: (role: CrewRole) => void;
    enabled: boolean;
    setEnabled: (enabled: boolean) => void;
    snapshot: CrewSnapshot;
    labels: Record<CrewRole, string>;
  };
  onClose: () => void;
  onViewMode: (mode: ViewMode) => void;
  skinSources: Record<AgentSkin, string>;
}

function readStrategies(): Record<string, boolean> {
  try {
    const parsed = JSON.parse(localStorage.getItem('gq-agent-strategies') ?? '{}') as Record<string, unknown>;
    return Object.fromEntries(STRATEGY_KEYS.map((key) => [key, parsed[key] !== false]));
  } catch {
    return Object.fromEntries(STRATEGY_KEYS.map((key) => [key, true]));
  }
}

function formatEvent(event: ReturnType<typeof useAgent>['state']['lastEvent']): string {
  if (!event) return '暂无信号';
  const direction = event.type === 'SIGNAL_LONG' ? 'LONG' : event.type === 'SIGNAL_SHORT' ? 'SHORT' : event.type;
  return `${direction} · ${event.price.toFixed(2)} · ${event.reason}`;
}

export default function AgentStatus({ onClose, onViewMode, skinSources, crew }: AgentStatusProps) {
  const { state, dispatch, paperState } = useAgent();
  const [strategies, setStrategies] = useState<Record<string, boolean>>(readStrategies);
  const [logVersion, setLogVersion] = useState(0);
  const [navClearance, setNavClearance] = useState('calc(68px + env(safe-area-inset-bottom, 0px))');
  const closeButton = useRef<HTMLButtonElement>(null);
  const close = useRef(onClose);
  close.current = onClose;
  const latest = state.lastEvent;
  const log = useMemo(() => signalBus.getLog().slice(-50).reverse(), [logVersion, latest]);
  const riskScore = useMemo(() => {
    const lossPct = paperState.dayStartEquity > 0
      ? Math.max(0, (paperState.dayStartEquity - paperState.account.equity) / paperState.dayStartEquity * 100) : 0;
    return Math.min(100, Math.round(Math.max(
      lossPct / 3 * 55,
      paperState.positions.length / Math.max(1, riskEngine.config.maxPositions) * 30,
      paperState.consecutiveLosses / Math.max(1, riskEngine.config.maxConsecutiveLosses) * 15,
    )));
  }, [paperState]);

  useEffect(() => {
    try { localStorage.setItem('gq-agent-strategies', JSON.stringify(strategies)); } catch { /* optional storage */ }
  }, [strategies]);

  useLayoutEffect(() => {
    const nav = document.querySelector('.tab-bar');
    const measure = () => {
      if (!nav) return;
      // The nav already includes the device's bottom safe area, and can grow
      // when its "more" menu opens. Keep the whole sheet above its actual top.
      const rect = nav.getBoundingClientRect();
      if (rect.height > 0) setNavClearance(`${Math.max(0, window.innerHeight - rect.top) + 8}px`);
    };
    measure();
    const observer = typeof ResizeObserver === 'undefined' ? null : new ResizeObserver(measure);
    if (nav) observer?.observe(nav);
    window.addEventListener('resize', measure);
    return () => {
      observer?.disconnect();
      window.removeEventListener('resize', measure);
    };
  }, []);

  useEffect(() => {
    const previousFocus = document.activeElement;
    closeButton.current?.focus({ preventScroll: true });
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape') close.current();
    };
    document.addEventListener('keydown', onKeyDown);
    return () => {
      document.removeEventListener('keydown', onKeyDown);
      if (previousFocus instanceof HTMLElement && previousFocus.isConnected) previousFocus.focus({ preventScroll: true });
    };
  }, []);

  const toggleStrategy = (key: string) => setStrategies((current) => ({ ...current, [key]: !current[key] }));
  const simulateSignal = () => {
    const long = Date.now() % 2 === 0;
    const price = 2650 + (Math.random() * 4 - 2);
    paperTrader.markToMarket(price, 42);
    signalBus.emit({
      type: long ? 'SIGNAL_LONG' : 'SIGNAL_SHORT', price, reason: 'DEMO：本地 PAPER 协作信号', confidence: 0.86,
      suggestedSize: 0.01, stopLoss: long ? price - 8 : price + 8, takeProfit: long ? price + 14 : price - 14,
      strategyKey: `demo-${Date.now()}`, ts: Date.now(),
    });
    setLogVersion((version) => version + 1);
  };
  const emergencyStop = () => {
    riskEngine.setEmergencyStopped(true);
  };
  const downloadLog = () => {
    const blob = new Blob([exportBehaviourLog()], { type: 'application/json' });
    const url = URL.createObjectURL(blob);
    const link = document.createElement('a');
    link.href = url;
    link.download = `gold-quant-agent-log-${new Date().toISOString().slice(0, 10)}.json`;
    link.click();
    URL.revokeObjectURL(url);
  };

  return createPortal(
    <div data-agent-overlay="true" className="gq-agent-sheet-layer" style={layerStyle}>
      <div aria-hidden="true" onClick={onClose} style={backdropStyle} />
      <div style={{ ...sheetFrameStyle, bottom: navClearance }}>
        <section className="gq-agent-status-panel" role="dialog" aria-modal="true" aria-label={crew ? "CREW 协作状态" : "自由活动 agent 状态"} style={panelStyle}>
          <div style={panelHeaderStyle}>
            <div>
              <div style={eyebrowStyle}>{crew ? 'CREW / PAPER WORK DESK' : 'FREE-ROAMING AGENT'}</div>
              <strong style={{ fontSize: 17 }}>{crew ? `${crew.members[crew.selected].name} · ${crew.labels[crew.selected]}` : '自由活动控制台'}</strong>
            </div>
            <button ref={closeButton} type="button" onClick={onClose} aria-label="关闭 agent 状态面板" style={iconButtonStyle}>×</button>
          </div>

          <div style={stateRowStyle}>
            <span className={`gq-agent-status-dot ${state.status.toLowerCase()}`} />
            <span>{crew ? !crew.enabled ? '协作已暂停 · 全员驻站' : crew.snapshot.running.find(t => t.role === crew.selected)?.title ?? '驻站待命' : state.status === 'Alert' ? '风控拦截！' : state.status === 'Signal' ? '发现信号！' : state.status === 'Scanning' ? '扫描信号…' : '巡视中'}</span>
            <span style={{ marginLeft: 'auto', color: state.emergencyStopped ? '#ff5e7a' : '#2ee6a8', fontSize: 11 }}>{state.emergencyStopped ? 'STOPPED' : 'PAPER'}</span>
          </div>

          <div style={sectionStyle}>
            <div style={labelStyle}>最新信号</div>
            <div style={{ color: latest?.type === 'SIGNAL_SHORT' ? '#ff7aa2' : '#5ff1c0', fontSize: 13 }}>{formatEvent(latest)}</div>
            {latest && <div style={metaStyle}>置信度 {(latest.confidence * 100).toFixed(0)}% · 策略 {latest.strategyKey}</div>}
            <div style={metaStyle}>仅纸面动作 · {latest?.type === 'SIGNAL_LONG' ? '做多' : latest?.type === 'SIGNAL_SHORT' ? '做空' : '观察'}</div>
          </div>

          <div style={metricGridStyle}>
            <div><span style={labelStyle}>纸面风险分</span><strong style={{ color: riskScore > 70 ? '#ff5e7a' : '#5ff1c0', fontSize: 20 }}>{riskScore}</strong></div>
            <div><span style={labelStyle}>持仓</span><strong style={{ fontSize: 20 }}>{paperState.positions.length}<small style={metaStyle}>/{riskEngine.config.maxPositions}</small></strong></div>
            <div><span style={labelStyle}>权益</span><strong style={{ fontSize: 16 }}>${paperState.account.equity.toFixed(2)}</strong></div>
          </div>

          {crew ? <div style={sectionStyle}>
            <div style={labelStyle}>CREW overview · {crew.snapshot.running.length}/3 工作槽 · {crew.snapshot.queued.length} 排队</div>
            <div className="crew-overview">{(Object.keys(crew.members) as CrewRole[]).map(role => {
              const task = crew.snapshot.running.find(t => t.role === role);
              const live = crew.enabled && !state.emergencyStopped && !!task;
              return <button key={role} type="button" aria-pressed={crew.selected === role} onClick={() => crew.onSelect(role)}>
                <span className={`crew-dot ${live ? 'live' : ''}`} />
                <img src={skinSources[crew.members[role].skin]} alt="" />
                <span>{crew.members[role].name}</span><small>{crew.labels[role]} · {live ? task?.status === 'travelling' ? '赶往任务' : '工作中' : '驻站'}</small>
              </button>;
            })}</div>
            <div style={{ ...labelStyle, marginTop: 12 }}>当前任务</div>
            {(() => {
              const task = crew.snapshot.running.find(t => t.role === crew.selected);
              return <p style={{ ...metaStyle, lineHeight: 1.7 }}>{crew.enabled && task ? `${task.title} · ${task.detail} · ${(task.durationMs / 1000).toFixed(1)}s` : '站点值守 · 等待工作引擎分派'}</p>;
            })()}
            <div style={labelStyle}>近期任务日志 · {crew.labels[crew.selected]}</div>
            <div className="crew-task-log">{crew.snapshot.log.filter(t => t.role === crew.selected).slice(-8).reverse().map(task => <p key={task.id}><b>{task.resultTag ?? 'PASS'}</b> · {task.title}<br />{task.detail}</p>)}
              {!crew.snapshot.log.some(t => t.role === crew.selected) && <p>暂无完成任务 · DEMO 可触发本地协作链</p>}
            </div>
          </div> : <div style={sectionStyle}>
            <div style={labelStyle}>皮肤</div>
            <div style={skinGridStyle}>
              {AGENT_SKINS.map((skin) => (
                <button key={skin} type="button" aria-label={`切换到${SKIN_LABELS[skin]}`} onClick={() => dispatch({ type: 'SET_SKIN', skin })}
                  style={{ ...skinButtonStyle, borderColor: state.skin === skin ? '#43d9ff' : 'rgba(200,237,255,.12)', boxShadow: state.skin === skin ? '0 0 12px rgba(67,217,255,.35)' : 'none' }}>
                  <img src={skinSources[skin]} alt="" style={skinThumbStyle} />
                  <span>{SKIN_LABELS[skin]}</span>
                </button>
              ))}
            </div>
          </div>}

          <div style={sectionStyle}>
            <div style={labelStyle}>策略开关</div>
            {STRATEGY_KEYS.map((key) => (
              <label key={key} style={toggleRowStyle}><span>{key}</span><input type="checkbox" checked={strategies[key]} onChange={() => toggleStrategy(key)} /><span className="gq-agent-toggle" /></label>
            ))}
          </div>

          <div style={controlRowStyle}>
            <label style={{ ...toggleRowStyle, flex: 1 }}><span>{crew ? '协作开关' : '自由活动'}</span><input type="checkbox" checked={crew ? crew.enabled : state.roamEnabled} onChange={(event) => crew ? crew.setEnabled(event.target.checked) : dispatch({ type: 'SET_ROAM_ENABLED', enabled: event.target.checked })} /><span className="gq-agent-toggle" /></label>
            {!crew && <select value={state.viewMode} onChange={(event) => onViewMode(event.target.value as ViewMode)} aria-label="agent 视图模式" style={selectStyle}>
              <option value="expanded">展开</option><option value="minimized">最小化</option><option value="hidden">隐藏</option>
            </select>}
          </div>

          <div style={buttonRowStyle}>
            <button type="button" onClick={simulateSignal} style={primaryButtonStyle}>DEMO 模拟信号</button>
            <button type="button" onClick={emergencyStop} disabled={state.emergencyStopped} style={dangerButtonStyle}>紧急停止</button>
          </div>

          <div style={{ ...sectionStyle, marginBottom: 0 }}>
            <div style={logHeaderStyle}><span style={labelStyle}>行为日志 · 最近 {Math.min(50, log.length)}</span><button type="button" onClick={downloadLog} style={textButtonStyle}>导出</button></div>
            <div style={logStyle}>{log.length === 0 ? <span style={metaStyle}>等待 agent 行为…</span> : log.map((entry, index) => <div key={`${entry.ts}-${index}`} style={logEntryStyle}><time>{new Date(entry.ts).toLocaleTimeString()}</time><span>{entry.summary}</span></div>)}</div>
          </div>
        </section>
      </div>
    </div>,
    document.body,
  );
}

const layerStyle: CSSProperties = { position: 'fixed', inset: 0, zIndex: 1000 };
const backdropStyle: CSSProperties = { position: 'absolute', inset: 0, background: 'rgba(0,0,0,.48)', touchAction: 'none' };
const sheetFrameStyle: CSSProperties = { position: 'absolute', top: 'calc(12px + env(safe-area-inset-top, 0px))', left: 'calc(12px + env(safe-area-inset-left, 0px))', right: 'calc(12px + env(safe-area-inset-right, 0px))', display: 'flex', alignItems: 'flex-end', justifyContent: 'center', pointerEvents: 'none' };
const panelStyle: CSSProperties = { position: 'relative', boxSizing: 'border-box', width: 'min(420px, 100%)', maxHeight: 'min(700px, 100%)', overflowY: 'auto', overscrollBehavior: 'contain', pointerEvents: 'auto', padding: 16, borderRadius: 18, color: '#eaf6ff', background: 'rgba(8,12,23,.94)', border: '1px solid rgba(129,222,255,.25)', boxShadow: '0 18px 60px rgba(0,0,0,.55), inset 0 1px 0 rgba(255,255,255,.08)', backdropFilter: 'blur(18px)' };
const panelHeaderStyle: CSSProperties = { display: 'flex', justifyContent: 'space-between', alignItems: 'flex-start', marginBottom: 14 };
const eyebrowStyle: CSSProperties = { color: '#43d9ff', fontSize: 9, letterSpacing: '.18em', marginBottom: 4 };
const iconButtonStyle: CSSProperties = { border: 0, background: 'transparent', color: '#a6bfd0', fontSize: 25, lineHeight: 1, cursor: 'pointer' };
const stateRowStyle: CSSProperties = { display: 'flex', alignItems: 'center', gap: 8, padding: '9px 11px', borderRadius: 10, background: 'rgba(67,217,255,.07)', fontSize: 13, fontWeight: 600 };
const sectionStyle: CSSProperties = { marginTop: 14, paddingTop: 12, borderTop: '1px solid rgba(200,237,255,.1)' };
const labelStyle: CSSProperties = { display: 'block', color: '#8ba3b3', fontSize: 10, letterSpacing: '.08em', textTransform: 'uppercase', marginBottom: 6 };
const metaStyle: CSSProperties = { color: '#7f97a8', fontSize: 10 };
const metricGridStyle: CSSProperties = { display: 'grid', gridTemplateColumns: 'repeat(3, 1fr)', gap: 8, marginTop: 12 };
const skinGridStyle: CSSProperties = { display: 'grid', gridTemplateColumns: 'repeat(3, 1fr)', gap: 6 };
const skinButtonStyle: CSSProperties = { display: 'flex', flexDirection: 'column', alignItems: 'center', gap: 2, padding: '5px 3px', borderRadius: 9, border: '1px solid', background: 'rgba(255,255,255,.03)', color: '#b5c9d5', cursor: 'pointer', fontSize: 9 };
const skinThumbStyle: CSSProperties = { width: 39, height: 39, objectFit: 'contain', filter: 'drop-shadow(0 4px 5px rgba(0,0,0,.45))' };
const toggleRowStyle: CSSProperties = { position: 'relative', display: 'flex', alignItems: 'center', justifyContent: 'space-between', minHeight: 27, color: '#b6cad6', fontSize: 12, cursor: 'pointer' };
const controlRowStyle: CSSProperties = { display: 'flex', alignItems: 'center', gap: 10, marginTop: 12, paddingTop: 10, borderTop: '1px solid rgba(200,237,255,.1)' };
const selectStyle: CSSProperties = { padding: '5px 7px', borderRadius: 7, border: '1px solid rgba(200,237,255,.15)', color: '#c9e4ef', background: '#101a29', fontSize: 11 };
const buttonRowStyle: CSSProperties = { display: 'flex', gap: 8, marginTop: 12 };
const primaryButtonStyle: CSSProperties = { flex: 1, padding: '9px 8px', border: 0, borderRadius: 8, color: '#02141c', background: '#43d9ff', fontSize: 11, fontWeight: 800, cursor: 'pointer' };
const dangerButtonStyle: CSSProperties = { padding: '9px 10px', border: '1px solid rgba(255,94,122,.55)', borderRadius: 8, color: '#ff9db3', background: 'rgba(255,94,122,.1)', fontSize: 11, cursor: 'pointer' };
const logHeaderStyle: CSSProperties = { display: 'flex', justifyContent: 'space-between', alignItems: 'center' };
const textButtonStyle: CSSProperties = { border: 0, background: 'transparent', color: '#43d9ff', cursor: 'pointer', fontSize: 10 };
const logStyle: CSSProperties = { maxHeight: 128, overflowY: 'auto', display: 'grid', gap: 4 };
const logEntryStyle: CSSProperties = { display: 'grid', gridTemplateColumns: '62px 1fr', gap: 5, color: '#9bb0bd', fontSize: 10, lineHeight: 1.35 };

