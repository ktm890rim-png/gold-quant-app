import { isDispatchKey, moduleKey } from '../Strategy/dispatch/accounts';
import type { AgentEvent } from '../types/events';
import { SignalBus, signalBus } from '../Strategy/signalBus';
import type { PaperState } from '../Strategy/paperTrader';

export interface PaperRiskConfig {
  maxDailyLossPct: number;
  maxPositions: number;
  maxConsecutiveLosses: number;
  maxAtrPercentile: number;
  hardMaxLot: number;
}
export type RiskRule = keyof PaperRiskConfig | 'emergencyStop' | 'riskAlert' | 'invalidEvent' | 'stopLoss' | 'invalidState' | 'volatilityCap';
export type RiskVerdict = { verdict: 'pass'; reason: string } | { verdict: 'veto'; rule: RiskRule; reason: string };
export const DEFAULT_RISK_CONFIG: Readonly<PaperRiskConfig> = Object.freeze({
  maxDailyLossPct: 3, maxPositions: 3, maxConsecutiveLosses: 3, maxAtrPercentile: 95, hardMaxLot: 0.03,
});

/** PAPER risk mirror only. It never calls the backend risk or execution services. */
export class RiskEngine {
  readonly config: Readonly<PaperRiskConfig>;
  private stopped = false;
  private auditDay = '';
  private audit = { checked: 0, passed: 0, killed: 0 };
  private readonly vetoedIntents = new Set<string>();
  private readonly unsubscribe: () => void;
  get emergencyStopped(): boolean { return this.stopped; }
  constructor(config: Partial<PaperRiskConfig> = {}, private readonly bus: SignalBus = signalBus, private readonly now: () => number = Date.now) {
    const merged = { ...DEFAULT_RISK_CONFIG, ...config };
    if (Object.values(merged).some(v => !Number.isFinite(v) || v <= 0)
      || !Number.isInteger(merged.maxPositions) || !Number.isInteger(merged.maxConsecutiveLosses)
      || merged.maxAtrPercentile > 100 || merged.maxDailyLossPct > 100 || merged.hardMaxLot > 0.03) {
      throw new Error('Invalid paper risk configuration (absolute lot ceiling is 0.03)');
    }
    this.config = Object.freeze(merged);
    this.stopped = bus.emergencyStopped;
    this.unsubscribe = bus.subscribe(event => {
      if (event.type === 'EMERGENCY_STOP') this.stopped = true;
      if (event.type === 'EMERGENCY_RESUME') this.stopped = false;
    }, 1000);
  }
  setEmergencyStopped(stopped: boolean): void {
    this.bus.emit({ type: stopped ? 'EMERGENCY_STOP' : 'EMERGENCY_RESUME', ts: Date.now() });
  }
  /** Daily entry-check totals are independent of the bounded behaviour log.
   * Rechecking an already-vetoed intent cannot inflate the killed count. */
  getDailyStats(): { day: string; checked: number; passed: number; killed: number } {
    const day = new Date(this.now()).toISOString().slice(0, 10);
    if (day !== this.auditDay) {
      this.auditDay = day;
      this.audit = { checked: 0, passed: 0, killed: 0 };
      this.vetoedIntents.clear();
    }
    return { day, ...this.audit };
  }
  evaluate(event: AgentEvent, state: PaperState): RiskVerdict {
    const freshModule = isDispatchKey(event.strategyKey);
    if (state.initialBalance === 2000) {
      const key=moduleKey(event.strategyKey), scoped=(k:string)=>freshModule?moduleKey(k)===key:!isDispatchKey(k);
      const initial=freshModule?500:1000;
      const positions=state.positions.filter(p=>scoped(p.strategyKey));
      const pnl=Object.entries(state.strategyTotals??{}).filter(([k])=>scoped(k)).reduce((n,[,r])=>n+r.pnl,0);
      const scope=state.scopedRisk?.[freshModule?key:'legacy'];
      const equity=initial+pnl+positions.reduce((n,p)=>n+p.profit,0);
      state={...state,initialBalance:initial,positions,consecutiveLosses:scope?.consecutiveLosses??0,
        dayStartEquity:scope?.dayStartEquity??initial,dailyHalted:scope?.dailyHalted??false,
        account:{...state.account,equity},atrPercentile:freshModule?(event.h1AtrPercentile??null):state.atrPercentile};
    }
    const result = this.check(event, state);
    this.getDailyStats();
    if (event.type === 'SIGNAL_LONG' || event.type === 'SIGNAL_SHORT') {
      this.audit.checked++;
      if (result.verdict === 'pass') this.audit.passed++;
      else {
        const intent = JSON.stringify([event.type, event.strategyKey, event.ts, event.barTime,
          event.price, event.suggestedSize, event.stopLoss, event.takeProfit, event.confidence]);
        if (!this.vetoedIntents.has(intent)) { this.vetoedIntents.add(intent); this.audit.killed++; }
      }
    }
    this.bus.log('risk-evaluation', JSON.stringify({ strategyKey: event.strategyKey, type: event.type, ...result }));
    return result;
  }
  private check(event: AgentEvent, state: PaperState): RiskVerdict {
    const veto = (rule: RiskRule, reason: string): RiskVerdict => ({ verdict: 'veto', rule, reason });
    if (event.type === 'RISK_ALERT') return veto('riskAlert', event.reason);
    if (!Number.isFinite(event.price) || event.price <= 0 || !Number.isFinite(event.ts)
      || !Number.isFinite(event.confidence) || event.confidence < 0 || event.confidence > 1
      || !event.strategyKey.trim() || (event.barTime !== undefined && !Number.isFinite(event.barTime))) {
      return veto('invalidEvent', 'Invalid paper signal');
    }
    // Entry breakers must not prevent a risk-reducing close (except emergency stop).
    if (event.type === 'CLOSE') return { verdict: 'pass', reason: 'Paper close allowed' };
    if (this.stopped) return veto('emergencyStop', 'Emergency stop active');
    if (state.mode !== 'paper' || !Number.isFinite(state.dayStartEquity) || state.dayStartEquity <= 0
      || !Number.isFinite(state.account.equity) || !Number.isFinite(state.consecutiveLosses) || state.consecutiveLosses < 0) {
      return veto('invalidState', 'Paper account risk data unavailable');
    }
    if (state.dailyHalted || state.dayStartEquity - state.account.equity >= state.initialBalance * this.config.maxDailyLossPct / 100) {
      return veto('maxDailyLossPct', `Daily loss reached ${this.config.maxDailyLossPct}%`);
    }
    if (state.positions.some(p => p.strategyKey === event.strategyKey)) return veto('maxPositions', 'One position per strategy');
    if (state.positions.length >= (isDispatchKey(event.strategyKey) ? 4 : this.config.maxPositions)) return veto('maxPositions', 'Maximum paper positions reached');
    if (state.consecutiveLosses >= (isDispatchKey(event.strategyKey) ? 6 : this.config.maxConsecutiveLosses)) return veto('maxConsecutiveLosses', 'Consecutive loss limit reached');
    if (state.atrPercentile === null || !Number.isFinite(state.atrPercentile) || state.atrPercentile < 0
      || state.atrPercentile > this.config.maxAtrPercentile) return veto('volatilityCap', 'ATR percentile unavailable or above cap');
    if (!Number.isFinite(event.suggestedSize) || event.suggestedSize < (isDispatchKey(event.strategyKey) ? .005 : .01) || event.suggestedSize > (isDispatchKey(event.strategyKey) ? .02 : this.config.hardMaxLot)) {
      return veto('hardMaxLot', 'Invalid paper lot size or size exceeds cap');
    }
    if(isDispatchKey(event.strategyKey)&&state.positions.reduce((n,p)=>n+p.lot,0)+event.suggestedSize>.020000001)return veto('hardMaxLot','Module aggregate nominal budget .02 lot');
    const long = event.type === 'SIGNAL_LONG';
    if (event.stopLoss === undefined || !Number.isFinite(event.stopLoss) || event.stopLoss <= 0
      || (long ? event.stopLoss >= event.price : event.stopLoss <= event.price)) {
      return veto('stopLoss', 'A correctly sided hard stop-loss is mandatory');
    }
    if ((!isDispatchKey(event.strategyKey) || event.takeProfit!==undefined) && (event.takeProfit === undefined || (!Number.isFinite(event.takeProfit) || event.takeProfit <= 0
      || (long ? event.takeProfit <= event.price : event.takeProfit >= event.price)))) {
      return veto('invalidEvent', 'Take-profit must be on the profitable side');
    }
    return { verdict: 'pass', reason: 'All paper risk checks passed' };
  }
  dispose(): void { this.unsubscribe(); }
}
export const riskEngine = new RiskEngine();
