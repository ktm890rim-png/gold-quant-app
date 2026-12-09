/**
 * overlays.ts — 图表叠加层辅助（lightweight-charts v5 为主，v4 自动回退）
 *
 * 提供三类能力，ChartView 只需 import 本文件即可接线：
 * 1. 主图叠加线：EMA / SMA / 布林带 / VWAP / 唐奇安通道（TradingView 风格配色）
 * 2. 买卖信号标记：买入青色上箭头（K线下方），卖出红色下箭头（K线上方）
 * 3. 持仓价格线：开仓价（青）/ 止损 SL（红）/ 止盈 TP（科技绿）
 *
 * 所有句柄都可移除，切换指标/周期时先 remove 再重建，避免残留。
 */

import {
  LineSeries,
  LineStyle,
  createSeriesMarkers,
} from 'lightweight-charts';
import type {
  IChartApi,
  IPriceLine,
  ISeriesApi,
  LineData,
  SeriesMarker,
  Time,
} from 'lightweight-charts';

import type { Bar, IndicatorSeries } from './indicators';
import { positionLineSpecs, type TerminalPosition } from './terminal';
import { bollinger, donchian, ema, sma, vwap } from './indicators';

/** 蜡烛系列（主图）的结构类型，兼容 v4/v5 的 ISeriesApi */
export type CandleSeries = ISeriesApi<'Candlestick'>;
export type LineSeriesHandle = ISeriesApi<'Line'>;

export interface OverlayHandle {
  series: LineSeriesHandle;
  /** 指标 id，如 'ema' / 'bollinger-upper'，便于按组清理 */
  key: string;
}

/** TradingView 风格默认配色 */
export const OVERLAY_COLORS = {
  ema: '#2962ff',
  sma: '#ff6d00',
  bollingerUpper: '#009688',
  bollingerMiddle: '#ff6d00',
  bollingerLower: '#009688',
  vwap: '#7e57c2',
  donchianUpper: '#089981',
  donchianMiddle: '#787b86',
  donchianLower: '#f23645',
  buy: '#43d9ff',
  sell: '#ff5e7a',
  entry: '#43d9ff',
  stopLoss: '#ff5e7a',
  takeProfit: '#2ee6a8',
} as const;

/** Intraday ISO strings must be epoch seconds, not chart business-day strings. */
function chartTime(value: number | string): Time | null {
  const seconds = typeof value === 'number' ? value : Date.parse(value) / 1000;
  return Number.isFinite(seconds) ? Math.floor(seconds) as Time : null;
}

/** 把指标序列（含 null 预热点）转成 lightweight-charts 的 LineData[] */
export function toLineData(series: IndicatorSeries): LineData[] {
  const out: LineData[] = [];
  for (const p of series) {
    const time = chartTime(p.time);
    if (time !== null && p.value !== null && Number.isFinite(p.value)) {
      out.push({ time, value: p.value });
    }
  }
  return out;
}

export interface AddLineOptions {
  color: string;
  lineWidth?: 1 | 2 | 3 | 4;
  lineStyle?: LineStyle;
  title?: string;
  dashed?: boolean;
}

/** 在主图上加一条线系列；v5 用 addSeries(LineSeries)，v4 回退 addLineSeries */
export function addLineSeries(
  chart: IChartApi,
  data: LineData[],
  options: AddLineOptions,
  key: string,
): OverlayHandle {
  const seriesOptions = {
    color: options.color,
    lineWidth: options.lineWidth ?? 1,
    lineStyle: options.lineStyle ?? (options.dashed ? LineStyle.Dashed : LineStyle.Solid),
    title: options.title ?? '',
    priceLineVisible: false,
    lastValueVisible: false,
    crosshairMarkerVisible: false,
  };
  let series: LineSeriesHandle;
  const anyChart = chart as unknown as {
    addSeries?: (def: unknown, opts: unknown) => LineSeriesHandle;
    addLineSeries?: (opts: unknown) => LineSeriesHandle;
  };
  if (typeof anyChart.addSeries === 'function') {
    series = anyChart.addSeries(LineSeries, seriesOptions);
  } else if (typeof anyChart.addLineSeries === 'function') {
    series = anyChart.addLineSeries(seriesOptions);
  } else {
    throw new Error('lightweight-charts: chart has no addSeries/addLineSeries');
  }
  series.setData(data);
  return { series, key };
}

/** 移除一批叠加线句柄 */
export function removeOverlays(chart: IChartApi, handles: OverlayHandle[]): void {
  for (const h of handles) {
    try {
      chart.removeSeries(h.series);
    } catch {
      // 系列可能已被图表销毁，忽略
    }
  }
}

/* ---------------- 单指标叠加 ---------------- */

export function addEmaLine(
  chart: IChartApi,
  bars: Bar[],
  period = 20,
  color: string = OVERLAY_COLORS.ema,
): OverlayHandle {
  return addLineSeries(chart, toLineData(ema(bars, period)), {
    color,
    lineWidth: 2,
    title: `EMA ${period}`,
  }, 'ema');
}

export function addSmaLine(
  chart: IChartApi,
  bars: Bar[],
  period = 20,
  color: string = OVERLAY_COLORS.sma,
): OverlayHandle {
  return addLineSeries(chart, toLineData(sma(bars, period)), {
    color,
    lineWidth: 1,
    title: `SMA ${period}`,
  }, 'sma');
}

export function addBollingerBands(
  chart: IChartApi,
  bars: Bar[],
  period = 20,
  mult = 2,
  color: string = OVERLAY_COLORS.bollingerUpper,
): OverlayHandle[] {
  const bb = bollinger(bars, period, mult);
  return [
    addLineSeries(chart, toLineData(bb.upper), { color, title: `BB上轨 ${period}` }, 'bollinger-upper'),
    addLineSeries(
      chart,
      toLineData(bb.middle),
      { color: OVERLAY_COLORS.bollingerMiddle, dashed: true, title: `BB中轨 ${period}` },
      'bollinger-middle',
    ),
    addLineSeries(chart, toLineData(bb.lower), { color, title: `BB下轨 ${period}` }, 'bollinger-lower'),
  ];
}

export function addVwapLine(
  chart: IChartApi,
  bars: Bar[],
  color: string = OVERLAY_COLORS.vwap,
): OverlayHandle {
  return addLineSeries(chart, toLineData(vwap(bars)), {
    color,
    lineWidth: 2,
    title: 'VWAP',
  }, 'vwap');
}

export function addDonchianChannel(
  chart: IChartApi,
  bars: Bar[],
  period = 20,
): OverlayHandle[] {
  const dc = donchian(bars, period);
  return [
    addLineSeries(chart, toLineData(dc.upper), { color: OVERLAY_COLORS.donchianUpper, title: `唐奇安上轨 ${period}` }, 'donchian-upper'),
    addLineSeries(chart, toLineData(dc.middle), { color: OVERLAY_COLORS.donchianMiddle, dashed: true, title: `唐奇安中线 ${period}` }, 'donchian-middle'),
    addLineSeries(chart, toLineData(dc.lower), { color: OVERLAY_COLORS.donchianLower, title: `唐奇安下轨 ${period}` }, 'donchian-lower'),
  ];
}

/* ---------------- 按选择状态批量叠加（与 IndicatorStudio 的状态同构） ---------------- */

export interface OverlayIndicatorConfig {
  enabled: boolean;
  params: Record<string, number>;
  color: string;
}

/** 与 IndicatorStudio 导出的 IndicatorSelectionState.indicators 同构 */
export type OverlaySelection = Record<string, OverlayIndicatorConfig>;

/**
 * 按 IndicatorStudio 的选择状态把主图叠加指标一次性画上，
 * 返回全部句柄；副图指标（RSI/MACD/ATR）不在主图叠加，自动跳过。
 */
export function applyIndicatorOverlays(
  chart: IChartApi,
  bars: Bar[],
  selection: OverlaySelection,
): OverlayHandle[] {
  const handles: OverlayHandle[] = [];
  const cfg = (id: string): OverlayIndicatorConfig | undefined => {
    const c = selection[id];
    return c && c.enabled ? c : undefined;
  };

  const emaCfg = cfg('ema');
  if (emaCfg) {
    handles.push(addEmaLine(chart, bars, emaCfg.params.period ?? 20, emaCfg.color));
  }
  const smaCfg = cfg('sma');
  if (smaCfg) {
    handles.push(addSmaLine(chart, bars, smaCfg.params.period ?? 50, smaCfg.color));
  }
  const bbCfg = cfg('bollinger');
  if (bbCfg) {
    handles.push(
      ...addBollingerBands(chart, bars, bbCfg.params.period ?? 20, bbCfg.params.mult ?? 2, bbCfg.color),
    );
  }
  const vwapCfg = cfg('vwap');
  if (vwapCfg) {
    handles.push(addVwapLine(chart, bars, vwapCfg.color));
  }
  const dcCfg = cfg('donchian');
  if (dcCfg) {
    handles.push(...addDonchianChannel(chart, bars, dcCfg.params.period ?? 20));
  }
  return handles;
}

/* ---------------- 买卖信号标记 ---------------- */

export interface TradeSignal {
  time: number | string;
  side: 'buy' | 'sell';
  /** 成交/信号价格，用于标记文字。 */
  price: number;
  /** 自定义标记文字，优先级高于自动生成 */
  label?: string;
}

function formatPrice(price: number): string {
  return Number.isInteger(price) ? String(price) : price.toFixed(1);
}

/** Keep recent arrows, group same-candle fills, and space text independently
 * above and below the chart. Candle indices avoid weekend-gap distortion. */
export function declutterTradeSignals(signals: TradeSignal[], barTimes: number[], maxMarkers = 24, labelGapBars = 8): TradeSignal[] {
  const indices = new Map(barTimes.map((time, index) => [time, index]));
  const groups = new Map<string, { signal: TradeSignal; count: number }>();
  for (const signal of signals) {
    const time = chartTime(signal.time);
    if (typeof time !== 'number' || !indices.has(time) || !Number.isFinite(signal.price) || signal.price <= 0) continue;
    const key = `${time}:${signal.side}`;
    const group = groups.get(key);
    groups.set(key, { signal: { ...signal, time }, count: (group?.count ?? 0) + 1 });
  }
  const recent = [...groups.values()].sort((a, b) => Number(a.signal.time) - Number(b.signal.time)).slice(-Math.max(0, maxMarkers));
  const lastLabel = { buy: Infinity, sell: Infinity };
  return recent.reverse().map(({ signal, count }) => {
    const index = indices.get(Number(signal.time))!;
    const show = lastLabel[signal.side] - index >= labelGapBars;
    if (show) lastLabel[signal.side] = index;
    return { ...signal, label: show ? `${signal.side.toUpperCase()}${count > 1 ? ` ×${count}` : ''}` : '' };
  }).reverse();
}

/** 把交易信号转成 lightweight-charts 标记（已按时间升序排列） */
export function buildSignalMarkers(signals: TradeSignal[]): SeriesMarker<Time>[] {
  const markers: SeriesMarker<Time>[] = signals.filter(s => chartTime(s.time) !== null && Number.isFinite(s.price)).map((s) => {
    if (s.side === 'buy') {
      return {
        time: chartTime(s.time)!,
        position: 'belowBar',
        shape: 'arrowUp',
        color: OVERLAY_COLORS.buy,
        text: s.label ?? `BUY ${formatPrice(s.price)}`,
      } as SeriesMarker<Time>;
    }
    return {
      time: chartTime(s.time)!,
      position: 'aboveBar',
      shape: 'arrowDown',
      color: OVERLAY_COLORS.sell,
      text: s.label ?? `SELL ${formatPrice(s.price)}`,
    } as SeriesMarker<Time>;
  });
  markers.sort((a, b) => {
    const ta = typeof a.time === 'number' ? a.time : 0;
    const tb = typeof b.time === 'number' ? b.time : 0;
    if (ta !== tb) return ta - tb;
    return String(a.time).localeCompare(String(b.time));
  });
  return markers;
}

/**
 * 把标记挂到蜡烛系列上，返回卸载函数。
 * v5 用 createSeriesMarkers 插件，v4 回退 series.setMarkers。
 */
export function setSignalMarkers(
  candleSeries: CandleSeries,
  markers: SeriesMarker<Time>[],
): () => void {
  const anySeries = candleSeries as unknown as {
    setMarkers?: (m: SeriesMarker<Time>[]) => void;
  };
  if (typeof createSeriesMarkers === 'function') {
    try {
      const plugin = createSeriesMarkers(candleSeries, markers);
      return () => {
        try {
          plugin.setMarkers([]);
          plugin.detach();
        } catch {
          // 图表已销毁时忽略
        }
      };
    } catch {
      // 落到 v4 回退
    }
  }
  if (typeof anySeries.setMarkers === 'function') {
    anySeries.setMarkers(markers);
    return () => {
      try {
        anySeries.setMarkers?.([]);
      } catch {
        // 忽略
      }
    };
  }
  return () => undefined;
}

/* ---------------- 持仓价格线（开仓 / SL / TP） ---------------- */

export type PositionLines = TerminalPosition;

export function createPositionPriceLines(
  candleSeries: CandleSeries,
  pos: PositionLines,
  mark?: number,
): IPriceLine[] {
  return positionLineSpecs(pos, mark).map(options => candleSeries.createPriceLine(options));
}

export function removePositionLines(
  candleSeries: CandleSeries,
  lines: IPriceLine[],
): void {
  for (const line of lines) {
    try {
      candleSeries.removePriceLine(line);
    } catch {
      // 系列已销毁时忽略
    }
  }
}
