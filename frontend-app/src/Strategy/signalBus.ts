import { isAgentEvent, type AgentBusEvent, type AgentEvent, type EventOf } from '../types/events';

export interface BehaviourLogEntry { ts: number; kind: string; summary: string }
type Listener = (event: AgentBusEvent) => void;
const isEntry = (e: AgentBusEvent): e is AgentEvent => e.type === 'SIGNAL_LONG' || e.type === 'SIGNAL_SHORT';
const barOf = (e: AgentEvent): number => e.barTime ?? Math.floor(e.ts / 300_000) * 300_000;

/** Local, synchronous safety channel with a 100 ms batch for trading signals only. */
export class SignalBus {
  private listeners = new Map<Listener, number>();
  private pending: AgentEvent[] = [];
  private seen = new Map<string, number>();
  private riskBars = new Map<number, number>();
  private entries: BehaviourLogEntry[] = [];
  private logCursor = 0;
  private timer: ReturnType<typeof setTimeout> | undefined;
  private stopped = false;
  private generation = 0;
  get emergencyStopped(): boolean { return this.stopped; }
  constructor(private readonly now: () => number = Date.now) {}

  subscribe(listener: Listener, priority = 0): () => void {
    this.listeners.set(listener, priority);
    return () => { this.listeners.delete(listener); };
  }
  on<T extends AgentBusEvent['type']>(type: T, listener: (event: EventOf<T>) => void, priority = 0): () => void {
    return this.subscribe(event => { if (event.type === type) listener(event as EventOf<T>); }, priority);
  }
  log(kind: string, summary: string): void {
    const entry = { ts: this.now(), kind, summary };
    if (this.entries.length < 300) this.entries.push(entry);
    else {
      this.entries[this.logCursor] = entry;
      this.logCursor = (this.logCursor + 1) % 300;
    }
  }
  getLog(): BehaviourLogEntry[] {
    const ordered = [...this.entries.slice(this.logCursor), ...this.entries.slice(0, this.logCursor)];
    return ordered.map(entry => ({ ...entry }));
  }
  exportLog(): string { return JSON.stringify(this.getLog(), null, 2); }

  /** Publish a completed SIM fill to observers. Execution is already finished;
   * cross-strategy arbitration cannot hide one strategy's fill or replay it. */
  publishPaperFill(event: AgentEvent & { paperFillTicket: number }): void {
    if (!Number.isFinite(event.paperFillTicket)) return;
    this.deliver({ ...event });
  }

  emit(event: AgentBusEvent): void {
    // Clone payloads so a publisher cannot change an already queued decision.
    event = { ...event };
    const now = this.now();
    for (const [key, at] of this.seen) if (now - at >= 60_000) this.seen.delete(key);
    for (const [bar, at] of this.riskBars) if (now - at >= 300_000) this.riskBars.delete(bar);
    if (event.type === 'EMERGENCY_STOP' || event.type === 'EMERGENCY_RESUME') {
      this.stopped = event.type === 'EMERGENCY_STOP';
      // Discard queued intent on BOTH transitions; resume never replays stale entries.
      this.cancelPending();
      this.log('emergency', event.type);
      this.deliver(event);
      return;
    }
    if (event.type === 'RISK_ALERT') {
      this.riskBars.set(barOf(event), now);
      for (const queued of this.pending) this.log('conflict', `${queued.strategyKey} ${queued.type} lost to RISK_ALERT`);
      this.cancelPending();
      this.log('risk-alert', event.reason);
      this.deliver(event);
      return;
    }
    if (!isAgentEvent(event)) { this.deliver(event); return; }
    if (this.stopped) { this.log('veto', `${event.type}: emergency stop active`); return; }
    if (isEntry(event) && this.riskBars.has(barOf(event))) {
      this.log('conflict', `${event.strategyKey} ${event.type} lost to RISK_ALERT`);
      return;
    }
    const key = JSON.stringify([event.strategyKey, event.type]);
    if (this.seen.has(key)) { this.log('dedupe', `${event.strategyKey} ${event.type} dropped within 60s`); return; }
    this.seen.set(key, now);
    this.pending.push(event);
    if (this.timer === undefined) this.timer = setTimeout(() => this.flush(), 100);
  }

  flush(): void {
    if (this.timer !== undefined) clearTimeout(this.timer);
    this.timer = undefined;
    const generation = this.generation;
    const batch = this.pending;
    this.pending = [];
    const winners = new Map<number, AgentEvent>();
    for (const event of batch) {
      if (!isEntry(event)) continue;
      const bar = barOf(event), winner = winners.get(bar);
      if (!winner || event.confidence > winner.confidence) winners.set(bar, event);
    }
    for (const event of batch) {
      // Recheck after each callback: a listener can synchronously raise an alert/stop.
      if (generation !== this.generation || this.stopped || (isEntry(event) && this.riskBars.has(barOf(event)))) {
        this.log('veto', `${event.strategyKey} ${event.type} suppressed by safety channel`);
        continue;
      }
      if (isEntry(event) && winners.get(barOf(event))?.type !== event.type) {
        this.log('conflict', `${event.strategyKey} ${event.type} lost confidence arbitration`);
        continue;
      }
      this.deliver(event);
    }
  }
  private deliver(event: AgentBusEvent): void {
    this.log('event', `${event.type}${isAgentEvent(event) ? ` ${event.strategyKey}: ${event.reason}` : ''}`);
    for (const [listener] of [...this.listeners].sort((a, b) => b[1] - a[1])) {
      try { listener({ ...event }); }
      catch (error) { this.log('listener-error', String(error)); }
    }
  }
  private cancelPending(): void {
    this.generation++;
    if (this.timer !== undefined) clearTimeout(this.timer);
    this.timer = undefined;
    this.pending = [];
  }
  dispose(): void { this.cancelPending(); this.listeners.clear(); this.seen.clear(); this.riskBars.clear(); }
}
export const signalBus = new SignalBus();
export const exportBehaviourLog = (): string => signalBus.exportLog();
