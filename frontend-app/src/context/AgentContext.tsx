import { createContext, useCallback, useContext, useEffect, useMemo, useReducer, type Dispatch, type ReactNode } from 'react';
import type { AgentEvent } from '../types/events';
import { signalBus } from '../Strategy/signalBus';
import { paperTrader, type PaperState } from '../Strategy/paperTrader';
import { riskEngine } from '../Risk/riskEngine';

export type AgentStatus = 'Idle' | 'Scanning' | 'Signal' | 'Alert';
export type MovementMode = 'idle' | 'roaming' | 'dragging' | 'goto';
export type ViewMode = 'expanded' | 'minimized' | 'hidden';
export const AGENT_SKINS = ['daodun', 'banana-cat', 'nailong', 'waibi', 'bababoyi', 'baga'] as const;
export type AgentSkin = typeof AGENT_SKINS[number];
export interface AgentPosition { x: number; y: number }
export interface AgentState {
  status: AgentStatus;
  movementMode: MovementMode;
  viewMode: ViewMode;
  skin: AgentSkin;
  roamEnabled: boolean;
  position: AgentPosition;
  chartInteracting: boolean;
  emergencyStopped: boolean;
  lastEvent: AgentEvent | null;
  alertReason: string | null;
  gotoTarget: { time?: number; price?: number } | null;
}
export type AgentAction =
  | { type: 'SET_STATUS'; status: AgentStatus }
  | { type: 'SET_MOVEMENT_MODE'; movementMode: MovementMode }
  | { type: 'SET_VIEW_MODE'; viewMode: ViewMode }
  | { type: 'SET_SKIN'; skin: AgentSkin }
  | { type: 'SET_ROAM_ENABLED'; enabled: boolean }
  | { type: 'SET_POSITION'; position: AgentPosition }
  | { type: 'SET_CHART_INTERACTING'; interacting: boolean }
  | { type: 'AGENT_EVENT'; event: AgentEvent }
  | { type: 'AGENT_GOTO'; time?: number; price?: number }
  | { type: 'RISK_CLEAR' | 'DISMISS_ALERT' | 'EMERGENCY_STOP' | 'EMERGENCY_RESUME' };
const KEYS = { skin: 'gq-agent-skin', roam: 'gq-agent-roam', pos: 'gq-agent-pos' } as const;

function stored(key: string): unknown {
  try { return typeof window === 'undefined' ? null : JSON.parse(window.localStorage.getItem(key) ?? 'null'); }
  catch { return null; } // Private browsing, corrupt data, or blocked storage must not break rendering.
}
function persist(key: string, value: unknown): void {
  try { window.localStorage.setItem(key, JSON.stringify(value)); } catch { /* Storage is optional. */ }
}
function viewport(): { width: number; height: number } {
  return typeof window === 'undefined' ? { width: 1024, height: 768 } : { width: window.innerWidth, height: window.innerHeight };
}
/** Reserve the foundation's 128px avatar footprint, including on small screens. */
export function clampPosition(position: AgentPosition, size = viewport()): AgentPosition {
  const clamp = (value: number, extent: number): number => Math.min(Math.max(0, Number.isFinite(value) ? value : 0), Math.max(0, extent - 128));
  return { x: clamp(position.x, size.width), y: clamp(position.y, size.height) };
}
export function createInitialAgentState(): AgentState {
  const skin = stored(KEYS.skin), roam = stored(KEYS.roam), pos = stored(KEYS.pos);
  const position = pos !== null && typeof pos === 'object' && 'x' in pos && 'y' in pos
    && typeof pos.x === 'number' && typeof pos.y === 'number' ? { x: pos.x, y: pos.y } : { x: 24, y: 160 };
  const stopped = riskEngine.emergencyStopped;
  return { status: stopped ? 'Alert' : 'Idle', movementMode: 'idle', viewMode: 'expanded',
    skin: AGENT_SKINS.includes(skin as AgentSkin) ? skin as AgentSkin : 'daodun', roamEnabled: typeof roam === 'boolean' ? roam : true,
    position: clampPosition(position), chartInteracting: false, emergencyStopped: stopped,
    lastEvent: null, alertReason: stopped ? 'Emergency stop active' : null, gotoTarget: null };
}
export function agentReducer(state: AgentState, action: AgentAction): AgentState {
  switch (action.type) {
    case 'SET_STATUS':
      // Alert is latched; ordinary scanning, close, or signal transitions cannot clear it.
      return state.status === 'Alert' ? state : { ...state, status: action.status };
    case 'SET_MOVEMENT_MODE':
      return (state.chartInteracting || state.emergencyStopped || !state.roamEnabled) && action.movementMode !== 'idle'
        ? state : { ...state, movementMode: action.movementMode };
    case 'SET_VIEW_MODE': return { ...state, viewMode: action.viewMode };
    case 'SET_SKIN': return { ...state, skin: action.skin };
    case 'SET_ROAM_ENABLED': return { ...state, roamEnabled: action.enabled, movementMode: action.enabled ? state.movementMode : 'idle' };
    case 'SET_POSITION': return { ...state, position: clampPosition(action.position) };
    case 'SET_CHART_INTERACTING': return { ...state, chartInteracting: action.interacting, movementMode: action.interacting ? 'idle' : state.movementMode };
    case 'AGENT_GOTO': return { ...state, gotoTarget: { time: action.time, price: action.price },
      movementMode: state.chartInteracting || state.emergencyStopped || !state.roamEnabled ? 'idle' : 'goto' };
    case 'AGENT_EVENT': return { ...state, lastEvent: action.event,
      status: action.event.type === 'RISK_ALERT' || state.status === 'Alert' ? 'Alert' : action.event.type === 'CLOSE' ? 'Idle' : 'Signal',
      alertReason: action.event.type === 'RISK_ALERT' ? action.event.reason : state.alertReason };
    case 'EMERGENCY_STOP': return { ...state, emergencyStopped: true, status: 'Alert', movementMode: 'idle', alertReason: 'Emergency stop active' };
    // Resume changes the safety flag only; the alert still requires explicit clearance.
    case 'EMERGENCY_RESUME': return { ...state, emergencyStopped: false };
    case 'RISK_CLEAR':
    case 'DISMISS_ALERT': return { ...state, status: 'Idle', alertReason: null };
  }
}
interface AgentContextValue {
  state: AgentState;
  dispatch: Dispatch<AgentAction>;
  paperState: PaperState;
}
export const AgentContext = createContext<AgentContextValue | undefined>(undefined);
export function AgentProvider({ children }: { children: ReactNode }) {
  const [state, reduce] = useReducer(agentReducer, undefined, createInitialAgentState);
  const [paperState, refreshPaper] = useReducer(() => paperTrader.getState(), undefined, () => paperTrader.getState());
  const dispatch = useCallback<Dispatch<AgentAction>>(action => {
    if (action.type === 'EMERGENCY_STOP' || action.type === 'EMERGENCY_RESUME') {
      // UI and bus controls use the same safety channel; reducer-only calls cannot bypass risk.
      signalBus.emit({ type: action.type, ts: Date.now() });
    } else reduce(action);
  }, []);
  useEffect(() => {
    const unsubscribe = signalBus.subscribe(event => {
      switch (event.type) {
        case 'CHART_INTERACT_START': reduce({ type: 'SET_CHART_INTERACTING', interacting: true }); break;
        case 'CHART_INTERACT_END': reduce({ type: 'SET_CHART_INTERACTING', interacting: false }); break;
        case 'EMERGENCY_STOP': reduce({ type: 'EMERGENCY_STOP' }); break;
        case 'EMERGENCY_RESUME': reduce({ type: 'EMERGENCY_RESUME' }); break;
        case 'AGENT_GOTO': reduce({ type: 'AGENT_GOTO', time: event.time, price: event.price }); break;
        default: reduce({ type: 'AGENT_EVENT', event });
      }
    });
    const unsubscribePaper = paperTrader.subscribe(refreshPaper);
    reduce({ type: riskEngine.emergencyStopped ? 'EMERGENCY_STOP' : 'EMERGENCY_RESUME' });
    refreshPaper();
    return () => { unsubscribe(); unsubscribePaper(); };
  }, []);
  useEffect(() => persist(KEYS.skin, state.skin), [state.skin]);
  useEffect(() => persist(KEYS.roam, state.roamEnabled), [state.roamEnabled]);
  useEffect(() => persist(KEYS.pos, state.position), [state.position]);
  useEffect(() => {
    const resize = () => reduce({ type: 'SET_POSITION', position: state.position });
    window.addEventListener('resize', resize);
    return () => window.removeEventListener('resize', resize);
  }, [state.position]);
  const value = useMemo(() => ({ state, dispatch, paperState }), [state, dispatch, paperState]);
  return <AgentContext.Provider value={value}>{children}</AgentContext.Provider>;
}
export function useAgent(): AgentContextValue {
  const context = useContext(AgentContext);
  if (!context) throw new Error('useAgent must be used inside AgentProvider');
  return context;
}
