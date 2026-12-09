import type { AgentBusEvent, AgentEvent } from '../types/events';
import { RiskEngine, riskEngine, type RiskVerdict } from '../Risk/riskEngine';
import { PaperTrader, paperTrader, type PaperState } from './paperTrader';
import { SignalBus, signalBus } from './signalBus';

export type CrewRole = 'risk_officer' | 'scout' | 'analyst' | 'executor' | 'manager' | 'sentinel';
export type AnchorKind = 'chart' | 'signals' | 'risk' | 'positions' | 'log' | 'news';
export interface CrewTask {
  id: string;
  kind: 'scan' | 'signal_found' | 'analyse' | 'risk_check' | 'execute' | 'manage' | 'news_check' | 'log';
  role: CrewRole;
  anchorKind: AnchorKind;
  title: string;
  detail: string;
  durationMs: number;
  resultTag?: 'FIRE' | 'PING' | 'LOCK' | 'KILL' | 'SCAN' | 'PASS' | 'VETO';
  chainId?: string;
}
export const CREW_ROLES = Object.freeze({
  risk_officer: Object.freeze({ name: '刀盾狗', skin: 'daodun', anchorKind: 'risk' }),
  scout: Object.freeze({ name: '香蕉猫', skin: 'banana-cat', anchorKind: 'chart' }),
  analyst: Object.freeze({ name: '歪比巴卜', skin: 'waibi', anchorKind: 'signals' }),
  executor: Object.freeze({ name: '奶龙', skin: 'nailong', anchorKind: 'positions' }),
  manager: Object.freeze({ name: '巴巴博一', skin: 'bababoyi', anchorKind: 'positions' }),
  sentinel: Object.freeze({ name: '八嘎狗', skin: 'baga', anchorKind: 'log' }),
} as const);
export type TaskStatus = 'queued' | 'travelling' | 'working' | 'done';
export interface CrewTaskState extends CrewTask {
  status: TaskStatus;
  queuedAt: number;
  startedAt?: number;
  completedAt?: number;
}
export interface CrewSnapshot {
  readonly queued: readonly Readonly<CrewTaskState>[];
  /** Travelling reserves a slot and a character, just like working. */
  readonly running: readonly Readonly<CrewTaskState>[];
  readonly log: readonly Readonly<CrewTaskState>[];
  readonly paused: boolean;
}
export type CrewEvent =
  | { type: 'TASK_QUEUED' | 'TASK_TRAVELLING' | 'TASK_WORKING' | 'TASK_DONE'; task: Readonly<CrewTaskState>; ts: number }
  | { type: 'PAUSED' | 'RESUMED'; ts: number };
type Listener = (event: CrewEvent) => void;
interface Job {
  task: CrewTaskState;
  finish?: (task: CrewTaskState) => void;
  timer?: ReturnType<typeof setTimeout>;
  dueAt: number;
  remainingMs: number;
  awaitingArrival?: boolean;
}
interface Relay {
  id: string;
  event: AgentEvent;
  before: PaperState;
  ticket?: number;
  cancelled?: string;
  rejection?: string;
}
const STAGES = [
  ['scout', 'signal_found', 'chart', '发现信号'],
  ['analyst', 'analyse', 'signals', '分析信号'],
  ['risk_officer', 'risk_check', 'risk', '核验模拟风控'],
  ['executor', 'execute', 'positions', '确认模拟执行'],
  ['manager', 'manage', 'positions', '检查模拟持仓'],
  ['sentinel', 'log', 'log', '归档工作链'],
] as const;
// RISK_ALERT preserves the original payload but replaces type/reason. Timestamp
// alone is not an identity: two directions or bars may share a publication time.
function sameIntent(a: AgentEvent, b: AgentEvent): boolean {
  return a.strategyKey === b.strategyKey && a.ts === b.ts && a.barTime === b.barTime
    && Object.is(a.price, b.price) && Object.is(a.confidence, b.confidence)
    && Object.is(a.suggestedSize, b.suggestedSize)
    && Object.is(a.stopLoss, b.stopLoss) && Object.is(a.takeProfit, b.takeProfit);
}

/** Local PAPER work desk. Importing services would start network feeds, so all
 * observations here come from the signal bus and the in-memory paper account. */
export class WorkEngine {
  private readonly listeners = new Set<Listener>();
  private readonly jobs = new Map<string, Job>();
  private readonly queue: Job[] = [];
  private readonly active = new Map<string, Job>();
  private readonly relays = new Map<string, Relay>();
  private readonly entries: Readonly<CrewTaskState>[] = [];
  private logCursor = 0;
  private serial = 0;
  private latestSignal?: AgentEvent;
  private ambientTimer?: ReturnType<typeof setTimeout>;
  private paused = typeof document !== 'undefined' && document.hidden;
  private stopped = false;
  private pumping = false;
  private publishing = 0;
  private snapshot: CrewSnapshot;
  private readonly unsubscribers: (() => void)[];

  constructor(private readonly bus: SignalBus = signalBus,
    private readonly risk: RiskEngine = riskEngine,
    private readonly trader: PaperTrader = paperTrader) {
    this.snapshot = this.makeSnapshot();
    // Bracket PaperTrader's priority-100 subscriber to identify its exact fill.
    // Replaying the signal at a later animation step would create a second trade.
    this.unsubscribers = [
      bus.subscribe(event => this.receive(event), 200),
      bus.subscribe(event => this.observeExecution(event), -200),
    ];
    if (typeof document !== 'undefined') document.addEventListener('visibilitychange', this.visibilityChanged);
    this.scheduleAmbient(true);
  }

  subscribe = (listener: Listener): (() => void) => {
    this.listeners.add(listener);
    return () => { this.listeners.delete(listener); };
  };
  /** Cached immutable snapshots are safe for useSyncExternalStore. */
  getSnapshot = (): CrewSnapshot => this.snapshot;
  getLog = (): readonly Readonly<CrewTaskState>[] => this.snapshot.log;

  dispatch(task: CrewTask): void { this.enqueue(task); }

  /** The visual layer reserves travel time synchronously on TASK_TRAVELLING.
   * Work duration begins only after the character's ground route has finished. */
  setTravelDuration(id: string, durationMs: number, awaitArrival = false): void {
    const job = this.active.get(id);
    if (!job || job.task.status !== 'travelling' || !Number.isFinite(durationMs)) return;
    const wasArmed = job.timer !== undefined;
    if (wasArmed) clearTimeout(job.timer);
    job.timer = undefined;
    job.remainingMs = Math.max(0, durationMs);
    job.awaitingArrival = awaitArrival;
    // During the initial publication pump() arms this job after listeners return.
    if (wasArmed || !this.publishing) this.arm(job);
  }

  /** Visual arrival is explicit so a delayed animation frame cannot teleport a figurine. */
  arrive(id: string): void {
    const job = this.active.get(id);
    if (!job || job.task.status !== 'travelling') return;
    this.setTravelDuration(id, 0);
  }

  /** Revisit a task after the visual crew resumes or its panel changes. */
  restartTravel(id: string): void {
    const job = this.active.get(id);
    if (!job || this.stopped) return;
    if (job.timer !== undefined) clearTimeout(job.timer);
    job.timer = undefined;
    job.task.status = 'travelling';
    job.remainingMs = 650;
    this.publish('TASK_TRAVELLING', job);
    this.arm(job);
  }

  private enqueue(task: CrewTask, finish?: Job['finish']): void {
    if (this.stopped) return;
    if (!task.id || this.jobs.has(task.id) || !Number.isFinite(task.durationMs) || task.durationMs < 0) {
      throw new Error('Crew task requires a unique active id and a non-negative duration');
    }
    const job: Job = { task: { ...task, status: 'queued', queuedAt: Date.now() }, finish, dueAt: 0, remainingMs: 650 };
    this.jobs.set(task.id, job);
    this.queue.push(job);
    this.publish('TASK_QUEUED', job);
    this.pump();
  }

  private pump(): void {
    if (this.stopped || this.paused || this.pumping || this.publishing > 0) return;
    this.pumping = true;
    try {
      while (!this.stopped && !this.paused && this.active.size < 3) {
        const busy = new Set([...this.active.values()].map(job => job.task.role));
        const index = this.queue.findIndex(job => !busy.has(job.task.role));
        if (index < 0) break;
        const [job] = this.queue.splice(index, 1);
        this.active.set(job.task.id, job);
        job.task.status = 'travelling';
        job.task.startedAt = Date.now();
        this.publish('TASK_TRAVELLING', job);
        this.arm(job);
      }
    } finally { this.pumping = false; }
  }

  private arm(job: Job): void {
    if (this.stopped || this.paused || !this.active.has(job.task.id)) return;
    job.dueAt = Date.now() + job.remainingMs;
    job.timer = setTimeout(() => {
      job.timer = undefined;
      if (this.stopped || this.paused) return;
      if (job.task.status === 'travelling') {
        if (job.awaitingArrival) { job.remainingMs = 0; return; }
        job.task.status = 'working';
        job.remainingMs = job.task.durationMs;
        this.publish('TASK_WORKING', job);
        this.arm(job);
      } else this.complete(job);
    }, job.remainingMs);
  }

  private complete(job: Job): void {
    try { job.finish?.(job.task); }
    catch (error) {
      job.task.resultTag = 'KILL';
      job.task.detail = `工作终止：${String(error)}`;
      if (job.task.chainId) this.relays.delete(job.task.chainId);
    }
    if (this.stopped) return;
    job.task.status = 'done';
    job.task.completedAt = Date.now();
    this.active.delete(job.task.id);
    this.jobs.delete(job.task.id);
    const entry = Object.freeze({ ...job.task });
    if (this.entries.length < 200) this.entries.push(entry);
    else {
      this.entries[this.logCursor] = entry;
      this.logCursor = (this.logCursor + 1) % 200;
    }
    this.publish('TASK_DONE', job);
    this.pump();
  }

  private receive(event: AgentBusEvent): void {
    if (event.type === 'EMERGENCY_STOP') {
      // Latch cancellation per chain: resuming must never revive stale intent.
      for (const relay of this.relays.values()) relay.cancelled = 'Emergency stop active';
    } else if (event.type === 'RISK_ALERT') {
      for (const relay of this.relays.values()) {
        if (sameIntent(relay.event, event)) relay.rejection = event.reason;
      }
    } else if (event.type === 'SIGNAL_LONG' || event.type === 'SIGNAL_SHORT') {
      const signal = { ...event };
      this.latestSignal = signal;
      const relay: Relay = { id: this.id('chain'), event: signal, before: this.trader.getState(), ticket: signal.paperFillTicket };
      if (relay.ticket !== undefined) relay.before.positions = relay.before.positions.filter(p => p.ticket !== relay.ticket);
      this.relays.set(relay.id, relay);
      this.relayStep(relay, 0);
    }
  }

  private observeExecution(event: AgentBusEvent): void {
    if (event.type !== 'SIGNAL_LONG' && event.type !== 'SIGNAL_SHORT') return;
    for (const relay of this.relays.values()) {
      if (relay.event.type !== event.type || !sameIntent(relay.event, event) || relay.ticket !== undefined) continue;
      const previous = new Set(relay.before.positions.map(position => position.ticket));
      const position = this.trader.getState().positions.find(p => !previous.has(p.ticket)
        && p.strategyKey === event.strategyKey && p.action === (event.type === 'SIGNAL_LONG' ? 'buy' : 'sell')
        && p.entry_price === event.price && p.lot === event.suggestedSize && p.sl === (event.stopLoss ?? null)
        && p.tp === (event.takeProfit ?? null));
      relay.ticket = position?.ticket;
    }
  }

  private relayStep(relay: Relay, step: number): void {
    const [role, kind, anchorKind, title] = STAGES[step];
    this.enqueue({ id: this.id('task'), chainId: relay.id, role, kind, anchorKind,
      title: `${CREW_ROLES[role].name} · ${title}`, durationMs: kind === 'analyse' ? 3200 : 2400,
      detail: `${relay.event.strategyKey} ${relay.event.type} · ${relay.event.reason}` }, task => {
      let proceed = true;
      if (relay.cancelled) {
        task.resultTag = 'KILL';
        task.detail = relay.cancelled;
        proceed = false;
      } else if (kind === 'signal_found') {
        task.resultTag = 'SCAN';
        task.detail = `${relay.event.strategyKey} @ ${relay.event.price} · ${relay.event.reason}`;
      } else if (kind === 'analyse') this.analyse(task, relay.event);
      else if (kind === 'risk_check') {
        // Check the original pre-fill state, then current safety conditions.
        // Exclude only this chain's already applied ticket from capacity checks.
        const initial: RiskVerdict = relay.event.paperFillTicket !== undefined ? { verdict: 'pass', reason: 'Observed completed risk-checked SIM fill' } : this.risk.evaluate(relay.event, relay.before);
        const verdict = relay.event.paperFillTicket !== undefined ? initial : initial.verdict === 'veto' ? initial : this.currentRisk(relay);
        task.resultTag = verdict.verdict === 'pass' && !relay.rejection ? 'PASS' : 'VETO';
        task.detail = relay.rejection ?? (verdict.verdict === 'veto' ? `${verdict.rule}: ${verdict.reason}` : verdict.reason);
        proceed = task.resultTag === 'PASS';
      } else if (kind === 'execute') {
        const verdict: RiskVerdict = relay.event.paperFillTicket !== undefined ? { verdict: 'pass', reason: 'SIM fill visualization only' } : this.currentRisk(relay);
        const position = this.trader.getState().positions.find(p => p.ticket === relay.ticket);
        // PaperTrader already applied the original bus event. Confirm its real
        // ticket; missing/closed/rejected fills must NEVER be recreated here.
        proceed = verdict.verdict === 'pass' && !relay.rejection && position !== undefined;
        task.resultTag = proceed ? 'FIRE' : 'VETO';
        task.detail = proceed && position
          ? `PAPER 已执行回执 #${position.ticket} · ${position.lot} lots @ ${position.entry_price}`
          : relay.rejection ?? (verdict.verdict === 'veto' ? `${verdict.rule}: ${verdict.reason}` : '没有可确认的模拟成交；不重放信号');
      } else if (kind === 'manage') this.manage(task);
      else {
        task.resultTag = 'PING';
        task.detail = `${relay.id} · PAPER #${relay.ticket ?? '未成交'} · 置信度 ${(relay.event.confidence * 100).toFixed(1)}% · 工作链归档`;
        this.bus.log('crew-chain', task.detail);
      }
      if (!proceed || step === STAGES.length - 1) this.relays.delete(relay.id);
      else {
        // Queue the handoff only after TASK_DONE is published, even if a
        // subscriber dispatches another job synchronously during notification.
        queueMicrotask(() => {
          if (!this.stopped && this.relays.has(relay.id)) this.relayStep(relay, step + 1);
        });
      }
    });
  }

  private currentRisk(relay: Relay): RiskVerdict {
    const state = this.trader.getState();
    state.positions = state.positions.filter(position => position.ticket !== relay.ticket);
    return this.risk.evaluate(relay.event, state);
  }

  private analyse(task: CrewTaskState, signal: AgentEvent | undefined): void {
    task.resultTag = signal ? 'PING' : 'SCAN';
    task.detail = signal
      ? `${signal.strategyKey} ${signal.type} · 置信度 ${(signal.confidence * 100).toFixed(1)}% · ${signal.reason}`
      : '尚无本地信号，等待 signalBus 观测；不生成信号';
  }
  private manage(task: CrewTaskState): void {
    const { positions, account } = this.trader.getState();
    task.resultTag = 'PING';
    task.detail = `PAPER · ${positions.length} 个持仓 · 净值 ${account.equity.toFixed(2)} ${account.currency}`
      + ` · 浮动盈亏 ${positions.reduce((sum, p) => sum + p.profit, 0).toFixed(2)}`;
  }

  private scheduleAmbient(initial = false): void {
    if (this.stopped || this.paused || this.ambientTimer !== undefined) return;
    this.ambientTimer = setTimeout(() => {
      this.ambientTimer = undefined;
      if (this.stopped || this.paused) return;
      // Keep ambient observations out of signal relays, including handoffs.
      if (this.active.size < 2 && this.queue.length === 0 && this.relays.size === 0) this.ambient();
      this.scheduleAmbient();
    }, initial ? 5_000 + Math.floor(Math.random() * 3_001) : 10_000 + Math.floor(Math.random() * 10_001));
  }
  private ambient(): void {
    // 70% goes to the three visible anchors; the other roles share 30%.
    const observations = [
      ['scout', 'scan', 'chart'],
      ['analyst', 'analyse', 'signals'],
      ['risk_officer', 'risk_check', 'risk'],
      ['executor', 'manage', 'positions'],
      ['manager', 'manage', 'positions'],
      ['sentinel', 'news_check', 'log'],
    ] as const;
    const index = (Math.random() < 0.7 ? 0 : 3) + Math.floor(Math.random() * 3);
    const [role, kind, anchorKind] = observations[index];
    // Capture the observation used by this job rather than swapping in a newer
    // signal halfway through an analysis. Ambient jobs never start trade chains.
    const signal = this.latestSignal;
    this.enqueue({ id: this.id('ambient'), kind, role, anchorKind, durationMs: 3600,
      title: `${CREW_ROLES[role].name} · ${kind}`, detail: '检查本地工作台观测' }, task => {
      if (kind === 'manage') this.manage(task);
      else if (kind === 'analyse') this.analyse(task, signal);
      else if (kind === 'risk_check') {
        const state = this.trader.getState();
        task.resultTag = 'PING';
        task.detail = `PAPER 风控观测 · 急停 ${this.risk.emergencyStopped ? '开启' : '关闭'}`
          + ` · 持仓 ${state.positions.length}/${this.risk.config.maxPositions}`
          + ` · 连亏 ${state.consecutiveLosses}/${this.risk.config.maxConsecutiveLosses}`
          + ` · ATR 百分位 ${state.atrPercentile ?? '未知'}；不生成交易或风控放行`;
      }
      else if (kind === 'news_check') {
        task.resultTag = 'PING';
        const local = this.bus.getLog();
        task.detail = `已检查 ${local.length} 条本地行为记录；没有接入本地新闻数据，事件风险未知`;
      } else {
        task.resultTag = 'SCAN';
        task.detail = signal ? `最近本地信号 ${signal.strategyKey} @ ${signal.price} · ${new Date(signal.ts).toISOString()}`
          : '检查本地信号缓存：尚无图表信号观测，等待行情输入';
      }
    });
  }

  private visibilityChanged = (): void => {
    const hidden = document.hidden;
    if (this.stopped || hidden === this.paused) return;
    this.paused = hidden;
    if (hidden) {
      if (this.ambientTimer !== undefined) clearTimeout(this.ambientTimer);
      this.ambientTimer = undefined;
      for (const job of this.active.values()) {
        if (job.timer !== undefined) {
          job.remainingMs = Math.max(0, job.dueAt - Date.now());
          clearTimeout(job.timer);
          job.timer = undefined;
        }
      }
    } else {
      for (const job of this.active.values()) this.arm(job);
      this.scheduleAmbient();
    }
    this.publish(hidden ? 'PAUSED' : 'RESUMED');
    this.pump();
  };

  private id(prefix: string): string { return `${prefix}-${Date.now()}-${++this.serial}`; }
  private makeSnapshot(): CrewSnapshot {
    const copy = (jobs: Iterable<Job>) => Object.freeze([...jobs].map(job => Object.freeze({ ...job.task })));
    const log = Object.freeze([...this.entries.slice(this.logCursor), ...this.entries.slice(0, this.logCursor)]);
    return Object.freeze({ queued: copy(this.queue), running: copy(this.active.values()), log, paused: this.paused });
  }
  private publish(type: CrewEvent['type'], job?: Job): void {
    this.snapshot = this.makeSnapshot();
    const ts = Date.now();
    const event: CrewEvent = job
      ? { type: type as 'TASK_QUEUED' | 'TASK_TRAVELLING' | 'TASK_WORKING' | 'TASK_DONE', task: Object.freeze({ ...job.task }), ts }
      : { type: type as 'PAUSED' | 'RESUMED', ts };
    this.publishing++;
    try {
      for (const listener of [...this.listeners]) {
        try { listener(event); } catch (error) { this.bus.log('crew-listener-error', String(error)); }
      }
    } finally { this.publishing--; }
  }

  dispose(): void {
    if (this.stopped) return;
    this.stopped = true;
    this.unsubscribers.forEach(unsubscribe => unsubscribe());
    if (typeof document !== 'undefined') document.removeEventListener('visibilitychange', this.visibilityChanged);
    if (this.ambientTimer !== undefined) clearTimeout(this.ambientTimer);
    for (const job of this.active.values()) if (job.timer !== undefined) clearTimeout(job.timer);
    this.active.clear();
    this.queue.length = 0;
    this.jobs.clear();
    this.relays.clear();
    this.listeners.clear();
    this.snapshot = this.makeSnapshot();
  }
}

export const workEngine = new WorkEngine();
export const crewBus = workEngine;
export const subscribe = workEngine.subscribe;
export const getSnapshot = workEngine.getSnapshot;
