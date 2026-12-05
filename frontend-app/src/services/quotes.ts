/**
 * Shared, read-only quotes for ticker tapes and dashboards.
 * The legacy WS ticker API below is preserved; F2 dual REST quotes follow it.
 *
 * `subscribe(listener)` immediately delivers a snapshot and returns unsubscribe.
 * The first subscriber opens one WS stream; the last unsubscribe closes it.
 * Consumers must badge `source: 'reference'`: those are static illustrative
 * values, NOT executable prices or a current market snapshot. No REST fallback
 * is used because api.ts exposes no quote endpoint.
 */
import { API_BASE } from './api';
import {
  connectTickStream,
  type TickMessage,
  type TickStreamHandle,
} from './ws';

export type QuoteSource = 'reference' | 'live';

export interface Quote {
  readonly symbol: string;
  readonly bid: number;
  readonly ask: number;
  readonly mid: number;
  /** Percent units. Live: change from first live tick, NOT daily change. */
  readonly change_pct: number;
  /** Epoch milliseconds from the tick, or null for undated static references. */
  readonly ts: number | null;
  readonly source: QuoteSource;
  /** Only live quotes can be stale; reference status is conveyed by source. */
  readonly stale: boolean;
}

export type QuoteSnapshot = readonly Quote[];
export type QuoteListener = (quotes: QuoteSnapshot) => void;

export const STALE_AFTER_MS = 30_000;

/**
 * STATIC REFERENCE TABLE — illustrative values from the existing ticker.
 * Equal bid/ask are display placeholders, not a claim of zero market spread.
 * Reference change percentages are illustrative too; there is no as-of date.
 */
export const REFERENCE_QUOTES: QuoteSnapshot = Object.freeze([
  ['XAUUSD', 2650, 0],
  ['XAGUSD', 31.24, 0.42],
  ['EURUSD', 1.0842, -0.08],
  ['GBPUSD', 1.2718, 0.15],
  ['USDJPY', 154.32, 0.06],
].map(([symbol, mid, change_pct]) => Object.freeze({
  symbol: symbol as string,
  bid: mid as number,
  ask: mid as number,
  mid: mid as number,
  change_pct: change_pct as number,
  ts: null,
  source: 'reference' as const,
  stale: false,
})));

/** Gold/silver precede the six-letter FX rule so XAUUSD never becomes 5dp. */
export function priceDigits(symbol: string): number {
  const normalized = symbol.replace(/[^a-z]/gi, '').toUpperCase();
  if (/^(XAU|XAG)/.test(normalized)) return 2;
  if (normalized.includes('JPY')) return 3;
  return /^[A-Z]{6}$/.test(normalized) ? 5 : 2;
}

export function formatPrice(symbol: string, price: number): string {
  if (!Number.isFinite(price)) return '—';
  const digits = priceDigits(symbol);
  return price.toLocaleString('en-US', {
    minimumFractionDigits: digits,
    maximumFractionDigits: digits,
  });
}

export function isQuoteStale(quote: Quote, now = Date.now()): boolean {
  return quote.source === 'live' &&
    (quote.ts === null || now - quote.ts > STALE_AFTER_MS);
}

let quotes: QuoteSnapshot = REFERENCE_QUOTES;
const listeners = new Set<QuoteListener>();
let stream: TickStreamHandle | null = null;
let staleTimer: ReturnType<typeof setTimeout> | null = null;
let confirmedLiveStream = false;
let firstLiveMid: number | null = null;

/** Fresh immutable snapshot; also refreshes staleness after background throttling. */
export function getQuotes(): QuoteSnapshot {
  const now = Date.now();
  if (quotes.some((quote) => quote.stale !== isQuoteStale(quote, now))) {
    quotes = Object.freeze(quotes.map((quote) => Object.freeze({
      ...quote,
      stale: isQuoteStale(quote, now),
    })));
  }
  return quotes;
}

function deliver(listener: QuoteListener, snapshot: QuoteSnapshot): void {
  try {
    listener(snapshot);
  } catch {
    // One dashboard must not prevent the other subscribers receiving updates.
  }
}

function notify(): void {
  const snapshot = getQuotes();
  for (const listener of Array.from(listeners)) {
    if (listeners.has(listener)) deliver(listener, snapshot);
  }
}

function clearStaleTimer(): void {
  if (staleTimer !== null) clearTimeout(staleTimer);
  staleTimer = null;
}

function scheduleStaleness(): void {
  clearStaleTimer();
  const live = getQuotes().find((quote) => quote.source === 'live');
  if (!listeners.size || !live || live.stale || live.ts === null) return;
  staleTimer = setTimeout(() => {
    staleTimer = null;
    notify();
    scheduleStaleness();
  }, Math.max(1, live.ts + STALE_AFTER_MS + 1 - Date.now()));
}

function tickTimestamp(time: TickMessage['time']): number | null {
  const numeric = typeof time === 'number' ? time : Number(time);
  const ts = typeof time === 'string' && !time.trim()
    ? NaN
    : Number.isFinite(numeric)
      ? (numeric < 1e12 ? numeric * 1000 : numeric)
      : Date.parse(String(time));
  return Number.isFinite(ts) && ts > 0 ? ts : null;
}

function onTick(tick: TickMessage): void {
  // Connection success or trading mode alone is never proof of real data.
  if (!confirmedLiveStream) return;
  const { bid, ask } = tick;
  const ts = tickTimestamp(tick.time);
  if (!Number.isFinite(bid) || !Number.isFinite(ask) ||
      bid <= 0 || ask < bid || ts === null) return;
  const previous = quotes.find((quote) => quote.symbol === 'XAUUSD');
  if (previous?.source === 'live' && previous.ts !== null && ts < previous.ts) return;
  const mid = bid / 2 + ask / 2;
  firstLiveMid ??= mid;
  const quote: Quote = Object.freeze({
    symbol: 'XAUUSD', bid, ask, mid,
    change_pct: (mid / firstLiveMid - 1) * 100,
    ts, source: 'live', stale: Date.now() - ts > STALE_AFTER_MS,
  });
  quotes = Object.freeze(quotes.map((item) => item.symbol === quote.symbol ? quote : item));
  scheduleStaleness();
  notify();
}

/** No connection or timers are created merely by importing this module. */
export function subscribe(listener: QuoteListener): () => void {
  // Each subscription is independent, even if the same callback is used twice.
  const subscription: QuoteListener = (snapshot) => listener(snapshot);
  listeners.add(subscription);
  if (listeners.size === 1 && typeof WebSocket !== 'undefined') {
    confirmedLiveStream = false;
    stream = connectTickStream({
      onTick,
      onHello: (hello) => {
        confirmedLiveStream = hello.symbol === 'XAUUSD' && hello.stub === false;
        if (!confirmedLiveStream) {
          quotes = REFERENCE_QUOTES;
          firstLiveMid = null;
          clearStaleTimer();
          notify();
        }
      },
      onStatus: (status) => {
        if (status !== 'open') confirmedLiveStream = false;
      },
    });
  }
  scheduleStaleness();
  deliver(subscription, getQuotes());
  return () => {
    listeners.delete(subscription);
    if (listeners.size === 0) {
      clearStaleTimer();
      confirmedLiveStream = false;
      stream?.close();
      stream = null;
    }
  };
}

export const quoteService = Object.freeze({ subscribe, getQuotes });
export default quoteService;


// F2: one shared REST poller, independent of the legacy multi-symbol WS ticker.
export type PrimarySource = 'spot' | 'broker';
export type DualQuoteStatus = 'live' | 'demo' | 'disconnected';
export interface SpotQuote {
  readonly price: number | null;
  readonly ts: number | null;
  readonly stale: boolean;
  readonly status: DualQuoteStatus;
  readonly transport: 'backend' | 'direct';
}
export interface BrokerQuote {
  readonly label: string;
  readonly bid: number | null;
  readonly ask: number | null;
  /** Ask minus Bid, in USD per troy ounce (not broker-specific points). */
  readonly spread: number | null;
  readonly ts: number | null;
  readonly stale: boolean;
  readonly status: DualQuoteStatus;
}
export interface DualQuoteSnapshot {
  readonly spot: SpotQuote;
  readonly broker: BrokerQuote;
  readonly primarySource: PrimarySource;
}
const DUAL_STALE_MS = 10_000;
const DIRECT_URL = 'https://api.gold-api.com/price/XAU';
const disconnectedBroker = (): BrokerQuote => ({
  label: '未连接网关', bid: null, ask: null, spread: null,
  ts: null, stale: true, status: 'disconnected',
});
let dualSnapshot: DualQuoteSnapshot = {
  spot: { price: null, ts: null, stale: true, status: 'disconnected', transport: 'backend' },
  broker: disconnectedBroker(), primarySource: 'spot',
};
const dualListeners = new Set<() => void>();
let dualTimer: ReturnType<typeof setInterval> | null = null;
let dualRequest: AbortController | null = null;
let backendRetryAt = 0;

function record(value: unknown): Record<string, unknown> {
  return value && typeof value === 'object' ? value as Record<string, unknown> : {};
}
function positive(value: unknown): number | null {
  return typeof value === 'number' && Number.isFinite(value) && value > 0 ? value : null;
}
function sourceTimestamp(value: Record<string, unknown>): number | null {
  const raw = value.ts ?? value.timestamp ?? value.updatedAt ?? value.updated_at ?? value.time;
  return typeof raw === 'number' || typeof raw === 'string' ? tickTimestamp(raw) : null;
}
function delayed(ts: number | null): boolean {
  return ts === null || Date.now() - ts > DUAL_STALE_MS;
}
function isDemo(value: Record<string, unknown>): boolean {
  return value.mock === true || value.stub === true || value.demo === true ||
    /^(mock|demo|演示)$/i.test(String(value.source ?? '')) ||
    /^(mock|demo|演示)$/i.test(String(value.status ?? ''));
}
function unavailable(value: Record<string, unknown>): boolean {
  return value.connected === false || value.available === false ||
    /^(disconnected|unavailable|offline|未连接)$/i.test(String(value.status ?? ''));
}
async function quoteJson(url: string, signal: AbortSignal | undefined, timeout: number): Promise<unknown> {
  const controller = new AbortController();
  const abort = () => controller.abort();
  if (signal?.aborted) controller.abort();
  signal?.addEventListener('abort', abort, { once: true });
  const timer = setTimeout(abort, timeout);
  try {
    const response = await fetch(url, { signal: controller.signal, cache: 'no-store' });
    if (!response.ok) throw new Error(`Quote HTTP ${response.status}`);
    return await response.json();
  } finally {
    clearTimeout(timer);
    signal?.removeEventListener('abort', abort);
  }
}

/** Backend first; a static host's HTML/404/network failure uses browser-direct XAU. */
export async function fetchDualQuotes(signal?: AbortSignal, directOnly = false): Promise<Pick<DualQuoteSnapshot, 'spot' | 'broker'>> {
  if (!directOnly) {
    try {
      const raw = record(await quoteJson(`${API_BASE}/quotes/dual`, signal, 1200));
      const data = record(raw.data ?? raw);
      const spot = record(data.spot ?? data.reference ?? data.swiss);
      const broker = record(data.broker);
      // A malformed envelope must not look like a successful connection.
      if (!Object.keys(spot).length && !Object.keys(broker).length) throw new Error('Invalid dual quote payload');
      const demo = isDemo(raw) || isDemo(data);
      const price = positive(spot.price ?? spot.mid);
      const ts = sourceTimestamp(spot);
      const bid = positive(broker.bid), ask = positive(broker.ask);
      const brokerValid = !unavailable(broker) && bid !== null && ask !== null && ask >= bid;
      const brokerTs = sourceTimestamp(broker);
      return {
        spot: { price, ts, transport: 'backend', stale: delayed(ts),
          status: price === null || unavailable(spot) ? 'disconnected' : demo || isDemo(spot) ? 'demo' : 'live' },
        broker: { label: String(broker.label ?? broker.broker_label ?? broker.broker ?? broker.name ?? 'MT5 网关'),
          bid: brokerValid ? bid : null, ask: brokerValid ? ask : null,
          spread: brokerValid ? ask - bid : null, ts: brokerTs, stale: delayed(brokerTs),
          status: demo || isDemo(broker) ? 'demo' : brokerValid ? 'live' : 'disconnected' },
      };
    } catch (error) {
      if (signal?.aborted) throw error;
    }
  }
  const data = record(await quoteJson(DIRECT_URL, signal, 4000));
  const price = positive(data.price);
  if (price === null) throw new Error('Invalid direct gold price');
  const ts = sourceTimestamp(data);
  return { spot: { price, ts, stale: delayed(ts), status: 'live', transport: 'direct' }, broker: disconnectedBroker() };
}

export function getDualSnapshot(): DualQuoteSnapshot { return dualSnapshot; }
function publishDual(): void { for (const listener of dualListeners) listener(); }
export function setPrimarySource(primarySource: PrimarySource): void {
  if (primarySource === dualSnapshot.primarySource) return;
  dualSnapshot = { ...dualSnapshot, primarySource };
  publishDual();
}
export function getPrimaryPrice(snapshot: DualQuoteSnapshot): number | null {
  if (snapshot.primarySource === 'spot') return snapshot.spot.status === 'disconnected' ? null : snapshot.spot.price;
  const { bid, ask, status } = snapshot.broker;
  return status !== 'disconnected' && bid !== null && ask !== null ? bid / 2 + ask / 2 : null;
}
function refreshDualAge(): void {
  const { spot, broker } = dualSnapshot;
  const spotStale = delayed(spot.ts), brokerStale = delayed(broker.ts);
  if (spot.stale !== spotStale || broker.stale !== brokerStale) {
    dualSnapshot = { ...dualSnapshot, spot: { ...spot, stale: spotStale }, broker: { ...broker, stale: brokerStale } };
    publishDual();
  }
}
async function pollDual(): Promise<void> {
  refreshDualAge();
  if (dualRequest || !dualListeners.size || (typeof document !== 'undefined' && document.hidden)) return;
  const controller = new AbortController();
  dualRequest = controller;
  try {
    const next = await fetchDualQuotes(controller.signal, Date.now() < backendRetryAt);
    if (controller.signal.aborted || !dualListeners.size) return;
    backendRetryAt = next.spot.transport === 'direct' ? backendRetryAt > Date.now() ? backendRetryAt : Date.now() + 30_000 : 0;
    dualSnapshot = { ...dualSnapshot, ...next };
    publishDual();
  } catch {
    if (controller.signal.aborted || !dualListeners.size) return;
    // Keep the source timestamp on the last spot sample; never re-date cached data.
    dualSnapshot = { ...dualSnapshot, spot: { ...dualSnapshot.spot, status: 'disconnected', stale: delayed(dualSnapshot.spot.ts) }, broker: disconnectedBroker() };
    publishDual();
  } finally {
    if (dualRequest === controller) dualRequest = null;
  }
}
function pauseDual(): void {
  if (dualTimer !== null) clearInterval(dualTimer);
  dualTimer = null;
  dualRequest?.abort();
  dualRequest = null;
}
function resumeDual(): void {
  pauseDual();
  refreshDualAge();
  if (typeof document !== 'undefined' && document.hidden) return;
  void pollDual();
  dualTimer = setInterval(() => { void pollDual(); }, 1000);
}
export function subscribeDual(listener: () => void): () => void {
  // Independent subscriptions are safe even when callback identities coincide.
  const subscription = () => listener();
  dualListeners.add(subscription);
  if (dualListeners.size === 1) {
    if (typeof document !== 'undefined') document.addEventListener('visibilitychange', resumeDual);
    resumeDual();
  }
  return () => {
    dualListeners.delete(subscription);
    if (!dualListeners.size) {
      pauseDual();
      if (typeof document !== 'undefined') document.removeEventListener('visibilitychange', resumeDual);
    }
  };
}
