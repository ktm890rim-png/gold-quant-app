import { magicFor, isDispatchKey, validModulePosition, moduleKey } from './dispatch/accounts';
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
  scopedRisk?: Record<string,{dayStartEquity:number;dailyHalted:boolean;consecutiveLosses:number}>;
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
  dailyHalted?: boolean;
  strategyTotals?: Record<string, { pnl: number; wins: number; trades: number }>;
}
const CONTRACT_SIZE = 100; // XAUUSD: 100 troy ounces per lot, matching the risk service.

/** In-memory PAPER simulator. No network, gateway, broker, or order service calls. */
export class PaperTrader {
  private state: PaperState;
  private nextTicket = 1;
  private listeners = new Set<() => void>();
  private readonly unsubscribe: () => void;
  constructor(private readonly risk: RiskEngine = riskEngine, private readonly bus: SignalBus = signalBus,
    initialBalance = 10_000, private readonly now: () => number = Date.now, acceptBus = true) {
    if (!Number.isFinite(initialBalance) || initialBalance <= 0) throw new Error('Invalid paper balance');
    this.state = {
      mode: 'paper', initialBalance, wins: 0, losses: 0, closedTrades: [], dayStartEquity: initialBalance, dayKey: this.day(), consecutiveLosses: 0, atrPercentile: null,
      positions: [], account: { balance: initialBalance, equity: initialBalance, margin: 0,
        free_margin: initialBalance, currency: 'USD', realized_pnl: 0, closed_trades: 0, source: 'MOCK', mock: true },
    };
    if(initialBalance===2000)this.state.scopedRisk={legacy:{dayStartEquity:1000,dailyHalted:false,consecutiveLosses:0},dispatch:{dayStartEquity:500,dailyHalted:false,consecutiveLosses:0},fixed:{dayStartEquity:500,dailyHalted:false,consecutiveLosses:0}};
    // Runs before UI subscribers. Risk is checked again against each updated snapshot.
    this.unsubscribe = bus.subscribe(event => { if (acceptBus && isAgentEvent(event) && event.paperFillTicket === undefined) this.handleEvent(event); }, 100);
  }
  getState(): PaperState {
    return { ...this.state, scopedRisk:this.state.scopedRisk?structuredClone(this.state.scopedRisk):undefined, strategyTotals: Object.fromEntries(Object.entries(this.state.strategyTotals ?? {}).map(([key, row]) => [key, { ...row }])), account: { ...this.state.account }, positions: this.state.positions.map(p => ({ ...p })), closedTrades: this.state.closedTrades.map(p => ({ ...p })) };
  }
  subscribe(listener: () => void): () => void {
    this.listeners.add(listener);
    return () => { this.listeners.delete(listener); };
  }
  handleEvent(event: AgentEvent): RiskVerdict {
    this.rollDay();
    if ((event.strategyKey === 'ultra_b' || event.strategyKey === 'pro_dyn_g2_causal') && (event.type === 'SIGNAL_LONG' || event.type === 'SIGNAL_SHORT')) event = { ...event, suggestedSize: Number.isFinite(event.suggestedSize) ? Math.max(0.01, Math.min(0.03, event.suggestedSize)) : event.suggestedSize };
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
        const totals = (this.state.strategyTotals ??= {});
        const row = (totals[p.strategyKey] ??= { pnl: 0, wins: 0, trades: 0 });
        row.pnl += pnl; row.trades++; if (pnl > 0) row.wins++;
        this.state.account.balance += pnl;
        this.state.account.realized_pnl += pnl;
        this.state.account.closed_trades = (this.state.account.closed_trades ?? 0) + 1;
        const scope=this.state.scopedRisk?.[isDispatchKey(p.strategyKey)?moduleKey(p.strategyKey):'legacy'];
        if(scope)scope.consecutiveLosses=pnl<0?scope.consecutiveLosses+1:0;
        this.state.consecutiveLosses = pnl < 0 ? this.state.consecutiveLosses + 1 : 0;
        this.bus.log('paper-close', `${p.magic} ${p.strategyKey} #${p.ticket} @${event.price} PnL ${pnl} · gold-api.com 实时现货 / SIM`);
      }
      this.state.positions = this.state.positions.filter(p => p.strategyKey !== event.strategyKey);
    } else if (event.type === 'SIGNAL_LONG' || event.type === 'SIGNAL_SHORT') {
      this.state.positions.push({ ticket: this.nextTicket++, symbol: 'XAUUSD', action: event.type === 'SIGNAL_LONG' ? 'buy' : 'sell',
        lot: event.suggestedSize, entry_price: event.price, current_price: event.price, sl: event.stopLoss ?? null,
        tp: event.takeProfit ?? null, profit: 0, magic: magicFor(event.strategyKey), open_time: new Date(this.now()).toISOString(),
        source: 'api', strategyKey: event.strategyKey, paperOnly: true,
        entryReason: event.reason, entryEquity: this.state.account.equity });
      this.bus.log('paper-open', `${event.strategyKey === 'ultra_b' ? '52001 ULTRA-B' : '52002 PRO-DYN+G2 causal'} ${event.type} ${event.suggestedSize} lots @${event.price} · gold-api.com 实时现货 / SIM`);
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
    return (price - p.entry_price) * (p.action === 'buy' ? 1 : -1) * p.lot * CONTRACT_SIZE - (isDispatchKey(p.strategyKey) ? .48 * p.lot / .01 : 0);
  }
  private scopedEquity(key:string):number {
    const matches=(k:string)=>key==='legacy'?!isDispatchKey(k):moduleKey(k)===key;
    return (key==='legacy'?1000:500)+Object.entries(this.state.strategyTotals??{}).filter(([k])=>matches(k)).reduce((n,[,r])=>n+r.pnl,0)+this.state.positions.filter(p=>matches(p.strategyKey)).reduce((n,p)=>n+p.profit,0);
  }
  private revalue(): void {
    for(const [key,r] of Object.entries(this.state.scopedRisk??{}))if(r.dayStartEquity-this.scopedEquity(key)>=(key==='legacy'?1000:500)*.03)r.dailyHalted=true;
    this.state.account.equity = this.state.account.balance + this.state.positions.reduce((sum, p) => sum + p.profit, 0);
    if (this.state.dayStartEquity - this.state.account.equity >= this.state.initialBalance * this.risk.config.maxDailyLossPct / 100) this.state.dailyHalted = true;
    this.state.account.free_margin = this.state.account.equity - this.state.account.margin;
  }
  private day(): string { return new Date(this.now()).toISOString().slice(0, 10); }
  private rollDay(): void {
    const day = this.day();
    if (day !== this.state.dayKey) {
      this.state.dayKey = day;
      this.state.dayStartEquity = this.state.account.equity;
      this.state.dailyHalted = false;
      this.state.consecutiveLosses = 0;
      for(const [key,r] of Object.entries(this.state.scopedRisk??{})){r.dayStartEquity=this.scopedEquity(key);r.dailyHalted=false;r.consecutiveLosses=0;}
      this.bus.log('paper-day', `UTC day ${day}: equity baseline ${this.state.dayStartEquity}`);
    }
  }
  tightenStop(key:string,stop:number):void {
    const p=this.state.positions.find(p=>p.strategyKey===key);if(!p||!isDispatchKey(key)||!Number.isFinite(stop))return;
    if(p.sl===null||(p.action==='buy'?stop>p.sl:stop<p.sl)){p.sl=stop;this.notify();}
  }
  reducePosition(key:string,price:number,fraction:number,reason:string):boolean {
    const p=this.state.positions.find(p=>p.strategyKey===key);if(!p||!isDispatchKey(key)||fraction<=0||fraction>=1)return false;
    const originalLot=p.lot,remaining=originalLot*(1-fraction);if(remaining<.005)return false;
    // Realize the reduced leg through the normal close ledger, then restore remainder.
    const remainder={...p,lot:remaining};p.lot=originalLot*fraction;
    this.handleEvent({type:'CLOSE',strategyKey:key,price,ts:this.now(),reason,confidence:1,suggestedSize:p.lot});
    this.state.positions.push({...remainder,ticket:this.nextTicket++,profit:this.profit(remainder,price)});this.revalue();this.notify();return true;
  }
  advanceClosedBar(): void {
    for (const p of this.state.positions) if (typeof p.g2BarsLeft === 'number') p.g2BarsLeft--;
    this.notify();
  }
  setExpiry(key: string, bars: number): void {
    const p = this.state.positions.find(p => p.strategyKey === key);
    if (p) p.g2BarsLeft = bars;
    this.notify();
  }
  private storage: Storage | null = null;
  enablePersistence(storage: Storage): void {
    this.storage = storage;
    try {
      let saved = JSON.parse(storage.getItem('gold-live-paper-v2') ?? 'null') as PaperState | null;
      // One-time migration preserves the owner's existing pair and its risk latch.
      if (!saved && this.state.initialBalance===2000) saved=JSON.parse(storage.getItem('gold-live-paper-v1')??'null') as PaperState|null;
      if(saved?.mode==='paper' && saved.initialBalance===1000 && this.state.initialBalance===2000
        && Array.isArray(saved.positions)&&saved.positions.every(p=>[52001,52002].includes(p.magic)&&validModulePosition(p))
        && Number.isFinite(saved.account.balance)&&Number.isFinite(saved.account.equity)&&Number.isFinite(saved.dayStartEquity)) {
        saved={...saved,initialBalance:2000,dayStartEquity:saved.dayStartEquity+1000,
          account:{...saved.account,balance:saved.account.balance+1000,equity:saved.account.equity+1000,free_margin:saved.account.free_margin+1000},
          scopedRisk:{legacy:{dayStartEquity:saved.dayStartEquity,dailyHalted:!!saved.dailyHalted,consecutiveLosses:saved.consecutiveLosses},
            dispatch:{dayStartEquity:500,dailyHalted:false,consecutiveLosses:0},fixed:{dayStartEquity:500,dailyHalted:false,consecutiveLosses:0}}};
      }
      if (saved?.mode === 'paper' && saved.initialBalance === this.state.initialBalance && Number.isFinite(saved.account.balance)
          && Number.isFinite(saved.account.equity) && Number.isFinite(saved.dayStartEquity)
          && Array.isArray(saved.positions) && saved.positions.length <= 10 && Array.isArray(saved.closedTrades)
          && saved.positions.every(validModulePosition)
          && saved.closedTrades.every(p => validModulePosition(p) && Number.isFinite(p.profit) && Number.isFinite(p.exit_price))
          && (saved.initialBalance!==2000 || ['legacy','dispatch','fixed'].every(k=>{const r=saved.scopedRisk?.[k];return r&&Number.isFinite(r.dayStartEquity)&&typeof r.dailyHalted==='boolean'&&Number.isInteger(r.consecutiveLosses)&&r.consecutiveLosses>=0;}))
          && Object.values(saved.strategyTotals??{}).every(r=>Number.isFinite(r.pnl)&&Number.isInteger(r.wins)&&Number.isInteger(r.trades))
          && Number.isFinite(saved.account.realized_pnl)
          && Math.abs(saved.account.balance - saved.initialBalance - saved.account.realized_pnl) < .001) {
        this.state = saved;
        this.nextTicket = Math.max(0, ...saved.positions.map(p => p.ticket), ...saved.closedTrades.map(p => p.ticket)) + 1;
        this.rollDay();
      }
    } catch { this.bus.log('paper-storage', 'Invalid saved account; fresh SIM account'); }
    this.state.account.source = 'api'; this.state.account.mock = false;
    this.notify();
  }
  reset(): void {
    const fresh = new PaperTrader(this.risk, new SignalBus(), this.state.initialBalance, this.now, false);
    this.state = fresh.getState(); fresh.dispose(); this.nextTicket = 1;
    this.state.account.source = 'api'; this.state.account.mock = false;
    this.bus.log('paper-reset', `SIM reset $${this.state.initialBalance}; positions and history cleared`);
    this.notify();
  }
  private notify(): void {
    try { this.storage?.setItem('gold-live-paper-v2', JSON.stringify(this.state)); }
    catch { this.bus.log('paper-storage', 'localStorage unavailable; SIM remains in memory'); }
    for (const listener of this.listeners) {
      try { listener(); } catch (error) { this.bus.log('paper-listener-error', String(error)); }
    }
  }
  dispose(): void { this.unsubscribe(); this.listeners.clear(); }
}
// Agents are visual observers: the shared account accepts only runtime decisions.
export const paperTrader = new PaperTrader(riskEngine, signalBus, 2000, Date.now, false);
