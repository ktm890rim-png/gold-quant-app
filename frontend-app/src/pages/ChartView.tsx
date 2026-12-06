/**
 * F3 professional chart terminal: one native v5 chart with synchronised panes,
 * UTC sessions, crosshair data window and independently controlled layers.
 * Positions combine gateway and paper services; MOCK rows retain provenance.
 * F1 feed status and F2 primary/dual-price readouts stay independently wired.
 * Manual orders and protection edits continue through the existing risk-gated services.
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

import { API_BASE, fetchPositions, fetchRiskConfig, panicCloseAll } from '../services/api';
import { connectTickStream } from '../services/ws';
import type { BarMessage, StreamStatus, TickMessage } from '../services/ws';
import { atr, bollinger, donchian, ema, macd, rsi, sma, vwap, type Bar } from '../chart/indicators';
import { fetchPaperPositions, fetchPending, modifyPosition, placeManualOrder, type PendingSignal } from '../services/manual';
import { DESK_LIGHT, lightChartColor } from '../chart/deskTheme';
import WheelDesk, { WheelDeskLog } from '../chart/WheelDesk';
import '../chart/chart-desk.css';
import { averagePositions, countdown, normalizePositions, type ChartPosition as Position } from '../chart/terminal';
import { DEFAULT_LAYERS, LAYER_LABELS, TerminalLayers, type LayerId } from '../chart/TerminalLayers';
import { toLineData } from '../chart/overlays';
import {
  applyIndicatorOverlays,
  buildSignalMarkers,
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
import FeedStatusPanel from '../components/FeedStatusPanel';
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
const HISTORY_LIMIT = 300;

type DataSource = 'live' | 'mock';

/* ------------------------------------------------------------------ */
/* 工具函数                                                            */
/* ------------------------------------------------------------------ */

/** 任意时间表示（unix 秒 / 毫秒 / ISO 字符串）-> unix 秒 */
function toUnixSeconds(t: number | string): number {
  if (typeof t === 'number') return t > 1e12 ? Math.floor(t / 1000) : Math.floor(t);
  const ms = Date.parse(t);
  return Number.isFinite(ms) ? Math.floor(ms / 1000) : 0;
}

function toBar(raw: BarMessage): Bar | null {
  const time = toUnixSeconds(raw.time);
  if (!time || ![raw.open, raw.high, raw.low, raw.close].every(Number.isFinite) || raw.low <= 0 || raw.high < Math.max(raw.open, raw.close) || raw.low > Math.min(raw.open, raw.close)) return null;
  return {
    time,
    open: raw.open,
    high: raw.high,
    low: raw.low,
    close: raw.close,
    volume: Number.isFinite(raw.volume) ? Math.max(0, raw.volume) : 0,
  };
}

/** 确定性伪随机（按周期播种），保证 MOCK K 线每次渲染一致 */
function seededRandom(seed: number): () => number {
  let s = seed >>> 0;
  return () => {
    s = (s * 1664525 + 1013904223) >>> 0;
    return s / 4294967296;
  };
}

/** 生成 MOCK 历史 K 线（后端不可用时的回退，页面会明确标注 MOCK） */
function generateMockBars(tf: Timeframe, count = HISTORY_LIMIT): Bar[] {
  const step = TF_SECONDS[tf];
  const rand = seededRandom(2650 * 1000 + step);
  const now = Math.floor(Date.now() / 1000);
  const lastAligned = Math.floor(now / step) * step;
  const bars: Bar[] = [];
  let price = 2642 + rand() * 12;
  for (let i = count - 1; i >= 0; i--) {
    const time = lastAligned - i * step;
    const drift = (rand() - 0.485) * 1.6;
    const open = price;
    const close = open + drift;
    const high = Math.max(open, close) + rand() * 0.9;
    const low = Math.min(open, close) - rand() * 0.9;
    bars.push({
      time,
      open: round2(open),
      high: round2(high),
      low: round2(low),
      close: round2(close),
      volume: Math.round(80 + rand() * 420),
    });
    price = close;
  }
  return bars;
}

function round2(n: number): number {
  return Math.round(n * 100) / 100;
}

/** 由 MOCK K 线派生演示信号（EMA 快慢线交叉），仅回退模式使用并标注 MOCK */
function deriveMockSignals(bars: Bar[]): TradeSignal[] {
  const signals: TradeSignal[] = [];
  const fast = 8;
  const slow = 21;
  const emaAt = (period: number, upto: number): number | null => {
    if (upto < period) return null;
    const k = 2 / (period + 1);
    let v = bars[0].close;
    for (let i = 1; i <= upto; i++) v = bars[i].close * k + v * (1 - k);
    return v;
  };
  let prevDiff: number | null = null;
  for (let i = slow; i < bars.length; i++) {
    const f = emaAt(fast, i);
    const s = emaAt(slow, i);
    if (f === null || s === null) continue;
    const diff = f - s;
    if (prevDiff !== null) {
      if (prevDiff <= 0 && diff > 0) {
        signals.push({ time: bars[i].time, side: 'buy', price: bars[i].close });
      } else if (prevDiff >= 0 && diff < 0) {
        signals.push({ time: bars[i].time, side: 'sell', price: bars[i].close });
      }
    }
    prevDiff = diff;
  }
  return signals.slice(-24);
}

/**
 * 向后端信号引擎取标准化信号（POST /signals，带 bars），映射为图表标记。
 * 后端不可达 / 无信号时返回空数组，图表保持无标记（不冒充 MOCK 信号）。
 */
async function fetchEngineSignals(tf: Timeframe, bars: Bar[]): Promise<TradeSignal[]> {
  try {
    const res = await fetch(`${API_BASE}/signals`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        symbol: 'XAUUSD',
        timeframe: tf,
        limit: 100,
        bars: bars.map((b) => ({
          time: b.time,
          open: b.open,
          high: b.high,
          low: b.low,
          close: b.close,
          volume: b.volume,
        })),
      }),
    });
    if (!res.ok) return [];
    const json: unknown = await res.json();
    const list: unknown[] = Array.isArray((json as { signals?: unknown[] })?.signals)
      ? ((json as { signals: unknown[] }).signals)
      : [];
    const out: TradeSignal[] = [];
    for (const item of list) {
      if (!item || typeof item !== 'object') continue;
      const r = item as Record<string, unknown>;
      const dirRaw = r.direction;
      const side: 'buy' | 'sell' | null =
        dirRaw === 'buy' || dirRaw === 1 || dirRaw === 'long'
          ? 'buy'
          : dirRaw === 'sell' || dirRaw === -1 || dirRaw === 'short'
            ? 'sell'
            : null;
      const price = Number(r.entry ?? r.entry_price);
      const t = r.bar_time ?? r.time ?? r.timestamp ?? r.created_at;
      if (!side || !Number.isFinite(price)) continue;
      out.push({
        // 标记时间必须与 K 线的 unix 秒对齐；引擎给的是 ISO 字符串
        time: Math.floor((typeof t === 'number' || typeof t === 'string'
          ? toUnixSeconds(t)
          : Number(bars[bars.length - 1]?.time ?? 0)) / TF_SECONDS[tf]) * TF_SECONDS[tf],
        side,
        price,
      });
    }
    return out.slice(-48);
  } catch {
    return [];
  }
}

/* ------------------------------------------------------------------ */
/* 样式：仅图表工作台使用的浅色主题                                    */
/* ------------------------------------------------------------------ */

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
  const [source, setSource] = useState<DataSource>('mock');
  const [streamStatus, setStreamStatus] = useState<StreamStatus>('connecting');
  const [mode, setMode] = useState<string>('DRY_RUN');
  const [isStub, setIsStub] = useState<boolean>(false);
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
  const refreshBusy = useRef(false);
  const positionRevision = useRef(0);
  const mockProtection = useRef(new Map<string, { sl: number; tp?: number }>());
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
  const streamRef = useRef<ReturnType<typeof connectTickStream> | null>(null);
  const barsRef = useRef<Bar[]>([]);
  const timeframeRef = useRef<Timeframe>('M5');
  const loadedTimeframeRef = useRef<Timeframe | null>(null);
  const markerSignalsRef = useRef(new Map<string, TradeSignal>());
  barsRef.current = bars;
  timeframeRef.current = timeframe;
  const sourceRef = useRef(source);
  sourceRef.current = source;

  /* ---------------- 历史 K 线加载 ---------------- */

  const historyRequest = useRef(0);
  const loadHistory = useCallback(async (tf: Timeframe) => {
    const request = ++historyRequest.current;
    try {
      const res = await fetch(
        `${API_BASE}/bars?symbol=XAUUSD&timeframe=${tf}&limit=${HISTORY_LIMIT}`,
      );
      if (!res.ok) throw new Error(`bars http ${res.status}`);
      const json: unknown = await res.json();
      const rawList: unknown[] = Array.isArray(json)
        ? json
        : Array.isArray((json as { bars?: unknown[] })?.bars)
          ? ((json as { bars: unknown[] }).bars)
          : Array.isArray((json as { data?: unknown[] })?.data)
            ? ((json as { data: unknown[] }).data)
            : [];
      const parsed = [...new Map(rawList
        .map((r) => toBar(r as BarMessage))
        .filter((b): b is Bar => b !== null).map(b => [b.time, b])).values()]
        .sort((a, b) => Number(a.time) - Number(b.time));
      if (parsed.length < 10) throw new Error('bars too few');
      if (request !== historyRequest.current) return;
      setTick(null);
      loadedTimeframeRef.current = tf;
      setBars(parsed);
      const meta = json as { source?: string; mock?: boolean; stub?: boolean };
      setSource(meta.source?.toUpperCase() === 'MOCK' || meta.mock || meta.stub ? 'mock' : 'live');
      // 真实模式下标记来自后端信号引擎（POST /signals）；取不到就无标记
      const nextSignals = await fetchEngineSignals(tf, parsed);
      if (request === historyRequest.current) setSignals(nextSignals);
    } catch {
      if (request !== historyRequest.current) return;
      setTick(null);
      const mock = generateMockBars(tf);
      loadedTimeframeRef.current = tf;
      setBars(mock);
      setSource('mock');
      setSignals(deriveMockSignals(mock));
    }
  }, []);

  useEffect(() => {
    void loadHistory(timeframe);
  }, [timeframe, loadHistory]);

  /* ---------------- 持仓与风控配置 ---------------- */

  const refreshPositions = useCallback(async () => {
    if (refreshBusy.current) return;
    refreshBusy.current = true;
    const revision = positionRevision.current;
    try {
      const [gateway, paper, waiting] = await Promise.all([fetchPositions(), fetchPaperPositions(), fetchPending()]);
      if (revision !== positionRevision.current) return;
      const live = normalizePositions(gateway);
      const paperRows = normalizePositions(paper.positions, paper.source === 'MOCK' ? 'MOCK' : 'PAPER');
      // Never mix fallback demo exposure into a successfully connected account.
      const actual = [...live, ...paperRows].filter(p => p.origin !== 'MOCK');
      const demo = [...live, ...paperRows].filter(p => p.origin === 'MOCK');
      const rows = actual.length || paper.source === 'api' ? actual : demo;
      const unique = new Map<string, Position>();
      rows.filter(p => p.symbol.toUpperCase() === 'XAUUSD').forEach((p, i) => {
        const account = p.origin === 'MOCK' ? 'MOCK' : p.origin;
        const key = `${account}:${p.ticket ?? i}`;
        unique.set(key, p.origin === 'MOCK' ? { ...p, ...mockProtection.current.get(String(p.ticket)) } : p);
      });
      setPositions([...unique.values()]);
      setPending(waiting.pending.filter(p => p.symbol.toUpperCase() === 'XAUUSD' && (!p.expires_at || Date.parse(p.expires_at) > Date.now()) && (waiting.source !== 'MOCK' || !actual.length)));
    } finally { refreshBusy.current = false; }
  }, []);

  useEffect(() => {
    void refreshPositions();
    const refresh = () => { if (!document.hidden) void refreshPositions(); };
    const id = setInterval(refresh, 1000);
    window.addEventListener('focus', refresh);
    window.addEventListener('positions-changed', refresh);
    return () => { clearInterval(id); window.removeEventListener('focus', refresh); window.removeEventListener('positions-changed', refresh); };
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
    if (!chart || !candle || bars.length === 0) return;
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
    const markers = (layers.markers ? signals.filter(s => bars.some(b => Number(b.time) === Number(s.time))) : [])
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
  }, [signals, bars, layers.markers]);

  /* ---------------- 持仓价格线（均价 / SL / TP） ---------------- */

  useEffect(() => {
    const candle = candleRef.current;
    if (!candle) return;
    removePositionLines(candle, priceLinesRef.current);
    priceLinesRef.current = [];
    if (!layers.positions) return;
    for (const pos of positions) {
      if (pos.symbol.toUpperCase() !== 'XAUUSD') continue;
      const mark = tick && (pos.origin === 'MOCK' || tick.source === 'api') ? (pos.side === 'buy' ? tick.bid : tick.ask) : pos.origin === 'MOCK' || source === 'live' ? bars[bars.length - 1]?.close : undefined;
      priceLinesRef.current.push(...createPositionPriceLines(candle, {
        entry: pos.avgPrice, stopLoss: pos.sl, takeProfit: pos.tp,
        side: pos.side, lot: pos.lot, contractSize: pos.contractSize, pending: pos.pending, floatingPnl: pos.profit,
        label: `${pos.origin} #${pos.ticket ?? '?'} ${pos.magic ? `自动 ${pos.magic}` : '手动'}`,
      }, mark));
    }
    for (const origin of ['MT5', 'PAPER', 'MOCK'] as const) {
      for (const average of averagePositions(positions.filter(p => p.origin === origin && !p.pending))) {
        priceLinesRef.current.push(candle.createPriceLine({ price: average.price, color: '#68718c', lineWidth: 2, lineStyle: LineStyle.Dashed, axisLabelVisible: true, title: `${origin} 同品种均价线 ${average.side === 'buy' ? '多' : '空'} ${average.lot.toFixed(2)}手` }));
      }
    }
    pending.filter(p => !p.expires_at || Date.parse(p.expires_at) > now * 1000).forEach(p => priceLinesRef.current.push(candle.createPriceLine({ price: p.entry_price, color: '#7b8599', lineWidth: 1, lineStyle: LineStyle.Dashed, axisLabelVisible: true, title: `${p.source === 'MOCK' ? 'MOCK ' : ''}待确认 #${p.id} ${p.action === 'buy' ? '多' : '空'} ${p.lot}手` })));
    priceLinesRef.current.forEach(line => line.applyOptions({ color: lightChartColor(line.options().color) }));
    return () => {
      if (candleRef.current) removePositionLines(candleRef.current, priceLinesRef.current);
      priceLinesRef.current = [];
    };
  }, [positions, pending, bars, tick, layers.positions, now, source]);

  /* ---------------- WS 实时流 ---------------- */

  useEffect(() => {
    const handle = connectTickStream({
      onBar: (msg: BarMessage) => {
        const bar = toBar(msg);
        if (!bar || (msg.source === 'MOCK' && sourceRef.current === 'live') || Number(bar.time) % TF_SECONDS[timeframeRef.current] !== 0) return;
        setBars((prev) => {
          const step = TF_SECONDS[timeframeRef.current];
          const t = Number(bar.time);
          // 只接受与当前周期对齐（或更新当前根）的 bar，避免混入其它周期
          const last = prev[prev.length - 1];
          let next: Bar[];
          if (!last || t > Number(last.time)) {
            next = [...prev.slice(-(HISTORY_LIMIT - 1)), bar];
          } else if (t === Number(last.time)) {
            next = [...prev.slice(0, -1), bar];
          } else if (t % step !== 0) {
            return prev; // 其它周期/未对齐帧，忽略
          } else {
            return prev;
          }
          // 同步推进蜡烛（setBars 的 effect 也会全量重绘，这里先做增量更新保证跟手）
          try {
            candleRef.current?.update({
              time: Number(bar.time) as UTCTimestamp,
              open: bar.open,
              high: bar.high,
              low: bar.low,
              close: bar.close,
            });
          } catch {
            /* 时间乱序时忽略，下一轮全量重绘会纠正 */
          }
          return next;
        });
      },
      onTick: (t: TickMessage) => {
        if (!Number.isFinite(t.bid) || !Number.isFinite(t.ask) || t.bid <= 0 || t.ask < t.bid) return;
        setTick(t);
        if (t.source === 'MOCK' && sourceRef.current === 'live') return;
        const last = barsRef.current[barsRef.current.length - 1];
        if (last && Number.isFinite(t.bid) && Number.isFinite(t.ask)) {
          const price = round2((t.bid + t.ask) / 2);
          const time = Math.floor(toUnixSeconds(t.time) / TF_SECONDS[timeframeRef.current]) * TF_SECONDS[timeframeRef.current];
          if (time < Number(last.time)) return;
          setBars(prev => {
            const tail = prev[prev.length - 1];
            if (!tail || time < Number(tail.time)) return prev;
            const next = time === Number(tail.time) ? { ...tail, high: Math.max(tail.high, price), low: Math.min(tail.low, price), close: price } : { time, open: price, high: price, low: price, close: price, volume: 0 };
            return time === Number(tail.time) ? [...prev.slice(0, -1), next] : [...prev.slice(-(HISTORY_LIMIT - 1)), next];
          });
        }
      },
      onHello: (hello) => {
        setMode(hello.mode || 'DRY_RUN');
        setIsStub(hello.stub === true);
      },
      onStatus: (s: StreamStatus) => setStreamStatus(s),
    });
    streamRef.current = handle;
    return () => {
      handle.close();
      streamRef.current = null;
    };
  }, []);

  // 周期切换时重新订阅
  useEffect(() => {
    streamRef.current?.subscribe(timeframe);
  }, [timeframe]);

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
      if (!manualValid || manualBusy) return;
      const ref = spread ? (side === 'buy' ? spread.ask : spread.bid) : lastClose;
      if (ref === null || ref === undefined) {
        setManualMsg('尚无报价，无法计算 SL/TP，请等行情到达后再试。');
        return;
      }
      const sl = round2(side === 'buy' ? ref - slDist : ref + slDist);
      const tp = Number.isFinite(tpDist) && tpDist > 0
        ? round2(side === 'buy' ? ref + tpDist : ref - tpDist)
        : undefined;
      setManualBusy(true);
      setManualMsg('');
      try {
        const res = await placeManualOrder({ symbol: 'XAUUSD', action: side, lot: lotNum, sl_price: sl, tp_price: tp ?? null });
        setManualMsg(`${res.source === 'MOCK' ? 'MOCK 演示回执 · ' : ''}${res.message}`);
        if (res.ok) void refreshPositions();
      } catch (err) {
        setManualMsg(
          `后端不可达，人工单未发出（MOCK 环境）：${err instanceof Error ? err.message : String(err)}`,
        );
      } finally {
        setManualBusy(false);
      }
    },
    [manualValid, manualBusy, spread, lastClose, slDist, tpDist, lotNum, mode, refreshPositions],
  );

  const onPanic = useCallback(async () => {
    setManualBusy(true);
    setManualMsg('');
    try {
      const r: unknown = await panicCloseAll();
      setManualMsg(`紧急平仓已触发：${JSON.stringify(r).slice(0, 160)}`);
      void refreshPositions();
    } catch (err) {
      setManualMsg(`紧急平仓调用失败：${err instanceof Error ? err.message : String(err)}`);
    } finally {
      setManualBusy(false);
    }
  }, [refreshPositions]);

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
  }, [bars, hoverTime, selection]);

  const saveProtection = async (p: Position) => {
    const sl = Number(editSl), tp = editTp === '' ? null : Number(editTp);
    if (!Number.isFinite(sl) || sl <= 0 || (tp !== null && (!Number.isFinite(tp) || tp <= 0))) { setPositionError('SL 必须 > 0；TP 留空或 > 0'); return; }
    setSaving(true); setPositionError('');
    // Invalidate any in-flight snapshot so a stale poll cannot undo the edit.
    positionRevision.current++;
    if (p.origin === 'MOCK') {
      mockProtection.current.set(String(p.ticket), { sl, tp: tp ?? undefined });
      setPositions(prev => prev.map(row => row.origin === p.origin && row.ticket === p.ticket ? { ...row, sl, tp: tp ?? undefined } : row));
      setEditing(null); setSaving(false); setPositionError('MOCK 本页改单演示，未提交后端'); return;
    }
    try {
      const result = await modifyPosition(Number(p.ticket), sl, tp);
      if (result.ok) {
        positionRevision.current++;
        setPositions(prev => prev.map(row => row.origin === p.origin && row.ticket === p.ticket ? { ...row, sl, tp: tp ?? undefined } : row));
        setEditing(null);
      }
      setPositionError(result.message);
    } finally { setSaving(false); }
  };

  /* ---------------- 渲染 ---------------- */

  return (
    <div className="chart-desk-light">
      <WheelDesk />
      <section aria-label="Professional chart terminal">
      <div className="dw-chart-heading"><h2>Market workspace</h2><small>XAUUSD / MAIN + VOLUME + RSI + MACD · ALL LAYERS AVAILABLE</small></div>
      <div style={styles.header}>
        <span style={styles.title}>XAUUSD / 图表</span>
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
        {(source === 'mock' || tick?.source === 'MOCK') && <span style={{ ...styles.badge, ...styles.badgeMock }}>MOCK 数据</span>}
        <FeedStatusPanel compact />
        {isStub && <span style={styles.badge}>后端演示流 stub</span>}
        <span style={styles.badge}>
          WS：{streamStatus === 'open' ? '已连接' : streamStatus === 'connecting' ? '连接中' : streamStatus === 'reconnecting' ? '重连中' : streamStatus}
        </span>
        <PrimaryPrice />
        <DualPrice compact />
      </div>

      <div style={styles.spreadBar}>
        <span>
          {tick?.source === 'MOCK' ? 'MOCK ' : ''}Bid{' '}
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
          {source === 'mock' ? '（信号为 MOCK 的 EMA 交叉演示）' : ''}
        </span>
      </div>

      {showStudio && <div className="dw-studio"><IndicatorStudio value={selection} onChange={setSelection} /></div>}
      <div style={styles.mainRow}>
        <div style={styles.chartWrap}>
          <div style={{ display: 'flex', flexWrap: 'wrap', gap: 4, padding: 8, borderBottom: '1px solid #e2e7f2' }} aria-label="图层图例">
            {(['ema', 'sma', 'bollinger', 'vwap', 'donchian'] as const).map(id => <button key={id} type="button" aria-pressed={selection.indicators[id].enabled} style={{ ...styles.tfBtn, opacity: selection.indicators[id].enabled ? 1 : 0.45 }} onClick={() => setSelection(prev => ({ ...prev, activePreset: null, indicators: { ...prev.indicators, [id]: { ...prev.indicators[id], enabled: !prev.indicators[id].enabled } } }))}>{({ ema: 'EMA', sma: 'MA', bollinger: 'BB', vwap: 'VWAP', donchian: 'DC' })[id]}</button>)}
            {(Object.keys(LAYER_LABELS) as LayerId[]).map(id => <button key={id} type="button" aria-pressed={layers[id]} style={{ ...styles.tfBtn, opacity: layers[id] ? 1 : 0.45 }} onClick={() => setLayers(prev => ({ ...prev, [id]: !prev[id] }))}>{LAYER_LABELS[id]}</button>)}
          </div>
          <div style={{ display: 'flex', flexWrap: 'wrap', gap: 10, padding: '8px 10px', color: '#68718c', fontSize: 11, minHeight: 48 }} aria-label="OHLC 数据窗口">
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
            <span style={{ ...styles.badge, color: tick ? '#0c9c6c' : '#7652c9' }}>{source === 'mock' ? 'MOCK · ' : ''}收盘 {bars.length ? countdown(Number(bars[bars.length - 1].time), TF_SECONDS[timeframe], now) : '—'}</span>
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
              const mark = tick && (p.origin === 'MOCK' || tick.source === 'api') ? (p.side === 'buy' ? tick.bid : tick.ask) : p.origin === 'MOCK' || source === 'live' ? lastClose : null;
              const pnl = mark === null ? p.profit : (mark - p.avgPrice) * (p.side === 'buy' ? 1 : -1) * p.lot * p.contractSize;
              return <div key={id} style={{ borderBottom: '1px solid #e2e7f2', padding: '8px 0', color: '#68718c', fontSize: 11 }}>
                <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap', marginBottom: 6 }}>
                  <span style={{ color: p.origin === 'MOCK' ? '#7652c9' : '#0899c9' }}>{p.origin} #{p.ticket} {p.magic ? `自动 ${p.magic}` : '手动'}</span>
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
                disabled={!manualValid || manualBusy || spreadTooWide}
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
                disabled={!manualValid || manualBusy || spreadTooWide}
                onClick={() => void sendManualOrder('sell')}
              >
                人工卖出
              </button>
              <button
                type="button"
                style={manualBusy ? { ...styles.dangerBtn, ...styles.btnDisabled } : styles.dangerBtn}
                disabled={manualBusy}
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
