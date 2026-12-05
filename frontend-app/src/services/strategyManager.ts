/**
 * strategyManager.ts — 策略总管智能体客户端（包 #76）
 *
 * 对接后端包 #75 的接口（backend/app/ai/strategy_manager.py +
 * backend/app/api/strategy_manager_routes.py）：
 *
 *   GET  {API_BASE}/strategy-manager/status          -> 全部策略成绩单 +
 *        生命周期状态 + 建议清单 + 纸交易自动暂停记录
 *   POST {API_BASE}/strategy-manager/review          -> 立即巡检一轮，
 *        返回本轮新产生的建议 / 自动暂停动作
 *   GET  {API_BASE}/strategy-manager/recommendations -> 只拉建议清单
 *   POST {API_BASE}/strategy-manager/set-state       -> 人工设置某策略的
 *        生命周期状态 { key, state }（最终决定权在用户）
 *
 * 策略总管的权力边界（后端强制，本模块只是传话筒）：
 *   - 软信号（衰减、样本不足、风格漂移…）只出「建议」，采纳与否由用户决定；
 *   - 只有纸交易里硬规则触发（回撤 / PF 跌破红线）才允许自动暂停，
 *     且每次自动暂停都必须留审计 + 出现在状态里的 auto_paused 记录中；
 *   - 上线新策略 / 退役策略的最终决定权永远在用户，本页的人工状态
 *     按钮就是行使这个决定权的入口。
 *
 * MOCK 兜底政策（与 api.ts / auto.ts 一致，后端不可达时启用）：
 *   - 读接口返回带 source:"MOCK" 的演示成绩单 / 演示建议，页面亮 MOCK 徽章；
 *   - setStrategyState 在离线时绝不假装已写入后端：返回 source:"MOCK"、
 *     ok:false，页面只做本地预览并明示「未写入后端」。
 */

import { API_BASE, dataSourceOf, type DataSource } from "./api";

// ---------------------------------------------------------------------------
// 类型
// ---------------------------------------------------------------------------

/** 策略生命周期状态：active 启用 / observe 观察 / paused 暂停 / retired 退役。 */
export type LifecycleState = "active" | "observe" | "paused" | "retired";

/** 生命周期状态中文名（面板徽章与按钮共用）。 */
export const LIFECYCLE_LABELS: Record<LifecycleState, string> = {
  active: "启用",
  observe: "观察",
  paused: "暂停",
  retired: "退役",
};

/** 全部生命周期状态（人工切换按钮顺序）。 */
export const LIFECYCLE_STATES: LifecycleState[] = [
  "active",
  "observe",
  "paused",
  "retired",
];

/** 单个策略的成绩单（策略总管按 Magic 记账）。 */
export interface StrategyScorecard {
  /** 注册表 key，如 "ema_atr_trend"。 */
  key: string;
  /** MT5 Magic 号（策略身份，成绩按此归集）。 */
  magic: number;
  /** 策略名。 */
  name: string;
  /** 累计成交笔数。 */
  trades: number;
  /** 胜率 %。 */
  win_rate_pct: number;
  /** 盈利因子（总盈利 / 总亏损）。 */
  profit_factor: number;
  /** 累计净盈亏（账户货币）。 */
  net_pnl: number;
  /** 最大回撤 %。 */
  max_drawdown_pct: number;
  /** 近期窗口的 PF（与全程 PF 对比看衰减）。 */
  recent_pf: number;
  /** 近期表现显著衰减标记。 */
  decay_flag: boolean;
  /** 最近一笔成交时间 ISO 字符串；从未成交为 null。 */
  last_trade_at: string | null;
  /** 当前生命周期状态。 */
  state: LifecycleState;
  source: DataSource;
  [extra: string]: unknown;
}

/** 建议严重度：info 提示 / warning 警告 / critical 严重。 */
export type RecommendationSeverity = "info" | "warning" | "critical";

/** 策略总管的一条建议（只是建议，采纳与否由用户决定）。 */
export interface Recommendation {
  /** 目标策略 key。 */
  key: string;
  /** 建议动作（中文短语，如「转观察」「建议暂停」「保持启用」）。 */
  action: string;
  /** 建议理由（中文，引用成绩单数字），原样展示。 */
  reason: string;
  severity: RecommendationSeverity;
  source: DataSource;
  [extra: string]: unknown;
}

/** 纸交易里被策略总管按硬规则自动暂停的一条记录。 */
export interface AutoPauseNotice {
  key: string;
  name: string;
  /** 自动暂停原因（中文，含触发的硬规则与数字），原样展示。 */
  reason: string;
  /** 暂停时间 ISO 字符串。 */
  paused_at: string | null;
  source: DataSource;
  [extra: string]: unknown;
}

/** 策略总管状态总览（GET /strategy-manager/status）。 */
export interface StrategyManagerStatus {
  ok: boolean;
  scorecards: StrategyScorecard[];
  recommendations: Recommendation[];
  auto_paused: AutoPauseNotice[];
  /** 最近一轮巡检时间 ISO 字符串。 */
  last_review_at: string | null;
  /** 总管说明（后端原文），逐字展示。 */
  note?: string | null;
  source: DataSource;
  error?: string | null;
}

/** 立即巡检结果（POST /strategy-manager/review）。 */
export interface ReviewResult {
  ok: boolean;
  /** 本轮巡检说明（后端原文）。 */
  message: string;
  /** 本轮新产生的建议。 */
  recommendations: Recommendation[];
  /** 本轮新发生的自动暂停。 */
  auto_paused: AutoPauseNotice[];
  source: DataSource;
}

/** 人工设置生命周期状态的结果（POST /strategy-manager/set-state）。 */
export interface SetStateResult {
  ok: boolean;
  key: string;
  /** 后端确认后的状态；离线时为请求的目标状态（仅本地预览）。 */
  state: LifecycleState;
  source: DataSource;
  /** 说明 / 未确认原因（后端原文），逐字展示。 */
  message: string;
}

// ---------------------------------------------------------------------------
// MOCK 兜底数据 —— 明确标注，演示专用。
// 数字取自本项目全量回测报告（XAUUSD M5，35,756 根，2026-05-24 至
// 2026-11-23）的量级，仅作离线演示，页面必须亮 MOCK 徽章。
// ---------------------------------------------------------------------------

export const MOCK_SCORECARDS: StrategyScorecard[] = [
  {
    key: "ema_atr_trend",
    magic: 51002,
    name: "EMA ATR Trend",
    trades: 597,
    win_rate_pct: 40.54,
    profit_factor: 0.99,
    net_pnl: -45.35,
    max_drawdown_pct: 3.3,
    recent_pf: 1.12,
    decay_flag: false,
    last_trade_at: null,
    state: "active",
    source: "MOCK",
  },
  {
    key: "bollinger_reversion",
    magic: 51003,
    name: "Bollinger Mean Reversion",
    trades: 675,
    win_rate_pct: 41.48,
    profit_factor: 0.91,
    net_pnl: -334.02,
    max_drawdown_pct: 4.04,
    recent_pf: 0.58,
    decay_flag: true,
    last_trade_at: null,
    state: "observe",
    source: "MOCK",
  },
  {
    key: "session_breakout",
    magic: 51004,
    name: "Session Breakout",
    trades: 118,
    win_rate_pct: 35.59,
    profit_factor: 0.9,
    net_pnl: -70.04,
    max_drawdown_pct: 1.43,
    recent_pf: 0.88,
    decay_flag: false,
    last_trade_at: null,
    state: "observe",
    source: "MOCK",
  },
  {
    key: "orb_breakout",
    magic: 51001,
    name: "ORB Breakout",
    trades: 0,
    win_rate_pct: 0,
    profit_factor: 0,
    net_pnl: 0,
    max_drawdown_pct: 0,
    recent_pf: 0,
    decay_flag: false,
    last_trade_at: null,
    state: "observe",
    source: "MOCK",
  },
  {
    key: "atr_trailing",
    magic: 51005,
    name: "ATR Trailing Stop",
    trades: 0,
    win_rate_pct: 0,
    profit_factor: 0,
    net_pnl: 0,
    max_drawdown_pct: 0,
    recent_pf: 0,
    decay_flag: false,
    last_trade_at: null,
    state: "active",
    source: "MOCK",
  },
];

/** MOCK 建议：理由逐条引用上面的 MOCK 成绩单数字。 */
export const MOCK_RECOMMENDATIONS: Recommendation[] = [
  {
    key: "bollinger_reversion",
    action: "转观察并复查参数",
    reason:
      "[MOCK] 布林回归近期 PF 只有 0.58，明显低于全程 PF 0.91，已触发衰减标记；全程净盈亏 -334.02、最大回撤 4.04%。建议先转观察，复查 bb_std 与 RSI 过滤参数后再决定是否恢复启用。（演示建议）",
    severity: "warning",
    source: "MOCK",
  },
  {
    key: "ema_atr_trend",
    action: "保持启用",
    reason:
      "[MOCK] EMA 趋势全程 PF 0.99 接近打平，但近期 PF 回升到 1.12，597 笔样本量充足、最大回撤 3.30% 在红线内，是当前最健康的一个。建议保持启用，继续在模拟盘积累样本。（演示建议）",
    severity: "info",
    source: "MOCK",
  },
  {
    key: "orb_breakout",
    action: "保持观察，先查时段对齐",
    reason:
      "[MOCK] ORB 在全量回测里 0 笔成交，没有样本就没法评估有效性。建议保持观察，先排查时段对齐（数据 UTC 与策略时段）问题，出样本后再议。（演示建议）",
    severity: "warning",
    source: "MOCK",
  },
  {
    key: "session_breakout",
    action: "继续观察",
    reason:
      "[MOCK] 时段突破 118 笔、PF 0.90、净盈亏 -70.04，但最大回撤只有 1.43%，风险不高。建议继续观察，等样本过 200 笔再评估。（演示建议）",
    severity: "info",
    source: "MOCK",
  },
  {
    key: "atr_trailing",
    action: "保持启用（组件）",
    reason:
      "[MOCK] ATR 移动止损是持仓管理组件，本身不独立开仓，成绩单笔数为 0 属正常。建议保持启用，继续为其它策略的持仓做移动止损管理。（演示建议）",
    severity: "info",
    source: "MOCK",
  },
];

/** MOCK 自动暂停记录：演示硬规则触发的样子（当前为空）。 */
export const MOCK_AUTO_PAUSED: AutoPauseNotice[] = [];

export const MOCK_MANAGER_STATUS: StrategyManagerStatus = {
  ok: false,
  scorecards: MOCK_SCORECARDS,
  recommendations: MOCK_RECOMMENDATIONS,
  auto_paused: MOCK_AUTO_PAUSED,
  last_review_at: null,
  note: "[MOCK] 后端未连接时显示的演示成绩单：数字取自全量回测报告量级，仅作离线演示。",
  source: "MOCK",
};

// ---------------------------------------------------------------------------
// HTTP plumbing（镜像 auto.ts：超时 + JSON；仅网络层失败才走 MOCK 兜底，
// HTTP 错误状态照常解析后端信封，把理由原样带回页面）
// ---------------------------------------------------------------------------

const REQUEST_TIMEOUT_MS = 15000;

async function callApi(path: string, init?: RequestInit): Promise<unknown> {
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
  console.warn(
    `[strategyManager] ${fnName}: backend unreachable, using MOCK fallback`,
    err,
  );
}

// ---------------------------------------------------------------------------
// 响应归一化（后端信封字段名防御式兼容）
// ---------------------------------------------------------------------------

function asRecord(v: unknown): Record<string, unknown> {
  return v !== null && typeof v === "object" && !Array.isArray(v)
    ? (v as Record<string, unknown>)
    : {};
}

function pickStr(
  rec: Record<string, unknown>,
  keys: string[],
): string | null {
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
    if (typeof v === "string" && v.trim() !== "" && Number.isFinite(Number(v))) {
      return Number(v);
    }
  }
  return 0;
}

function normalizeState(v: unknown): LifecycleState {
  const s = typeof v === "string" ? v.toLowerCase() : "";
  if (s === "active" || s === "enabled" || s === "on" || s === "running")
    return "active";
  if (s === "paused" || s === "pause" || s === "stopped" || s === "halted")
    return "paused";
  if (s === "retired" || s === "retire" || s === "disabled" || s === "off")
    return "retired";
  return "observe";
}

function normalizeSeverity(v: unknown): RecommendationSeverity {
  const s = typeof v === "string" ? v.toLowerCase() : "";
  if (s === "critical" || s === "high" || s === "severe" || s === "error")
    return "critical";
  if (s === "warning" || s === "warn" || s === "medium") return "warning";
  return "info";
}

function toScorecard(raw: unknown, source: DataSource): StrategyScorecard {
  const rec = asRecord(raw);
  return {
    ...rec,
    key: pickStr(rec, ["key", "strategy", "strategy_key"]) ?? "",
    magic: pickNum(rec, ["magic", "magic_number"]),
    name: pickStr(rec, ["name", "strategy_name"]) ?? "",
    trades: pickNum(rec, ["trades", "trade_count", "total_trades"]),
    win_rate_pct: pickNum(rec, ["win_rate_pct", "win_rate", "winrate_pct"]),
    profit_factor: pickNum(rec, ["profit_factor", "pf"]),
    net_pnl: pickNum(rec, ["net_pnl", "pnl", "net_profit"]),
    max_drawdown_pct: pickNum(rec, [
      "max_drawdown_pct",
      "max_dd_pct",
      "max_drawdown",
    ]),
    recent_pf: pickNum(rec, ["recent_pf", "recent_profit_factor"]),
    decay_flag: Boolean(rec.decay_flag ?? rec.decaying ?? rec.decay),
    last_trade_at: pickStr(rec, ["last_trade_at", "last_trade", "last_at"]),
    state: normalizeState(rec.state ?? rec.lifecycle ?? rec.lifecycle_state),
    source,
  };
}

function toRecommendation(raw: unknown, source: DataSource): Recommendation {
  const rec = asRecord(raw);
  return {
    ...rec,
    key: pickStr(rec, ["key", "strategy", "strategy_key"]) ?? "",
    action: pickStr(rec, ["action", "suggestion", "title"]) ?? "建议",
    reason: pickStr(rec, ["reason", "detail", "message", "note"]) ?? "（无说明）",
    severity: normalizeSeverity(rec.severity ?? rec.level),
    source,
  };
}

function toAutoPause(raw: unknown, source: DataSource): AutoPauseNotice {
  const rec = asRecord(raw);
  return {
    ...rec,
    key: pickStr(rec, ["key", "strategy", "strategy_key"]) ?? "",
    name: pickStr(rec, ["name", "strategy_name"]) ?? "",
    reason: pickStr(rec, ["reason", "detail", "message"]) ?? "（无说明）",
    paused_at: pickStr(rec, ["paused_at", "at", "ts", "time"]),
    source,
  };
}

function pickList(
  root: Record<string, unknown>,
  keys: string[],
): unknown[] | null {
  for (const k of keys) {
    if (Array.isArray(root[k])) return root[k] as unknown[];
  }
  return null;
}

function toStatus(data: unknown, source: DataSource): StrategyManagerStatus {
  const root = asRecord(data);
  const inner = asRecord(root.status ?? root.data ?? root);
  const rec = Object.keys(inner).length > 0 ? inner : root;
  const cardsRaw =
    pickList(rec, ["scorecards", "strategies", "cards", "score_cards"]) ??
    pickList(root, ["scorecards", "strategies", "cards", "score_cards"]);
  const recsRaw =
    pickList(rec, ["recommendations", "advice", "suggestions"]) ??
    pickList(root, ["recommendations", "advice", "suggestions"]);
  const pausedRaw =
    pickList(rec, ["auto_paused", "auto_paused_strategies", "auto_pauses"]) ??
    pickList(root, ["auto_paused", "auto_paused_strategies", "auto_pauses"]);
  return {
    ok: (rec.ok ?? root.ok) === true && source !== "MOCK",
    scorecards: (cardsRaw ?? []).map((c) => toScorecard(c, source)),
    recommendations: (recsRaw ?? []).map((r) => toRecommendation(r, source)),
    auto_paused: (pausedRaw ?? []).map((p) => toAutoPause(p, source)),
    last_review_at: pickStr(rec, [
      "last_review_at",
      "last_review",
      "reviewed_at",
    ]),
    note: pickStr(rec, ["note", "message"]) ?? pickStr(root, ["note", "message"]),
    error: pickStr(rec, ["error"]) ?? pickStr(root, ["error"]),
    source,
  };
}

// ---------------------------------------------------------------------------
// 接口函数
// ---------------------------------------------------------------------------

/** 拉取策略总管状态（成绩单 + 建议 + 自动暂停记录）。离线返回 MOCK。 */
export async function fetchStrategyManagerStatus(): Promise<StrategyManagerStatus> {
  try {
    const data = await callApi("/strategy-manager/status");
    if (data === null || typeof data !== "object") {
      throw new Error("malformed /strategy-manager/status response");
    }
    return toStatus(data, dataSourceOf(data));
  } catch (err) {
    mockWarn("fetchStrategyManagerStatus", err);
    return {
      ...MOCK_MANAGER_STATUS,
      scorecards: MOCK_SCORECARDS.map((c) => ({ ...c })),
      recommendations: MOCK_RECOMMENDATIONS.map((r) => ({ ...r })),
      auto_paused: [],
    };
  }
}

/** 只拉建议清单。离线返回 MOCK 建议。 */
export async function fetchRecommendations(): Promise<{
  recommendations: Recommendation[];
  source: DataSource;
}> {
  try {
    const data = await callApi("/strategy-manager/recommendations");
    const root = asRecord(data);
    const list =
      pickList(root, ["recommendations", "advice", "suggestions"]) ??
      (Array.isArray(data) ? (data as unknown[]) : null);
    if (list === null) {
      throw new Error("malformed /strategy-manager/recommendations response");
    }
    return {
      recommendations: list.map((r) => toRecommendation(r, dataSourceOf(data))),
      source: dataSourceOf(data),
    };
  } catch (err) {
    mockWarn("fetchRecommendations", err);
    return {
      recommendations: MOCK_RECOMMENDATIONS.map((r) => ({ ...r })),
      source: "MOCK",
    };
  }
}

/**
 * 立即巡检一轮。后端不可达时绝不假装巡检过：ok:false 并明说
 * 未真正执行（成绩单与建议保持原样，页面会继续显示旧数据 + MOCK 徽章）。
 */
export async function runStrategyReview(): Promise<ReviewResult> {
  try {
    const data = await callApi("/strategy-manager/review", {
      method: "POST",
      body: JSON.stringify({}),
    });
    if (data === null || typeof data !== "object") {
      throw new Error("malformed /strategy-manager/review response");
    }
    const root = asRecord(data);
    const inner = asRecord(root.review ?? root.data ?? root);
    const rec = Object.keys(inner).length > 0 ? inner : root;
    const recsRaw =
      pickList(rec, ["recommendations", "new_recommendations", "advice"]) ??
      pickList(root, ["recommendations", "new_recommendations", "advice"]);
    const pausedRaw =
      pickList(rec, ["auto_paused", "new_auto_paused", "auto_pauses"]) ??
      pickList(root, ["auto_paused", "new_auto_paused", "auto_pauses"]);
    return {
      ok: (rec.ok ?? root.ok) === true && dataSourceOf(data) !== "MOCK",
      message:
        pickStr(rec, ["message", "note", "summary"]) ??
        pickStr(root, ["message", "note", "summary"]) ??
        ((rec.ok ?? root.ok) === true ? "巡检完成。" : "巡检未得到后端确认。"),
      recommendations: (recsRaw ?? []).map((r) => toRecommendation(r, dataSourceOf(data))),
      auto_paused: (pausedRaw ?? []).map((p) => toAutoPause(p, dataSourceOf(data))),
      source: dataSourceOf(data),
    };
  } catch (err) {
    mockWarn("runStrategyReview", err);
    return {
      ok: false,
      message:
        "MOCK/离线：后端不可达，本次巡检未真正执行。恢复连接后再点「立即巡检」。",
      recommendations: [],
      auto_paused: [],
      source: "MOCK",
    };
  }
}

/**
 * 人工设置某策略的生命周期状态（最终决定权在用户）。
 * 离线时绝不假装已写入：返回 source:"MOCK"、ok:false，页面只做
 * 本地预览并明示未写入后端。
 */
export async function setStrategyState(
  key: string,
  state: LifecycleState,
): Promise<SetStateResult> {
  try {
    const data = await callApi("/strategy-manager/set-state", {
      method: "POST",
      body: JSON.stringify({ key, state }),
    });
    if (data === null || typeof data !== "object") {
      throw new Error("malformed /strategy-manager/set-state response");
    }
    const root = asRecord(data);
    const inner = asRecord(root.result ?? root.data ?? root);
    const rec = Object.keys(inner).length > 0 ? inner : root;
    return {
      ok: (rec.ok ?? root.ok) === true && dataSourceOf(data) !== "MOCK",
      key: pickStr(rec, ["key", "strategy", "strategy_key"]) ?? key,
      state: normalizeState(rec.state ?? rec.lifecycle ?? state),
      source: dataSourceOf(data),
      message:
        pickStr(rec, ["message", "note", "reason", "error"]) ??
        pickStr(root, ["message", "note", "reason", "error"]) ??
        ((rec.ok ?? root.ok) === true ? "状态已更新。" : "状态更新未得到后端确认。"),
    };
  } catch (err) {
    mockWarn("setStrategyState", err);
    return {
      ok: false,
      key,
      state,
      source: "MOCK",
      message:
        "MOCK/离线：后端不可达，状态未写入后端，当前只是本地预览。恢复连接后请重新设置。",
    };
  }
}
