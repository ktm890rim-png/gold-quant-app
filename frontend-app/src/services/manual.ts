import { refuseRemoteTrading } from './browserPaperOnly';
/**
 * manual.ts — 手动 / 半自动交易台客户端（包 #65）
 *
 * 对接后端包 #63 / #64 的接口（backend/app/api/paper_routes.py +
 * manual_routes.py，风控在 backend/app/core/manual_trader.py）：
 *
 *   GET  {API_BASE}/manual/mode                 -> { ok, mode }
 *   POST {API_BASE}/manual/mode                 { mode }
 *   POST {API_BASE}/manual/order                { symbol, action, lot, sl_price, tp_price }
 *   POST {API_BASE}/manual/close                { ticket }
 *   POST {API_BASE}/manual/close-all            {}
 *   POST {API_BASE}/manual/modify               { ticket, sl_price, tp_price }
 *   GET  {API_BASE}/manual/pending              -> { ok, count, pending: PendingSignal[] }
 *   POST {API_BASE}/manual/pending/{id}/approve {}
 *   POST {API_BASE}/manual/pending/{id}/reject  {}
 *   GET  {API_BASE}/paper/account               -> { ok, account: PaperAccount }
 *   GET  {API_BASE}/paper/positions             -> { ok, count, positions: PaperPosition[] }
 *   POST {API_BASE}/paper/reset                 {}
 *
 * 三种交易模式（TradingMode）：
 *   "auto"   全自动：策略信号过风控后直接下单（原 AutoTrader 行为）。
 *   "semi"   半自动：策略信号进入待确认队列，用户点「同意开仓」才下单，
 *            超时未确认自动过期作废。
 *   "manual" 手动：自动下单关闭，只有用户在交易台手动买卖才开仓。
 *
 * 铁律（后端强制执行，本模块只是传话筒）：
 *   - 每笔订单必须带硬止损，无 SL 直接拒绝；
 *   - 单笔手数硬上限 0.03，超限直接拒绝；
 *   - 半自动的「同意」也只是放行信号，订单仍要过同一套风控。
 *
 * MOCK 兜底政策（与 api.ts 一致，后端不可达时启用，全部明确标注）：
 *   - 读接口（模式 / 待确认 / 模拟盘账户与持仓）返回带 source:"MOCK"
 *     的演示数据，页面会亮 MOCK 徽章；
 *   - placeManualOrder / closePosition 在离线时返回 ok:true 的
 *     source:"MOCK" 演示回执 —— UI 必须把它徽章标注为演示数据，
 *     绝不能当作真实成交展示；
 *   - 其余写操作（全平 / 改单 / 同意 / 拒绝 / 重置）在离线时一律
 *     ok:false，绝不假装执行成功（与 api.ts 的 panicCloseAll 同一原则）。
 *   - 后端可达但拒绝（风控拦截等）时，message 原样透传后端理由，
 *     source 为 "api"，页面逐字显示。
 */

import { API_BASE, dataSourceOf, type DataSource } from "./api";

// ---------------------------------------------------------------------------
// 类型
// ---------------------------------------------------------------------------

/** 交易模式：全自动 / 半自动（信号待确认）/ 纯手动。 */
export type TradingMode = "auto" | "semi" | "manual";

/** 模式状态（GET/POST /manual/mode）。 */
export interface ModeState {
  mode: TradingMode;
  source: DataSource;
  /** 后端附带的说明（如模式切换的生效范围），离线时为本地说明。 */
  note?: string;
}

/** 手动下单请求。sl_price 必填（铁律：无硬止损的单后端直接拒绝）。 */
export interface ManualOrderRequest {
  symbol: string;
  action: "buy" | "sell";
  /** 手数，默认 0.01，硬上限 0.03（后端强制）。 */
  lot: number;
  /** 硬止损价（必填）。 */
  sl_price: number;
  /** 止盈价，可选；不设传 null / 省略。 */
  tp_price?: number | null;
}

/** 下单 / 平仓回执。source 为 "MOCK" 时是演示回执，不是真实成交。 */
export interface OrderResult {
  ok: boolean;
  /** 成交单号；演示回执为 9xxxxx 段的假单号，真实回执为后端单号。 */
  ticket: number | null;
  symbol?: string;
  action?: "buy" | "sell";
  /** 成交价（后端回执给出时）；演示回执为 null。 */
  price: number | null;
  /** 后端理由 / 结果说明，逐字透传，页面原样显示。 */
  message: string;
  source: DataSource;
}

/** 通用操作结果（平仓全平 / 改单 / 同意 / 拒绝 / 重置等）。 */
export interface ActionResult {
  ok: boolean;
  message: string;
  source: DataSource;
}

/**
 * 半自动模式的待确认信号。策略出信号后进入此队列，用户在
 * expires_at 之前点「同意开仓」才会真正下单（仍过风控），
 * 点「拒绝」或超时则作废。
 */
export interface PendingSignal {
  id: string;
  /** 策略注册表 key，如 "ema_atr_trend"。 */
  strategy: string;
  /** 策略显示名（后端给出时）。 */
  strategy_name?: string;
  magic: number;
  symbol: string;
  action: "buy" | "sell";
  entry_price: number;
  sl_price: number;
  tp_price: number | null;
  lot: number;
  /** 信号置信度 0..1（信号引擎标准化输出）。 */
  confidence: number;
  /** 信号理由（中文），原样展示。 */
  reason: string;
  /** ISO 时间字符串。 */
  created_at: string;
  /** ISO 时间字符串；倒计时归零即过期。 */
  expires_at: string;
  source: DataSource;
}

/** 内置模拟盘账户（包 #63，不连 MT5 也可全功能运行）。 */
export interface PaperAccount {
  balance: number;
  equity: number;
  margin: number;
  free_margin: number;
  currency: string;
  /** 已平仓累计盈亏。 */
  realized_pnl: number;
  /** 已平仓笔数（后端给出时）。 */
  closed_trades?: number;
  source: DataSource;
  mock: boolean;
}

/** 内置模拟盘持仓。 */
export interface PaperPosition {
  ticket: number;
  symbol: string;
  action: "buy" | "sell";
  lot: number;
  entry_price: number;
  current_price: number | null;
  sl: number | null;
  tp: number | null;
  profit: number;
  /** 0 = 手动单；策略单为对应策略 Magic。 */
  magic: number;
  open_time: string;
  source: DataSource;
  [extra: string]: unknown;
}

// ---------------------------------------------------------------------------
// MOCK 兜底数据 —— 明确标注，演示专用，绝不冒充真实账户 / 真实成交
// ---------------------------------------------------------------------------

export const MOCK_MODE: TradingMode = "semi";

export const MOCK_PAPER_ACCOUNT: PaperAccount = {
  balance: 10000.0,
  equity: 10002.65,
  margin: 26.48,
  free_margin: 9976.17,
  currency: "USD",
  realized_pnl: 0.0,
  closed_trades: 0,
  source: "MOCK",
  mock: true,
};

export const MOCK_PAPER_POSITIONS: PaperPosition[] = [
  {
    ticket: 900001,
    symbol: "XAUUSD",
    action: "buy",
    lot: 0.01,
    entry_price: 2648.2,
    current_price: 2650.85,
    sl: 2641.2,
    tp: 2659.7,
    profit: 2.65,
    magic: 0,
    open_time: "",
    source: "MOCK",
  },
];

/** MOCK 待确认信号：过期时间按调用时刻生成，保证倒计时演示真实跳动。 */
export function mockPendingSignals(): PendingSignal[] {
  const now = Date.now();
  const iso = (ms: number) => new Date(ms).toISOString();
  return [
    {
      id: "mock-pending-1",
      strategy: "ema_atr_trend",
      strategy_name: "EMA ATR Trend",
      magic: 51002,
      symbol: "XAUUSD",
      action: "buy",
      entry_price: 2650.85,
      sl_price: 2643.35,
      tp_price: 2662.1,
      lot: 0.01,
      confidence: 0.78,
      reason: "[MOCK] EMA20 上穿 EMA50 且 ATR 处于健康区间，趋势组合投票做多。（后端未连接时显示的演示信号）",
      created_at: iso(now - 15000),
      expires_at: iso(now + 75000),
      source: "MOCK",
    },
    {
      id: "mock-pending-2",
      strategy: "bollinger_reversion",
      strategy_name: "Bollinger Mean Reversion",
      magic: 51003,
      symbol: "XAUUSD",
      action: "sell",
      entry_price: 2651.4,
      sl_price: 2658.9,
      tp_price: 2643.9,
      lot: 0.01,
      confidence: 0.64,
      reason: "[MOCK] 价格触及布林上轨且 RSI 超买，震荡组合投票做空。（后端未连接时显示的演示信号）",
      created_at: iso(now - 45000),
      expires_at: iso(now + 40000),
      source: "MOCK",
    },
  ];
}

// ---------------------------------------------------------------------------
// HTTP plumbing（镜像 api.ts：超时 + JSON；仅网络层失败才抛错，
// HTTP 错误状态照常解析后端信封，把拒绝理由原样带回页面）
// ---------------------------------------------------------------------------

const REQUEST_TIMEOUT_MS = 15000;

async function callApi(path: string, init?: RequestInit): Promise<unknown> {
  refuseRemoteTrading();
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), REQUEST_TIMEOUT_MS);
  try {
    const res = await fetch(`${API_BASE}${path}`, {
      headers: { "Content-Type": "application/json" },
      ...init,
      signal: controller.signal,
    });
    const text = await res.text();
    let data: unknown = null;
    if (text) {
      try {
        data = JSON.parse(text);
      } catch {
        data = null;
      }
    }
    if (data && typeof data === "object") {
      if (!res.ok) return { ...data, ok: false };
      return data;
    }
    // 无 JSON 信封：合成为 ok:false，把 HTTP 状态作为理由带回。
    return {
      ok: false,
      message: `HTTP ${res.status} ${res.statusText} for ${path}`,
    };
  } finally {
    clearTimeout(timer);
  }
}

function mockWarn(fnName: string, err: unknown): void {
  // eslint-disable-next-line no-console
  console.warn(`[manual] ${fnName}: backend unreachable, using MOCK fallback`, err);
}

function num(v: unknown, fallback = 0): number {
  const n = typeof v === "string" ? Number(v) : (v as number);
  return typeof n === "number" && Number.isFinite(n) ? n : fallback;
}

function unwrap(raw: unknown): Record<string, unknown> {
  if (raw && typeof raw === "object") {
    const r = raw as Record<string, unknown>;
    if (r.data && typeof r.data === "object") return r.data as Record<string, unknown>;
    return r;
  }
  return {};
}

/** 从后端信封里逐字提取理由：message > error > detail > reason。 */
function backendMessage(raw: unknown, fallback: string): string {
  const r = unwrap(raw);
  for (const key of ["message", "error", "detail", "reason"]) {
    const v = r[key];
    if (typeof v === "string" && v.trim()) return v;
  }
  return fallback;
}

function isMockPayload(raw: unknown): boolean {
  return dataSourceOf(raw) === "MOCK";
}

function asMode(v: unknown): TradingMode {
  return v === "auto" || v === "manual" ? v : "semi";
}

function offlineAction(fnName: string, err: unknown, what: string): ActionResult {
  mockWarn(fnName, err);
  return {
    ok: false,
    message: `MOCK/离线：后端不可达，${what}未执行、未得到后端确认。`,
    source: "MOCK",
  };
}

// ---------------------------------------------------------------------------
// 交易模式
// ---------------------------------------------------------------------------

interface ModeResponse {
  ok?: boolean;
  mode?: string;
  note?: string;
  mock?: boolean;
  source?: string;
}

/** 读取当前交易模式。后端不可达时返回 MOCK 模式（semi，演示）。 */
export async function fetchMode(): Promise<ModeState> {
  try {
    const data = (await callApi("/manual/mode")) as ModeResponse;
    return {
      mode: asMode(data?.mode),
      note: typeof data?.note === "string" ? data.note : undefined,
      source: isMockPayload(data) ? "MOCK" : "api",
    };
  } catch (err) {
    mockWarn("fetchMode", err);
    return {
      mode: MOCK_MODE,
      note: "后端不可达，显示 MOCK 演示模式（半自动）。",
      source: "MOCK",
    };
  }
}

/**
 * 切换交易模式。离线时只在本页本地生效（演示），并明确标注 MOCK，
 * 绝不声称后端已切换。
 */
export async function setMode(mode: TradingMode): Promise<ModeState> {
  try {
    const data = (await callApi("/manual/mode", {
      method: "POST",
      body: JSON.stringify({ mode }),
    })) as ModeResponse;
    return {
      mode: asMode(data?.mode ?? mode),
      note:
        typeof data?.note === "string"
          ? data.note
          : data?.ok === false
            ? backendMessage(data, "") || undefined
            : undefined,
      source: isMockPayload(data) ? "MOCK" : "api",
    };
  } catch (err) {
    mockWarn("setMode", err);
    return {
      mode,
      note: "后端不可达：模式仅在本页本地切换（演示），后端未确认。",
      source: "MOCK",
    };
  }
}

// ---------------------------------------------------------------------------
// 手动下单 / 平仓 / 改单
// ---------------------------------------------------------------------------

interface OrderResponse {
  ok?: boolean;
  ticket?: number | string | null;
  symbol?: string;
  action?: string;
  price?: number | null;
  message?: string;
  error?: string;
  mock?: boolean;
  source?: string;
}

function toOrderResult(data: OrderResponse, fallbackMsg: string): OrderResult {
  const ticketRaw = data?.ticket;
  return {
    ok: data?.ok === true && !isMockPayload(data),
    ticket:
      typeof ticketRaw === "number"
        ? ticketRaw
        : typeof ticketRaw === "string" && ticketRaw.trim()
          ? Number(ticketRaw)
          : null,
    symbol: typeof data?.symbol === "string" ? data.symbol : undefined,
    action: data?.action === "sell" ? "sell" : data?.action === "buy" ? "buy" : undefined,
    price: typeof data?.price === "number" ? data.price : null,
    message: backendMessage(data, fallbackMsg),
    source: isMockPayload(data) ? "MOCK" : "api",
  };
}

/**
 * 手动开仓。订单仍由后端走全套风控：无硬止损 / 手数超 0.03 /
 * 点差过大 / 日亏损熔断都会被拒，拒绝理由逐字透传到 message。
 *
 * 离线时返回 ok:false 的 MOCK 失败回执（source:"MOCK"）——
 * UI 必须徽章标注为演示数据，绝不能当作真实成交。
 */
export async function placeManualOrder(req: ManualOrderRequest): Promise<OrderResult> {
  try {
    const data = (await callApi("/manual/order", {
      method: "POST",
      body: JSON.stringify({
        symbol: req.symbol,
        action: req.action,
        lot: req.lot,
        sl_price: req.sl_price,
        tp_price: req.tp_price ?? null,
      }),
    })) as OrderResponse;
    return toOrderResult(
      data,
      data?.ok ? "下单指令已提交" : "后端拒绝了这笔订单（未给出理由）",
    );
  } catch (err) {
    mockWarn("placeManualOrder", err);
    return {
      ok: false,
      ticket: null,
      symbol: req.symbol,
      action: req.action,
      price: null,
      message:
        "[MOCK] 后端未连接：这是演示回执，未真实成交。接通后端后订单才会真正发出。",
      source: "MOCK",
    };
  }
}

/**
 * 平掉指定单号的持仓。离线时同样只返回 MOCK 演示回执
 * （source:"MOCK"），不是真实平仓。
 */
export async function closePosition(ticket: number): Promise<OrderResult> {
  try {
    const data = (await callApi("/manual/close", {
      method: "POST",
      body: JSON.stringify({ ticket }),
    })) as OrderResponse;
    return toOrderResult(
      data,
      data?.ok ? `已平仓 #${ticket}` : "后端拒绝了平仓（未给出理由）",
    );
  } catch (err) {
    mockWarn("closePosition", err);
    return {
      ok: false,
      ticket,
      price: null,
      message: "[MOCK] 后端未连接：这是演示回执，未真实平仓。",
      source: "MOCK",
    };
  }
}

/** 一键全平（交易台范围内的全部持仓）。离线时绝不假装成功。 */
export async function closeAllPositions(): Promise<ActionResult> {
  try {
    const data = await callApi("/manual/close-all", {
      method: "POST",
      body: JSON.stringify({}),
    });
    return {
      ok: unwrap(data).ok === true && !isMockPayload(data),
      message: backendMessage(data, unwrap(data).ok ? "已全部平仓" : "全平失败（后端未给出理由）"),
      source: isMockPayload(data) ? "MOCK" : "api",
    };
  } catch (err) {
    return offlineAction("closeAllPositions", err, "全平");
  }
}

/** 修改持仓的止损 / 止盈。止损只能往保护方向改的规则由后端把关。 */
export async function modifyPosition(
  ticket: number,
  sl_price: number | null,
  tp_price: number | null,
): Promise<ActionResult> {
  try {
    const data = await callApi("/manual/modify", {
      method: "POST",
      body: JSON.stringify({ ticket, sl_price, tp_price }),
    });
    return {
      ok: unwrap(data).ok === true && !isMockPayload(data),
      message: backendMessage(data, unwrap(data).ok ? `已修改 #${ticket} 的止损/止盈` : "改单被后端拒绝（未给出理由）"),
      source: isMockPayload(data) ? "MOCK" : "api",
    };
  } catch (err) {
    return offlineAction("modifyPosition", err, "改单");
  }
}

// ---------------------------------------------------------------------------
// 半自动：待确认信号队列
// ---------------------------------------------------------------------------

function normalizePending(item: unknown): PendingSignal | null {
  if (!item || typeof item !== "object") return null;
  const p = item as Record<string, unknown>;
  const id = p.id ?? p.pending_id;
  if (id == null) return null;
  const actionRaw = String(p.action ?? p.direction ?? "").toLowerCase();
  return {
    id: String(id),
    strategy: typeof p.strategy === "string" ? p.strategy : "unknown",
    strategy_name: typeof p.strategy_name === "string" ? p.strategy_name : undefined,
    magic: num(p.magic),
    symbol: typeof p.symbol === "string" ? p.symbol : "XAUUSD",
    action: actionRaw.includes("sell") || actionRaw === "-1" ? "sell" : "buy",
    entry_price: num(p.entry_price ?? p.entry ?? p.price),
    sl_price: num(p.sl_price ?? p.sl),
    tp_price:
      p.tp_price != null || p.tp != null ? num(p.tp_price ?? p.tp) : null,
    lot: num(p.lot ?? p.volume, 0.01),
    confidence: Math.max(0, Math.min(1, num(p.confidence))),
    reason: typeof p.reason === "string" ? p.reason : "",
    created_at: typeof p.created_at === "string" ? p.created_at : "",
    expires_at: typeof p.expires_at === "string" ? p.expires_at : "",
    source: isMockPayload(p) ? "MOCK" : "api",
  };
}

/** 拉取半自动待确认队列。后端不可达时返回 MOCK 演示信号（明确标注）。 */
export async function fetchPending(): Promise<{ pending: PendingSignal[]; source: DataSource }> {
  try {
    const data = await callApi("/manual/pending");
    const r = unwrap(data);
    const list: unknown[] = Array.isArray(r.pending)
      ? (r.pending as unknown[])
      : Array.isArray(data)
        ? (data as unknown[])
        : [];
    const pending = list
      .map(normalizePending)
      .filter((p): p is PendingSignal => p !== null);
    const mock = isMockPayload(data) || pending.some((p) => p.source === "MOCK");
    return { pending, source: mock ? "MOCK" : "api" };
  } catch (err) {
    mockWarn("fetchPending", err);
    return { pending: mockPendingSignals(), source: "MOCK" };
  }
}

/**
 * 同意一笔待确认信号：后端随即按信号参数下单（仍过风控）。
 * 离线时 ok:false，绝不假装已开仓。
 */
export async function approvePending(id: string): Promise<ActionResult> {
  try {
    const data = await callApi(`/manual/pending/${encodeURIComponent(id)}/approve`, {
      method: "POST",
      body: JSON.stringify({}),
    });
    return {
      ok: unwrap(data).ok === true && !isMockPayload(data),
      message: backendMessage(data, unwrap(data).ok ? "已同意并下单" : "同意失败（后端未给出理由）"),
      source: isMockPayload(data) ? "MOCK" : "api",
    };
  } catch (err) {
    return offlineAction("approvePending", err, "同意开仓");
  }
}

/** 拒绝一笔待确认信号：信号作废，不会下单。 */
export async function rejectPending(id: string): Promise<ActionResult> {
  try {
    const data = await callApi(`/manual/pending/${encodeURIComponent(id)}/reject`, {
      method: "POST",
      body: JSON.stringify({}),
    });
    return {
      ok: unwrap(data).ok === true && !isMockPayload(data),
      message: backendMessage(data, unwrap(data).ok ? "已拒绝该信号" : "拒绝失败（后端未给出理由）"),
      source: isMockPayload(data) ? "MOCK" : "api",
    };
  } catch (err) {
    return offlineAction("rejectPending", err, "拒绝信号");
  }
}

// ---------------------------------------------------------------------------
// 内置模拟盘（包 #63）
// ---------------------------------------------------------------------------

function normalizePaperAccount(raw: unknown): PaperAccount {
  const r = unwrap(raw);
  const a =
    r.account && typeof r.account === "object"
      ? (r.account as Record<string, unknown>)
      : r;
  const mock = isMockPayload(raw) || a.mock === true;
  const balance = num(a.balance, 10000);
  return {
    balance,
    equity: num(a.equity, balance),
    margin: num(a.margin),
    free_margin: num(a.free_margin ?? a.freeMargin, num(a.equity, balance) - num(a.margin)),
    currency: typeof a.currency === "string" ? a.currency : "USD",
    realized_pnl: num(a.realized_pnl ?? a.realizedPnl),
    closed_trades:
      a.closed_trades != null || a.closedTrades != null
        ? num(a.closed_trades ?? a.closedTrades)
        : undefined,
    source: mock ? "MOCK" : "api",
    mock,
  };
}

/** 内置模拟盘账户快照。后端不可达时返回 MOCK 演示账户（明确标注）。 */
export async function fetchPaperAccount(): Promise<PaperAccount> {
  try {
    const data = await callApi("/paper/account");
    return normalizePaperAccount(data);
  } catch (err) {
    mockWarn("fetchPaperAccount", err);
    return { ...MOCK_PAPER_ACCOUNT };
  }
}

function normalizePaperPosition(item: unknown): PaperPosition | null {
  if (!item || typeof item !== "object") return null;
  const p = item as Record<string, unknown>;
  const ticket = p.ticket ?? p.id;
  if (ticket == null) return null;
  const actionRaw = String(p.action ?? p.type ?? p.side ?? "").toLowerCase();
  return {
    ticket: num(ticket),
    symbol: typeof p.symbol === "string" ? p.symbol : "XAUUSD",
    action: actionRaw.includes("sell") || actionRaw === "1" || actionRaw === "-1" ? "sell" : "buy",
    lot: num(p.lot ?? p.volume),
    entry_price: num(p.entry_price ?? p.price_open ?? p.open_price),
    current_price:
      p.current_price != null || p.price_current != null
        ? num(p.current_price ?? p.price_current)
        : null,
    sl: p.sl != null && num(p.sl) !== 0 ? num(p.sl) : null,
    tp: p.tp != null && num(p.tp) !== 0 ? num(p.tp) : null,
    profit: num(p.profit ?? p.pnl),
    magic: num(p.magic),
    open_time:
      typeof p.open_time === "string"
        ? p.open_time
        : typeof p.time === "string"
          ? p.time
          : "",
    source: isMockPayload(p) ? "MOCK" : "api",
  };
}

/** 内置模拟盘持仓。后端不可达时返回 MOCK 演示持仓（明确标注）。 */
export async function fetchPaperPositions(): Promise<{ positions: PaperPosition[]; source: DataSource }> {
  try {
    const data = await callApi("/paper/positions");
    const r = unwrap(data);
    const list: unknown[] = Array.isArray(r.positions)
      ? (r.positions as unknown[])
      : Array.isArray(data)
        ? (data as unknown[])
        : [];
    const positions = list
      .map(normalizePaperPosition)
      .filter((p): p is PaperPosition => p !== null);
    const mock = isMockPayload(data) || positions.some((p) => p.source === "MOCK");
    return { positions, source: mock ? "MOCK" : "api" };
  } catch (err) {
    mockWarn("fetchPaperPositions", err);
    return {
      positions: MOCK_PAPER_POSITIONS.map((p) => ({ ...p })),
      source: "MOCK",
    };
  }
}

/**
 * 重置内置模拟盘（余额回到初始值、清空持仓与记录）。
 * 离线时 ok:false，绝不假装已重置。
 */
export async function resetPaper(): Promise<ActionResult> {
  try {
    const data = await callApi("/paper/reset", {
      method: "POST",
      body: JSON.stringify({}),
    });
    return {
      ok: unwrap(data).ok === true && !isMockPayload(data),
      message: backendMessage(data, unwrap(data).ok ? "模拟盘已重置" : "重置失败（后端未给出理由）"),
      source: isMockPayload(data) ? "MOCK" : "api",
    };
  } catch (err) {
    return offlineAction("resetPaper", err, "模拟盘重置");
  }
}
