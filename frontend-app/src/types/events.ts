/** Prices are XAUUSD prices; ts/barTime are Unix milliseconds, confidence is 0..1. */
export interface AgentEvent {
  type: 'SIGNAL_LONG' | 'SIGNAL_SHORT' | 'CLOSE' | 'RISK_ALERT';
  price: number;
  reason: string;
  confidence: number;
  /** Advisory lots for the local PAPER simulator only; never an order instruction. */
  suggestedSize: number;
  stopLoss?: number;
  h1AtrPercentile?: number;
  takeProfit?: number;
  strategyKey: string;
  ts: number;
  /** Set to the actual candle opening timestamp; fallback is the project's M5 bar. */
  barTime?: number;
  /** Already risk-checked SIM fill; visual observers must never replay it. */
  paperFillTicket?: number;
}

export type AgentBusEvent = AgentEvent
  | { type: 'CHART_INTERACT_START' | 'CHART_INTERACT_END'; ts: number }
  | { type: 'AGENT_GOTO'; time?: number; price?: number; ts: number }
  | { type: 'EMERGENCY_STOP' | 'EMERGENCY_RESUME'; ts: number };
export type BusEvent = AgentBusEvent;
type NarrowEvent<E, T> = E extends { type: infer K } ? T extends K ? E & { type: T } : never : never;
export type EventOf<T extends AgentBusEvent['type']> = NarrowEvent<AgentBusEvent, T>;
export const isAgentEvent = (event: AgentBusEvent): event is AgentEvent =>
  event.type === 'SIGNAL_LONG' || event.type === 'SIGNAL_SHORT'
  || event.type === 'CLOSE' || event.type === 'RISK_ALERT';
