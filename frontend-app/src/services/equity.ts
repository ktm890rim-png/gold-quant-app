/** 动态分析只读客户端。接口不可用时返回固定 MOCK，绝不伪造实时增长。
 * GET /paper/equity-history: {ok, history: [{ts, equity}], source?}
 * GET /paper/equity-stats: {ok, stats: {equity, balance, margin_used,
 *   wins, losses, breakeven, positions, per_strategy, pipeline, activity}, source?}
 * 可选统计字段缺失保留 null，页面显示暂无数据；不会以演示值补入真实统计。
 */
import { API_BASE, dataSourceOf, type DataSource } from './api';

export interface EquityPoint { ts: number; equity: number }
export interface EquityHistory {
  points: EquityPoint[];
  source: DataSource;
  error?: string;
}
export interface Exposure { symbol: string; side: string; lots: number }
export interface StrategyPnl { strategy: string; pnl: number }
export interface ActivityHour { hour: string; count: number | null }
export interface EquityStats {
  source: DataSource;
  error?: string;
  asOf: string | null;
  currency: string;
  equity: number | null;
  balance: number | null;
  marginUsed: number | null;
  wins: number | null;
  losses: number | null;
  breakeven: number | null;
  exposures: Exposure[] | null;
  strategies: StrategyPnl[] | null;
  /** 顺序：扫描、信号、AI研判、议会、风控、执行、管仓。 */
  pipeline: (number | null)[] | null;
  /** 连续 24 个小时桶；未知小时为 null，不能当成 0。 */
  activity: ActivityHour[] | null;
}
export interface DeskAnalyticsData { history: EquityHistory; stats: EquityStats }

type Json = Record<string, unknown>;
const object = (value: unknown): Json => value && typeof value === 'object' && !Array.isArray(value)
  ? value as Json : {};
function number(value: unknown): number | null {
  if (typeof value !== 'number' && !(typeof value === 'string' && value.trim())) return null;
  const n = Number(value);
  return Number.isFinite(n) ? n : null;
}
const count = (value: unknown) => {
  const n = number(value);
  return n !== null && n >= 0 ? Math.floor(n) : null;
};
const text = (value: unknown, fallback: string) => typeof value === 'string' && value.trim() ? value : fallback;
function timestamp(value: unknown): number {
  if (typeof value === 'string' && value.trim() && !Number.isFinite(Number(value))) return Date.parse(value);
  const n = number(value);
  return n === null ? NaN : Math.abs(n) < 1e11 ? n * 1000 : n;
}
function source(raw: unknown, body: unknown): DataSource {
  return dataSourceOf(raw) === 'MOCK' || dataSourceOf(body) === 'MOCK' ? 'MOCK' : 'api';
}
function abortError(): DOMException { return new DOMException('请求已取消', 'AbortError'); }
async function read(path: string, signal?: AbortSignal): Promise<unknown> {
  if (signal?.aborted) throw abortError();
  const controller = new AbortController();
  const abort = () => controller.abort();
  signal?.addEventListener('abort', abort, { once: true });
  const timeout = setTimeout(abort, 7000);
  try {
    const response = await fetch(`${API_BASE}${path}`, { signal: controller.signal, cache: 'no-store' });
    if (!response.ok) throw new Error(`HTTP ${response.status}`);
    const raw: unknown = await response.json();
    if (object(raw).ok === false || object(object(raw).data).ok === false) {
      throw new Error(text(object(raw).error, '接口尚未就绪'));
    }
    return raw;
  } finally {
    clearTimeout(timeout);
    signal?.removeEventListener('abort', abort);
  }
}

// 演示日期、曲线、计数全部固定；重复刷新不会制造交易或增长。
const MOCK_END = Date.UTC(2026, 11, 5, 23);
function mockHistory(error?: string): EquityHistory {
  return { source: 'MOCK', error, points: Array.from({ length: 97 }, (_, i) => ({
    ts: MOCK_END - (96 - i) * 900000,
    equity: Math.round((10000 + i * 4.8 + Math.sin(i / 5) * 78 - Math.cos(i / 11) * 30) * 100) / 100,
  })) };
}
function mockStats(error?: string): EquityStats {
  const equity = mockHistory().points[96].equity;
  return {
    source: 'MOCK', error, asOf: new Date(MOCK_END).toISOString(), currency: 'USD',
    equity, balance: 10432, marginUsed: 1260, wins: 28, losses: 13, breakeven: 3,
    exposures: [
      { symbol: 'XAUUSD', side: 'BUY', lots: 0.02 },
      { symbol: 'XAUUSD', side: 'SELL', lots: 0.01 },
      { symbol: 'EURUSD', side: 'BUY', lots: 0.01 },
    ],
    strategies: [{ strategy: '趋势跟随 · 演示', pnl: 286 }, { strategy: '区间突破 · 演示', pnl: 193 },
      { strategy: '均值回归 · 演示', pnl: -94 }, { strategy: '时段动量 · 演示', pnl: 47 }],
    pipeline: [1280, 246, 182, 126, 83, 44, 31],
    activity: [2, 1, 0, 0, 1, 4, 8, 14, 21, 16, 11, 8, 6, 13, 24, 31, 26, 18, 12, 9, 7, 5, 3, 2]
      .map((value, i) => ({ hour: `${String(i).padStart(2, '0')}:00`, count: value })),
  };
}
const reason = (error: unknown) => error instanceof Error ? error.message : '接口不可用';

export async function fetchEquityHistory(signal?: AbortSignal): Promise<EquityHistory> {
  try {
    const raw = await read('/paper/equity-history', signal);
    const root = object(raw);
    const body = root.data ?? raw;
    const r = object(body);
    const rows = Array.isArray(body) ? body : r.history ?? r.points ?? r.equity_history ?? r.equity_curve;
    if (!Array.isArray(rows)) throw new Error('净值序列格式无效');
    const unique = new Map<number, EquityPoint>();
    for (const row of rows) {
      const p = object(row);
      const ts = timestamp(p.ts ?? p.timestamp ?? p.time);
      const equity = number(p.equity);
      if (Number.isFinite(ts) && Math.abs(ts) <= 8.64e15 && equity !== null) unique.set(ts, { ts, equity });
    }
    if (rows.length && !unique.size) throw new Error('净值序列没有有效采样');
    return { points: [...unique.values()].sort((a, b) => a.ts - b.ts), source: source(raw, body) };
  } catch (error) {
    if (signal?.aborted) throw abortError();
    return mockHistory(reason(error));
  }
}

export async function fetchEquityStats(signal?: AbortSignal): Promise<EquityStats> {
  try {
    const raw = await read('/paper/equity-stats', signal);
    const root = object(raw);
    const envelope = object(root.data ?? raw);
    const s = object(envelope.stats ?? envelope);
    if (!['equity', 'balance', 'wins', 'losses', 'total_trades', 'per_strategy', 'strategies', 'pipeline', 'positions', 'exposures', 'activity', 'account', 'strategy_pnl', 'counters', 'hourly_activity', 'winning_trades', 'losing_trades']
      .some(key => key in s)) throw new Error('净值统计格式无效');
    const account = object(s.account);
    const positionRows = s.exposures ?? s.positions;
    const strategyRows = s.per_strategy ?? s.strategies ?? s.strategy_pnl;
    const pipeline = object(s.pipeline ?? s.counters);
    const stageKeys = [['scan', 'scanned', 'scans'], ['signal', 'signals'], ['ai', 'ai_reviews'],
      ['council', 'council_reviews'], ['risk', 'risk_passed'], ['execute', 'executed'], ['manage', 'managed']];
    const hourly = s.activity ?? s.hourly_activity;
    const exposures = Array.isArray(positionRows) ? positionRows.flatMap(row => {
      const p = object(row);
      const lots = number(p.lots ?? p.lot ?? p.volume);
      if (lots === null || lots < 0) return [];
      const direction = String(p.side ?? p.type ?? '').toUpperCase();
      return [{ symbol: text(p.symbol, '未知品种'), side: ['BUY', 'LONG', '0'].includes(direction) ? 'BUY'
        : ['SELL', 'SHORT', '1'].includes(direction) ? 'SELL' : 'UNKNOWN', lots }];
    }) : null;
    const strategies = Array.isArray(strategyRows) ? strategyRows.flatMap(row => {
      const p = object(row);
      const pnl = number(p.pnl ?? p.profit ?? p.net_pnl);
      return pnl === null ? [] : [{ strategy: text(p.strategy ?? p.name ?? p.key, '未命名策略'), pnl }];
    }) : null;
    return {
      source: source(raw, s), asOf: text(s.as_of ?? s.checked_at ?? root.checked_at, '') || null,
      currency: text(s.currency ?? account.currency, 'USD'),
      equity: number(s.equity ?? account.equity), balance: number(s.balance ?? account.balance),
      marginUsed: number(s.margin_used ?? s.margin ?? account.margin_used ?? account.margin),
      wins: count(s.wins ?? s.winning_trades), losses: count(s.losses ?? s.losing_trades),
      breakeven: count(s.breakeven ?? s.breakeven_trades), exposures, strategies,
      pipeline: Array.isArray(s.pipeline) ? stageKeys.map((_, i) => count((s.pipeline as unknown[])[i]))
        : Object.keys(pipeline).length ? stageKeys.map(keys => count(keys.map(key => pipeline[key]).find(v => v != null))) : null,
      activity: Array.isArray(hourly) && hourly.length === 24 ? hourly.map((row, i) => ({
        hour: text(object(row).hour, `${String(i).padStart(2, '0')}:00`),
        count: count(typeof row === 'object' ? object(row).count : row),
      })) : null,
    };
  } catch (error) {
    if (signal?.aborted) throw abortError();
    return mockStats(reason(error));
  }
}

export async function fetchDeskAnalytics(signal?: AbortSignal): Promise<DeskAnalyticsData> {
  const [history, stats] = await Promise.all([fetchEquityHistory(signal), fetchEquityStats(signal)]);
  return { history, stats };
}

/** 显式静态演示模式：不发起网络请求。 */
export function getMockDeskAnalytics(): DeskAnalyticsData {
  return { history: mockHistory(), stats: mockStats() };
}
