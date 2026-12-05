/**
 * WebSocket tick / bar stream service for the Gold Quant App frontend.
 *
 * Connects to the backend stream at `/ws/xauusd` (see backend/app/main.py).
 * The backend speaks JSON frames:
 *
 *   server -> client:
 *     { "type": "hello", "symbol": "XAUUSD", "mode": "DRY_RUN"|"LIVE", "stub": true }
 *     { "type": "bar",   "data": { time, open, high, low, close, volume } }
 *     { "type": "tick",  "data": { time, bid, ask, last?, spread_points? } }
 *     { "type": "ack",   "echo": "<client frame>" }
 *
 *   client -> server:
 *     { "type": "subscribe", "symbol": "XAUUSD", "timeframe": "M5" }
 *     { "type": "ping" }
 *
 * Features:
 *  - automatic reconnect with exponential backoff + jitter (1s -> 30s cap)
 *  - keep-alive ping (the backend answers with an ack frame)
 *  - timeframe (re)subscription, re-sent automatically after every reconnect
 *  - defensive parsing: malformed frames are dropped, never thrown
 *  - close() permanently stops the stream (no further reconnects)
 *
 * Pages import ONLY from this service; they never touch WebSocket directly.
 *
 * Safety note: this stream is read-only market data. It carries no
 * credentials and can never place, modify or close an order.
 */

// ---------------------------------------------------------------------------
// Types
// ---------------------------------------------------------------------------

/** One OHLCV bar. `time` is an ISO string or epoch seconds, as sent. */
export interface BarMessage {
  /** MOCK includes backend stub feeds; no local prices are fabricated. */
  source?: "api" | "MOCK";
  time: string | number;
  open: number;
  high: number;
  low: number;
  close: number;
  volume: number;
}

/** One tick update. */
export interface TickMessage {
  source?: "api" | "MOCK";
  time: string | number;
  bid: number;
  ask: number;
  last?: number;
  /** Spread in points (1 point = 0.01 for XAUUSD), when provided. */
  spread_points?: number;
}

/** Initial frame sent by the backend right after the socket opens. */
export interface HelloMessage {
  symbol: string;
  /** "DRY_RUN" (paper, the default) or "LIVE". */
  mode: string;
  /** True while the backend is serving its built-in demo stream. */
  stub?: boolean;
}

export type StreamStatus =
  | "connecting"
  | "open"
  | "reconnecting"
  | "closed"
  | "error";

export interface TickStreamHandlers {
  onBar?: (bar: BarMessage) => void;
  onTick?: (tick: TickMessage) => void;
  onHello?: (hello: HelloMessage) => void;
  onStatus?: (status: StreamStatus) => void;
}

export interface TickStreamHandle {
  /** Permanently close the stream and stop reconnecting. */
  close: () => void;
  /** Subscribe (or re-subscribe) to a timeframe, e.g. "M1" | "M5" | "H1". */
  subscribe: (timeframe: string) => void;
  /** Send a raw JSON-serialisable frame; returns false when not open. */
  send: (message: Record<string, unknown>) => boolean;
  /** True while the underlying socket is OPEN. */
  isOpen: () => boolean;
  /** The timeframe most recently subscribed to (default "M5"). */
  readonly timeframe: string;
}

// ---------------------------------------------------------------------------
// URL resolution
// ---------------------------------------------------------------------------

/**
 * Resolve the WebSocket URL.
 *
 * Priority:
 *  1. `VITE_WS_URL` env override (full ws:// or wss:// URL).
 *  2. Same origin as the page: in dev the Vite proxy forwards `/ws` to the
 *     backend on :8000; in production the app is served behind the backend
 *     (or a reverse proxy), so same-origin is correct there too.
 */
export function resolveWsUrl(path = "/ws/xauusd"): string {
  const override = import.meta.env?.VITE_WS_URL as string | undefined;
  if (override) return override;
  if (typeof window !== "undefined" && window.location) {
    const proto = window.location.protocol === "https:" ? "wss:" : "ws:";
    return `${proto}//${window.location.host}${path}`;
  }
  // Non-browser fallback (SSR / tests).
  return `ws://localhost:8000${path}`;
}

export const WS_URL = resolveWsUrl();

// ---------------------------------------------------------------------------
// Frame parsing helpers
// ---------------------------------------------------------------------------

function toFiniteNumber(value: unknown): number | null {
  const n = typeof value === "string" && value.trim() ? Number(value) : (value as number);
  return typeof n === "number" && Number.isFinite(n) ? n : null;
}

function validTime(value: unknown): value is number | string {
  return typeof value === 'number' ? Number.isFinite(value) && value > 0
    : typeof value === 'string' && value.trim() !== '' && Number.isFinite(Date.parse(value));
}

function parseBar(raw: unknown): BarMessage | null {
  if (!raw || typeof raw !== "object") return null;
  const r = raw as Record<string, unknown>;
  const open = toFiniteNumber(r.open);
  const high = toFiniteNumber(r.high);
  const low = toFiniteNumber(r.low);
  const close = toFiniteNumber(r.close);
  if (open === null || high === null || low === null || close === null) {
    return null;
  }
  if (low <= 0 || high < Math.max(open, close) || low > Math.min(open, close)) return null;
  const time = r.time;
  if (!validTime(time)) return null;
  return {
    time,
    open,
    high,
    low,
    close,
    volume: toFiniteNumber(r.volume) ?? 0,
  };
}

function parseTick(raw: unknown): TickMessage | null {
  if (!raw || typeof raw !== "object") return null;
  const r = raw as Record<string, unknown>;
  const bid = toFiniteNumber(r.bid);
  const ask = toFiniteNumber(r.ask);
  if (bid === null || ask === null || bid <= 0 || ask < bid) return null;
  const time = r.time;
  if (!validTime(time)) return null;
  const tick: TickMessage = { time, bid, ask };
  const last = toFiniteNumber(r.last);
  if (last !== null) tick.last = last;
  const spread = toFiniteNumber(r.spread_points);
  if (spread !== null) tick.spread_points = spread;
  return tick;
}

// ---------------------------------------------------------------------------
// connectTickStream
// ---------------------------------------------------------------------------

const RECONNECT_BASE_MS = 1_000;
const RECONNECT_MAX_MS = 30_000;
const PING_INTERVAL_MS = 25_000;
const DEFAULT_TIMEFRAME = "M5";

/**
 * Open the XAUUSD tick/bar stream.
 *
 * Contract signature: `connectTickStream(onBar, onTick)`.
 * A handlers object may also be passed as the first argument to receive
 * hello/status events as well:
 *
 *   const stream = connectTickStream({ onBar, onTick, onStatus });
 *   stream.subscribe("H1");
 *   // later:
 *   stream.close();
 *
 * The returned handle's `close()` is the only way to stop the stream;
 * unexpected disconnects reconnect automatically with backoff.
 */
export function connectTickStream(
  onBarOrHandlers: ((bar: BarMessage) => void) | TickStreamHandlers,
  onTick?: (tick: TickMessage) => void,
  timeframe: string = DEFAULT_TIMEFRAME,
): TickStreamHandle {
  const handlers: TickStreamHandlers =
    typeof onBarOrHandlers === "function"
      ? { onBar: onBarOrHandlers, onTick }
      : onBarOrHandlers;

  let socket: WebSocket | null = null;
  let closedByUser = false;
  let reconnectAttempts = 0;
  let reconnectTimer: ReturnType<typeof setTimeout> | null = null;
  let pingTimer: ReturnType<typeof setInterval> | null = null;
  let currentTimeframe = timeframe;
  let source: "api" | "MOCK" = "MOCK";

  const setStatus = (status: StreamStatus): void => {
    try {
      handlers.onStatus?.(status);
    } catch {
      /* a broken status handler must not kill the stream */
    }
  };

  const stopPing = (): void => {
    if (pingTimer !== null) {
      clearInterval(pingTimer);
      pingTimer = null;
    }
  };

  const startPing = (): void => {
    stopPing();
    pingTimer = setInterval(() => {
      sendFrame({ type: "ping" });
    }, PING_INTERVAL_MS);
  };

  const sendFrame = (message: Record<string, unknown>): boolean => {
    if (!closedByUser && socket && socket.readyState === WebSocket.OPEN) {
      try { socket.send(JSON.stringify(message)); return true; }
      catch { return false; }
    }
    return false;
  };

  const sendSubscribe = (): void => {
    sendFrame({
      type: "subscribe",
      symbol: "XAUUSD",
      timeframe: currentTimeframe,
    });
  };

  const scheduleReconnect = (): void => {
    if (closedByUser || reconnectTimer !== null) return;
    const backoff = Math.min(
      RECONNECT_MAX_MS,
      RECONNECT_BASE_MS * 2 ** reconnectAttempts,
    );
    // +/- 25% jitter so many clients do not reconnect in lockstep.
    const delay = backoff * (0.75 + Math.random() * 0.5);
    reconnectAttempts += 1;
    setStatus("reconnecting");
    reconnectTimer = setTimeout(() => {
      reconnectTimer = null;
      openSocket();
    }, delay);
  };

  const handleMessage = (event: MessageEvent): void => {
    if (closedByUser) return;
    let frame: unknown;
    try {
      frame = JSON.parse(String(event.data));
    } catch {
      return; // non-JSON frame: ignore
    }
    if (!frame || typeof frame !== "object") return;
    const msg = frame as Record<string, unknown>;
    try {
      switch (msg.type) {
        case "bar": {
          const bar = parseBar(msg.data ?? msg);
          if (bar) handlers.onBar?.({ ...bar, source: msg.stub === true || (msg.data as Record<string, unknown> | undefined)?.stub === true ? "MOCK" : source });
          break;
        }
        case "tick": {
          const tick = parseTick(msg.data ?? msg);
          if (tick) handlers.onTick?.({ ...tick, source: msg.stub === true || (msg.data as Record<string, unknown> | undefined)?.stub === true ? "MOCK" : source });
          break;
        }
        case "hello": {
          source = msg.stub === false && msg.source !== "MOCK" && msg.mock !== true ? "api" : "MOCK";
          handlers.onHello?.({
            symbol: typeof msg.symbol === "string" ? msg.symbol : "XAUUSD",
            mode: typeof msg.mode === "string" ? msg.mode : "DRY_RUN",
            stub: msg.stub === true,
          });
          break;
        }
        case "ack":
        default:
          // Acks and unknown frame types need no handling.
          break;
      }
    } catch {
      /* a broken page handler must not kill the stream */
    }
  };

  function openSocket(): void {
    if (closedByUser) return;
    setStatus(reconnectAttempts > 0 ? "reconnecting" : "connecting");
    let ws: WebSocket;
    try {
      ws = new WebSocket(WS_URL);
    } catch {
      setStatus("error");
      scheduleReconnect();
      return;
    }
    socket = ws;
    source = "MOCK";

    ws.onopen = () => {
      if (closedByUser || socket !== ws) { ws.close(); return; }
      reconnectAttempts = 0;
      setStatus("open");
      sendSubscribe();
      startPing();
    };
    ws.onmessage = handleMessage;
    ws.onerror = () => {
      setStatus("error");
      // onclose follows an error in practice; closing here makes the
      // reconnect path deterministic across browsers.
      try {
        ws.close();
      } catch {
        /* already closing */
      }
    };
    ws.onclose = () => {
      stopPing();
      if (socket === ws) socket = null;
      if (!closedByUser) {
        scheduleReconnect();
      } else {
        setStatus("closed");
      }
    };
  }

  openSocket();

  return {
    close: () => {
      closedByUser = true;
      if (reconnectTimer !== null) {
        clearTimeout(reconnectTimer);
        reconnectTimer = null;
      }
      stopPing();
      if (socket) {
        socket.onopen = null;
        socket.onmessage = null;
        socket.onerror = null;
        socket.onclose = null;
        try {
          socket.close();
        } catch {
          /* already closed */
        }
        socket = null;
      }
      setStatus("closed");
    },
    subscribe: (nextTimeframe: string) => {
      if (!nextTimeframe) return;
      currentTimeframe = nextTimeframe;
      // If the socket is down, openSocket()/onopen re-sends the subscribe
      // frame with the new timeframe after the reconnect.
      sendSubscribe();
    },
    send: (message: Record<string, unknown>) => sendFrame(message),
    isOpen: () =>
      socket !== null && socket.readyState === WebSocket.OPEN,
    get timeframe() {
      return currentTimeframe;
    },
  };
}

export default connectTickStream;
