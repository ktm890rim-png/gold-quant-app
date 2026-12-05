import { useEffect, useRef, useState, type CSSProperties } from 'react';
import bananaCat from '../../assets/agents/banana-cat.png';
import bababoyi from '../../assets/agents/bababoyi.png';
import baga from '../../assets/agents/baga.png';
import daodun from '../../assets/agents/daodun.png';
import nailong from '../../assets/agents/nailong.png';
import waibi from '../../assets/agents/waibi.png';
import { useAgent, type AgentSkin, type ViewMode } from '../../context/AgentContext';
import AgentStatus from './AgentStatus';
import { useAgentMovement } from './useAgentMovement';

const SKIN_SOURCES: Record<AgentSkin, string> = { daodun, 'banana-cat': bananaCat, nailong, waibi, bababoyi, baga };

function statusVerb(status: string, anchor: string): string {
  if (status === 'Alert') return '风控拦截！';
  if (status === 'Signal') return '发现信号！';
  if (status === 'Scanning') {
    if (anchor === 'positions') return '读取持仓…';
    if (anchor === 'risk') return '检查风控…';
    return '扫描信号…';
  }
  if (anchor === 'positions') return '读取持仓…';
  if (anchor === 'risk') return '检查风控…';
  return '巡视中';
}

export default function Agent() {
  const { state, dispatch } = useAgent();
  const movement = useAgentMovement();
  const [panelOpen, setPanelOpen] = useState(false);
  const tap = useRef<{ pointerId: number; x: number; y: number; startedAt: number; moved: boolean } | null>(null);
  const skinSrc = SKIN_SOURCES[state.skin];
  const statusClass = state.status.toLowerCase();
  const signalDirection = state.lastEvent?.type === 'SIGNAL_SHORT' ? 'short' : 'long';
  const viewMode = state.viewMode;

  useEffect(() => {
    if (!state.gotoTarget) return;
    dispatch({ type: 'SET_VIEW_MODE', viewMode: 'expanded' });
    setPanelOpen(true);
  }, [dispatch, state.gotoTarget]);

  const setViewMode = (mode: ViewMode) => {
    dispatch({ type: 'SET_VIEW_MODE', viewMode: mode });
    if (mode === 'hidden') setPanelOpen(false);
  };

  if (viewMode === 'hidden') {
    return (
      <>
        <style>{AGENT_CSS}</style>
        <button type="button" data-agent-overlay="true" aria-label="恢复自由活动 agent" onClick={() => setViewMode('expanded')} style={edgeTabStyle}>
          <img src={skinSrc} alt="" style={{ width: 42, height: 42, objectFit: 'contain', filter: 'drop-shadow(0 4px 5px rgba(0,0,0,.5))' }} />
          <span style={edgeTabLabelStyle}>恢复</span>
        </button>
      </>
    );
  }

  const compact = viewMode === 'minimized';
  const size = compact ? 64 : 128;
  return (
    <>
      <style>{AGENT_CSS}</style>
      <div
        data-agent-overlay="true"
        className={`gq-agent-overlay ${compact ? 'minimized' : ''}`}
        style={{ left: 0, top: 0, width: size, height: size, opacity: movement.opacity, transform: `translate3d(${movement.position.x + (128 - size) / 2}px, ${movement.position.y + (128 - size) / 2}px, 0)`, transition: movement.moving ? 'opacity 260ms ease' : 'opacity 260ms ease' }}
        onPointerDown={(event) => {
          if (event.button !== 0 || tap.current) return;
          tap.current = { pointerId: event.pointerId, x: event.clientX, y: event.clientY, startedAt: performance.now(), moved: false };
          movement.dragHandlers.onPointerDown(event);
        }}
        onPointerMove={(event) => {
          const gesture = tap.current;
          if (!gesture || gesture.pointerId !== event.pointerId) return;
          if (Math.hypot(event.clientX - gesture.x, event.clientY - gesture.y) >= 6) gesture.moved = true;
          movement.dragHandlers.onPointerMove(event);
        }}
        onPointerUp={(event) => {
          const gesture = tap.current;
          if (!gesture || gesture.pointerId !== event.pointerId) return;
          tap.current = null;
          movement.dragHandlers.onPointerUp(event);
          // Pointer capture belongs to this container, so recognize taps here,
          // without depending on a click reaching the nested sprite button.
          if (!gesture.moved && Math.hypot(event.clientX - gesture.x, event.clientY - gesture.y) < 6
            && performance.now() - gesture.startedAt < 350) setPanelOpen(true);
        }}
        onPointerCancel={(event) => {
          if (tap.current?.pointerId !== event.pointerId) return;
          tap.current = null;
          movement.dragHandlers.onPointerCancel(event);
        }}
        onLostPointerCapture={(event) => {
          if (tap.current?.pointerId !== event.pointerId) return;
          tap.current = null;
          movement.dragHandlers.onPointerCancel(event);
        }}
      >
        {!compact && <div className={`gq-agent-bubble ${statusClass}`}>{statusVerb(state.status, movement.anchorKind)}</div>}
        <button
          type="button"
          aria-label="打开 agent 状态面板"
          className={`gq-agent-sprite ${statusClass} ${movement.moving ? 'travelling' : ''}`}
          aria-expanded={panelOpen}
          aria-haspopup="dialog"
          onClick={(event) => {
            // Keep keyboard/assistive activation; pointer taps open on pointerup.
            if (event.detail === 0) setPanelOpen(true);
          }}
          style={{ width: size, height: size }}
        >
          <span className={`gq-agent-ring ${statusClass} ${statusClass === 'signal' ? signalDirection : ''}`} />
          <span className={`gq-agent-art ${movement.direction}`}>
            <img src={skinSrc} alt="自由活动交易 agent" style={{ width: compact ? 43 : 76, height: compact ? 43 : 76, objectFit: 'contain', filter: 'drop-shadow(0 7px 7px rgba(0,0,0,.55))' }} />
          </span>
          {state.status === 'Signal' && <span className={`gq-agent-chevron ${signalDirection}`}>{signalDirection === 'long' ? '↗' : '↘'}</span>}
          {state.status === 'Alert' && <span className="gq-agent-alert-badge">!</span>}
          {movement.flightKind && <span className={`gq-agent-packet ${movement.flightKind}`} />}
        </button>

      </div>
      {panelOpen && <AgentStatus onClose={() => setPanelOpen(false)} onViewMode={setViewMode} skinSources={SKIN_SOURCES} />}
    </>
  );
}

const edgeTabStyle: CSSProperties = { position: 'fixed', right: 0, top: '45%', zIndex: 30, display: 'flex', flexDirection: 'column', alignItems: 'center', gap: 0, padding: '7px 4px 5px 7px', border: '1px solid rgba(67,217,255,.35)', borderRight: 0, borderRadius: '14px 0 0 14px', background: 'rgba(8,12,23,.93)', color: '#7ddff5', cursor: 'pointer', boxShadow: '0 8px 24px rgba(0,0,0,.4)', backdropFilter: 'blur(12px)' };
const edgeTabLabelStyle: CSSProperties = { fontSize: 9, writingMode: 'vertical-rl', letterSpacing: '.12em' };

const AGENT_CSS = `
@keyframes gq-agent-idle { 0%,100% { transform: translateY(0) rotate(-1deg); } 50% { transform: translateY(-4px) rotate(1.5deg); } }
@keyframes gq-agent-travel { 0%,100% { transform: translateY(0) rotate(-4deg); } 50% { transform: translateY(-7px) rotate(4deg); } }
@keyframes gq-agent-scan { 0%,100% { transform: translateY(-1px) rotate(-7deg); } 50% { transform: translateY(-3px) rotate(7deg); } }
@keyframes gq-agent-signal { 0%,100% { transform: translateY(0) scale(1); } 25% { transform: translateY(-11px) scale(1.03); } 52% { transform: translateY(0) scale(1); } 75% { transform: translateY(-7px) scale(1.02); } }
@keyframes gq-agent-alert { 0%,100% { transform: translateX(0) rotate(0); } 18% { transform: translateX(-6px) rotate(-4deg); } 36% { transform: translateX(6px) rotate(4deg); } 54% { transform: translateX(-4px) rotate(-2deg); } 72% { transform: translateX(4px) rotate(2deg); } }
@keyframes gq-agent-ring { 0% { transform: scale(.78); opacity: .8; } 100% { transform: scale(1.25); opacity: 0; } }
@keyframes gq-agent-scan-ring { 0% { transform: rotate(0deg) scale(.84); opacity: .2; } 50% { opacity: .85; } 100% { transform: rotate(360deg) scale(1.08); opacity: .2; } }
@keyframes gq-agent-flash { 0%,100% { opacity: .35; } 50% { opacity: 1; } }
.gq-agent-overlay { position: fixed; z-index: 30; pointer-events: auto; will-change: transform, opacity; touch-action: none; }
.gq-agent-sprite { position: absolute; inset: 0; display: grid; place-items: center; padding: 0; border: 0; background: transparent; cursor: grab; touch-action: none; }
.gq-agent-sprite:active { cursor: grabbing; }
.gq-agent-art { position: relative; z-index: 2; display: grid; place-items: center; }
.gq-agent-art.left { transform: scaleX(-1); }
.gq-agent-sprite.idle .gq-agent-art { animation: gq-agent-idle 3.6s ease-in-out infinite; }
.gq-agent-sprite.travelling .gq-agent-art { animation: gq-agent-travel .72s ease-in-out infinite; }
.gq-agent-sprite.scanning .gq-agent-art { animation: gq-agent-scan 1.45s ease-in-out infinite; }
.gq-agent-sprite.signal .gq-agent-art { animation: gq-agent-signal 1.1s ease-in-out 2; }
.gq-agent-sprite.alert .gq-agent-art { animation: gq-agent-alert .78s ease-in-out 2; }
.gq-agent-ring { position: absolute; inset: 13px; z-index: 1; border-radius: 50%; border: 1px solid rgba(67,217,255,.42); box-shadow: 0 0 18px rgba(67,217,255,.28), inset 0 0 14px rgba(67,217,255,.12); }
.gq-agent-ring.scanning { border: 1px dashed rgba(67,240,255,.82); animation: gq-agent-scan-ring 1.7s linear infinite; }
.gq-agent-ring.signal { border-color: #2ee6a8; box-shadow: 0 0 22px rgba(46,230,168,.55); animation: gq-agent-ring 1.2s ease-out infinite; }
.gq-agent-ring.signal.short { border-color: #ff4edb; box-shadow: 0 0 22px rgba(255,78,219,.58); }
.gq-agent-ring.alert { border-color: #ff3e64; box-shadow: 0 0 25px rgba(255,62,100,.72); animation: gq-agent-flash .42s ease-in-out infinite; }
.gq-agent-chevron, .gq-agent-alert-badge { position: absolute; z-index: 4; display: grid; place-items: center; width: 23px; height: 23px; border-radius: 50%; color: #03151a; font-size: 15px; font-weight: 900; background: #2ee6a8; box-shadow: 0 0 14px rgba(46,230,168,.8); }
.gq-agent-chevron { right: 9px; top: 14px; }
.gq-agent-chevron.short { color: #fff; background: #ff4edb; box-shadow: 0 0 14px rgba(255,78,219,.85); }
.gq-agent-alert-badge { right: 8px; top: 12px; color: white; background: #ff3e64; box-shadow: 0 0 16px rgba(255,62,100,.9); animation: gq-agent-flash .42s ease-in-out infinite; }
.gq-agent-packet { position: absolute; z-index: 5; right: 18px; bottom: 20px; width: 8px; height: 8px; border-radius: 50%; background: #2ee6a8; box-shadow: 0 0 12px #2ee6a8; animation: gq-agent-ring 1.1s ease-out infinite; }
.gq-agent-packet.risk { background: #ff3e64; box-shadow: 0 0 12px #ff3e64; }
.gq-agent-bubble { position: absolute; z-index: 8; left: 50%; top: -22px; transform: translateX(-50%); white-space: nowrap; padding: 5px 9px; border-radius: 8px; color: #c9f2ff; background: rgba(8,16,28,.88); border: 1px solid rgba(67,217,255,.27); box-shadow: 0 8px 20px rgba(0,0,0,.3); backdrop-filter: blur(10px); font-size: 10px; letter-spacing: .06em; pointer-events: none; }
.gq-agent-bubble.signal { color: #71f4c5; border-color: rgba(46,230,168,.38); }
.gq-agent-bubble.alert { color: #ff9aae; border-color: rgba(255,62,100,.5); }
.gq-agent-status-dot { display: inline-block; width: 8px; height: 8px; border-radius: 50%; background: #43d9ff; box-shadow: 0 0 8px #43d9ff; }
.gq-agent-status-dot.signal { background: #2ee6a8; box-shadow: 0 0 8px #2ee6a8; }
.gq-agent-status-dot.alert { background: #ff3e64; box-shadow: 0 0 8px #ff3e64; }
.gq-agent-status-panel input[type=checkbox] { position: absolute; opacity: 0; pointer-events: none; }
.gq-agent-toggle { width: 31px; height: 17px; border-radius: 10px; background: rgba(132,154,168,.3); border: 1px solid rgba(200,237,255,.15); position: relative; transition: .2s ease; }
.gq-agent-toggle::after { content: ''; position: absolute; width: 11px; height: 11px; top: 2px; left: 2px; border-radius: 50%; background: #99aeb9; transition: .2s ease; }
.gq-agent-status-panel input:checked + .gq-agent-toggle { background: rgba(67,217,255,.38); border-color: rgba(67,217,255,.65); }
.gq-agent-status-panel input:checked + .gq-agent-toggle::after { left: 16px; background: #43d9ff; box-shadow: 0 0 8px #43d9ff; }
@media (prefers-reduced-motion: reduce) { .gq-agent-art, .gq-agent-ring, .gq-agent-alert-badge, .gq-agent-packet { animation: none !important; } }
`;
