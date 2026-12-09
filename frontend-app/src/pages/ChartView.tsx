/**
 * F3 professional chart terminal: one native v5 chart with synchronised panes,
 * UTC sessions, crosshair data window and independently controlled layers.
 * Positions use the browser paper simulator; all candles use shared Bitget CFD data.
 * F1 feed status and F2 primary/dual-price readouts stay independently wired.
 * Manual/broker execution is disabled in this browser-only build.
 */

import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { CandlestickSeries, HistogramSeries, LineSeries, LineStyle, createChart, createTextWatermark } from 'lightweight-charts';
import type {
  CandlestickData,
  IChartApi,
  IPriceLine,
  IPanePrimitive,
  IPrimitivePaneRenderer,
  ISeriesApi,
  MouseEventParams,
  UTCTimestamp,
} from 'lightweight-charts';

import { fetchRiskConfig } from '../services/api';
import { paperTrader } from '../Strategy/paperTrader';
import { getBitgetSnapshot, subscribeBitget, watchCandles } from '../services/bitget';
import type { TickMessage } from '../services/ws';
import { atr, bollinger, donchian, ema, macd, rsi, sma, vwap, type Bar } from '../chart/indicators';
import type { PendingSignal } from '../services/manual';
import { DESK_LIGHT, lightChartColor } from '../chart/deskTheme';
import WheelDesk, { WheelDeskLog } from '../chart/WheelDesk';
import '../chart/chart-desk.css';
import { averagePositions, countdown, normalizePositions, type ChartPosition as Position } from '../chart/terminal';
import { DEFAULT_LAYERS, LAYER_LABELS, TerminalLayers, type LayerId } from '../chart/TerminalLayers';
import { toLineData } from '../chart/overlays';
import {
  applyIndicatorOverlays,
  buildSignalMarkers,
  declutterTradeSignals,
  createPositionPriceLines,
  removeOverlays,
  removePositionLines,
  setSignalMarkers,
} from '../chart/overlays';
import type { OverlayHandle, TradeSignal } from '../chart/overlays';
import IndicatorStudio, {
  DEFAULT_INDICATOR_SELECTION,
} from '../chart/IndicatorStudio';
import type { IndicatorSelectionState } from '../chart/IndicatorStudio';
import DualPrice, { PrimaryPrice } from '../components/DualPrice';
import { registerAgentChartResolver, refreshAgentChartGoto } from '../chart/agentBridge';
import { signalBus } from '../Strategy/signalBus';

/* ------------------------------------------------------------------ */
/* 常量与类型                                                          */
/* ------------------------------------------------------------------ */

export const TIMEFRAMES = ['M1', 'M5', 'M15', 'H1', 'H4', 'D1'] as const;
export type Timeframe = (typeof TIMEFRAMES)[number];

const TF_SECONDS: Record<Timeframe, number> = {
  M1: 60,
  M5: 300,
  M15: 900,
  H1: 3600,
  H4: 14400,
  D1: 86400,
};

const POINT = 0.01; // XAUUSD: 1 point = 0.01
const HARD_MAX_LOT = 0.03;
const DEFAULT_MAX_SPREAD_POINTS = 350;


type DataSource = 'live' | 'history';

/* ------------------------------------------------------------------ */
/* 工具函数                                                            */
/* ------------------------------------------------------------------ */

/** 任意时间表示（unix 秒 / 毫秒 / ISO 字符串）-> unix 秒 */
function toUnixSeconds(t: number | string): number {
  if (typeof t === 'number') return t > 1e12 ? Math.floor(t / 1000) : Math.floor(t);
  const ms = Date.parse(t);
  return Number.isFinite(ms) ? Math.floor(ms / 1000) : 0;
}

const styles: Record<string, React.CSSProperties> = {
  header: { display: 'flex', alignItems: 'center', gap: 10, flexWrap: 'wrap', marginBottom: 8 },
  title: { fontSize: 16, fontWeight: 700, color: '#0899c9' },
  tfGroup: { display: 'flex', flexWrap: 'wrap', gap: 4 },
  tfBtn: { background: '#ffffff', color: '#0899c9', border: '1px solid #e2e7f2', borderRadius: 6, padding: '4px 10px', cursor: 'pointer', fontSize: 12 },
  tfBtnActive: { background: '#7652c9', color: '#ffffff', border: '1px solid #7652c9' },
  badge: { borderRadius: 10, padding: '2px 8px', fontSize: 11, background: '#ffffff', color: '#0899c9', border: '1px solid #e2e7f2' },
  badgeMock: { background: '#ffffff', color: '#7652c9', borderColor: '#7652c9' },
  badgeLive: { background: '#ffffff', color: '#0899c9', borderColor: '#0899c9' },
  badgeErr: { background: '#ffffff', color: '#7652c9', borderColor: '#7652c9' },
  spreadBar: { display: 'flex', gap: 14, alignItems: 'center', flexWrap: 'wrap', background: '#ffffff', border: '1px solid #e2e7f2', borderRadius: 10, padding: '6px 10px', marginBottom: 8 },
  spreadNum: { fontVariantNumeric: 'tabular-nums', fontWeight: 600 },
  mainRow: { display: 'flex', flexDirection: 'column', gap: 14, alignItems: 'stretch' },
  chartWrap: { minWidth: 0, width: '100%', background: '#ffffff', border: '1px solid #e2e7f2', borderRadius: 12, overflow: 'hidden', boxShadow: '0 4px 18px #25345c06' },
  chartBox: { width: '100%', height: '72vh', minHeight: 520 },
  sideCol: { flex: '1 1 280px', minWidth: 0, display: 'flex', flexDirection: 'column', gap: 10 },
  panel: { color: '#141a2e', boxShadow: '0 4px 18px #25345c06', background: '#ffffff', border: '1px solid #e2e7f2', borderRadius: 10, padding: 10 },
  panelTitle: { fontSize: 13, fontWeight: 600, color: '#0899c9', marginBottom: 6 },
  warn: { fontSize: 11, color: '#7652c9', lineHeight: 1.5 },
  input: { width: 76, background: '#ffffff', color: '#0899c9', border: '1px solid #edf5fa', borderRadius: 4, padding: '3px 6px', fontSize: 12 },
  buyBtn: { background: '#0c9c6c', color: '#ffffff', border: 'none', borderRadius: 6, padding: '6px 14px', cursor: 'pointer', fontWeight: 600 },
  sellBtn: { background: '#d43e61', color: '#ffffff', border: 'none', borderRadius: 6, padding: '6px 14px', cursor: 'pointer', fontWeight: 600 },
  ghostBtn: { background: '#edf5fa', color: '#0899c9', border: '1px solid #e2e7f2', borderRadius: 6, padding: '6px 10px', cursor: 'pointer', fontSize: 12 },
  dangerBtn: { background: 'transparent', color: '#7652c9', border: '1px solid #7652c9', borderRadius: 6, padding: '6px 10px', cursor: 'pointer', fontSize: 12, fontWeight: 600 },
  btnDisabled: { opacity: 0.45, cursor: 'not-allowed' },
  posRow: { display: 'flex', justifyContent: 'space-between', gap: 6, padding: '4px 0', borderBottom: '1px solid #e2e7f2', fontVariantNumeric: 'tabular-nums' },
  msg: { fontSize: 12, marginTop: 6, lineHeight: 1.5, wordBreak: 'break-word' },
};

/* ------------------------------------------------------------------ */
/* 组件                                                                */
/* ------------------------------------------------------------------ */

export default function ChartView() {
  const [timeframe, setTimeframe] = useState<Timeframe>('M5');
  const [bars, setBars] = useState<Bar[]>([]);
  const [source, setSource] = useState<DataSource>('history');
  const [feedLabel, setFeedLabel] = useState('Bitget CFD XAUUSD.s · 等待行情');
  const [candleLabel, setCandleLabel] = useState('正在载入 Bitget 历史 K 线');
  const [mode] = useState<string>('DRY_RUN / SIM');
  const [isStub] = useState<boolean>(false);
  const [tick, setTick] = useState<TickMessage | null>(null);
  const [positions, setPositions] = useState<Position[]>([]);
  const [signals, setSignals] = useState<TradeSignal[]>([]);
  const [maxSpreadPoints, setMaxSpreadPoints] = useState<number>(DEFAULT_MAX_SPREAD_POINTS);
  const [selection, setSelection] = useState<IndicatorSelectionState>(() => ({ ...DEFAULT_INDICATOR_SELECTION, indicators: Object.fromEntries(Object.entries(DEFAULT_INDICATOR_SELECTION.indicators).map(([id, config]) => [id, { ...config, params: { ...config.params }, color: lightChartColor(config.color) }])) as IndicatorSelectionState['indicators'] }));
  const [showStudio, setShowStudio] = useState<boolean>(false);
  const [layers, setLayers] = useState({ ...DEFAULT_LAYERS });
  const [volumeVisible, setVolumeVisible] = useState(true);
  const [mainCollapsed, setMainCollapsed] = useState(false);
  const [timezone, setTimezone] = useState<'Asia/Shanghai' | 'UTC'>('Asia/Shanghai');
  const [hoverTime, setHoverTime] = useState<number | null>(null);
  const [now, setNow] = useState(Date.now() / 1000);
  const [pending, setPending] = useState<PendingSignal[]>([]);
  const [positionError, setPositionError] = useState('');
  const [editing, setEditing] = useState<string | null>(null);
  const [editSl, setEditSl] = useState('');
  const [editTp, setEditTp] = useState('');
  const [saving, setSaving] = useState(false);
  const terminalLayers = useRef<TerminalLayers | null>(null);
  const paneSeries = useRef<{ volume?: ISeriesApi<'Histogram'>; rsi?: ISeriesApi<'Line'>; macd?: ISeriesApi<'Line'>; signal?: ISeriesApi<'Line'>; histogram?: ISeriesApi<'Histogram'>; atr?: ISeriesApi<'Line'> }>({});
  const fittedTimeframe = useRef<Timeframe | null>(null);
  useEffect(() => { const id = setInterval(() => setNow(Date.now() / 1000), 1000); return () => clearInterval(id); }, []);

  // Manual override 表单状态
  const [manualLot, setManualLot] = useState<string>('0.01');
  const [manualSlDist, setManualSlDist] = useState<string>('8');
  const [manualTpDist, setManualTpDist] = useState<string>('16');
  const [manualBusy, setManualBusy] = useState<boolean>(false);
  const [manualMsg, setManualMsg] = useState<string>('');

  const containerRef = useRef<HTMLDivElement | null>(null);
  const chartRef = useRef<IChartApi | null>(null);
  const candleRef = useRef<ISeriesApi<'Candlestick'> | null>(null);
  const overlayHandlesRef = useRef<OverlayHandle[]>([]);
  const priceLinesRef = useRef<IPriceLine[]>([]);
  const detachMarkersRef = useRef<(() => void) | null>(null);
  const barsRef = useRef<Bar[]>([]);
  const timeframeRef = useRef<Timeframe>('M5');
  const loadedTimeframeRef = useRef<Timeframe | null>(null);
  const markerSignalsRef = useRef(new Map<string, TradeSignal>());
  barsRef.current = bars;
  timeframeRef.current = timeframe;

  /* ---------------- 历史 K 线加载 ---------------- */

  useEffect(() => {
    setBars([]);
    setSource('history');
    setCandleLabel(`Bitget CFD XAUUSD.s ${timeframe} · 正在载入历史`);
    return watchCandles(timeframe, snapshot => {
      loadedTimeframeRef.current = timeframe;
      setBars(snapshot.bars);
      setCandleLabel(snapshot.label);
      setSource(snapshot.transport.startsWith('WS实时') ? 'live' : 'history');
    });
  }, [timeframe]);

  useEffect(() => {
    const update = () => {
      const snapshot = getBitgetSnapshot();
      const quote = snapshot.quotes.find(q => q.symbol === 'XAUUSD.s');
      setFeedLabel(snapshot.label);
      if (quote) setTick({ time: quote.ts, bid: quote.bid, ask: quote.ask,
        spread_points: (quote.ask - quote.bid) / POINT, source: 'api' });
    };
    const stop = subscribeBitget(update);
    update();
    return stop;
  }, []);

  useEffect(() => signalBus.subscribe(event => {
    if (event.type !== 'SIGNAL_LONG' && event.type !== 'SIGNAL_SHORT') return;
    setSignals(previous => [...previous, {
      time: Math.floor((event.barTime ?? event.ts) / 1000),
      side: event.type === 'SIGNAL_LONG' ? 'buy' : 'sell', price: event.price,
    }].slice(-500) as TradeSignal[]);
  }), []);

  const refreshPositions = useCallback(async () => {
    setPositions(normalizePositions(paperTrader.getState().positions, 'PAPER').filter(p => p.origin !== 'MOCK'));
    setPending([]);
  }, []);
  useEffect(() => {
    void refreshPositions();
    return paperTrader.subscribe(() => { void refreshPositions(); });
  }, [refreshPositions]);

  useEffect(() => {
    let cancelled = false;
    (async () => {
      try {
        const cfg: unknown = await fetchRiskConfig();
        const c = (cfg ?? {}) as Record<string, unknown>;
        const nested = (c.config ?? {}) as Record<string, unknown>;
        const v = c.max_spread_points ?? c.maxSpreadPoints ?? nested.max_spread_points;
        if (!cancelled && typeof v === 'number' && Number.isFinite(v) && v > 0) {
          setMaxSpreadPoints(v);
        }
      } catch {
        /* 保持默认 350 */
      }
    })();
    return () => {
      cancelled = true;
    };
  }, []);

  /* ---------------- 图表初始化（只建一次） ---------------- */

  useEffect(() => {
    const el = containerRef.current;
    if (!el) return;
    const chart = createChart(el, {
      ...DESK_LIGHT.chartOptions,
      width: el.clientWidth,
      height: Math.max(el.clientHeight, 520),
      layout: { ...DESK_LIGHT.chartOptions.layout, panes: { separatorColor: '#e2e7f2', separatorHoverColor: '#0899c9', enableResize: true } },
    });
    chartRef.current = chart;
    const candle = chart.addSeries(CandlestickSeries, { ...DESK_LIGHT.candleOptions, priceLineVisible: true, lastValueVisible: true }, 0);
    candleRef.current = candle;
    const primitive = new TerminalLayers(chart, candle, true);
    chart.panes()[0].attachPrimitive(primitive);
    terminalLayers.current = primitive;
    const watermark = createTextWatermark(chart.panes()[0], { horzAlign: 'center', vertAlign: 'center', lines: [{ text: 'Gold Quant · XAUUSD', color: 'rgba(139,147,167,0.12)', fontSize: 24, fontFamily: 'ui-monospace, monospace' }] });
    // Resolve only loaded, visible bars. Gotos never change the visible range.
    const unregisterAgent = registerAgentChartResolver((time, price) => {
      if (loadedTimeframeRef.current !== timeframeRef.current) return null;
      const step = TF_SECONDS[timeframeRef.current];
      const bar = barsRef.current.find(b => time >= Number(b.time) && time < Number(b.time) + step);
      if (!bar) return null;
      const x = chart.timeScale().timeToCoordinate(Number(bar.time) as UTCTimestamp);
      const y = candle.priceToCoordinate(price);
      const size = chart.paneSize(0);
      if (x === null || y === null || x < 0 || x > size.width || y < 0 || y > size.height) return null;
      return { x, y };
    });
    let idleTimer: ReturnType<typeof setTimeout> | undefined;
    let interacting = false;
    const interact = () => {
      if (!interacting) {
        interacting = true;
        signalBus.emit({ type: 'CHART_INTERACT_START', ts: Date.now() });
      }
      clearTimeout(idleTimer);
      idleTimer = setTimeout(() => {
        interacting = false;
        signalBus.emit({ type: 'CHART_INTERACT_END', ts: Date.now() });
      }, 1500);
    };
    const crosshair = (param: MouseEventParams) => {
      setHoverTime(typeof param.time === 'number' ? param.time : null);
      if (param.point) interact();
    };
    const rangeChanged = () => {
      refreshAgentChartGoto();
    };
    const click = (param: MouseEventParams) => {
      const id = param.hoveredInfo?.objectId ?? param.hoveredObjectId;
      const signal = typeof id === 'string' ? markerSignalsRef.current.get(id) : undefined;
      if (signal) signalBus.emit({ type: 'AGENT_GOTO', time: toUnixSeconds(signal.time), price: signal.price, ts: Date.now() });
    };
    chart.subscribeCrosshairMove(crosshair);
    chart.subscribeClick(click);
    chart.timeScale().subscribeVisibleLogicalRangeChange(rangeChanged);
    el.addEventListener('pointerdown', interact);
    el.addEventListener('pointermove', interact);
    el.addEventListener('wheel', interact, { passive: true });
    window.addEventListener('pointerup', interactAfterDrag);
    function interactAfterDrag() { if (interacting) interact(); }

    // A native pane overlay follows zoom/scroll without adding data or changing autoscale.
    let highlight: { time: number; color: string } | null = null;
    let highlightTimer: ReturnType<typeof setTimeout> | undefined;
    let redrawHighlight = () => {};
    const highlightRenderer: IPrimitivePaneRenderer = {
      draw: target => target.useMediaCoordinateSpace(({ context, mediaSize }) => {
        if (!highlight || loadedTimeframeRef.current !== timeframeRef.current) return;
        const signalTime = highlight.time;
        const step = TF_SECONDS[timeframeRef.current];
        const index = barsRef.current.findIndex(b => signalTime >= Number(b.time) && signalTime < Number(b.time) + step);
        if (index < 0) return;
        const scale = chart.timeScale();
        const left = scale.logicalToCoordinate((index - 0.5) as import('lightweight-charts').Logical);
        const right = scale.logicalToCoordinate((index + 0.5) as import('lightweight-charts').Logical);
        if (left === null || right === null) return;
        context.save();
        context.fillStyle = highlight.color;
        context.fillRect(left, 0, right - left, mediaSize.height);
        context.restore();
      }),
    };
    const highlightOverlay: IPanePrimitive = {
      attached: ({ requestUpdate }) => { redrawHighlight = requestUpdate; },
      paneViews: () => [{ zOrder: () => 'top', renderer: () => highlightRenderer }],
    };
    chart.panes()[0].attachPrimitive(highlightOverlay);
    const unsubscribeSignals = signalBus.subscribe(event => {
      if (event.type !== 'SIGNAL_LONG' && event.type !== 'SIGNAL_SHORT') return;
      highlight = { time: (event.barTime ?? event.ts) / 1000, color: event.type === 'SIGNAL_LONG' ? 'rgba(46,230,168,0.18)' : 'rgba(255,94,122,0.18)' };
      clearTimeout(highlightTimer);
      redrawHighlight();
      highlightTimer = setTimeout(() => { highlight = null; redrawHighlight(); }, 5000);
    });

    const ro = new ResizeObserver((entries) => {
      const { width, height } = entries[0]?.contentRect ?? { width: 0, height: 0 };
      if (width > 0 && height > 0) {
        chart.applyOptions({ width: Math.floor(width), height: Math.max(Math.floor(height), 520) });
        refreshAgentChartGoto();
      }
    });
    ro.observe(el);

    return () => {
      ro.disconnect();
      unregisterAgent();
      unsubscribeSignals();
      clearTimeout(idleTimer);
      clearTimeout(highlightTimer);
      el.removeEventListener('pointerdown', interact);
      el.removeEventListener('pointermove', interact);
      el.removeEventListener('wheel', interact);
      window.removeEventListener('pointerup', interactAfterDrag);
      if (interacting) signalBus.emit({ type: 'CHART_INTERACT_END', ts: Date.now() });
      chart.unsubscribeClick(click);
      chart.timeScale().unsubscribeVisibleLogicalRangeChange(rangeChanged);
      chart.panes()[0].detachPrimitive(highlightOverlay);
      detachMarkersRef.current?.();
      detachMarkersRef.current = null;
      chart.unsubscribeCrosshairMove(crosshair);
      watermark.detach();
      terminalLayers.current = null;
      chart.remove();
      chartRef.current = null;
      candleRef.current = null;
      overlayHandlesRef.current = [];
      priceLinesRef.current = [];
      paneSeries.current = {};
      fittedTimeframe.current = null;
    };
  }, []);

  useEffect(() => {
    const chart = chartRef.current;
    if (!chart) return;
    const format = (time: import('lightweight-charts').Time, withDate = false) => {
      const seconds = typeof time === 'number' ? time : typeof time === 'string' ? Date.parse(time) / 1000 : Date.UTC(time.year, time.month - 1, time.day) / 1000;
      return new Intl.DateTimeFormat('zh-CN', { timeZone: timezone, ...(withDate ? { month: '2-digit', day: '2-digit' } : {}), hour: '2-digit', minute: '2-digit', hourCycle: 'h23' }).format(new Date(seconds * 1000));
    };
    chart.applyOptions({ localization: { timeFormatter: (time: import('lightweight-charts').Time) => format(time, true) }, timeScale: { tickMarkFormatter: (time: import('lightweight-charts').Time) => format(time, timeframe === 'D1') } });
  }, [timezone, timeframe]);

  useEffect(() => {
    const chart = chartRef.current;
    if (!chart) return;
    for (const series of Object.values(paneSeries.current)) chart.removeSeries(series);
    paneSeries.current = {};
    let pane = 1;
    const lineOptions = { priceLineVisible: false, lastValueVisible: true, lineWidth: 1 as const };
    if (volumeVisible) paneSeries.current.volume = chart.addSeries(HistogramSeries, { priceFormat: { type: 'volume' }, priceLineVisible: false, title: 'VOL' }, pane++);
    if (selection.indicators.rsi.enabled) {
      const series = chart.addSeries(LineSeries, { ...lineOptions, color: selection.indicators.rsi.color, title: 'RSI', autoscaleInfoProvider: () => ({ priceRange: { minValue: 0, maxValue: 100 } }) }, pane++);
      [30, 70].forEach(price => series.createPriceLine({ price, color: '#65718a', lineWidth: 1, lineStyle: LineStyle.Dashed, axisLabelVisible: true }));
      paneSeries.current.rsi = series;
    }
    if (selection.indicators.macd.enabled) {
      paneSeries.current.histogram = chart.addSeries(HistogramSeries, { priceLineVisible: false, lastValueVisible: false, title: 'MACD HIST' }, pane);
      paneSeries.current.macd = chart.addSeries(LineSeries, { ...lineOptions, color: selection.indicators.macd.color, title: 'DIF' }, pane);
      paneSeries.current.signal = chart.addSeries(LineSeries, { ...lineOptions, color: '#b47b13', title: 'DEA' }, pane++);
    }
    if (selection.indicators.atr.enabled) paneSeries.current.atr = chart.addSeries(LineSeries, { ...lineOptions, color: selection.indicators.atr.color, title: 'ATR' }, pane++);
    const panes = chart.panes();
    panes.forEach((p, i) => p.setStretchFactor(i ? 1 : mainCollapsed ? 0.25 : 4));
    if (mainCollapsed) panes[0]?.setHeight(36);
  }, [volumeVisible, selection, mainCollapsed]);

  /* ---------------- bars -> 蜡烛数据 + 指标叠加 ---------------- */

  useEffect(() => {
    const chart = chartRef.current;
    const candle = candleRef.current;
    if (!chart || !candle) return;
    if (bars.length === 0) {
      candle.setData([]);
      Object.values(paneSeries.current).forEach(series => series?.setData([]));
      removeOverlays(chart, overlayHandlesRef.current);
      overlayHandlesRef.current = [];
      terminalLayers.current?.setData([], layers);
      return;
    }
    const data: CandlestickData[] = bars.map((b) => ({
      time: Number(b.time) as UTCTimestamp,
      open: b.open,
      high: b.high,
      low: b.low,
      close: b.close,
    }));
    candle.setData(data);
    if (fittedTimeframe.current !== timeframe) {
      chart.timeScale().fitContent();
      fittedTimeframe.current = timeframe;
    }
    candle.applyOptions({ priceLineColor: bars[bars.length - 1].close >= bars[bars.length - 1].open ? '#0c9c6c' : '#d43e61' });
    const panes = paneSeries.current;
    panes.volume?.setData(bars.map(b => ({ time: Number(b.time) as UTCTimestamp, value: b.volume, color: b.close >= b.open ? '#0c9c6c66' : '#d43e6166' })));
    panes.rsi?.setData(toLineData(rsi(bars, selection.indicators.rsi.params.period)));
    const m = selection.indicators.macd.params;
    const values = macd(bars, m.fast, m.slow, m.signal);
    panes.macd?.setData(toLineData(values.macd));
    panes.signal?.setData(toLineData(values.signal));
    panes.histogram?.setData(toLineData(values.histogram).map(p => ({ ...p, color: p.value >= 0 ? '#0c9c6c99' : '#d43e6199' })));
    panes.atr?.setData(toLineData(atr(bars, selection.indicators.atr.params.period)));
    terminalLayers.current?.setData(bars, layers);

    // 指标叠加重画（先清旧的）
    removeOverlays(chart, overlayHandlesRef.current);
    overlayHandlesRef.current = applyIndicatorOverlays(
      chart,
      bars,
      selection.indicators as unknown as Record<
        string,
        { enabled: boolean; params: Record<string, number>; color: string }
      >,
    );
    refreshAgentChartGoto();
  }, [bars, selection, volumeVisible, mainCollapsed, timeframe, layers]);

  /* ---------------- 信号标记 ---------------- */

  useEffect(() => {
    const candle = candleRef.current;
    if (!candle) return;
    detachMarkersRef.current?.();
    markerSignalsRef.current.clear();
    const markers = declutterTradeSignals(layers.markers ? signals.map(signal => ({ ...signal, time: Math.floor(Number(signal.time) / TF_SECONDS[timeframe]) * TF_SECONDS[timeframe] })) : [], bars.map(b => Number(b.time)))
      .flatMap((signal, index) => {
        const id = `agent-signal-${index}`;
        markerSignalsRef.current.set(id, signal);
        return buildSignalMarkers([signal]).map(marker => ({ ...marker, color: lightChartColor(marker.color), id }));
      }).sort((a, b) => Number(a.time) - Number(b.time));
    detachMarkersRef.current = setSignalMarkers(candle, markers);
    return () => {
      detachMarkersRef.current?.();
      detachMarkersRef.current = null;
      markerSignalsRef.current.clear();
    };
  }, [signals, bars, layers.markers, timeframe]);

  /* ---------------- 持仓价格线（均价 / SL / TP） ---------------- */

  useEffect(() => {
    const candle = candleRef.current;
    if (!candle) return;
    removePositionLines(candle, priceLinesRef.current);
    priceLinesRef.current = [];
    if (!layers.positions) return;
    for (const pos of positions) {
      if (pos.symbol.toUpperCase() !== 'XAUUSD') continue;
      const mark = tick && tick.source === 'api' ? (pos.side === 'buy' ? tick.bid : tick.ask) : source === 'live' ? bars[bars.length - 1]?.close : undefined;
      priceLinesRef.current.push(...createPositionPriceLines(candle, {
        breakeven: pos.origin === 'PAPER', entry: pos.avgPrice, stopLoss: pos.sl, takeProfit: pos.tp,
        side: pos.side, lot: pos.lot, contractSize: pos.contractSize, pending: pos.pending, floatingPnl: pos.profit,
        label: `${pos.origin} #${pos.ticket ?? '?'} ${pos.magic ?? 'SIM'} Bitget CFD XAUUSD.s` ,
      }, mark));
    }
    for (const origin of ['MT5', 'PAPER'] as const) {
      for (const average of averagePositions(positions.filter(p => p.origin === origin && !p.pending))) {
        priceLinesRef.current.push(candle.createPriceLine({ price: average.price, color: '#68718c', lineWidth: 2, lineStyle: LineStyle.Dashed, axisLabelVisible: true, title: `${origin} 同品种均价线 ${average.side === 'buy' ? '多' : '空'} ${average.lot.toFixed(2)}手` }));
      }
    }
    pending.filter(p => !p.expires_at || Date.parse(p.expires_at) > now * 1000).forEach(p => priceLinesRef.current.push(candle.createPriceLine({ price: p.entry_price, color: '#7b8599', lineWidth: 1, lineStyle: LineStyle.Dashed, axisLabelVisible: true, title: `待确认 #${p.id} ${p.action === 'buy' ? '多' : '空'} ${p.lot}手` })));
    priceLinesRef.current.forEach(line => line.applyOptions({ color: lightChartColor(line.options().color) }));
    return () => {
      if (candleRef.current) removePositionLines(candleRef.current, priceLinesRef.current);
      priceLinesRef.current = [];
    };
  }, [positions, pending, bars, tick, layers.positions, now, source]);

  /* ---------------- 点差派生 ---------------- */

  const spread = useMemo(() => {
    if (!tick) return null;
    const points =
      typeof tick.spread_points === 'number' && Number.isFinite(tick.spread_points)
        ? tick.spread_points
        : Math.round(((tick.ask - tick.bid) / POINT) * 10) / 10;
    return { bid: tick.bid, ask: tick.ask, points };
  }, [tick]);

  const spreadTooWide = spread !== null && spread.points > maxSpreadPoints;
  const lastClose = bars.length > 0 ? bars[bars.length - 1].close : null;

  /* ---------------- 人工干预（Manual Override） ---------------- */

  const lotNum = Number(manualLot);
  const slDist = Number(manualSlDist);
  const tpDist = Number(manualTpDist);
  const manualValid =
    Number.isFinite(lotNum) && lotNum >= 0.01 && lotNum <= HARD_MAX_LOT &&
    Number.isFinite(slDist) && slDist > 0;

  const sendManualOrder = useCallback(
    async (side: 'buy' | 'sell') => {
      setManualMsg(`${side.toUpperCase()}：仅自动双策略 SIM；交易商未连接，无真实下单接口`);

    },
    [manualValid, manualBusy, spread, lastClose, slDist, tpDist, lotNum, mode, refreshPositions],
  );

  const onPanic = useCallback(async () => {
    setManualBusy(false);
    setManualMsg('仅浏览器双策略 SIM；重置模拟盘可清除本地持仓。');
  }, []);

  const dataWindow = useMemo(() => {
    const match = hoverTime === null ? -1 : bars.findIndex(b => Number(b.time) === hoverTime);
    const i = match >= 0 ? match : bars.length - 1;
    const bar = bars[i];
    if (!bar) return null;
    const cfg = selection.indicators;
    const values: [string, number | null | undefined][] = [['VOL', bar.volume]];
    if (cfg.ema.enabled) values.push([`EMA ${cfg.ema.params.period}`, ema(bars, cfg.ema.params.period)[i]?.value]);
    if (cfg.sma.enabled) values.push([`MA ${cfg.sma.params.period}`, sma(bars, cfg.sma.params.period)[i]?.value]);
    if (cfg.bollinger.enabled) { const bb = bollinger(bars, cfg.bollinger.params.period, cfg.bollinger.params.mult); values.push(['BB上', bb.upper[i]?.value], ['BB中', bb.middle[i]?.value], ['BB下', bb.lower[i]?.value]); }
    if (cfg.vwap.enabled) values.push(['VWAP', vwap(bars)[i]?.value]);
    if (cfg.donchian.enabled) { const dc = donchian(bars, cfg.donchian.params.period); values.push(['DC上', dc.upper[i]?.value], ['DC中', dc.middle[i]?.value], ['DC下', dc.lower[i]?.value]); }
    if (cfg.rsi.enabled) values.push(['RSI', rsi(bars, cfg.rsi.params.period)[i]?.value]);
    if (cfg.macd.enabled) { const m = macd(bars, cfg.macd.params.fast, cfg.macd.params.slow, cfg.macd.params.signal); values.push(['DIF', m.macd[i]?.value], ['DEA', m.signal[i]?.value], ['HIST', m.histogram[i]?.value]); }
    if (cfg.atr.enabled) values.push(['ATR', atr(bars, cfg.atr.params.period)[i]?.value]);
    const previous = bars[i - 1]?.close ?? bar.open;
    return { bar, values, change: previous ? (bar.close - previous) / previous * 100 : 0 };
  }, [bars, hoverTime, selection, timeframe]);

  const saveProtection = async (_p: Position) => {
    setSaving(false); setEditing(null);
    setPositionError('SIM 使用策略原始硬 SL/TP，保护价由策略管理。');
  };

  /* ---------------- 渲染 ---------------- */

  return (
    <div className="chart-desk-light">
      <WheelDesk />
      <p>Bitget CFD XAUUSD.s · 与 MT5/策略研究 App 同源<br />{feedLabel}<br />{candleLabel} · CFD 不提供成交量，VOL=0；VWAP 无真实量可用。</p>
      <section aria-label="Professional chart terminal">
      <div className="dw-chart-heading"><h2>Market workspace</h2><small>XAUUSD.s / MAIN + VOLUME + RSI + MACD · ALL LAYERS AVAILABLE</small></div>
      <div style={styles.header}>
        <span style={styles.title}>XAUUSD.s / 图表</span>
        <div style={styles.tfGroup} role="group" aria-label="周期切换">
          {TIMEFRAMES.map((tf) => (
            <button
              key={tf}
              type="button"
              style={tf === timeframe ? { ...styles.tfBtn, ...styles.tfBtnActive } : styles.tfBtn}
              onClick={() => { setHoverTime(null); setTimeframe(tf); }}
            >
              {tf}
            </button>
          ))}
        </div>
        <button type="button" style={styles.ghostBtn} onClick={() => setShowStudio((v) => !v)}>
          {showStudio ? '隐藏指标' : '指标'}
        </button>
        <span style={{ ...styles.badge, ...(mode === 'LIVE' ? styles.badgeErr : styles.badgeLive) }}>
          {mode === 'LIVE' ? 'LIVE 实盘' : 'DRY_RUN 模拟'}
        </span>
        <span style={{ ...styles.badge, ...styles.badgeMock }}>{candleLabel}</span>
        {isStub && <span style={styles.badge}>后端演示流 stub</span>}
        <span style={styles.badge}>
          {feedLabel}
        </span>
        <PrimaryPrice />
        <DualPrice compact />
      </div>

      <div style={styles.spreadBar}>
        <span>
          Bid{' '}
          <span style={styles.spreadNum}>{spread ? spread.bid.toFixed(2) : '--'}</span>
        </span>
        <span>
          Ask{' '}
          <span style={styles.spreadNum}>{spread ? spread.ask.toFixed(2) : '--'}</span>
        </span>
        <span style={spreadTooWide ? { color: '#7652c9' } : undefined}>
          点差{' '}
          <span style={styles.spreadNum}>
            {spread ? `${spread.points.toFixed(0)} 点` : '--'}
          </span>
          {spreadTooWide ? `（超上限 ${maxSpreadPoints} 点，禁止开仓）` : ''}
        </span>
        <span style={{ color: '#7652c9' }}>
          青=成本 · 灰=均价 · 红=SL · 绿=TP · 紫=保本 · 灰虚线=待确认
          （信号仅来自实时确认；历史种子不执行交易；同柱聚合，最多 24 个箭头，标签间隔 8 根）
        </span>
      </div>

      {showStudio && <div className="dw-studio"><IndicatorStudio value={selection} onChange={setSelection} /></div>}
      <div style={styles.mainRow}>
        <div style={styles.chartWrap}>
          <div style={{ display: 'flex', flexWrap: 'wrap', gap: 4, padding: 8, borderBottom: '1px solid #e2e7f2' }} aria-label="图层图例">
            {(['ema', 'sma', 'bollinger', 'vwap', 'donchian'] as const).map(id => <button key={id} type="button" aria-pressed={selection.indicators[id].enabled} style={{ ...styles.tfBtn, opacity: selection.indicators[id].enabled ? 1 : 0.45 }} onClick={() => setSelection(prev => ({ ...prev, activePreset: null, indicators: { ...prev.indicators, [id]: { ...prev.indicators[id], enabled: !prev.indicators[id].enabled } } }))}>{({ ema: 'EMA', sma: 'MA', bollinger: 'BB', vwap: 'VWAP', donchian: 'DC' })[id]}</button>)}
            {(Object.keys(LAYER_LABELS) as LayerId[]).map(id => <button key={id} type="button" aria-pressed={layers[id]} style={{ ...styles.tfBtn, opacity: layers[id] ? 1 : 0.45 }} onClick={() => setLayers(prev => ({ ...prev, [id]: !prev[id] }))}>{LAYER_LABELS[id]}</button>)}
          </div>
          <div style={{ display: 'flex', flexWrap: 'wrap', gap: 10, padding: '8px 10px', color: '#68718c', fontSize: 11, minHeight: 48 }} aria-label="OHLC 数据窗口"><small>{candleLabel}</small>
            {dataWindow && <>
              <span>{hoverTime === null ? '最新' : '十字光标'} {new Intl.DateTimeFormat('zh-CN', { timeZone: timezone, month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', hourCycle: 'h23' }).format(new Date(Number(dataWindow.bar.time) * 1000))}</span>
              {(['open', 'high', 'low', 'close'] as const).map((key, i) => <span key={key}>{['O', 'H', 'L', 'C'][i]} <b style={{ color: dataWindow.bar.close >= dataWindow.bar.open ? '#0c9c6c' : '#d43e61' }}>{dataWindow.bar[key].toFixed(2)}</b></span>)}
              <span style={{ color: dataWindow.change >= 0 ? '#0c9c6c' : '#d43e61' }}>涨跌 {dataWindow.change >= 0 ? '+' : ''}{dataWindow.change.toFixed(2)}%</span>
              {dataWindow.values.map(([key, value]) => <span key={key}>{key} <b>{value == null ? '—' : value.toFixed(2)}</b></span>)}
            </>}
          </div>
          <div style={{ display: 'flex', flexWrap: 'wrap', alignItems: 'center', gap: 6, padding: '4px 8px', borderBottom: '1px solid #e2e7f2' }}>
            <button type="button" style={styles.tfBtn} aria-expanded={!mainCollapsed} onClick={() => setMainCollapsed(v => !v)}>主图 {mainCollapsed ? '展开' : '收起'}</button>
            <button type="button" style={styles.tfBtn} aria-pressed={volumeVisible} onClick={() => setVolumeVisible(v => !v)}>VOL {volumeVisible ? '−' : '+'}</button>
            {(['rsi', 'macd', 'atr'] as const).map(id => <button key={id} type="button" style={styles.tfBtn} aria-pressed={selection.indicators[id].enabled} onClick={() => setSelection(prev => ({ ...prev, indicators: { ...prev.indicators, [id]: { ...prev.indicators[id], enabled: !prev.indicators[id].enabled } } }))}>{id.toUpperCase()} {selection.indicators[id].enabled ? '−' : '+'}</button>)}
            <button type="button" style={styles.tfBtn} onClick={() => setTimezone(v => v === 'UTC' ? 'Asia/Shanghai' : 'UTC')}>{timezone} ⇄</button>
            <span style={{ ...styles.badge, color: tick ? '#0c9c6c' : '#7652c9' }}>收盘 {bars.length ? countdown(Number(bars[bars.length - 1].time), TF_SECONDS[timeframe], now) : '—'}</span>
            <button type="button" style={styles.tfBtn} onClick={() => chartRef.current?.timeScale().scrollToRealTime()}>回到实时</button>
          </div>
          <div ref={containerRef} data-agent-chart="true" style={styles.chartBox} />
          <div style={{ color: '#63718b', fontSize: 10, padding: 6 }}>时段固定 UTC：Asia 00–09 · London 07–16 · New York 13–22（不随夏令时移动）· OB/FVG/结构/流动性为本地价格行为推导</div>
        </div>

        <div className="dw-support-grid" style={styles.sideCol}>

          <div style={styles.panel}>
            <div style={styles.panelTitle}>持仓（{positions.filter(p => !p.pending).length}）</div>
            {positions.length === 0 && <div style={{ color: '#7652c9' }}>暂无持仓</div>}
            {positions.map((p, i) => {
              const id = `${p.origin}:${p.ticket ?? i}`;
              const mark = tick && (tick.source === 'api') ? (p.side === 'buy' ? tick.bid : tick.ask) : source === 'live' ? lastClose : null;
              const pnl = mark === null ? p.profit : (mark - p.avgPrice) * (p.side === 'buy' ? 1 : -1) * p.lot * p.contractSize;
              return <div key={id} style={{ borderBottom: '1px solid #e2e7f2', padding: '8px 0', color: '#68718c', fontSize: 11 }}>
                <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap', marginBottom: 6 }}>
                  <span style={{ color: '#0899c9' }}>{p.origin} #{p.ticket} {p.magic ? `自动 ${p.magic}` : '手动'}</span>
                  <b style={{ color: p.side === 'buy' ? '#0c9c6c' : '#d43e61' }}>{p.side === 'buy' ? '多' : '空'} {p.lot.toFixed(2)}手</b>
                  <span>成本 {p.avgPrice.toFixed(2)}</span>
                  <span style={{ color: pnl !== undefined && pnl >= 0 ? '#0c9c6c' : '#d43e61' }}>{p.pending ? '挂单 · 未成交' : pnl === undefined ? '浮盈待报价' : `${mark === null ? '浮盈(快照)' : '浮盈≈'}${pnl >= 0 ? '+' : ''}${pnl.toFixed(2)} USD`}</span>
                </div>
                <div style={{ display: 'flex', gap: 8, alignItems: 'center', flexWrap: 'wrap' }}>
                  <span style={{ color: '#d43e61' }}>SL {p.sl?.toFixed(2) ?? '未设置'}</span>
                  <span style={{ color: '#0c9c6c' }}>TP {p.tp?.toFixed(2) ?? '未设置'}</span>
                  <button type="button" style={styles.tfBtn} disabled={saving || p.origin === 'MT5' || p.pending} title={p.origin === 'MT5' ? 'MT5 请在交易终端修改，图表每秒同步' : undefined} onClick={() => { setEditing(id); setEditSl(p.sl?.toString() ?? ''); setEditTp(p.tp?.toString() ?? ''); }}>改 SL/TP</button>
                </div>
                {editing === id && <div style={{ display: 'flex', flexWrap: 'wrap', gap: 6, marginTop: 6 }}>
                  <label>SL <input aria-label={`SL ${id}`} type="number" step="0.01" value={editSl} onChange={e => setEditSl(e.target.value)} style={styles.input} /></label>
                  <label>TP <input aria-label={`TP ${id}`} type="number" step="0.01" value={editTp} onChange={e => setEditTp(e.target.value)} style={styles.input} /></label>
                  <button type="button" disabled={saving} style={styles.tfBtn} onClick={() => void saveProtection(p)}>{saving ? '保存中' : '保存'}</button>
                  <button type="button" disabled={saving} style={styles.tfBtn} onClick={() => setEditing(null)}>取消</button>
                </div>}
              </div>;
            })}
            <div style={{ ...styles.warn, marginTop: 6 }}>金额为 USD 估算：按合约单位 × 手数；未扣点差外费用。不同账户、多空分别加权。每秒同步；MT5 改单在交易终端操作。</div>
            {pending.length > 0 && <div style={styles.warn}>待确认信号 {pending.length}（尚未成交，非经纪商挂单）</div>}
            {positionError && <div role="status" style={styles.warn}>{positionError}</div>}
          </div>

          <div style={styles.panel}>
            <div style={styles.panelTitle}>人工干预 · Manual Override</div>
            <div style={styles.warn}>
              本面板仅供人工干预：系统默认全自动交易。手动单同样强制硬止损、
              手数上限 {HARD_MAX_LOT} 手，并经后端风控复核；当前模式 {mode}
              {mode !== 'LIVE' ? '（不会真实成交）' : ''}。
            </div>
            <div style={{ display: 'flex', gap: 10, flexWrap: 'wrap', margin: '8px 0' }}>
              <label>
                手数{' '}
                <input
                  style={styles.input}
                  type="number"
                  min={0.01}
                  max={HARD_MAX_LOT}
                  step={0.01}
                  value={manualLot}
                  onChange={(e) => setManualLot(e.target.value)}
                />
              </label>
              <label>
                SL 距离($){' '}
                <input
                  style={styles.input}
                  type="number"
                  min={0.1}
                  step={0.5}
                  value={manualSlDist}
                  onChange={(e) => setManualSlDist(e.target.value)}
                />
              </label>
              <label>
                TP 距离($){' '}
                <input
                  style={styles.input}
                  type="number"
                  min={0}
                  step={0.5}
                  value={manualTpDist}
                  onChange={(e) => setManualTpDist(e.target.value)}
                />
              </label>
            </div>
            {!manualValid && (
              <div style={{ ...styles.warn, color: '#7652c9' }}>
                手数须在 0.01–{HARD_MAX_LOT} 之间且 SL 距离必须 &gt; 0（无止损不下单）。
              </div>
            )}
            {spreadTooWide && (
              <div style={{ ...styles.warn, color: '#7652c9' }}>
                当前点差超上限，手动开仓按钮已禁用。
              </div>
            )}
            <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap', marginTop: 6 }}>
              <button
                type="button"
                style={
                  !manualValid || manualBusy || spreadTooWide
                    ? { ...styles.buyBtn, ...styles.btnDisabled }
                    : styles.buyBtn
                }
                disabled={true} title="浏览器双策略 SIM，人工及真实交易接口均已禁用"
                onClick={() => void sendManualOrder('buy')}
              >
                人工买入
              </button>
              <button
                type="button"
                style={
                  !manualValid || manualBusy || spreadTooWide
                    ? { ...styles.sellBtn, ...styles.btnDisabled }
                    : styles.sellBtn
                }
                disabled={true} title="浏览器双策略 SIM，人工及真实交易接口均已禁用"
                onClick={() => void sendManualOrder('sell')}
              >
                人工卖出
              </button>
              <button
                type="button"
                style={manualBusy ? { ...styles.dangerBtn, ...styles.btnDisabled } : styles.dangerBtn}
                disabled={true} title="网关离线；请在夜盘台重置本地模拟盘"
                onClick={() => void onPanic()}
              >
                紧急全平
              </button>
            </div>
            {manualMsg && <div style={styles.msg}>{manualMsg}</div>}
          </div>
        </div>
      </div>
      </section>
      <WheelDeskLog />
    </div>
  );
}
