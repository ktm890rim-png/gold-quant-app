import { refuseRemoteTrading } from './browserPaperOnly';
/**
 * auto.ts — 全自动 AI 交易闭环客户端（包 #68）
 *
 * 对接后端包 #67 的接口（backend/app/api/auto_routes.py，
 * 闭环在 backend/app/core/ai_auto_loop.py）：
 *
 *   GET  {API_BASE}/auto/status              -> 闭环状态 + 计数器
 *   POST {API_BASE}/auto/start               -> 启动闭环，返回状态
 *   POST {API_BASE}/auto/stop                -> 停止闭环，返回状态
 *   GET  {API_BASE}/auto/decisions?limit=100 -> { ok, decisions: AutoDecision[] }
 *
 * 闭环流水线（每根闭合 K 线一轮）：
 *   信号引擎 → 新闻过滤 → AI 研判 → AI 确认门 → 风控 → 执行 → 订单编排管仓
 *
 * 铁律（后端强制执行，本模块只是传话筒）：
 *   - AI 只能「拦截」信号，永远不能绕过风控、不能自己下单；
 *   - 每笔订单必须带硬止损，手数硬上限 0.03；
 *   - 默认在内置模拟盘（paper）上全自动运行；切实盘需要
 *     GOLDQUANT_LIVE=1 环境开关 + 应用内总开关 + 本人确认，三者缺一不可。
 *
 * MOCK 兜底政策（与 api.ts / manual.ts 一致，后端不可达时启用）：
 *   - 读接口返回带 source:"MOCK" 的演示状态 / 演示决策流水，页面亮 MOCK 徽章；
 *   - startAuto / stopAuto 在离线时绝不假装成功：返回的 status 带
 *     source:"MOCK" 且 error 明说「未真正启动 / 未得到后端确认」，
 *     绝不把演示状态冒充成后端真的在跑（与 api.ts 的 startAutoTrader 同一原则）。
 */

import { API_BASE, dataSourceOf, type DataSource } from "./api";

// ---------------------------------------------------------------------------
// 类型
// ---------------------------------------------------------------------------

/** 执行器：paper = 内置模拟盘；live = MT5 实盘网关。 */
export type AutoExecutor = "paper" | "live";

/** AI 确认门模式：off 关闭 / advisory 仅建议 / confirm 确认门（可拦截）。 */
export type AiGateMode = "off" | "advisory" | "confirm";

/** 闭环各阶段的累计计数。 */
export interface AutoCounters {
  /** 信号引擎产出的信号数。 */
  signals: number;
  /** AI 研判次数。 */
  ai_reviews: number;
  /** 新闻过滤拦截数。 */
  news_blocks: number;
  /** AI 确认门拦截数。 */
  ai_blocks: number;
  /** 风控拦截数。 */
  risk_blocks: number;
  /** 已执行开仓数。 */
  executed: number;
  /** 订单编排管仓动作数（分批止盈 / 保本 / 超时平仓等）。 */
  managed: number;
  [extra: string]: unknown;
}

/** 全自动闭环状态（GET /auto/status、POST /auto/start|stop 的返回）。 */
export interface AutoStatus {
  ok: boolean;
  /** 闭环是否正在运行。 */
  running: boolean;
  /** 当前执行器。 */
  executor: AutoExecutor;
  /** 后端 GOLDQUANT_LIVE 环境开关是否打开（实盘三重门之一）。 */
  live_env_enabled: boolean;
  /** 应用内实盘总开关是否打开（实盘三重门之一）。 */
  master_switch: boolean;
  /** 风控熔断是否已触发停机。 */
  halted: boolean;
  /** AI 确认门模式。 */
  ai_gate_mode: AiGateMode;
  symbol: string;
  timeframe: string;
  /** 已启用策略数。 */
  strategies_enabled: number;
  /** 已启用策略 key 列表（后端给出时）。 */
  strategy_keys: string[];
  /** 闭环启动时间 ISO 字符串。 */
  started_at: string | null;
  /** 最近一轮决策时间 ISO 字符串。 */
  last_cycle_at: string | null;
  counters: AutoCounters;
  source: DataSource;
  /** 后端说明（如被降级为模拟盘的原因），逐字展示。 */
  note?: string | null;
  /** 失败 / 未确认说明，逐字展示。 */
  error?: string | null;
}

/** 决策流水的阶段。 */
export type DecisionStage =
  | "signal" // 信号引擎
  | "news" // 新闻过滤
  | "ai" // AI 研判
  | "gate" // AI 确认门
  | "risk" // 风控
  | "execute" // 执行
  | "manage"; // 订单编排管仓

/** 决策结果：pass 放行 / block 拦截 / executed 已执行 / info 记录。 */
export type DecisionOutcome = "pass" | "block" | "executed" | "info";

/** 决策流水一条（GET /auto/decisions）。 */
export interface AutoDecision {
  id: string;
  /** ISO 时间字符串。 */
  ts: string;
  stage: DecisionStage;
  outcome: DecisionOutcome;
  symbol?: string;
  /** 策略注册表 key（信号 / 执行类条目给出时）。 */
  strategy?: string;
  /** "buy" | "sell"（后端给出时）。 */
  direction?: string;
  /** 决策理由（中文），原样展示。 */
  reason: string;
  source: DataSource;
  [extra: string]: unknown;
}

/** 阶段中文名（页面与流水共用）。 */
export const STAGE_LABELS: Record<DecisionStage, string> = {
  signal: "信号",
  news: "新闻",
  ai: "AI研判",
  gate: "确认门",
  risk: "风控",
  execute: "执行",
  manage: "管仓",
};

/** 流水线阶段顺序（管线图与流水共用）。 */
export const PIPELINE_STAGES: DecisionStage[] = [
  "signal",
  "news",
  "ai",
  "gate",
  "risk",
  "execute",
  "manage",
];

/** AI 门模式中文名。 */
export const GATE_MODE_LABELS: Record<AiGateMode, string> = {
  off: "关闭",
  advisory: "仅建议",
  confirm: "确认门",
};

// ---------------------------------------------------------------------------
// MOCK 兜底数据 —— 明确标注，演示专用，绝不冒充后端真的在跑
// ---------------------------------------------------------------------------

const MOCK_COUNTERS: AutoCounters = {
  signals: 14,
  ai_reviews: 11,
  news_blocks: 1,
  ai_blocks: 2,
  risk_blocks: 1,
  executed: 3,
  managed: 5,
};

/** MOCK 状态：演示用的「模拟盘运行中」，页面必须亮 MOCK 徽章。 */
export const MOCK_AUTO_STATUS: AutoStatus = {
  ok: false,
  running: true,
  executor: "paper",
  live_env_enabled: false,
  master_switch: false,
  halted: false,
  ai_gate_mode: "confirm",
  symbol: "XAUUSD",
  timeframe: "M5",
  strategies_enabled: 5,
  strategy_keys: [
    "orb_breakout",
    "ema_atr_trend",
    "bollinger_reversion",
    "session_breakout",
    "atr_trailing",
  ],
  started_at: null,
  last_cycle_at: null,
  counters: { ...MOCK_COUNTERS },
  source: "MOCK",
  note: "[MOCK] 后端未连接时显示的演示状态：闭环在模拟盘上运行（演示）。",
};

/** MOCK 决策流水：时间按调用时刻生成，保证演示时间真实递减。 */
export function mockDecisions(): AutoDecision[] {
  const now = Date.now();
  const iso = (ms: number) => new Date(ms).toISOString();
  interface MockRow {
    stage: DecisionStage;
    outcome: DecisionOutcome;
    symbol: string;
    strategy: string;
    direction: string;
    reason: string;
  }
  const rows: MockRow[] = [
    {
      stage: "manage",
      outcome: "executed",
      symbol: "XAUUSD",
      strategy: "ema_atr_trend",
      direction: "buy",
      reason:
        "[MOCK] 持仓浮盈达到 +1R，订单编排触发保本：止损上移至开仓价 + 缓冲。（演示流水）",
    },
    {
      stage: "execute",
      outcome: "executed",
      symbol: "XAUUSD",
      strategy: "ema_atr_trend",
      direction: "buy",
      reason:
        "[MOCK] 信号通过全部关卡，已在模拟盘开仓 0.01 手，硬止损 2643.35 / 止盈 2662.10。（演示流水）",
    },
    {
      stage: "risk",
      outcome: "pass",
      symbol: "XAUUSD",
      strategy: "ema_atr_trend",
      direction: "buy",
      reason:
        "[MOCK] 风控过检：点差 30 点在上限内、手数 0.01 未超顶、今日亏损未触及 3% 熔断。（演示流水）",
    },
    {
      stage: "gate",
      outcome: "pass",
      symbol: "XAUUSD",
      strategy: "ema_atr_trend",
      direction: "buy",
      reason:
        "[MOCK] AI 确认门放行：AI 判断与信号方向一致（偏多，置信度 0.72），未行使拦截权。（演示流水）",
    },
    {
      stage: "ai",
      outcome: "info",
      symbol: "XAUUSD",
      strategy: "ema_atr_trend",
      direction: "buy",
      reason:
        "[MOCK] AI 研判：趋势偏多，建议 open_paper；风险点为临近前高阻力。（演示流水）",
    },
    {
      stage: "news",
      outcome: "pass",
      symbol: "XAUUSD",
      strategy: "ema_atr_trend",
      direction: "buy",
      reason: "[MOCK] 新闻过滤放行：当前不在高影响事件黑窗内。（演示流水）",
    },
    {
      stage: "signal",
      outcome: "info",
      symbol: "XAUUSD",
      strategy: "ema_atr_trend",
      direction: "buy",
      reason:
        "[MOCK] 信号引擎出信号：EMA 趋势组合投票做多，置信度 0.78，RR 2.0。（演示流水）",
    },
    {
      stage: "gate",
      outcome: "block",
      symbol: "XAUUSD",
      strategy: "bollinger_reversion",
      direction: "sell",
      reason:
        "[MOCK] AI 确认门拦截：AI 判断震荡未确认反转，建议 avoid，本轮信号作废。（演示流水）",
    },
    {
      stage: "news",
      outcome: "block",
      symbol: "XAUUSD",
      strategy: "session_breakout",
      direction: "buy",
      reason:
        "[MOCK] 新闻过滤拦截：CPI 公布前 30 分钟黑窗，暂停开新仓。（演示流水）",
    },
    {
      stage: "risk",
      outcome: "block",
      symbol: "XAUUSD",
      strategy: "orb_breakout",
      direction: "buy",
      reason:
        "[MOCK] 风控拦截：同策略同方向已有持仓（Magic 隔离），跳过重复开仓。（演示流水）",
    },
  ];
  return rows.map((r, i) => ({
    ...r,
    id: `mock-decision-${i + 1}`,
    ts: iso(now - i * 5 * 60 * 1000),
    source: "MOCK" as DataSource,
  }));
}

// ---------------------------------------------------------------------------
// HTTP plumbing（镜像 api.ts / manual.ts：超时 + JSON；仅网络层失败才走
// MOCK 兜底，HTTP 错误状态照常解析后端信封，把理由原样带回页面）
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
    if (!res.ok) {
      const failure = data as Record<string, unknown> | null;
      throw new Error(String(failure?.error ?? failure?.detail ?? failure?.message ?? `HTTP ${res.status} ${res.statusText} for ${path}`));
    }
    return data;
  } finally {
    clearTimeout(timer);
  }
}

function mockWarn(fnName: string, err: unknown): void {
  // eslint-disable-next-line no-console
  console.warn(`[auto] ${fnName}: backend unreachable, using MOCK fallback`, err);
}

// ---------------------------------------------------------------------------
// 响应归一化（后端信封字段名防御式兼容）
// ---------------------------------------------------------------------------

function asRecord(v: unknown): Record<string, unknown> {
  return v !== null && typeof v === "object" && !Array.isArray(v)
    ? (v as Record<string, unknown>)
    : {};
}

function pickStr(rec: Record<string, unknown>, keys: string[]): string | null {
  for (const k of keys) {
    const v = rec[k];
    if (typeof v === "string" && v.trim() !== "") return v;
  }
  return null;
}

function pickNum(rec: Record<string, unknown>, keys: string[]): number {
  for (const k of keys) {
    const v = rec[k];
    if (typeof v === "number" && Number.isFinite(v)) return v;
  }
  return 0;
}

function normalizeGateMode(v: unknown): AiGateMode {
  const s = typeof v === "string" ? v.toLowerCase() : "";
  if (s === "off" || s === "disabled" || s === "none") return "off";
  if (s === "advisory" || s === "advise" || s === "suggest") return "advisory";
  return "confirm";
}

function normalizeCounters(raw: unknown, flat: Record<string, unknown>): AutoCounters {
  const c = asRecord(raw);
  const src = Object.keys(c).length > 0 ? c : flat;
  return {
    signals: pickNum(src, ["signals", "signal_count", "signals_total"]),
    ai_reviews: pickNum(src, ["ai_reviews", "ai_review_count", "ai_judgements", "ai_count"]),
    news_blocks: pickNum(src, ["news_blocks", "news_block_count", "news_blocked"]),
    ai_blocks: pickNum(src, ["ai_blocks", "ai_block_count", "gate_blocks", "ai_blocked"]),
    risk_blocks: pickNum(src, ["risk_blocks", "risk_block_count", "risk_blocked"]),
    executed: pickNum(src, ["executed", "executed_count", "orders_executed", "fills"]),
    managed: pickNum(src, ["managed", "manage_actions", "managed_count", "orchestrator_actions"]),
  };
}

function toAutoStatus(data: unknown, source: DataSource): AutoStatus {
  const root = asRecord(data);
  const inner = asRecord(root.status ?? root.data ?? root);
  const rec = Object.keys(inner).length > 0 ? inner : root;
  const executorRaw =
    pickStr(rec, ["executor", "executor_kind", "account_kind"]) ??
    pickStr(rec, ["mode"]);
  const countersRaw = rec.counters ?? rec.stats ?? rec.counts;
  const keysRaw = rec.strategy_keys ?? rec.enabled_strategies ?? rec.strategies;
  const keys = Array.isArray(keysRaw)
    ? keysRaw.filter((k): k is string => typeof k === "string")
    : [];
  return {
    ok: (rec.ok ?? root.ok) === true && source !== "MOCK",
    running: Boolean(rec.running ?? rec.is_running ?? rec.active),
    executor: executorRaw === "live" ? "live" : "paper",
    live_env_enabled: Boolean(rec.live_env_enabled ?? rec.live_env_gate),
    master_switch: Boolean(rec.master_switch ?? rec.master_live_enabled),
    halted: Boolean(rec.halted ?? rec.risk_halted),
    ai_gate_mode: normalizeGateMode(
      rec.ai_gate_mode ?? rec.gate_mode ?? rec.ai_gate,
    ),
    symbol: pickStr(rec, ["symbol"]) ?? "XAUUSD",
    timeframe: pickStr(rec, ["timeframe", "tf"]) ?? "M5",
    strategies_enabled:
      pickNum(rec, ["strategies_enabled", "enabled_count"]) || keys.length,
    strategy_keys: keys,
    started_at: pickStr(rec, ["started_at", "start_time"]),
    last_cycle_at: pickStr(rec, ["last_cycle_at", "last_cycle", "updated_at"]),
    counters: normalizeCounters(countersRaw, rec),
    source,
    note: pickStr(rec, ["note", "message"]) ?? pickStr(root, ["note", "message"]),
    error: pickStr(rec, ["error"]) ?? pickStr(root, ["error"]),
  };
}

function normalizeStage(v: unknown): DecisionStage {
  const s = typeof v === "string" ? v.toLowerCase() : "";
  if (s.startsWith("signal")) return "signal";
  if (s.startsWith("news")) return "news";
  if (s === "gate" || s.startsWith("confirm") || s.includes("确认")) return "gate";
  if (s.startsWith("ai")) return "ai";
  if (s.startsWith("risk")) return "risk";
  if (s.startsWith("exec") || s.startsWith("order") || s.startsWith("fill")) return "execute";
  if (s.startsWith("manage") || s.startsWith("orchestr")) return "manage";
  return "signal";
}

function normalizeOutcome(v: unknown): DecisionOutcome {
  const s = typeof v === "string" ? v.toLowerCase() : "";
  if (s === "block" || s === "blocked" || s === "reject" || s === "rejected" || s === "denied" || s === "veto")
    return "block";
  if (s === "executed" || s === "filled" || s === "done" || s === "applied")
    return "executed";
  if (s === "pass" || s === "passed" || s === "allow" || s === "allowed" || s === "ok")
    return "pass";
  return "info";
}

function toDecision(raw: unknown, idx: number, source: DataSource): AutoDecision {
  const rec = asRecord(raw);
  return {
    ...rec,
    id: pickStr(rec, ["id", "decision_id"]) ?? `decision-${idx}`,
    ts:
      pickStr(rec, ["ts", "time", "created_at", "timestamp"]) ??
      new Date().toISOString(),
    stage: normalizeStage(rec.stage ?? rec.step ?? rec.phase),
    outcome: normalizeOutcome(rec.outcome ?? rec.result ?? rec.status),
    symbol: pickStr(rec, ["symbol"]) ?? undefined,
    strategy: pickStr(rec, ["strategy", "strategy_key"]) ?? undefined,
    direction: pickStr(rec, ["direction", "action", "side"]) ?? undefined,
    reason:
      pickStr(rec, ["reason", "message", "detail", "note"]) ?? "（无说明）",
    source,
  };
}

// ---------------------------------------------------------------------------
// 接口函数
// ---------------------------------------------------------------------------

/** 拉取全自动闭环状态。后端不可达时返回明确标注的 MOCK 演示状态。 */
export async function fetchAutoStatus(): Promise<AutoStatus> {
  try {
    const data = await callApi("/auto/status");
    if (data === null || typeof data !== "object") {
      throw new Error("malformed /auto/status response");
    }
    return toAutoStatus(data, dataSourceOf(data));
  } catch (err) {
    mockWarn("fetchAutoStatus", err);
    return { ...MOCK_AUTO_STATUS, counters: { ...MOCK_COUNTERS } };
  }
}

/**
 * 启动全自动闭环。离线时绝不假装已启动：返回 source:"MOCK" 且
 * error 明说未真正启动，running 保持 false。
 */
export async function startAuto(): Promise<AutoStatus> {
  try {
    const data = await callApi("/auto/start", {
      method: "POST",
      body: JSON.stringify({}),
    });
    if (data === null || typeof data !== "object") {
      throw new Error("malformed /auto/start response");
    }
    return toAutoStatus(data, dataSourceOf(data));
  } catch (err) {
    mockWarn("startAuto", err);
    return {
      ...MOCK_AUTO_STATUS,
      ok: false,
      running: false,
      counters: { ...MOCK_COUNTERS },
      error:
        "MOCK/离线：后端不可达，全自动闭环未真正启动。请检查后端服务后再点启动。",
    };
  }
}

/**
 * 停止全自动闭环。离线时不假装已确认停止：返回 source:"MOCK" 且
 * error 明说未得到后端确认。
 */
export async function stopAuto(): Promise<AutoStatus> {
  try {
    const data = await callApi("/auto/stop", {
      method: "POST",
      body: JSON.stringify({}),
    });
    if (data === null || typeof data !== "object") {
      throw new Error("malformed /auto/stop response");
    }
    return toAutoStatus(data, dataSourceOf(data));
  } catch (err) {
    mockWarn("stopAuto", err);
    return {
      ...MOCK_AUTO_STATUS,
      ok: false,
      running: false,
      counters: { ...MOCK_COUNTERS },
      error:
        "MOCK/离线：后端不可达，停止指令未得到后端确认！如闭环正在后端运行，请恢复连接后再确认状态。",
    };
  }
}

/** 拉取决策流水（最新在前）。后端不可达时返回 MOCK 演示流水。 */
export async function fetchDecisions(limit = 100): Promise<AutoDecision[]> {
  try {
    const data = await callApi(`/auto/decisions?limit=${encodeURIComponent(String(limit))}`);
    const root = asRecord(data);
    const list = Array.isArray(data)
      ? data
      : (root.decisions ?? root.feed ?? root.items ?? root.records);
    if (!Array.isArray(list)) {
      throw new Error("malformed /auto/decisions response");
    }
    return list.map((d, i) => toDecision(d, i, dataSourceOf(data)));
  } catch (err) {
    mockWarn("fetchDecisions", err);
    return mockDecisions();
  }
}
