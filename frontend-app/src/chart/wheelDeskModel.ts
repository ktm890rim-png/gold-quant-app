import type { CrewTaskState, CrewSnapshot, WorkEngine } from '../Strategy/workEngine';
import type { PaperState, PaperTrader } from '../Strategy/paperTrader';
import type { BehaviourLogEntry, SignalBus } from '../Strategy/signalBus';
import type { RiskEngine } from '../Risk/riskEngine';
import { isAgentEvent, type AgentEvent, type AgentBusEvent } from '../types/events';

export type WheelNode = 'SCANNER' | 'VOLATILITY' | 'PRICER' | 'RANKER' | 'SKEPTIC' | 'RISK' | 'EXECUTOR' | 'LOGGER' | 'SENTINEL';
export function taskNode(task: Pick<CrewTaskState, 'role' | 'kind' | 'detail'>): WheelNode {
  switch (task.role) {
    case 'scout': return 'SCANNER';
    case 'analyst': return /SIGNAL_|置信度/.test(task.detail) ? 'RANKER' : 'PRICER';
    case 'risk_officer': return /ATR|volatility/i.test(task.detail) ? 'VOLATILITY' : 'RISK';
    case 'executor': return 'EXECUTOR';
    case 'manager': return 'SKEPTIC';
    case 'sentinel': return task.kind === 'news_check' ? 'SENTINEL' : 'LOGGER';
  }
}
export function paperPerformance(paper: PaperState) {
  const closed = paper.account.closed_trades ?? 0;
  return {
    winRate: closed ? paper.wins / closed * 100 : null,
    // The service retains 300 closed trades; never imply an all-time maximum.
    bestTrade: paper.closedTrades.length ? Math.max(...paper.closedTrades.map(t => t.profit)) : null,
    growth: (paper.account.equity - paper.initialBalance) / paper.initialBalance * 100,
  };
}
export interface DeskSnapshot {
  crew: CrewSnapshot;
  paper: PaperState;
  busLog: BehaviourLogEntry[];
  signal: AgentEvent | null;
  latestEvent: AgentBusEvent | null;
  verdict: 'BUY' | 'SELL' | 'FLAT';
  reason: string;
  counters: { scanned: number; signals: number; passed: number; blocked: number; considered: number };
}
const intentKey = (event: AgentEvent) => JSON.stringify([event.strategyKey, event.ts, event.barTime, event.price, event.suggestedSize, event.stopLoss, event.takeProfit, event.confidence]);

/** Read-only desk projection. No evaluate(), markToMarket(), emit(), or I/O.
 * A singleton in the page component keeps 本轮 counters across tab navigation.
 * Risk totals count service checks (including relay rechecks), not unique fills.
 */
export class WheelDeskObserver {
  private listeners = new Set<() => void>();
  private signal: AgentEvent | null = null;
  private latestEvent: AgentBusEvent | null = null;
  private alert: AgentEvent | null = null;
  private rejected = new Map<string, string>();
  private counters = { scanned: 0, signals: 0, passed: 0, blocked: 0, considered: 0 };
  private audit: ReturnType<RiskEngine['getDailyStats']>;
  private snapshot: DeskSnapshot;
  private unsubscribers: (() => void)[];
  constructor(private engine: WorkEngine, private bus: SignalBus, private trader: PaperTrader, private risk: RiskEngine) {
    this.audit = risk.getDailyStats();
    this.snapshot = this.project();
    this.unsubscribers = [engine.subscribe(event => {
      if (event.type === 'TASK_DONE' && (event.task.kind === 'scan' || event.task.kind === 'signal_found')) this.counters.scanned++;
      this.refresh();
    }), bus.subscribe(event => {
      if (isAgentEvent(event)) {
        this.latestEvent = event;
        if (event.type === 'RISK_ALERT') {
          this.alert = event;
          this.rejected.set(intentKey(event), event.reason);
          if (this.rejected.size > 300) this.rejected.delete(this.rejected.keys().next().value!);
        } else {
          this.signal = event;
          if (event.type !== 'CLOSE') this.counters.signals++;
          // PaperTrader can synchronously veto inside the original delivery.
          if (this.rejected.has(intentKey(event)) && this.alert) this.latestEvent = this.alert;
        }
      } else if (event.type === 'EMERGENCY_STOP' || event.type === 'EMERGENCY_RESUME') {
        this.latestEvent = event;
        if (event.type === 'EMERGENCY_STOP') this.signal = null;
      }
      this.refresh();
    }, -500), trader.subscribe(() => this.refresh())];
  }
  subscribe = (listener: () => void) => { this.listeners.add(listener); return () => { this.listeners.delete(listener); }; };
  getSnapshot = () => this.snapshot;
  refresh = () => {
    const next = this.risk.getDailyStats();
    const prior = this.audit.day === next.day ? this.audit : { checked: 0, passed: 0, killed: 0 };
    this.counters.considered += Math.max(0, next.checked - prior.checked);
    this.counters.passed += Math.max(0, next.passed - prior.passed);
    this.counters.blocked += Math.max(0, next.killed - prior.killed);
    this.audit = next;
    this.snapshot = this.project();
    this.listeners.forEach(listener => listener());
  };
  private project(): DeskSnapshot {
    const paper = this.trader.getState(), signal = this.signal;
    const rejection = signal && this.rejected.get(intentKey(signal));
    const latestAlert = this.alert && (!signal || this.alert.ts > signal.ts) ? this.alert.reason : null;
    const config = this.risk.config;
    const gate = this.risk.emergencyStopped ? 'Emergency stop active'
      : rejection || latestAlert
      || (paper.atrPercentile === null ? 'ATR percentile unavailable · waiting for market observations' : null)
      || (paper.atrPercentile !== null && paper.atrPercentile > config.maxAtrPercentile ? 'ATR percentile above risk cap' : null)
      || (paper.consecutiveLosses >= config.maxConsecutiveLosses ? 'Consecutive loss limit reached' : null)
      || (paper.dailyHalted || paper.dayStartEquity - paper.account.equity >= paper.initialBalance * config.maxDailyLossPct / 100 ? 'Daily loss limit reached' : null);
    return { crew: this.engine.getSnapshot(), paper, busLog: this.bus.getLog(), signal, latestEvent: this.latestEvent,
      verdict: gate || !signal || signal.type === 'CLOSE' ? 'FLAT' : signal.type === 'SIGNAL_LONG' ? 'BUY' : 'SELL',
      reason: gate || signal?.reason || '等待本地信号 · no directional call', counters: { ...this.counters } };
  }
  dispose() { this.unsubscribers.forEach(unsubscribe => unsubscribe()); this.listeners.clear(); }
}
