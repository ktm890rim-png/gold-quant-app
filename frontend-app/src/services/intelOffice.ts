import { API_BASE } from './api';

/** Read-only OFFICE pipeline. URL hints are references, never claims of direct access. */
export type IntelCategory = 'market' | 'policy';
export type IntelStage = 'COLLECTED' | 'ORGANISING' | 'SUMMARISED';
export interface IntelSource {
  id: string;
  name: string;
  kind: 'exchange' | 'government' | 'central-bank';
  urlHint: string;
}
export const INTEL_FEEDS: Readonly<Record<IntelCategory, {
  readonly label: string; readonly sources: readonly Readonly<IntelSource>[];
}>> = {
  market: { label: '股市资讯', sources: [
    { id: 'sse', name: '上海证券交易所', kind: 'exchange', urlHint: 'https://www.sse.com.cn/' },
    { id: 'szse', name: '深圳证券交易所', kind: 'exchange', urlHint: 'https://www.szse.cn/' },
  ] },
  policy: { label: '政策资讯', sources: [
    { id: 'gov', name: '中国政府网', kind: 'government', urlHint: 'https://www.gov.cn/zhengce/' },
    { id: 'pboc', name: '中国人民银行', kind: 'central-bank', urlHint: 'https://www.pbc.gov.cn/' },
  ] },
};

export interface IntelItem {
  id: string;
  title: string;
  brief: string;
  category: IntelCategory;
  source: string;
  url?: string;
  /** ISO timestamps. Missing publication times are rejected rather than invented. */
  publishedAt: string;
  fetchedAt: string;
  importance: 1 | 2 | 3 | 4 | 5;
  demo: boolean;
}
export type IntelTransport = 'idle' | 'fetching' | 'api' | 'DEMO';
export interface IntelSourceState {
  source: IntelSource;
  category: IntelCategory;
  transport: IntelTransport;
  count: number;
  fetchedAt?: string;
  reason?: string;
}
export interface IntelStageState {
  status: 'idle' | 'running' | 'done' | 'paused';
  updatedAt?: string;
}
export interface IntelStageCount { input: number; output: number; dropped: number }
export interface IntelDigest {
  generatedAt: string;
  demo: boolean;
  /** Includes source, timestamps and demo flags even when rendered independently. */
  groups: { category: IntelCategory; label: '市场' | '政策'; items: IntelItem[] }[];
}
export interface IntelSnapshot {
  items: IntelItem[];
  digest: IntelDigest | null;
  stages: Record<IntelStage, IntelStageState>;
  counts: Record<IntelStage, IntelStageCount>;
  sources: IntelSourceState[];
  mode: 'idle' | 'api' | 'DEMO' | 'mixed';
  running: boolean;
  paused: boolean;
}
type EventBase = { ts: number; snapshot: IntelSnapshot };
export type IntelEvent = EventBase & (
  | { type: 'COLLECTED'; source: string; count: number; items: IntelItem[] }
  | { type: 'ORGANISING'; input: number; count: number; dropped: number }
  | { type: 'SUMMARISED'; digest: IntelDigest; count: number }
);
type Listener = (event: IntelEvent) => void;
const listeners = new Set<Listener>();
const sources = (['market', 'policy'] as const).flatMap(category =>
  INTEL_FEEDS[category].sources.map(source => ({ source: { ...source }, category, transport: 'idle' as const, count: 0 })));
const state: IntelSnapshot = {
  items: [], digest: null, sources, mode: 'idle', running: false, paused: false,
  stages: { COLLECTED: { status: 'idle' }, ORGANISING: { status: 'idle' }, SUMMARISED: { status: 'idle' } },
  counts: {
    COLLECTED: { input: 0, output: 0, dropped: 0 },
    ORGANISING: { input: 0, output: 0, dropped: 0 },
    SUMMARISED: { input: 0, output: 0, dropped: 0 },
  },
};
const copy = <T>(value: T): T => JSON.parse(JSON.stringify(value)) as T;
/** Defensive copies keep UI consumers from mutating the shared pipeline. */
export function getIntelSnapshot(): IntelSnapshot { return copy(state); }
/** Synchronous, isolated delivery like signalBus; subscribe does not start polling. */
export function subscribeIntel(fn: Listener): () => void {
  listeners.add(fn);
  return () => { listeners.delete(fn); };
}
function emit(event: IntelEvent, signal: AbortSignal): void {
  for (const listener of [...listeners]) {
    if (signal.aborted) break;
    try { listener(copy(event)); }
    catch (error) { console.error('[intelOffice] listener failed', error); }
  }
}
function stage(name: IntelStage, status: IntelStageState['status']): void {
  state.stages[name] = { status, updatedAt: new Date().toISOString() };
}
function updateMode(): void {
  const active = state.sources.filter(s => s.transport === 'api' || s.transport === 'DEMO');
  const demo = active.filter(s => s.transport === 'DEMO').length;
  state.mode = !active.length ? 'idle' : demo === active.length ? 'DEMO' : demo ? 'mixed' : 'api';
}
const line = (text: string): string => text.replace(/\s+/g, ' ').trim().slice(0, 180);
const labelDemo = (text: string): string => text.startsWith('[DEMO]') ? text : `[DEMO] ${text}`;
function record(value: unknown): Record<string, unknown> {
  return value !== null && typeof value === 'object' && !Array.isArray(value)
    ? value as Record<string, unknown> : {};
}
function isDemo(raw: Record<string, unknown>): boolean {
  return raw.demo === true || raw.mock === true || raw.stub === true
    || /^(demo|mock)$/i.test(String(raw.source)) || /^(demo|mock)$/i.test(String(raw.mode));
}
function safeUrl(value: unknown): string | undefined {
  if (typeof value !== 'string') return undefined;
  try { const url = new URL(value); return /^https?:$/.test(url.protocol) ? url.href : undefined; }
  catch { return undefined; }
}
function importance(text: string): IntelItem['importance'] {
  if (/降息|加息|降准|利率|紧急|重大|interest rate|emergency/i.test(text)) return 5;
  if (/政策|监管|财政|央行|policy|regulat/i.test(text)) return 4;
  if (/财报|业绩|指数|earnings|index/i.test(text)) return 3;
  return 2;
}
function classify(item: IntelItem): IntelCategory {
  return /政策|国务院|央行|监管|财政|货币|利率|policy|central bank|regulat/i.test(`${item.title} ${item.brief}`)
    ? 'policy' : item.category;
}
/** Stable IDs for repeated reports, without depending on random numbers or publication order. */
function idFor(text: string): string {
  let hash = 2166136261;
  for (const char of text) hash = Math.imul(hash ^ char.charCodeAt(0), 16777619);
  return `intel-${(hash >>> 0).toString(36)}`;
}
function demoItems(source: IntelSource, category: IntelCategory, fetchedAt: string): IntelItem[] {
  const title = category === 'market'
    ? `[DEMO] ${source.name}：示例行业指数与企业业绩观察`
    : `[DEMO] ${source.name}：示例财政政策与利率信息整理`;
  return [{ id: idFor(`demo:${source.id}`), title,
    brief: '[DEMO] 本条为办公室流程演示样本，并非真实新闻或该机构发布的消息。',
    source: `[DEMO] 本地样本（来源参考：${source.name}）`, category,
    publishedAt: '2026-01-01T00:00:00.000Z', fetchedAt, importance: importance(title), demo: true }];
}

/**
 * Backend contract: GET /intel/feed?category=market|policy&source=<descriptor id>
 * -> {items: IntelItem[], demo?: boolean}. A bare item array is also accepted.
 * Empty arrays are valid live feeds. Invalid/unreachable feeds fall back per source.
 */
async function collect(entry: IntelSourceState, signal: AbortSignal): Promise<IntelItem[]> {
  entry.transport = 'fetching';
  entry.reason = undefined;
  const request = new AbortController();
  const abort = () => request.abort();
  signal.addEventListener('abort', abort, { once: true });
  const timeout = setTimeout(abort, 6000);
  try {
    const query = new URLSearchParams({ category: entry.category, source: entry.source.id });
    const response = await fetch(`${API_BASE}/intel/feed?${query}`, { signal: request.signal, headers: { Accept: 'application/json' } });
    if (!response.ok) throw new Error(`HTTP ${response.status}`);
    const payload: unknown = await response.json();
    const envelope = record(payload);
    const rows: unknown = Array.isArray(payload) ? payload : envelope.items;
    if (envelope.ok === false || !Array.isArray(rows)) throw new Error('Invalid intel feed envelope');
    const fetchedAt = new Date().toISOString();
    const items = rows.slice(0, 100).map((value: unknown): IntelItem => {
      const raw = record(value);
      if (typeof raw.title !== 'string' || !raw.title.trim()
        || typeof raw.source !== 'string' || !raw.source.trim()
        || typeof raw.publishedAt !== 'string' || !Number.isFinite(Date.parse(raw.publishedAt))) {
        throw new Error('Invalid intel item: title, source and publishedAt required');
      }
      const demo = isDemo(envelope) || isDemo(raw);
      const title = line(raw.title);
      const brief = line(typeof raw.brief === 'string' && raw.brief.trim() ? raw.brief : title);
      return {
        id: idFor(`${demo}:${raw.source}:${title}:${raw.publishedAt}`),
        title: demo ? labelDemo(title) : title, brief: demo ? labelDemo(brief) : brief,
        category: raw.category === 'market' || raw.category === 'policy' ? raw.category : entry.category,
        source: demo ? labelDemo(raw.source) : raw.source, url: safeUrl(raw.url),
        publishedAt: new Date(raw.publishedAt).toISOString(), fetchedAt,
        importance: importance(`${title} ${brief}`), demo,
      };
    });
    if (signal.aborted) return [];
    entry.transport = isDemo(envelope) || items.some(item => item.demo) ? 'DEMO' : 'api';
    entry.fetchedAt = fetchedAt;
    if (entry.transport === 'DEMO') entry.reason = 'DEMO：后端明确标记的演示数据';
    return items;
  } catch (error) {
    if (signal.aborted) return [];
    entry.transport = 'DEMO';
    entry.reason = `DEMO：资讯接口不可用，使用本地样本（${error instanceof Error ? error.message : '请求失败'}）`;
    entry.fetchedAt = new Date().toISOString();
    return demoItems(entry.source, entry.category, entry.fetchedAt);
  } finally {
    clearTimeout(timeout);
    signal.removeEventListener('abort', abort);
  }
}

/** Character bigram Dice similarity handles both Chinese titles and English headlines. */
function titleKey(title: string): string { return title.toLowerCase().replace(/\[demo\]|[^\p{L}\p{N}]/gu, ''); }
function similar(a: string, b: string): boolean {
  if (a === b) return true;
  if (a.length < 4 || b.length < 4) return false;
  const pairs = (text: string) => new Set(Array.from({ length: text.length - 1 }, (_, i) => text.slice(i, i + 2)));
  const left = pairs(a), right = pairs(b);
  let matches = 0;
  left.forEach(pair => { if (right.has(pair)) matches++; });
  return 2 * matches / (left.size + right.size) >= 0.86;
}
function organise(items: IntelItem[]): IntelItem[] {
  const unique: IntelItem[] = [];
  // Live reports win over samples; demo and live items are never merged together.
  for (const item of [...items].sort((a, b) => Number(a.demo) - Number(b.demo))) {
    if (unique.some(other => other.demo === item.demo && similar(titleKey(other.title), titleKey(item.title)))) continue;
    unique.push({ ...item, category: classify(item), importance: importance(`${item.title} ${item.brief}`) });
  }
  return unique.sort((a, b) => b.importance - a.importance || b.publishedAt.localeCompare(a.publishedAt));
}
function delay(ms: number, signal: AbortSignal): Promise<void> {
  return new Promise(resolve => {
    if (signal.aborted) { resolve(); return; }
    const done = () => { clearTimeout(timer); signal.removeEventListener('abort', done); resolve(); };
    const timer = setTimeout(done, ms);
    signal.addEventListener('abort', done, { once: true });
  });
}
const CYCLE_MS = 45_000;
let timer: ReturnType<typeof setTimeout> | undefined;
let active: AbortController | undefined;
const hidden = () => typeof document !== 'undefined' && document.hidden;

async function cycle(): Promise<void> {
  if (!state.running || hidden() || active) return;
  const controller = new AbortController();
  active = controller;
  const { signal } = controller;
  const startedAt = Date.now();
  try {
    state.items = [];
    state.digest = null;
    state.mode = 'idle';
    for (const name of ['COLLECTED', 'ORGANISING', 'SUMMARISED'] as const) {
      stage(name, 'idle');
      state.counts[name] = { input: 0, output: 0, dropped: 0 };
    }
    state.sources.forEach(entry => { entry.transport = 'idle'; entry.count = 0; entry.reason = undefined; entry.fetchedAt = undefined; });
    stage('COLLECTED', 'running');
    // Independent source requests start in staggered order, keeping the whole cycle bounded.
    await Promise.all(state.sources.map(async (entry, index) => {
      await delay(index * 450, signal);
      if (signal.aborted) return;
      const items = await collect(entry, signal);
      if (signal.aborted) return;
      entry.count = items.length;
      state.items.push(...items);
      state.counts.COLLECTED.input++;
      state.counts.COLLECTED.output += items.length;
      updateMode();
      emit({ type: 'COLLECTED', ts: Date.now(), source: entry.source.id, count: items.length, items, snapshot: getIntelSnapshot() }, signal);
    }));
    if (signal.aborted) return;
    stage('COLLECTED', 'done');
    stage('ORGANISING', 'running');
    const input = state.items.length;
    state.items = organise(state.items);
    const count = state.items.length, dropped = input - count;
    state.counts.ORGANISING = { input, output: count, dropped };
    emit({ type: 'ORGANISING', ts: Date.now(), input, count, dropped, snapshot: getIntelSnapshot() }, signal);
    await delay(700, signal);
    if (signal.aborted) return;
    stage('ORGANISING', 'done');
    stage('SUMMARISED', 'running');
    await delay(500, signal);
    if (signal.aborted) return;
    const digest: IntelDigest = {
      generatedAt: new Date().toISOString(), demo: state.sources.some(entry => entry.transport === 'DEMO'),
      groups: (['market', 'policy'] as const).map(category => ({
        category, label: category === 'market' ? '市场' : '政策',
        // Extractive one-line briefs preserve reporting provenance; no fabricated analysis.
        items: state.items.filter(item => item.category === category).slice(0, 5).map(item => ({ ...item, brief: line(item.brief) })),
      })),
    };
    state.digest = digest;
    state.counts.SUMMARISED = { input: count, output: digest.groups.reduce((n, group) => n + group.items.length, 0), dropped: 0 };
    stage('SUMMARISED', 'done');
    emit({ type: 'SUMMARISED', ts: Date.now(), digest, count: state.counts.SUMMARISED.output, snapshot: getIntelSnapshot() }, signal);
  } finally {
    // An old cancelled run must not clear or schedule over a newly started run.
    if (active === controller) {
      active = undefined;
      if (state.running && !hidden()) timer = setTimeout(() => { void cycle(); }, Math.max(0, CYCLE_MS - (Date.now() - startedAt)));
    }
  }
}
function cancel(): void {
  if (timer !== undefined) clearTimeout(timer);
  timer = undefined;
  active?.abort();
  active = undefined;
  for (const name of ['COLLECTED', 'ORGANISING', 'SUMMARISED'] as const) {
    if (state.stages[name].status === 'running') stage(name, 'paused');
  }
  state.sources.forEach(entry => { if (entry.transport === 'fetching') entry.transport = 'idle'; });
}
function visibilityChanged(): void {
  state.paused = hidden();
  if (state.paused) cancel();
  else if (state.running) void cycle();
}
/** Idempotent. Imports have no timers or network side effects. Resume starts a fresh cycle. */
export function startIntelCycle(): void {
  if (state.running) return;
  state.running = true;
  state.paused = hidden();
  if (typeof document !== 'undefined') document.addEventListener('visibilitychange', visibilityChanged);
  if (!state.paused) void cycle();
}
/** Aborts requests and stagger/stage timers, retaining the last available snapshot. */
export function stopIntelCycle(): void {
  state.running = false;
  state.paused = false;
  if (typeof document !== 'undefined') document.removeEventListener('visibilitychange', visibilityChanged);
  cancel();
}
