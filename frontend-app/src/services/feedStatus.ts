import { API_BASE } from './api';

export type FeedQuality = '正常' | '延迟' | '异常';

export interface FeedSourceStatus {
  name: string;
  latencyMs: number | null;
  lastBarAgeMs: number | null;
  gapWarning: boolean | null;
  flatBarWarning: boolean | null;
  quality: FeedQuality;
  detail?: string;
}

export interface FeedStatusSnapshot {
  sources: FeedSourceStatus[];
  quality: FeedQuality;
  isMock: boolean;
  checkedAt: string;
  backendHealth: string;
}

type JsonRecord = Record<string, unknown>;

function record(value: unknown): JsonRecord {
  return value && typeof value === 'object' && !Array.isArray(value)
    ? value as JsonRecord
    : {};
}

function firstRecord(...values: unknown[]): JsonRecord {
  for (const value of values) {
    const result = record(value);
    if (Object.keys(result).length > 0) return result;
  }
  return {};
}

function finiteNumber(...values: unknown[]): number | null {
  for (const value of values) {
    const parsed = typeof value === 'number' ? value : typeof value === 'string' ? Number(value) : NaN;
    if (Number.isFinite(parsed) && parsed >= 0) return parsed;
  }
  return null;
}

function booleanWarning(source: JsonRecord, fields: string[], counts: string[]): boolean | null {
  for (const field of fields) {
    const value = source[field];
    if (typeof value === 'boolean') return value;
    if (typeof value === 'string' && /^(true|false|yes|no)$/i.test(value)) return /^(true|yes)$/i.test(value);
  }
  for (const field of counts) {
    const value = source[field];
    const count = finiteNumber(value);
    if (count !== null) return count > 0;
    if (Array.isArray(value)) return value.length > 0;
  }
  const warnings = Array.isArray(source.warnings) ? source.warnings.map(String) : [];
  const prefixes = fields.some((field) => field.includes('gap')) ? /gap|缺口/i : /flat|平线/i;
  if (warnings.some((warning) => prefixes.test(warning))) return true;
  return null;
}

function timestampAge(source: JsonRecord, nowMs: number): number | null {
  const directMs = finiteNumber(source.last_bar_age_ms, source.lastBarAgeMs, source.bar_age_ms);
  if (directMs !== null) return directMs;
  const directSeconds = finiteNumber(source.last_bar_age_seconds, source.lastBarAgeSeconds, source.bar_age_seconds);
  if (directSeconds !== null) return directSeconds * 1000;
  const timestamp = source.last_bar_time ?? source.lastBarTime ?? source.last_bar ?? source.last_time ?? source.lastTime;
  if (typeof timestamp === 'number') {
    const at = timestamp > 1e12 ? timestamp : timestamp * 1000;
    return Math.max(0, nowMs - at);
  }
  if (typeof timestamp === 'string' && timestamp) {
    const at = Date.parse(timestamp);
    if (Number.isFinite(at)) return Math.max(0, nowMs - at);
  }
  return null;
}

function qualityFrom(source: JsonRecord, gapWarning: boolean | null, flatBarWarning: boolean | null,
  latencyMs: number | null, lastBarAgeMs: number | null): FeedQuality {
  if (gapWarning === true || flatBarWarning === true) return '异常';
  const raw = String(source.quality ?? source.verdict ?? source.health ?? source.state ?? source.status ?? '').toLowerCase();
  if (/异常|unhealthy|failed|error|down|offline|disconnected/.test(raw)) return '异常';
  if (/延迟|stale|delay|warning|degraded/.test(raw)) return '延迟';
  if (latencyMs !== null && latencyMs > 2000) return '延迟';
  if (lastBarAgeMs !== null && lastBarAgeMs > 5 * 60_000) return '延迟';
  if (raw && /正常|healthy|connected|online|^ok$|^ready$|success/.test(raw)) return '正常';
  return '延迟';
}

function sourceFrom(value: unknown, index: number, nowMs: number): FeedSourceStatus {
  const source = record(value);
  const latencyMs = finiteNumber(source.latency_ms, source.latencyMs, source.latency,
    source.ping_ms, source.pingMs, source.response_time_ms);
  const lastBarAgeMs = timestampAge(source, nowMs);
  const gapWarning = booleanWarning(source, ['gap_warning', 'gapWarning', 'has_gaps', 'hasGaps'],
    ['gap_count', 'gapCount', 'gaps', 'missing_bars', 'missingBars']);
  const flatBarWarning = booleanWarning(source,
    ['flat_bar_warning', 'flatBarWarning', 'has_flat_bars', 'hasFlatBars'],
    ['flat_bar_count', 'flatBarCount', 'flat_bars', 'flatBars', 'repeated_bars']);
  const rawName = source.name ?? source.source_name ?? source.sourceName ?? source.provider ?? source.feed_name;
  const name = typeof rawName === 'string' && rawName.trim()
    ? rawName
    : typeof source.symbol === 'string'
      ? `${source.symbol}${source.timeframe ? ` ${String(source.timeframe)}` : ''}`
      : `行情源 ${index + 1}`;
  const flags = [
    gapWarning === true ? '检测到 K 线缺口' : null,
    flatBarWarning === true ? '检测到平线/重复 K 线' : null,
  ].filter((item): item is string => item !== null);
  return {
    name,
    latencyMs,
    lastBarAgeMs,
    gapWarning,
    flatBarWarning,
    quality: qualityFrom(source, gapWarning, flatBarWarning, latencyMs, lastBarAgeMs),
    detail: flags.length ? flags.join('；') : undefined,
  };
}

function sourceList(...roots: JsonRecord[]): unknown[] | null {
  for (const root of roots) {
    for (const candidate of [root.sources, root.data_sources, root.dataSources, root.feeds, root.providers, root.connections]) {
      if (Array.isArray(candidate)) return candidate;
      if (candidate && typeof candidate === 'object') {
        return Object.entries(candidate as JsonRecord).map(([name, item]) => ({ name, ...record(item) }));
      }
    }
  }
  return null;
}

export function normalizeFeedStatus(feedRaw: unknown, healthRaw: unknown, nowMs = Date.now()): FeedStatusSnapshot {
  const feed = record(feedRaw);
  const feedDetails = firstRecord(feed.status, feed.feed, feed.data);
  const health = record(healthRaw);
  const healthDetails = firstRecord(health.health, health.data, health);
  const sources = sourceList(feed, feedDetails, health, healthDetails);
  let normalized: FeedSourceStatus[];
  if (sources && sources.length > 0) {
    normalized = sources.map((item, index) => sourceFrom(item, index, nowMs));
  } else {
    const wired = typeof feed.wired === 'boolean' ? feed.wired : feedDetails.wired;
    const feedStatus = {
      ...feedDetails,
      ...feed,
      name: '行情 Feed',
      status: wired === false ? '异常' : wired === true ? '正常' : feed.ok === false ? '异常' : '延迟',
    };
    normalized = [sourceFrom(feedStatus, 0, nowMs)];
  }

  const severity: Record<FeedQuality, number> = { 正常: 0, 延迟: 1, 异常: 2 };
  const quality = normalized.reduce<FeedQuality>(
    (worst, source) => severity[source.quality] > severity[worst] ? source.quality : worst,
    '正常',
  );
  const rawHealth = String(health.status ?? healthDetails.status ?? healthDetails.state ?? '未上报');
  return {
    sources: normalized,
    quality,
    isMock: false,
    checkedAt: new Date(nowMs).toISOString(),
    backendHealth: rawHealth,
  };
}

function mockSnapshot(nowMs: number): FeedStatusSnapshot {
  return {
    sources: [{
      name: 'XAUUSD 行情源 (MOCK)',
      latencyMs: 42,
      lastBarAgeMs: 18_000,
      gapWarning: false,
      flatBarWarning: false,
      quality: '正常',
      detail: '演示状态，不代表真实数据源。',
    }],
    quality: '正常',
    isMock: true,
    checkedAt: new Date(nowMs).toISOString(),
    backendHealth: 'MOCK · 后端不可达',
  };
}

async function getJson(path: string): Promise<unknown> {
  const controller = new AbortController();
  const timeout = window.setTimeout(() => controller.abort(), 5000);
  try {
    const response = await fetch(`${API_BASE}${path}`, { signal: controller.signal });
    if (!response.ok) throw new Error(`${path} HTTP ${response.status}`);
    return await response.json();
  } finally {
    window.clearTimeout(timeout);
  }
}

export async function fetchFeedStatus(): Promise<FeedStatusSnapshot> {
  const [feedResult, healthResult] = await Promise.allSettled([
    getJson('/feed/status'),
    getJson('/health'),
  ]);
  if (feedResult.status === 'rejected' && healthResult.status === 'rejected') {
    return mockSnapshot(Date.now());
  }
  const feed = feedResult.status === 'fulfilled' ? feedResult.value : { ok: false };
  const health = healthResult.status === 'fulfilled' ? healthResult.value : {};
  return normalizeFeedStatus(feed, health);
}
