/**
 * ai.ts — AI 分析服务客户端（包 #56，配合后端包 #53-55 的 api/ai_routes.py）。
 *
 * 页面只经本模块访问 AI 接口，绝不直连任何 AI 供应商：
 * App → 后端 → Codex（真实 Codex CLI / 星驰）/ Grok（xAI API）/
 * Muse·兼容端点（可配置）。API Key 只存在于后端环境变量里，
 * 前端不持有、不发送任何 AI 凭证。
 *
 * 接口契约（后端 ai_routes.py）：
 *   GET  {API_BASE}/ai/providers            -> { ok, providers: AiProviderStatus[] }
 *   POST {API_BASE}/ai/analyze {symbol, timeframe} -> { ok, analysis: AiAnalysis }
 *   GET  {API_BASE}/ai/analyses?symbol=&limit=     -> { ok, analyses: AiAnalysis[] }
 *   GET  {API_BASE}/ai/gate                 -> { ok, mode: AiGateMode }
 *   POST {API_BASE}/ai/gate {mode}          -> { ok, mode: AiGateMode }
 *
 * AI 门（gate）三种模式：
 *   "off"          关闭：AI 分析不参与交易流程，只在面板里看。
 *   "advisory"     仅建议：AI 判断展示给人看，不拦截任何订单。
 *   "confirm_gate" 确认门：策略信号与 AI 判断明显矛盾时拦下这一单；
 *                  但 AI 永远不能自己下单——下单只来自策略信号，
 *                  且仍必须过风控（硬止损 / 手数上限 / 熔断）。
 *
 * MOCK 兜底政策（与 services/api.ts 一致）：
 *   后端不可达时返回明确标注 source:"MOCK" 的演示数据，页面显示
 *   MOCK 徽章。setAiGate 在离线时绝不假装设置成功：返回的 state
 *   带 source:"MOCK" 与 note 说明「未得到后端确认」。
 *
 * 延迟说明：真实 Codex 分析一次可达几十秒量级，故 /ai/analyze 的
 * 超时单独放宽到 120s，其余接口 15s。
 */

import { API_BASE, dataSourceOf, type Bar, type DataSource } from "./api";

export type { DataSource };

// ---------------------------------------------------------------------------
// 类型
// ---------------------------------------------------------------------------

/** 一个 AI 供应商的可用状态（后端 providers.py 的状态快照）。 */
export interface AiProviderStatus {
  /** 供应商键："codex" | "grok" | "claude"（兼容端点）等。 */
  name: string;
  /** 当前配置的模型名；未配置时为空串或 "—"。 */
  model: string;
  /** 是否可用（已配置且后端自检通过）。 */
  available: boolean;
  /** 不可用原因（中文），如「未配置 XAI_API_KEY」。可用时可缺省。 */
  reason?: string;
}

/**
 * 一条结构化 AI 分析（后端 analyst.py 的输出形状）。
 * 这是「分析与建议」，不是订单：任何字段都不能直接触发下单。
 */
export interface AiAnalysis {
  /** 供应商键："codex" | "grok" | "claude" … */
  provider: string;
  /** 实际出判断的模型名。 */
  model: string;
  /** 品种，如 "XAUUSD" / "EURUSD"。 */
  symbol: string;
  /** 周期，如 "M5" / "H1"。 */
  timeframe: string;
  /**
   * 趋势判断。后端常用值："long" | "short" | "range"；
   * 也兼容 "bullish" | "bearish" | "sideways" | "up" | "down" 等别名，
   * 页面用 TREND_LABELS 归一化显示，未知值原样显示。
   */
  trend: string;
  /** 置信度 0..1（后端若给 0..100，本模块归一化时除以 100）。 */
  confidence: number;
  /**
   * 对当前策略信号的表态。后端常用值：
   * "support"（支持）| "oppose"（反对）| "neutral"（中立）|
   * "no_signal"（当前无策略信号可表态）。未知值原样显示。
   */
  verdict: string;
  /** 风险点列表（中文短句）。 */
  risks: string[];
  /** 建议（中文一句话，如「等回踩再入场」「止损别贴太近」）。 */
  suggestion: string;
  /** 给出该判断的理由（中文）。 */
  reason: string;
  /** 本次分析耗时（毫秒）。 */
  latency_ms: number;
  /** ISO 时间字符串。 */
  created_at: string;
  /** 数据来源标记：真实后端 "api" / 离线兜底 "MOCK"。 */
  source?: DataSource;
  /** true 表示这条是 MOCK 演示分析。 */
  mock?: boolean;
}

/** AI 门模式。 */
export type AiGateMode = "off" | "advisory" | "confirm_gate";

/** AI 门模式的中文标签（页面直接用）。 */
export const AI_GATE_LABELS: Record<AiGateMode, string> = {
  off: "关闭",
  advisory: "仅建议",
  confirm_gate: "确认门",
};

/** AI 门当前状态。 */
export interface AiGateState {
  mode: AiGateMode;
  /** "api" 为后端确认值；"MOCK" 表示离线兜底、未得到后端确认。 */
  source: DataSource;
  /** 后端回执的更新时间（ISO），可缺省。 */
  updated_at?: string | null;
  /** 附加说明（如离线时「设置未得到后端确认」）。 */
  note?: string | null;
}

/** fetchAiProviders 的返回包。 */
export interface AiProvidersResult {
  providers: AiProviderStatus[];
  source: DataSource;
}

/** fetchLatestAnalyses 的返回包。 */
export interface AiAnalysesResult {
  analyses: AiAnalysis[];
  source: DataSource;
}

/** requestAnalysis 的返回包。 */
export interface AiAnalyzeResult {
  /** 分析结果；真实失败且无兜底意义时为 null（MOCK 时为演示分析）。 */
  analysis: AiAnalysis | null;
  source: DataSource;
  /** 失败 / 兜底原因说明。 */
  error?: string;
}

// ---------------------------------------------------------------------------
// 趋势 / 表态显示映射（页面共用）
// ---------------------------------------------------------------------------

/** 趋势值 → 中文标签。 */
export const TREND_LABELS: Record<string, string> = {
  long: "偏多",
  bullish: "偏多",
  up: "偏多",
  buy: "偏多",
  short: "偏空",
  bearish: "偏空",
  down: "偏空",
  sell: "偏空",
  range: "震荡",
  sideways: "震荡",
  neutral: "震荡/中性",
  unknown: "不明确",
};

/** 表态值 → 中文标签。 */
export const VERDICT_LABELS: Record<string, string> = {
  support: "支持开单",
  agree: "支持开单",
  oppose: "反对开单",
  veto: "反对开单",
  against: "反对开单",
  neutral: "中立",
  no_signal: "暂无信号可表态",
  none: "暂无信号可表态",
};

// ---------------------------------------------------------------------------
// MOCK 兜底数据 — 明确标注，演示专用，绝不是真实 AI 判断
// ---------------------------------------------------------------------------

/** MOCK 供应商状态：codex / grok 演示可用，Muse 兼容端点未配置。 */
export const MOCK_AI_PROVIDERS: AiProviderStatus[] = [
  {
    name: "codex",
    model: "gpt-6.1-sol",
    available: true,
  },
  {
    name: "grok",
    model: "grok-4",
    available: true,
  },
  {
    name: "claude",
    model: "—",
    available: false,
    reason: "[MOCK] 未配置兼容端点（后端未连接时显示的演示状态）",
  },
];

/** 供应商键 → 展示名。 */
export const AI_PROVIDER_LABELS: Record<string, string> = {
  codex: "Codex",
  grok: "Grok",
  claude: "Muse · 兼容端点",
};

/** 生成一条 MOCK 分析（按品种套用演示文案，理由全中文且带 [MOCK] 标记）。 */
export function mockAnalysis(
  provider: string,
  symbol: string,
  timeframe = "M5",
): AiAnalysis {
  const isGold = symbol.toUpperCase() === "XAUUSD";
  const base: AiAnalysis = {
    provider,
    model:
      MOCK_AI_PROVIDERS.find((p) => p.name === provider)?.model ?? "mock-model",
    symbol,
    timeframe,
    trend: "range",
    confidence: 0.52,
    verdict: "neutral",
    risks: ["[MOCK] 演示数据：后端未连接，这不是真实 AI 判断"],
    suggestion: "[MOCK] 演示建议：等后端接通后再参考 AI 分析",
    reason: "[MOCK] 后端未连接时显示的演示分析，仅用于预览面板布局。",
    latency_ms: provider === "codex" ? 81234 : 4210,
    created_at: new Date().toISOString(),
    source: "MOCK",
    mock: true,
  };
  if (provider === "codex") {
    return {
      ...base,
      trend: isGold ? "long" : "range",
      confidence: 0.64,
      verdict: "support",
      risks: isGold
        ? [
            "[MOCK] 美盘开盘前后波动放大，止损容易被扫",
            "[MOCK] 上方整数关口附近有前期密集成交区",
          ]
        : ["[MOCK] 该品种点差在亚盘时段偏宽"],
      suggestion: isGold
        ? "[MOCK] 演示建议：顺势单可以跟，但仓位按最小手数，止损放结构外侧"
        : "[MOCK] 演示建议：先观望，等欧盘流动性起来再评估",
      reason: isGold
        ? "[MOCK] 演示理由：H1 均线多头排列、M5 回踩不破 VWAP，趋势组合与动量组合同向，演示数据如此描述。"
        : "[MOCK] 演示理由：多周期方向不一致，演示数据如此描述。",
    };
  }
  // grok
  return {
    ...base,
    trend: isGold ? "long" : "short",
    confidence: 0.58,
    verdict: isGold ? "support" : "oppose",
    risks: isGold
      ? ["[MOCK] 短线涨幅已大，追高盈亏比变差", "[MOCK] 临近数据公布窗口"]
      : ["[MOCK] 演示风险：趋势与震荡指标打架"],
    suggestion: isGold
      ? "[MOCK] 演示建议：同意方向，但建议等回踩再入场，不要追价"
      : "[MOCK] 演示建议：与策略信号矛盾，确认门模式下这一单会被拦下",
    reason: isGold
      ? "[MOCK] 演示理由：动量仍在多头一侧，但 RSI 已进入偏热区，演示数据如此描述。"
      : "[MOCK] 演示理由：演示数据如此描述。",
  };
}

/** MOCK 最新分析列表：codex + grok 两家，符合任务书要求。 */
export function mockLatestAnalyses(symbol = "XAUUSD"): AiAnalysis[] {
  return [mockAnalysis("codex", symbol), mockAnalysis("grok", symbol)];
}

// ---------------------------------------------------------------------------
// HTTP plumbing（与 api.ts 同款：超时 + JSON；本模块自带一份）
// ---------------------------------------------------------------------------

const REQUEST_TIMEOUT_MS = 15000;
/** 真实 Codex 分析耗时可达几十秒，单独放宽。 */
const ANALYZE_TIMEOUT_MS = 120000;

async function requestJson<T>(
  path: string,
  init?: RequestInit,
  timeoutMs: number = REQUEST_TIMEOUT_MS,
): Promise<T> {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), timeoutMs);
  try {
    const res = await fetch(`${API_BASE}${path}`, {
      headers: { "Content-Type": "application/json" },
      ...init,
      signal: controller.signal,
    });
    if (!res.ok) {
      throw new Error(`HTTP ${res.status} ${res.statusText} for ${path}`);
    }
    return (await res.json()) as T;
  } finally {
    clearTimeout(timer);
  }
}

function mockWarn(fnName: string, err: unknown): void {
  // eslint-disable-next-line no-console
  console.warn(`[ai] ${fnName}: backend unreachable, using MOCK fallback data`, err);
}

// ---------------------------------------------------------------------------
// 归一化（防御后端字段微调）
// ---------------------------------------------------------------------------

function clampConfidence(v: unknown): number {
  const n = typeof v === "string" ? Number(v) : (v as number);
  if (typeof n !== "number" || !Number.isFinite(n)) return 0;
  const frac = n > 1 ? n / 100 : n;
  return Math.min(1, Math.max(0, frac));
}

function normalizeProvider(raw: Partial<AiProviderStatus>): AiProviderStatus {
  return {
    name: typeof raw.name === "string" ? raw.name : "unknown",
    model: typeof raw.model === "string" ? raw.model : "",
    available: Boolean(raw.available),
    reason: typeof raw.reason === "string" ? raw.reason : undefined,
  };
}

function normalizeAnalysis(
  raw: Partial<AiAnalysis>,
  source: DataSource,
): AiAnalysis {
  if (dataSourceOf(raw) === "MOCK") source = "MOCK";
  return {
    provider: typeof raw.provider === "string" ? raw.provider : "unknown",
    model: typeof raw.model === "string" ? raw.model : "",
    symbol: typeof raw.symbol === "string" ? raw.symbol : "XAUUSD",
    timeframe: typeof raw.timeframe === "string" ? raw.timeframe : "M5",
    trend: typeof raw.trend === "string" ? raw.trend : "unknown",
    confidence: clampConfidence(raw.confidence),
    verdict: typeof raw.verdict === "string" ? raw.verdict : "neutral",
    risks: Array.isArray(raw.risks)
      ? raw.risks.filter((r): r is string => typeof r === "string")
      : [],
    suggestion: typeof raw.suggestion === "string" ? raw.suggestion : "",
    reason: typeof raw.reason === "string" ? raw.reason : "",
    latency_ms:
      typeof raw.latency_ms === "number" && Number.isFinite(raw.latency_ms)
        ? raw.latency_ms
        : 0,
    created_at:
      typeof raw.created_at === "string"
        ? raw.created_at
        : new Date().toISOString(),
    source,
    mock: source === "MOCK" ? true : raw.mock,
  };
}

function normalizeGateMode(v: unknown): AiGateMode {
  if (v === "confirm") return "confirm_gate";
  return v === "advisory" || v === "confirm_gate" ? v : "off";
}

// ---------------------------------------------------------------------------
// 供应商状态
// ---------------------------------------------------------------------------

interface ProvidersResponse {
  ok: boolean;
  providers: AiProviderStatus[];
}

/** 拉取各 AI 供应商的可用状态。离线时返回 MOCK_AI_PROVIDERS。 */
export async function fetchAiProviders(): Promise<AiProvidersResult> {
  try {
    const data = await requestJson<ProvidersResponse>("/ai/providers");
    if (!data || !Array.isArray(data.providers)) {
      throw new Error("malformed /ai/providers response");
    }
    return { providers: data.providers.map(normalizeProvider), source: dataSourceOf(data) };
  } catch (err) {
    mockWarn("fetchAiProviders", err);
    return { providers: MOCK_AI_PROVIDERS.map(normalizeProvider), source: "MOCK" };
  }
}

// ---------------------------------------------------------------------------
// 分析
// ---------------------------------------------------------------------------

interface AnalyzeResponse {
  ok: boolean;
  analysis: AiAnalysis;
}

/**
 * 立即请求一次 AI 分析（后端会 fan-out 到已配置的供应商并回主判断，
 * 或按后端实现返回指定供应商结果——前端只认 AiAnalysis 形状）。
 * 离线时返回该品种的 MOCK 演示分析（codex 版），并在 error 里说明。
 */
export async function requestAnalysis(
  symbol: string,
  timeframe = "M5",
  bars?: Bar[],
): Promise<AiAnalyzeResult> {
  try {
    // Never feed synthetic fallback bars to a real AI request.
    if (!bars) {
      const query = new URLSearchParams({ symbol, timeframe, limit: "300" });
      const history = await requestJson<{ bars: Bar[]; mock?: boolean; source?: string }>(`/bars?${query}`);
      if (!Array.isArray(history.bars) || dataSourceOf(history) === "MOCK") {
        throw new Error("real market bars unavailable for AI analysis");
      }
      bars = history.bars;
    }
    const data = await requestJson<AnalyzeResponse>(
      "/ai/analyze",
      { method: "POST", body: JSON.stringify({ symbol, timeframe, bars }) },
      ANALYZE_TIMEOUT_MS,
    );
    if (!data || !data.analysis || data.ok !== true) throw new Error("AI analysis not confirmed by backend");
    return { analysis: normalizeAnalysis(data.analysis, dataSourceOf(data)), source: dataSourceOf(data) };
  } catch (err) {
    mockWarn("requestAnalysis", err);
    return {
      analysis: mockAnalysis("codex", symbol, timeframe),
      source: "MOCK",
      error: `MOCK fallback: backend unreachable (${err instanceof Error ? err.message : String(err)})`,
    };
  }
}

interface AnalysesResponse {
  ok: boolean;
  analyses?: AiAnalysis[];
  latest?: Record<string, { symbol: string; timeframe: string; analysis: AiAnalysis }>;
}

/**
 * 拉取最新分析列表（可按品种过滤）。离线时返回该品种的 MOCK 两家分析。
 */
export async function fetchLatestAnalyses(
  symbol?: string,
  limit = 12,
): Promise<AiAnalysesResult> {
  const q = new URLSearchParams();
  if (symbol) q.set("symbol", symbol);
  q.set("limit", String(limit));
  try {
    const data = await requestJson<AnalysesResponse>(`/ai/latest?${q.toString()}`);
    if (!data || (!Array.isArray(data.analyses) && (!data.latest || typeof data.latest !== "object"))) {
      throw new Error("malformed /ai/latest response");
    }
    const analyses = data.analyses ?? Object.values(data.latest ?? {}).map(record => ({
      ...record.analysis, symbol: record.symbol, timeframe: record.timeframe,
    }));
    return {
      analyses: analyses.slice(0, Math.max(0, limit)).map((a) => normalizeAnalysis(a, dataSourceOf(data))),
      source: dataSourceOf(data),
    };
  } catch (err) {
    mockWarn("fetchLatestAnalyses", err);
    return { analyses: mockLatestAnalyses(symbol ?? "XAUUSD"), source: "MOCK" };
  }
}

// ---------------------------------------------------------------------------
// AI 门
// ---------------------------------------------------------------------------

interface GateResponse {
  ok: boolean;
  mode: AiGateMode;
  updated_at?: string | null;
}

/** 读取 AI 门模式。离线时返回 off + MOCK 标记（不假装是后端状态）。 */
export async function getAiGate(): Promise<AiGateState> {
  try {
    const data = await requestJson<GateResponse>("/ai/gate");
    return {
      mode: normalizeGateMode(data?.mode),
      source: dataSourceOf(data),
      updated_at: data?.updated_at ?? null,
    };
  } catch (err) {
    mockWarn("getAiGate", err);
    return {
      mode: "off",
      source: "MOCK",
      updated_at: null,
      note: "MOCK/离线：后端不可达，显示的是本地默认值，不是后端真实门模式。",
    };
  }
}

/**
 * 设置 AI 门模式。与 panic 一样不假装成功：离线时返回 source:"MOCK"
 * 并在 note 里明说设置未得到后端确认，页面须提示用户。
 */
export async function setAiGate(mode: AiGateMode): Promise<AiGateState> {
  try {
    const data = await requestJson<GateResponse>("/ai/gate", {
      method: "POST",
      body: JSON.stringify({ mode: mode === "confirm_gate" ? "confirm" : mode }),
    });
    if (data?.ok !== true) throw new Error("AI gate update not confirmed");
    return {
      mode: normalizeGateMode(data.mode),
      source: dataSourceOf(data),
      updated_at: data?.updated_at ?? null,
    };
  } catch (err) {
    mockWarn("setAiGate", err);
    return {
      mode,
      source: "MOCK",
      updated_at: null,
      note: "MOCK/离线：后端不可达，门模式设置未得到后端确认，重新连上后请再设一次。",
    };
  }
}
