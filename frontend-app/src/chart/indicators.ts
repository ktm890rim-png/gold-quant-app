/**
 * indicators.ts — 前端指标纯函数库（与后端 backend/app/indicators/library.py 同口径）
 *
 * 约定：
 * - 输入 bars 为升序 K 线数组 { time, open, high, low, close, volume }，
 *   time 可以是 unix 秒（number）或时间字符串（string），原样透传到输出。
 * - 每个函数返回与 bars 等长的数组，预热期（数据不足）的位置为 null。
 * - 无未来函数：下标 i 的输出只使用 bars[0..i] 的数据。
 * - 公式与后端/pandas 对齐：
 *   EMA  = ewm(span=period, adjust=False)
 *   ATR  = True Range 的 Wilder 平滑 ewm(alpha=1/period, adjust=False)
 *   RSI  = 涨跌幅的 Wilder 平滑（同 ATR 口径）
 *   布林 = SMA ± k * 样本标准差（ddof=1，与 pandas rolling.std() 一致）
 */

export interface Bar {
  /** unix 秒或时间字符串，与 lightweight-charts 的 Time 兼容 */
  time: number | string;
  open: number;
  high: number;
  low: number;
  close: number;
  volume: number;
}

/** 指标数据点：预热期 value 为 null（画图时过滤掉） */
export interface IndicatorPoint {
  time: number | string;
  value: number | null;
}

export type IndicatorSeries = IndicatorPoint[];

function closes(bars: Bar[]): number[] {
  return bars.map((b) => b.close);
}

function toSeries(bars: Bar[], values: Array<number | null>): IndicatorSeries {
  return bars.map((b, i) => ({ time: b.time, value: values[i] }));
}

function assertPeriod(period: number): void {
  if (!Number.isInteger(period) || period < 1) {
    throw new Error(`indicator period must be >= 1, got ${period}`);
  }
}

/** 简单移动平均 SMA(period)，前 period-1 根为 null */
export function sma(bars: Bar[], period = 20): IndicatorSeries {
  assertPeriod(period);
  const src = closes(bars);
  const out: Array<number | null> = new Array(src.length).fill(null);
  let windowSum = 0;
  for (let i = 0; i < src.length; i++) {
    windowSum += src[i];
    if (i >= period) windowSum -= src[i - period];
    if (i >= period - 1) out[i] = windowSum / period;
  }
  return toSeries(bars, out);
}

/** 指数移动平均 EMA(period)，口径同 pandas ewm(span=period, adjust=False) */
export function ema(bars: Bar[], period = 20): IndicatorSeries {
  return emaOfValues(bars, closes(bars), period);
}

/** 对任意数值序列求 EMA（MACD 信号线等内部复用），预热处理同 ema() */
export function emaOfValues(
  bars: Bar[],
  values: Array<number | null>,
  period: number,
): IndicatorSeries {
  assertPeriod(period);
  const k = 2 / (period + 1);
  const out: Array<number | null> = new Array(values.length).fill(null);
  let prev: number | null = null;
  let seen = 0;
  for (let i = 0; i < values.length; i++) {
    const v = values[i];
    if (v === null || v === undefined || !Number.isFinite(v)) {
      out[i] = prev !== null && seen >= period ? prev : null;
      continue;
    }
    seen += 1;
    prev = prev === null ? v : v * k + prev * (1 - k);
    // 与 pandas 一致：从第 1 根起就有值；但为与后端库口径统一，预热期
    // （不足 period 根有效值）输出 null，避免前端画出未收敛的线。
    out[i] = seen >= period ? prev : null;
  }
  return toSeries(bars, out);
}

/** 原始 EMA 数值（内部用，不截断预热期），供 MACD 等复合指标使用 */
function emaRaw(values: number[], period: number): number[] {
  const k = 2 / (period + 1);
  const out: number[] = new Array(values.length);
  let prev: number | null = null;
  for (let i = 0; i < values.length; i++) {
    prev = prev === null ? values[i] : values[i] * k + prev * (1 - k);
    out[i] = prev;
  }
  return out;
}

/**
 * RSI(period=14)，Wilder 平滑口径与后端一致。
 * 前 period 根为 null；只有下跌时为 0，只有上涨时为 100，无波动时为 50。
 */
export function rsi(bars: Bar[], period = 14): IndicatorSeries {
  assertPeriod(period);
  const src = closes(bars);
  const out: Array<number | null> = new Array(src.length).fill(null);
  if (src.length <= period) return toSeries(bars, out);

  // pandas adjust=False seeds from the first delta, not an initial SMA.
  let avgGain = Math.max(src[1] - src[0], 0);
  let avgLoss = Math.max(src[0] - src[1], 0);
  for (let i = 1; i < src.length; i++) {
    if (i > 1) {
      const diff = src[i] - src[i - 1];
      avgGain = (avgGain * (period - 1) + Math.max(diff, 0)) / period;
      avgLoss = (avgLoss * (period - 1) + Math.max(-diff, 0)) / period;
    }
    if (i >= period) out[i] = rsiFromAvg(avgGain, avgLoss);
  }
  return toSeries(bars, out);
}

function rsiFromAvg(avgGain: number, avgLoss: number): number {
  if (avgLoss === 0) return avgGain === 0 ? 50 : 100;
  const rs = avgGain / avgLoss;
  return 100 - 100 / (1 + rs);
}

export interface MacdResult {
  /** DIF 快线 = EMA(fast) - EMA(slow)，从首根开始 */
  macd: IndicatorSeries;
  /** DEA 信号线 = DIF 的 EMA(signal)，从首根开始 */
  signal: IndicatorSeries;
  /** 柱 = DIF - DEA，与 signal 同步出现 */
  histogram: IndicatorSeries;
}

/** MACD(fast=12, slow=26, signal=9)，口径同后端 */
export function macd(bars: Bar[], fast = 12, slow = 26, signalPeriod = 9): MacdResult {
  assertPeriod(fast);
  assertPeriod(slow);
  assertPeriod(signalPeriod);
  const src = closes(bars);
  const emaFast = emaRaw(src, fast);
  const emaSlow = emaRaw(src, slow);
  const dif = src.map((_, i) => emaFast[i] - emaSlow[i]);
  const signalVals = emaRaw(dif, signalPeriod);
  const hist = dif.map((v, i) => v - signalVals[i]);
  return {
    macd: toSeries(bars, dif),
    signal: toSeries(bars, signalVals),
    histogram: toSeries(bars, hist),
  };
}

export interface BollingerResult {
  upper: IndicatorSeries;
  middle: IndicatorSeries;
  lower: IndicatorSeries;
}

/** 布林带(period=20, mult=2)：中轨 SMA，上下轨 ± mult * 样本标准差(ddof=1) */
export function bollinger(bars: Bar[], period = 20, mult = 2): BollingerResult {
  assertPeriod(period);
  const src = closes(bars);
  const upper: Array<number | null> = new Array(src.length).fill(null);
  const middle: Array<number | null> = new Array(src.length).fill(null);
  const lower: Array<number | null> = new Array(src.length).fill(null);
  for (let i = period - 1; i < src.length; i++) {
    let sum = 0;
    for (let j = i - period + 1; j <= i; j++) sum += src[j];
    const mean = sum / period;
    let sq = 0;
    for (let j = i - period + 1; j <= i; j++) sq += (src[j] - mean) * (src[j] - mean);
    const std = period > 1 ? Math.sqrt(sq / (period - 1)) : null;
    middle[i] = mean;
    upper[i] = std === null ? null : mean + mult * std;
    lower[i] = std === null ? null : mean - mult * std;
  }
  return {
    upper: toSeries(bars, upper),
    middle: toSeries(bars, middle),
    lower: toSeries(bars, lower),
  };
}

/** True Range 序列（内部用） */
function trueRanges(bars: Bar[]): number[] {
  const out: number[] = new Array(bars.length);
  for (let i = 0; i < bars.length; i++) {
    const b = bars[i];
    if (i === 0) {
      out[i] = b.high - b.low;
    } else {
      const prevClose = bars[i - 1].close;
      out[i] = Math.max(
        b.high - b.low,
        Math.abs(b.high - prevClose),
        Math.abs(b.low - prevClose),
      );
    }
  }
  return out;
}

/**
 * ATR(period=14)，Wilder 平滑，口径同后端 base.atr：
 * tr.ewm(alpha=1/period, adjust=False)，前 period-1 根为 null。
 */
export function atr(bars: Bar[], period = 14): IndicatorSeries {
  assertPeriod(period);
  const tr = trueRanges(bars);
  const alpha = 1 / period;
  const out: Array<number | null> = new Array(bars.length).fill(null);
  let prev: number | null = null;
  for (let i = 0; i < tr.length; i++) {
    prev = prev === null ? tr[i] : tr[i] * alpha + prev * (1 - alpha);
    out[i] = i >= period - 1 ? prev : null;
  }
  return toSeries(bars, out);
}

/**
 * VWAP：典型价 (H+L+C)/3 按成交量加权，按 UTC 自然日重置（与后端日线口径一致）。
 * 当日累计量为 0 时使用当日典型价的累计均值。
 */
export function vwap(bars: Bar[]): IndicatorSeries {
  const out: Array<number | null> = new Array(bars.length).fill(null);
  let cumPV = 0;
  let cumVol = 0;
  let currentDay: string | null = null;
  let sumTypical = 0;
  let count = 0;
  for (let i = 0; i < bars.length; i++) {
    const b = bars[i];
    const day = dayKey(b.time);
    if (day !== currentDay) {
      currentDay = day;
      cumPV = 0;
      cumVol = 0;
      sumTypical = 0;
      count = 0;
    }
    const typical = (b.high + b.low + b.close) / 3;
    if (!Number.isFinite(b.volume) || b.volume < 0) throw new Error("volume must be finite and nonnegative");
    const vol = b.volume;
    sumTypical += typical;
    count += 1;
    cumPV += typical * vol;
    cumVol += vol;
    out[i] = cumVol > 0 ? cumPV / cumVol : sumTypical / count;
  }
  return toSeries(bars, out);
}

function dayKey(time: number | string): string {
  if (typeof time === 'number') {
    const d = new Date(time * 1000);
    return `${d.getUTCFullYear()}-${d.getUTCMonth()}-${d.getUTCDate()}`;
  }
  // 字符串时间取日期部分（'2026-11-23 01:35:00+00:00' / '2026-11-23'）
  return String(time).slice(0, 10);
}

export interface DonchianResult {
  upper: IndicatorSeries;
  middle: IndicatorSeries;
  lower: IndicatorSeries;
}

/**
 * 唐奇安通道(period=20)：过去 period 根（含当前根）的最高/最低，
 * 口径同 TradingView Donchian 与后端库；前 period-1 根为 null。
 */
export function donchian(bars: Bar[], period = 20): DonchianResult {
  assertPeriod(period);
  const upper: Array<number | null> = new Array(bars.length).fill(null);
  const middle: Array<number | null> = new Array(bars.length).fill(null);
  const lower: Array<number | null> = new Array(bars.length).fill(null);
  for (let i = period - 1; i < bars.length; i++) {
    let hi = -Infinity;
    let lo = Infinity;
    for (let j = i - period + 1; j <= i; j++) {
      if (bars[j].high > hi) hi = bars[j].high;
      if (bars[j].low < lo) lo = bars[j].low;
    }
    upper[i] = hi;
    lower[i] = lo;
    middle[i] = (hi + lo) / 2;
  }
  return {
    upper: toSeries(bars, upper),
    middle: toSeries(bars, middle),
    lower: toSeries(bars, lower),
  };
}


export interface IchimokuResult {
  tenkan: IndicatorSeries;
  kijun: IndicatorSeries;
  senkou_a: IndicatorSeries;
  senkou_b: IndicatorSeries;
  /** Unshifted close; backward displacement belongs to the plotting layer. */
  chikou: IndicatorSeries;
}

/** Backend-aligned Ichimoku; cloud values are shifted forward within the series. */
export function ichimoku(
  bars: Bar[], tenkanPeriod = 9, kijunPeriod = 26,
  senkouBPeriod = 52, displacement = 26,
): IchimokuResult {
  if (!Number.isInteger(displacement) || displacement < 0) {
    throw new Error('displacement must be a nonnegative integer');
  }
  const tenkan = donchian(bars, tenkanPeriod).middle;
  const kijun = donchian(bars, kijunPeriod).middle;
  const spanB = donchian(bars, senkouBPeriod).middle;
  const spanA = bars.map((_, i) => tenkan[i].value === null || kijun[i].value === null
    ? null : (tenkan[i].value! + kijun[i].value!) / 2);
  const shift = (values: Array<number | null>) =>
    toSeries(bars, bars.map((_, i) => i < displacement ? null : values[i - displacement]));
  return {
    tenkan, kijun, senkou_a: shift(spanA),
    senkou_b: shift(spanB.map(p => p.value)), chikou: toSeries(bars, closes(bars)),
  };
}

export interface SupertrendResult {
  supertrend: IndicatorSeries;
  direction: IndicatorSeries;
}

/** Wilder ATR bands with the same carry/flip order as the backend library. */
export function supertrend(bars: Bar[], period = 10, multiplier = 3): SupertrendResult {
  if (!Number.isFinite(multiplier) || multiplier <= 0) throw new Error('multiplier must be positive');
  const ranges = atr(bars, period);
  const line: Array<number | null> = bars.map(() => null);
  const direction = bars.map(() => 0);
  let upper = 0, lower = 0, trend = 1, started = false;
  bars.forEach((bar, i) => {
    const range = ranges[i].value;
    if (range === null) return;
    const mid = (bar.high + bar.low) / 2;
    const basicUpper = mid + multiplier * range;
    const basicLower = mid - multiplier * range;
    if (!started) {
      upper = basicUpper;
      lower = basicLower;
      trend = bar.close >= mid ? 1 : -1;
      started = true;
    } else {
      if (basicUpper < upper || bars[i - 1].close > upper) upper = basicUpper;
      if (basicLower > lower || bars[i - 1].close < lower) lower = basicLower;
      if (trend === 1 && bar.close < lower) trend = -1;
      else if (trend === -1 && bar.close > upper) trend = 1;
    }
    direction[i] = trend;
    line[i] = trend === 1 ? lower : upper;
  });
  return { supertrend: toSeries(bars, line), direction: toSeries(bars, direction) };
}
