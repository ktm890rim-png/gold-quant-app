import type { PaperAccount, PaperPosition } from '../services/manual';
import { isAgentEvent, type AgentEvent } from '../types/events';
import { RiskEngine, riskEngine, type RiskVerdict } from '../Risk/riskEngine';
import { SignalBus, signalBus } from './signalBus';

export interface AgentPaperPosition extends PaperPosition {
  strategyKey: string;
  paperOnly: true;
  entryReason: string;
  entryEquity: number;
}
export interface ClosedPaperTrade extends AgentPaperPosition {
  exit_price: number;
  close_time: string;
  exitReason: string;
}
export interface PaperState {
  mode: 'paper';
  initialBalance: number;
  wins: number;
  losses: number;
  /** Bounded local history; aggregate account counters remain lifetime totals. */
  closedTrades: ClosedPaperTrade[];
  account: PaperAccount;
  positions: AgentPaperPosition[];
  dayStartEquity: number;
  dayKey: string;
  consecutiveLosses: number;
  /** Percentile on a 0..100 scale; missing market data blocks entries. */
  atrPercentile: number | null;
}
const CONTRACT_SIZE = 100; // XAUUSD: 100 troy ounces per lot, matching the risk service.

/** In-memory PAPER simulator. No network, gateway, broker, or order service calls. */
export class PaperTrader {
  private state: PaperState;
  private nextTicket = 1;
  private listeners = new Set<() => void>();
  private readonly unsubscribe: () => void;
  constructor(private readonly risk: RiskEngine = riskEngine, private readonly bus: SignalBus = signalBus,
    initialBalance = 10_000, private readonly now: () => number = Date.now) {
    if (!Number.isFinite(initialBalance) || initialBalance <= 0) throw new Error('Invalid paper balance');
    this.state = {
      mode: 'paper', initialBalance, wins: 0, losses: 0, closedTrades: [], dayStartEquity: initialBalance, dayKey: this.day(), consecutiveLosses: 0, atrPercentile: null,
      positions: [], account: { balance: initialBalance, equity: initialBalance, margin: 0,
        free_margin: initialBalance, currency: 'USD', realized_pnl: 0, closed_trades: 0, source: 'MOCK', mock: true },
    };
    // Runs before UI subscribers. Risk is checked again against each updated snapshot.
    this.unsubscribe = bus.subscribe(event => { if (isAgentEvent(event)) this.handleEvent(event); }, 100);
  }
  getState(): PaperState {
    return { ...this.state, account: { ...this.state.account }, positions: this.state.positions.map(p => ({ ...p })), closedTrades: this.state.closedTrades.map(p => ({ ...p })) };
  }
  subscribe(listener: () => void): () => void {
    this.listeners.add(listener);
    return () => { this.listeners.delete(listener); };
  }
  handleEvent(event: AgentEvent): RiskVerdict {
    this.rollDay();
    const verdict = this.risk.evaluate(event, this.getState());
    if (verdict.verdict === 'veto') {
      if (event.type !== 'RISK_ALERT') this.bus.emit({ ...event, type: 'RISK_ALERT', reason: `${verdict.rule}: ${verdict.reason}` });
      return verdict;
    }
    if (event.type === 'CLOSE') {
      const closing = this.state.positions.filter(p => p.strategyKey === event.strategyKey);
      for (const p of closing) {
        const pnl = this.profit(p, event.price);
        this.state.closedTrades.push({ ...p, current_price: event.price, profit: pnl,
          exit_price: event.price, close_time: new Date(this.now()).toISOString(), exitReason: event.reason });
        if (this.state.closedTrades.length > 300) this.state.closedTrades.shift();
        if (pnl > 0) this.state.wins++;
        if (pnl < 0) this.state.losses++;
        this.state.account.balance += pnl;
        this.state.account.realized_pnl += pnl;
        this.state.account.closed_trades = (this.state.account.closed_trades ?? 0) + 1;
        this.state.consecutiveLosses = pnl < 0 ? this.state.consecutiveLosses + 1 : 0;
        this.bus.log('paper-close', `${p.strategyKey} #${p.ticket} PnL ${pnl}`);
      }
      this.state.positions = this.state.positions.filter(p => p.strategyKey !== event.strategyKey);
    } else if (event.type === 'SIGNAL_LONG' || event.type === 'SIGNAL_SHORT') {
      this.state.positions.push({ ticket: this.nextTicket++, symbol: 'XAUUSD', action: event.type === 'SIGNAL_LONG' ? 'buy' : 'sell',
        lot: event.suggestedSize, entry_price: event.price, current_price: event.price, sl: event.stopLoss ?? null,
        tp: event.takeProfit ?? null, profit: 0, magic: 0, open_time: new Date(this.now()).toISOString(),
        source: 'MOCK', strategyKey: event.strategyKey, paperOnly: true,
        entryReason: event.reason, entryEquity: this.state.account.equity });
      this.bus.log('paper-open', `${event.strategyKey} ${event.type} ${event.suggestedSize} lots at ${event.price}`);
    }
    this.revalue();
    this.notify();
    return verdict;
  }
  /** Caller supplies market observations; this method performs no I/O or execution. */
  markToMarket(price: number, atrPercentile: number | null = this.state.atrPercentile): void {
    if (!Number.isFinite(price) || price <= 0) throw new Error('Invalid paper market price');
    if (atrPercentile !== null && (!Number.isFinite(atrPercentile) || atrPercentile < 0 || atrPercentile > 100)) {
      throw new Error('ATR percentile must be 0..100 or null');
    }
    this.rollDay();
    this.state.atrPercentile = atrPercentile;
    for (const p of this.state.positions) { p.current_price = price; p.profit = this.profit(p, price); }
    this.revalue();
    this.notify();
  }
  private profit(p: AgentPaperPosition, price: number): number {
    return (price - p.entry_price) * (p.action === 'buy' ? 1 : -1) * p.lot * CONTRACT_SIZE;
  }
  private revalue(): void {
    this.state.account.equity = this.state.account.balance + this.state.positions.reduce((sum, p) => sum + p.profit, 0);
    this.state.account.free_margin = this.state.account.equity - this.state.account.margin;
  }
  private day(): string { return new Date(this.now()).toISOString().slice(0, 10); }
  private rollDay(): void {
    const day = this.day();
    if (day !== this.state.dayKey) {
      this.state.dayKey = day;
      this.state.dayStartEquity = this.state.account.equity;
      this.bus.log('paper-day', `UTC day ${day}: equity baseline ${this.state.dayStartEquity}`);
    }
  }
  private notify(): void {
    for (const listener of this.listeners) {
      try { listener(); } catch (error) { this.bus.log('paper-listener-error', String(error)); }
    }
  }
  dispose(): void { this.unsubscribe(); this.listeners.clear(); }
}
export const paperTrader = new PaperTrader();
