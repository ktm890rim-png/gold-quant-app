/**
 * SignalPanel.tsx — 实时信号面板（追加包 #52）
 *
 * 展示后端信号引擎（backend/app/core/signal_engine.py）产出的标准化信号：
 * 每条信号带 品种 / 周期 / 策略 / 方向 / 入场 / 止损 / 止盈 / 风险回报比(RR) /
 * 置信度 / 理由（中文）。
 *
 * 数据来源：
 *   - services/api.ts 目前没有信号专用导出，本页用它导出的 API_BASE
 *     尝试 GET {API_BASE}/signals，成功且形状合法时用真实数据；
 *   - 失败（后端未连接 / 接口未上线 / 形状不合法）时回退到本文件内的
 *     MOCK_SIGNALS，页面顶部有醒目的 MOCK 徽标，绝不冒充真实信号。
 *
 * 功能：
 *   - 按品种、按策略筛选；
 *   - 置信度用横条展示；
 *   - 历史回放：滑杆按信号时间轴拖动，只显示该时刻（含）之前的信号，
 *     拖到最右端 = 实时模式；回放模式下停止自动刷新。
 *
 * 本页只展示信号，不下单、不改风控。信号是否执行由后端
 * AutoTrader + RiskManager 决定（每单必带硬止损、手数硬顶 0.03）。
 */

import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { API_BASE } from '../services/api';
import type { DataSource } from '../services/api';

// ---------------------------------------------------------------------------
// 类型
// ---------------------------------------------------------------------------

/** 标准化信号（与后端 signal_engine 输出对齐）。 */
export interface StandardSignal {
  id?: string | number;
  /** 品种，如 XAUUSD / EURUSD。 */
  symbol: string;
  /** 周期，如 M5 / M15 / H1。 */
  timeframe: string;
  /** 策略注册表 key 或中文名，如 ema_atr_trend / 趋势组合。 */
  strategy: string;
  /** 方向：buy=做多，sell=做空（后端也可能给 1 / -1，本页会归一化）。 */
  direction: 'buy' | 'sell';
  entry: number;
  /** 硬止损价（每条可执行信号必须有）。 */
  sl: number;
  tp: number;
  /** 风险回报比，如 2.0 表示潜在收益是风险的 2 倍。 */
  rr: number;
  /** 置信度 0~1。 */
  confidence: number;
  /** 信号理由（中文）。 */
  reason: string;
  /** 生成时间：ISO 字符串或 unix 秒。 */
  created_at: string | number;
}

// ---------------------------------------------------------------------------
// MOCK 数据 — 后端未连接时的演示信号，明确标注 MOCK，绝不是真实信号
// ---------------------------------------------------------------------------

const nowSec = Math.floor(Date.now() / 1000);
const H = 3600;

export const MOCK_SIGNALS: StandardSignal[] = [
  {
    id: 'mock-1',
    symbol: 'XAUUSD',
    timeframe: 'M15',
    strategy: 'ema_atr_trend',
    direction: 'buy',
    entry: 2651.2,
    sl: 2642.8,
    tp: 2676.4,
    rr: 3.0,
    confidence: 0.82,
    reason: '[MOCK] EMA20 上穿 EMA50 后回踩不破，ATR 止损空间合理，多周期（H1/M15）同向共振。',
    created_at: nowSec - 5 * H,
  },
  {
    id: 'mock-2',
    symbol: 'XAUUSD',
    timeframe: 'M5',
    strategy: 'orb_breakout',
    direction: 'buy',
    entry: 2648.6,
    sl: 2641.1,
    tp: 2663.6,
    rr: 2.0,
    confidence: 0.74,
    reason: '[MOCK] 伦敦开盘区间上沿被放量突破，点差在允许范围内，顺势跟随。',
    created_at: nowSec - 4 * H,
  },
  {
    id: 'mock-3',
    symbol: 'EURUSD',
    timeframe: 'H1',
    strategy: 'bollinger_reversion',
    direction: 'sell',
    entry: 1.0862,
    sl: 1.0891,
    tp: 1.0804,
    rr: 2.0,
    confidence: 0.63,
    reason: '[MOCK] 价格冲出布林上轨后收回带内，RSI 顶背离，均值回归做空。',
    created_at: nowSec - 3.5 * H,
  },
  {
    id: 'mock-4',
    symbol: 'XAUUSD',
    timeframe: 'H1',
    strategy: '趋势组合',
    direction: 'buy',
    entry: 2639.4,
    sl: 2628.9,
    tp: 2670.9,
    rr: 3.0,
    confidence: 0.88,
    reason: '[MOCK] EMA 趋势 + MACD 同侧确认 + 价格站上 VWAP，三票全过，趋势组合做多。',
    created_at: nowSec - 3 * H,
  },
  {
    id: 'mock-5',
    symbol: 'GBPUSD',
    timeframe: 'M15',
    strategy: 'session_breakout',
    direction: 'sell',
    entry: 1.2678,
    sl: 1.2712,
    tp: 1.261,
    rr: 2.0,
    confidence: 0.58,
    reason: '[MOCK] 纽约时段跌破亚盘区间低点，波动率过滤通过，轻仓试空（置信度偏低）。',
    created_at: nowSec - 2.5 * H,
  },
  {
    id: 'mock-6',
    symbol: 'XAUUSD',
    timeframe: 'M5',
    strategy: '突破组合',
    direction: 'sell',
    entry: 2622.7,
    sl: 2629.3,
    tp: 2609.5,
    rr: 2.0,
    confidence: 0.69,
    reason: '[MOCK] Donchian 下轨突破且价格位于 VWAP 下方，顺势做空，ATR 止损已带。',
    created_at: nowSec - 2 * H,
  },
  {
    id: 'mock-7',
    symbol: 'USDJPY',
    timeframe: 'H1',
    strategy: 'ema_atr_trend',
    direction: 'buy',
    entry: 154.32,
    sl: 153.94,
    tp: 155.46,
    rr: 3.0,
    confidence: 0.77,
    reason: '[MOCK] 均线多头排列，回调至 EMA20 获得支撑后重新放量上行。',
    created_at: nowSec - 1.5 * H,
  },
  {
    id: 'mock-8',
    symbol: 'XAUUSD',
    timeframe: 'M15',
    strategy: '震荡组合',
    direction: 'buy',
    entry: 2618.9,
    sl: 2612.4,
    tp: 2631.9,
    rr: 2.0,
    confidence: 0.66,
    reason: '[MOCK] 布林下轨收回 + RSI 超卖回升，震荡市均值回归做多。',
    created_at: nowSec - 1 * H,
  },
  {
    id: 'mock-9',
    symbol: 'XAUUSD',
    timeframe: 'M5',
    strategy: '动量组合',
    direction: 'sell',
    entry: 2611.3,
    sl: 2617.8,
    tp: 2598.3,
    rr: 2.0,
    confidence: 0.71,
    reason: '[MOCK] MACD 死叉触发，RSI 跌破 50，价格在 EMA 下方，动量组合做空。',
    created_at: nowSec - 0.5 * H,
  },
  {
    id: 'mock-10',
    symbol: 'XAUUSD',
    timeframe: 'M15',
    strategy: 'ema_atr_trend',
    direction: 'buy',
    entry: 2615.8,
    sl: 2607.1,
    tp: 2641.9,
    rr: 3.0,
    confidence: 0.79,
    reason: '[MOCK] 下跌趋势线突破后回踩确认，EMA 金叉，止损止盈均已按 ATR 计算。',
    created_at: nowSec - 0.1 * H,
  },
];

// ---------------------------------------------------------------------------
// 数据加载：先试真实接口，失败回退 MOCK
// ---------------------------------------------------------------------------

function toEpochSec(v: string | number): number {
  if (typeof v === 'number') return v > 1e12 ? Math.floor(v / 1000) : v;
  const t = Date.parse(v);
  return Number.isNaN(t) ? 0 : Math.floor(t / 1000);
}

function normalizeSignal(raw: unknown): StandardSignal | null {
  if (!raw || typeof raw !== 'object') return null;
  const r = raw as Record<string, unknown>;
  const dirRaw = r.direction;
  const direction: 'buy' | 'sell' | null =
    dirRaw === 'buy' || dirRaw === 1 || dirRaw === 'long'
      ? 'buy'
      : dirRaw === 'sell' || dirRaw === -1 || dirRaw === 'short'
        ? 'sell'
        : null;
  const entry = Number(r.entry);
  const sl = Number(r.sl);
  const tp = Number(r.tp);
  if (!direction || !Number.isFinite(entry) || !Number.isFinite(sl) || !Number.isFinite(tp)) {
    return null;
  }
  const rrRaw = Number(r.rr);
  const rr =
    Number.isFinite(rrRaw) && rrRaw > 0
      ? rrRaw
      : Math.abs(tp - entry) / Math.max(Math.abs(entry - sl), 1e-9);
  const confRaw = Number(r.confidence);
  const confidence = Number.isFinite(confRaw)
    ? Math.min(1, Math.max(0, confRaw > 1 ? confRaw / 100 : confRaw))
    : 0;
  return {
    id: (r.id as string | number | undefined) ?? undefined,
    symbol: String(r.symbol ?? 'XAUUSD'),
    timeframe: String(r.timeframe ?? ''),
    strategy: String(r.strategy ?? ''),
    direction,
    entry,
    sl,
    tp,
    rr,
    confidence,
    reason: String(r.reason ?? ''),
    created_at: (r.created_at as string | number | undefined) ?? 0,
  };
}

async function fetchSignals(): Promise<{ signals: StandardSignal[]; source: DataSource }> {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), 8000);
  try {
    const res = await fetch(`${API_BASE}/signals?limit=100`, {
      headers: { 'Content-Type': 'application/json' },
      signal: controller.signal,
    });
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    const data: unknown = await res.json();
    const list: unknown[] = Array.isArray(data)
      ? data
      : Array.isArray((data as { signals?: unknown[] })?.signals)
        ? ((data as { signals: unknown[] }).signals)
        : [];
    const signals = list
      .map(normalizeSignal)
      .filter((s): s is StandardSignal => s !== null)
      .sort((a, b) => toEpochSec(b.created_at) - toEpochSec(a.created_at));
    if (signals.length === 0) throw new Error('empty /signals response');
    return { signals, source: 'api' };
  } catch {
    return {
      signals: [...MOCK_SIGNALS].sort(
        (a, b) => toEpochSec(b.created_at) - toEpochSec(a.created_at),
      ),
      source: 'MOCK',
    };
  } finally {
    clearTimeout(timer);
  }
}

// ---------------------------------------------------------------------------
// 展示辅助
// ---------------------------------------------------------------------------

function fmtTime(v: string | number): string {
  const d = new Date(toEpochSec(v) * 1000);
  if (Number.isNaN(d.getTime())) return String(v);
  const p = (n: number) => String(n).padStart(2, '0');
  return `${p(d.getMonth() + 1)}-${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}`;
}

function fmtPrice(symbol: string, v: number): string {
  if (symbol.includes('JPY')) return v.toFixed(3);
  if (v < 10) return v.toFixed(4);
  return v.toFixed(2);
}

const S = {
  page: { padding: '12px', display: 'flex', flexDirection: 'column', gap: '12px' } as React.CSSProperties,
  header: { display: 'flex', alignItems: 'center', gap: '8px', flexWrap: 'wrap' } as React.CSSProperties,
  title: { fontSize: '17px', fontWeight: 700, margin: 0 } as React.CSSProperties,
  mockBadge: {
    background: 'var(--gq-gold-dim, rgba(212,160,23,0.25))',
    color: 'var(--gq-gold, #d4a017)',
    border: '1px solid var(--gq-gold, #d4a017)',
    borderRadius: '6px',
    padding: '1px 8px',
    fontSize: '12px',
    fontWeight: 700,
  } as React.CSSProperties,
  liveBadge: {
    background: 'rgba(38,166,154,0.15)',
    color: 'var(--gq-up, #26a69a)',
    border: '1px solid var(--gq-up, #26a69a)',
    borderRadius: '6px',
    padding: '1px 8px',
    fontSize: '12px',
    fontWeight: 700,
  } as React.CSSProperties,
  controls: { display: 'flex', gap: '8px', flexWrap: 'wrap', alignItems: 'center' } as React.CSSProperties,
  select: {
    background: 'var(--gq-surface, #1c2233)',
    color: 'var(--gq-text, #d1d4dc)',
    border: '1px solid var(--gq-border, #2a2e39)',
    borderRadius: '8px',
    padding: '6px 8px',
    fontSize: '13px',
  } as React.CSSProperties,
  replayBox: {
    background: 'var(--gq-surface, #1c2233)',
    border: '1px solid var(--gq-border, #2a2e39)',
    borderRadius: '10px',
    padding: '10px 12px',
    display: 'flex',
    flexDirection: 'column',
    gap: '6px',
  } as React.CSSProperties,
  card: {
    background: 'var(--gq-surface, #1c2233)',
    border: '1px solid var(--gq-border, #2a2e39)',
    borderRadius: '10px',
    padding: '10px 12px',
    display: 'flex',
    flexDirection: 'column',
    gap: '6px',
  } as React.CSSProperties,
  rowTop: { display: 'flex', alignItems: 'center', gap: '8px', flexWrap: 'wrap' } as React.CSSProperties,
  muted: { color: 'var(--gq-muted, #787b86)', fontSize: '12px' } as React.CSSProperties,
  prices: { display: 'flex', gap: '12px', flexWrap: 'wrap', fontSize: '13px', fontVariantNumeric: 'tabular-nums' } as React.CSSProperties,
  confTrack: {
    height: '8px',
    borderRadius: '4px',
    background: 'var(--gq-border, #2a2e39)',
    overflow: 'hidden',
    flex: 1,
  } as React.CSSProperties,
  button: {
    background: 'var(--gq-surface, #1c2233)',
    color: 'var(--gq-text, #d1d4dc)',
    border: '1px solid var(--gq-border, #2a2e39)',
    borderRadius: '8px',
    padding: '6px 12px',
    fontSize: '13px',
    cursor: 'pointer',
  } as React.CSSProperties,
};

// ---------------------------------------------------------------------------
// 组件
// ---------------------------------------------------------------------------

export default function SignalPanel() {
  const [signals, setSignals] = useState<StandardSignal[]>([]);
  const [source, setSource] = useState<DataSource>('MOCK');
  const [loading, setLoading] = useState<boolean>(true);
  const [symbolFilter, setSymbolFilter] = useState<string>('ALL');
  const [strategyFilter, setStrategyFilter] = useState<string>('ALL');
  /** 回放进度 0~100；100 = 实时。 */
  const [replayPct, setReplayPct] = useState<number>(100);
  const loadingRef = useRef<boolean>(false);

  const load = useCallback(async () => {
    if (loadingRef.current) return;
    loadingRef.current = true;
    try {
      const { signals: list, source: src } = await fetchSignals();
      setSignals(list);
      setSource(src);
    } finally {
      loadingRef.current = false;
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void load();
  }, [load]);

  // 实时模式下每 15 秒刷新；回放模式暂停刷新，避免时间轴跳动。
  useEffect(() => {
    if (replayPct < 100) return;
    const t = setInterval(() => void load(), 15000);
    return () => clearInterval(t);
  }, [load, replayPct]);

  const symbols = useMemo(
    () => Array.from(new Set(signals.map((s) => s.symbol))).sort(),
    [signals],
  );
  const strategies = useMemo(
    () => Array.from(new Set(signals.map((s) => s.strategy))).sort(),
    [signals],
  );

  const timeRange = useMemo(() => {
    if (signals.length === 0) return { min: 0, max: 0 };
    const times = signals.map((s) => toEpochSec(s.created_at));
    return { min: Math.min(...times), max: Math.max(...times) };
  }, [signals]);

  const cutoff =
    replayPct >= 100
      ? Number.POSITIVE_INFINITY
      : timeRange.min + ((timeRange.max - timeRange.min) * replayPct) / 100;

  const visible = useMemo(
    () =>
      signals.filter(
        (s) =>
          (symbolFilter === 'ALL' || s.symbol === symbolFilter) &&
          (strategyFilter === 'ALL' || s.strategy === strategyFilter) &&
          toEpochSec(s.created_at) <= cutoff,
      ),
    [signals, symbolFilter, strategyFilter, cutoff],
  );

  const isReplay = replayPct < 100;

  return (
    <div style={S.page}>
      <div style={S.header}>
        <h2 style={S.title}>实时信号</h2>
        {source === 'MOCK' ? (
          <span style={S.mockBadge}>MOCK 演示数据 · 后端未连接</span>
        ) : (
          <span style={S.liveBadge}>实时</span>
        )}
        {isReplay && <span style={S.mockBadge}>历史回放中</span>}
        <span style={{ flex: 1 }} />
        <button type="button" style={S.button} onClick={() => void load()}>
          刷新
        </button>
      </div>

      <div style={S.controls}>
        <label style={S.muted}>
          品种{' '}
          <select
            style={S.select}
            value={symbolFilter}
            onChange={(e) => setSymbolFilter(e.target.value)}
          >
            <option value="ALL">全部</option>
            {symbols.map((sym) => (
              <option key={sym} value={sym}>
                {sym}
              </option>
            ))}
          </select>
        </label>
        <label style={S.muted}>
          策略{' '}
          <select
            style={S.select}
            value={strategyFilter}
            onChange={(e) => setStrategyFilter(e.target.value)}
          >
            <option value="ALL">全部</option>
            {strategies.map((st) => (
              <option key={st} value={st}>
                {st}
              </option>
            ))}
          </select>
        </label>
        <span style={S.muted}>
          显示 {visible.length} / {signals.length} 条
        </span>
      </div>

      <div style={S.replayBox}>
        <div style={{ display: 'flex', alignItems: 'center', gap: '8px', flexWrap: 'wrap' }}>
          <strong style={{ fontSize: '13px' }}>历史回放</strong>
          <span style={S.muted}>
            {signals.length === 0
              ? '暂无信号'
              : isReplay
                ? `回放到 ${fmtTime(cutoff)} 为止（含该时刻之前的信号）`
                : `实时 · 最新 ${fmtTime(timeRange.max)}`}
          </span>
          <span style={{ flex: 1 }} />
          {isReplay && (
            <button type="button" style={S.button} onClick={() => setReplayPct(100)}>
              回到实时
            </button>
          )}
        </div>
        <input
          type="range"
          min={0}
          max={100}
          step={1}
          value={replayPct}
          disabled={signals.length === 0}
          onChange={(e) => setReplayPct(Number(e.target.value))}
          style={{ width: '100%', accentColor: 'var(--gq-gold, #d4a017)' }}
          aria-label="信号历史回放时间轴"
        />
        <div style={{ display: 'flex', justifyContent: 'space-between', ...S.muted }}>
          <span>{signals.length ? fmtTime(timeRange.min) : '--'}</span>
          <span>{signals.length ? fmtTime(timeRange.max) : '--'}</span>
        </div>
      </div>

      {loading && <div style={S.muted}>加载中…</div>}
      {!loading && visible.length === 0 && (
        <div style={S.muted}>当前筛选 / 回放时刻下没有信号。</div>
      )}

      {visible.map((s, i) => {
        const isBuy = s.direction === 'buy';
        const dirColor = isBuy ? 'var(--gq-up, #26a69a)' : 'var(--gq-down, #ef5350)';
        return (
          <div key={String(s.id ?? `${s.symbol}-${s.created_at}-${i}`)} style={S.card}>
            <div style={S.rowTop}>
              <strong style={{ fontSize: '15px' }}>{s.symbol}</strong>
              <span style={S.muted}>{s.timeframe}</span>
              <span
                style={{
                  color: dirColor,
                  border: `1px solid ${dirColor}`,
                  borderRadius: '6px',
                  padding: '0 8px',
                  fontSize: '12px',
                  fontWeight: 700,
                }}
              >
                {isBuy ? '做多 BUY' : '做空 SELL'}
              </span>
              <span style={S.muted}>{s.strategy}</span>
              <span style={{ flex: 1 }} />
              <span style={S.muted}>{fmtTime(s.created_at)}</span>
            </div>

            <div style={S.prices}>
              <span>
                入场 <strong>{fmtPrice(s.symbol, s.entry)}</strong>
              </span>
              <span style={{ color: 'var(--gq-down, #ef5350)' }}>
                止损 {fmtPrice(s.symbol, s.sl)}
              </span>
              <span style={{ color: 'var(--gq-up, #26a69a)' }}>
                止盈 {fmtPrice(s.symbol, s.tp)}
              </span>
              <span>
                RR <strong>{s.rr.toFixed(2)}</strong>
              </span>
            </div>

            <div style={{ display: 'flex', alignItems: 'center', gap: '8px' }}>
              <span style={S.muted}>置信度 {Math.round(s.confidence * 100)}%</span>
              <div style={S.confTrack}>
                <div
                  style={{
                    height: '100%',
                    width: `${Math.round(s.confidence * 100)}%`,
                    background: 'var(--gq-gold, #d4a017)',
                    borderRadius: '4px',
                  }}
                />
              </div>
            </div>

            {s.reason && <div style={{ fontSize: '13px', lineHeight: 1.5 }}>{s.reason}</div>}
          </div>
        );
      })}

      <div style={S.muted}>
        信号只做展示与回放；是否开单由后端自动引擎 + 风控决定（硬止损必带、手数硬顶 0.03、日亏损熔断默认 3%）。
      </div>
    </div>
  );
}
