/**
 * agents.ts — 多智能体议会客户端（包 #71）
 *
 * 对接后端包 #70 的接口（backend/app/api/agent_routes.py，
 * 议会在 backend/app/ai/agents.py）：
 *
 *   GET  {API_BASE}/agents                    -> 议会成员名单与可用状态
 *   POST {API_BASE}/agents/discuss            -> 召开一次议会，返回完整实录 + 裁决
 *        body: { symbol, timeframe }
 *   GET  {API_BASE}/agents/last               -> 最近一次议会结果（实录 + 裁决）
 *   GET  {API_BASE}/agents/support            -> 支持组顾问简报（接口未上线时
 *        fetchSupportNotes 返回 notes:null，页面按整体状态如实标注，见下）
 *
 * 议会构成（共 16 席，分两组，各绑一家 AI、各有专属职责与提示词）：
 *   决策议会（11 席，投票裁决）：分析师（盘面趋势）/ 策略师（策略库信号）/
 *   新闻官（事件风险）/ 宏观经济（利率、通胀与政策路径）/ 技术结构（SMC 结构）/
 *   市场情绪（多空热度与拥挤度）/ 波动率（ATR 与止损校准）/
 *   时段流动性（时段成交深度）/ 风控官（仓位与回撤审查，一票否决）/
 *   执行官（点差与滑点）/ 总指挥（汇总加权、最终裁决）。
 *   支持组（5 席，只顾问不投票）：数据质检（会前数据闸门）/ 持仓管理 /
 *   组合相关性 / 复盘学习 / 策略挖掘，只出顾问简报，不影响裁决。
 *
 * 铁律（后端强制执行，本模块只是传话筒）：
 *   - 议会只出「裁决意见」，裁决通过后执行仍须过硬风控（硬止损、
 *     手数上限 0.03、当日亏损熔断），议会绕不过风控；
 *   - 风控官有一票否决：veto=true 时本轮不执行，页面红色高亮；
 *   - AI 全部不可用时议会弃权，规则策略路径照常运行，不受影响。
 *
 * MOCK 兜底政策（与 api.ts / auto.ts 一致，后端不可达时启用）：
 *   - 返回带 source:"MOCK" 的演示成员名单与一整场演示讨论实录，
 *     页面亮 MOCK 徽章，绝不冒充真实议会结论；
 *   - discuss() 在离线时返回的演示实录同样带 source:"MOCK" 明示。
 *
 * 注意：真实议会是各席依次调用 AI（Codex 一次可达几十秒），
 * 一场讨论可能持续数分钟，discuss 的超时单独放宽到 300 秒。
 */

import { API_BASE, dataSourceOf, type DataSource } from "./api";

// ---------------------------------------------------------------------------
// 类型（与包 #70 文档契约对齐）
// ---------------------------------------------------------------------------

/** 智能体分组：council 决策议会（投票裁决）/ support 支持组（只顾问不投票）。 */
export type AgentGroup = "council" | "support";

/** 议会成员（GET /agents 的一项）。 */
export interface AgentInfo {
  /** 角色键，如 analyst / strategist / news_officer / risk_officer / executor / commander。 */
  role: string;
  /** 中文名，如 分析师 / 风控官 / 总指挥。 */
  name_cn: string;
  /** 绑定的 AI 供应商键：codex / grok / generic 等。 */
  provider: string;
  /** 绑定的模型名；未配置时后端可能给空串或说明。 */
  model: string;
  /** 该席当前是否可用（供应商已配置且可达）。 */
  available: boolean;
  /** 职责一句话。 */
  duty: string;
  /** 所属分组：council 决策议会（投票）/ support 支持组（只顾问）。 */
  group: AgentGroup;
  /** 是否握有一票否决权（风控官为 true）。 */
  veto?: boolean;
  /** 不可用原因（后端给出时），逐字展示。 */
  reason?: string;
  [extra: string]: unknown;
}

/** 立场：long 做多 / short 做空 / wait 观望 / abstain 弃权 / veto 否决。 */
export type AgentStance = "long" | "short" | "wait" | "abstain" | "veto" | string;

/** 一位成员的一次发言（讨论实录一条）。 */
export interface AgentOpinion {
  /** 发言成员：角色键或中文名（后端口径不一，页面做映射兜底）。 */
  agent: string;
  /** 发言所用的供应商键。 */
  provider: string;
  stance: AgentStance;
  /** 置信度 0-1。 */
  confidence: number;
  /** 发言正文（中文）。 */
  comment: string;
  /** 要点列表。 */
  key_points: string[];
  /** 本次发言耗时（毫秒）。 */
  latency_ms: number;
  [extra: string]: unknown;
}

/** 共识度：三方加权得分（0-1）。 */
export interface CouncilConsensus {
  long_score: number;
  short_score: number;
  wait_score: number;
}

/** 裁决动作：long 执行做多 / short 执行做空 / skip 跳过本轮。 */
export type CouncilAction = "long" | "short" | "skip";

/** 总指挥裁决。 */
export interface CouncilDecision {
  action: CouncilAction;
  /** 裁决理由（中文），原样展示。 */
  reason: string;
}

/** 支持组一位成员的一条顾问简报（GET /agents/support 的一项）。 */
export interface SupportNote {
  /** 成员角色键，如 data_qa / position_manager / strategy_miner。 */
  agent: string;
  /** 简短结论，如 数据正常 / 建议保本 / 暴露偏高。 */
  verdict: string;
  /** 简报正文（中文）。 */
  comment: string;
  /** 标签列表（品种、持仓号、指标等）。 */
  flags: string[];
  [extra: string]: unknown;
}

/** 一场议会的完整结果（POST /agents/discuss、GET /agents/last）。 */
export interface CouncilResult {
  opinions: AgentOpinion[];
  consensus: CouncilConsensus;
  /** 风控官是否行使了一票否决。 */
  veto: boolean;
  decision: CouncilDecision;
  /** 议会时间 ISO 字符串。 */
  ts: string;
  source: DataSource;
  [extra: string]: unknown;
}

/** 立场中文名（页面共用）。 */
export const STANCE_LABELS: Record<string, string> = {
  long: "做多",
  buy: "做多",
  short: "做空",
  sell: "做空",
  wait: "观望",
  hold: "观望",
  abstain: "弃权",
  veto: "否决",
};

/** 裁决动作中文横幅文案。 */
export const ACTION_LABELS: Record<CouncilAction, string> = {
  long: "执行做多",
  short: "执行做空",
  skip: "跳过本轮",
};

/** 供应商中文名（与 AiPanel 的 AI_PROVIDER_LABELS 口径一致）。 */
export const AGENT_PROVIDER_LABELS: Record<string, string> = {
  codex: "Codex",
  grok: "Grok",
  generic: "兼容端点",
  Muse: "Muse·兼容端点",
};

// ---------------------------------------------------------------------------
// MOCK 兜底数据 —— 明确标注，演示专用，绝不冒充真实议会
// ---------------------------------------------------------------------------

/**
 * MOCK 成员名单：全 16 席——决策议会 11 席（投票裁决）+ 支持组 5 席
 * （只顾问不投票）。供应商在 codex / grok 间轮转；风控官与组合相关性
 * 绑定的兼容端点未配置（available:false + 原因），与包 #70 示例口径一致。
 */
export const MOCK_AGENTS: AgentInfo[] = [
  // ---- 决策议会（council，投票裁决）----
  {
    role: "analyst",
    name_cn: "分析师",
    provider: "codex",
    model: "gpt-6.1-sol",
    available: true,
    duty: "看盘面结构与指标，给出趋势判断",
    group: "council",
  },
  {
    role: "strategist",
    name_cn: "策略师",
    provider: "codex",
    model: "gpt-6.1-sol",
    available: true,
    duty: "对照策略库信号，评估入场时机与盈亏比",
    group: "council",
  },
  {
    role: "news_officer",
    name_cn: "新闻官",
    provider: "grok",
    model: "grok-4",
    available: true,
    duty: "盯宏观事件与市场情绪，提示事件风险窗口",
    group: "council",
  },
  {
    role: "macro_economist",
    name_cn: "宏观经济",
    provider: "grok",
    model: "grok-4",
    available: true,
    duty: "跟踪利率、通胀与央行政策路径，判断宏观顺风逆风",
    group: "council",
  },
  {
    role: "structure_analyst",
    name_cn: "技术结构",
    provider: "codex",
    model: "gpt-6.1-sol",
    available: true,
    duty: "用 SMC 结构（BOS/CHoCH、流动性池、订单块）读图定方向",
    group: "council",
  },
  {
    role: "sentiment_analyst",
    name_cn: "市场情绪",
    provider: "grok",
    model: "grok-4",
    available: true,
    duty: "汇总多空热度与持仓情绪，识别拥挤交易与逆向机会",
    group: "council",
  },
  {
    role: "volatility_analyst",
    name_cn: "波动率",
    provider: "codex",
    model: "gpt-6.1-sol",
    available: true,
    duty: "看 ATR 与波动状态，校准止损距离与仓位大小",
    group: "council",
  },
  {
    role: "liquidity_analyst",
    name_cn: "时段流动性",
    provider: "grok",
    model: "grok-4",
    available: true,
    duty: "按亚盘/伦敦/纽约时段与重叠窗口评估成交深度",
    group: "council",
  },
  {
    role: "risk_officer",
    name_cn: "风控官",
    provider: "generic",
    model: "未配置",
    available: false,
    duty: "审查仓位与回撤，手握一票否决权",
    group: "council",
    veto: true,
    reason: "兼容端点未配置（AI_COMPAT_BASE_URL / AI_COMPAT_MODEL 未设置）",
  },
  {
    role: "executor",
    name_cn: "执行官",
    provider: "grok",
    model: "grok-4",
    available: true,
    duty: "核对点差与流动性，给出执行方式",
    group: "council",
  },
  {
    role: "commander",
    name_cn: "总指挥",
    provider: "codex",
    model: "gpt-6.1-sol",
    available: true,
    duty: "汇总各席意见，加权裁决最终动作",
    group: "council",
  },
  // ---- 支持组（support，只顾问不投票）----
  {
    role: "data_qa",
    name_cn: "数据质检",
    provider: "codex",
    model: "gpt-6.1-sol",
    available: true,
    duty: "会前校验 K 线数据完整性，数据不过关不开会",
    group: "support",
  },
  {
    role: "position_manager",
    name_cn: "持仓管理",
    provider: "grok",
    model: "grok-4",
    available: true,
    duty: "盯已开持仓，给保本、移动止损与离场建议",
    group: "support",
  },
  {
    role: "correlation_analyst",
    name_cn: "组合相关性",
    provider: "generic",
    model: "未配置",
    available: false,
    duty: "监控跨品种同向暴露，防止隐性重复下注",
    group: "support",
    reason: "兼容端点未配置（AI_COMPAT_BASE_URL / AI_COMPAT_MODEL 未设置）",
  },
  {
    role: "review_learner",
    name_cn: "复盘学习",
    provider: "grok",
    model: "grok-4",
    available: true,
    duty: "复盘历史成交，找出重复犯错模式并提醒",
    group: "support",
  },
  {
    role: "strategy_miner",
    name_cn: "策略挖掘",
    provider: "codex",
    model: "gpt-6.1-sol",
    available: true,
    duty: "持续跑参数挖掘，把接近门槛的组合提请观察",
    group: "support",
  },
];

/** MOCK 讨论实录：一整场演示议会（XAUUSD · M5），时间按调用时刻生成。 */
export function mockCouncilResult(symbol = "XAUUSD", timeframe = "M5"): CouncilResult {
  const opinions: AgentOpinion[] = [
    {
      agent: "analyst",
      provider: "codex",
      stance: "long",
      confidence: 0.72,
      comment:
        "[MOCK] M5 收盘站上 EMA20/50 上方，MACD 红柱放大，短线趋势偏多；但价格临近前高 2660 一带，上方空间要打折看。（演示发言）",
      key_points: ["EMA 多头排列", "MACD 动能增强", "临近前高阻力"],
      latency_ms: 52400,
    },
    {
      agent: "structure_analyst",
      provider: "codex",
      stance: "long",
      confidence: 0.69,
      comment:
        "[MOCK] 结构面偏多：M5 先扫掉亚盘低点下方的流动性后快速回收，随后出现向上的 CHoCH，价格回踩 2648 一带订单块企稳——这是扫流动性后的多头结构，不是追高位置。（演示发言）",
      key_points: ["扫流动性后回收", "CHoCH 向上", "订单块 2648 支撑"],
      latency_ms: 50100,
    },
    {
      agent: "strategist",
      provider: "codex",
      stance: "long",
      confidence: 0.66,
      comment:
        "[MOCK] 策略库里 EMA 趋势组合刚出做多信号：入场 2652.40、止损 2645.90、止盈 2665.40，盈亏比约 2.0，符合开仓标准。（演示发言）",
      key_points: ["EMA 趋势信号已触发", "盈亏比约 2.0", "止损距离合理"],
      latency_ms: 47800,
    },
    {
      agent: "macro_economist",
      provider: "grok",
      stance: "wait",
      confidence: 0.55,
      comment:
        "[MOCK] 宏观面中性：实际利率高位横盘、美元指数无趋势，金价既缺顺风也无强逆风；本周重头在周五非农，数据落地前宏观面不构成方向否决，但不支持重仓押注。（演示发言）",
      key_points: ["实际利率高位横盘", "美元无趋势", "周五非农前控仓"],
      latency_ms: 4600,
    },
    {
      agent: "news_officer",
      provider: "grok",
      stance: "wait",
      confidence: 0.58,
      comment:
        "[MOCK] 今晚没有非农 / CPI 级别事件落地，但两小时后有美联储官员讲话，波动可能放大；建议仓位别打满，或等讲话后再考虑加仓。（演示发言）",
      key_points: ["无高影响数据临近", "官员讲话在 2 小时后", "情绪面中性偏多"],
      latency_ms: 4300,
    },
    {
      agent: "sentiment_analyst",
      provider: "grok",
      stance: "long",
      confidence: 0.6,
      comment:
        "[MOCK] 情绪面逆向偏多：散户多空比已回落到偏空一侧，拥挤的多头并不存在；期货持仓未见极端净多堆积，情绪不构成反向风险，反而给顺势多头留了空间。（演示发言）",
      key_points: ["散户偏空，逆向利多", "持仓未极端拥挤"],
      latency_ms: 4100,
    },
    {
      agent: "volatility_analyst",
      provider: "codex",
      stance: "long",
      confidence: 0.63,
      comment:
        "[MOCK] 波动率正常：ATR(14) 约 3.2 美元，处在近一月 55 分位，不是死水也不是失控带；按 1.5×ATR 止损约 4.8 美元，与策略师方案基本一致——支持执行，但不许为了多开仓而缩止损。（演示发言）",
      key_points: ["ATR 3.2，正常分位", "止损 1.5×ATR 合理", "不缩止损"],
      latency_ms: 47200,
    },
    {
      agent: "liquidity_analyst",
      provider: "grok",
      stance: "long",
      confidence: 0.66,
      comment:
        "[MOCK] 时段流动性合格：当前是伦敦盘中段，马上进入伦敦-纽约重叠窗口，全天深度最好的时段之一；唯一注意避开整点数据分钟的瞬间点差放大，执行窗口没有问题。（演示发言）",
      key_points: ["伦敦盘深度充足", "临近重叠窗口", "避开整点分钟"],
      latency_ms: 3700,
    },
    {
      agent: "risk_officer",
      provider: "generic",
      stance: "abstain",
      confidence: 0,
      comment:
        "[MOCK] 本席绑定的兼容端点尚未配置，无法发言，本席弃权。提醒：硬风控规则在执行层照常生效，不受议会结果影响。（演示发言）",
      key_points: ["端点未配置，本席弃权", "硬风控照常生效"],
      latency_ms: 0,
    },
    {
      agent: "executor",
      provider: "grok",
      stance: "long",
      confidence: 0.7,
      comment:
        "[MOCK] 当前点差 30 点在上限内，伦敦盘流动性充足，市价单滑点可控；若裁决执行，建议 0.01 手、带硬止损一次到位。（演示发言）",
      key_points: ["点差 30 点合格", "流动性充足", "0.01 手起步"],
      latency_ms: 3900,
    },
    {
      agent: "commander",
      provider: "codex",
      stance: "long",
      confidence: 0.68,
      comment:
        "[MOCK] 综合各席：趋势、结构与策略信号同向偏多，宏观与新闻面无硬伤，波动与流动性合格，情绪面逆向帮忙；风控官弃权，但硬风控未触发任何拦截。裁决执行做多，仓位与止损止盈按策略师方案。（演示发言）",
      key_points: ["11 席中 7 席偏多", "宏观/新闻投观望不反对", "无否决", "按计划执行"],
      latency_ms: 55300,
    },
  ];
  return {
    opinions,
    consensus: { long_score: 0.66, short_score: 0.06, wait_score: 0.28 },
    veto: false,
    decision: {
      action: "long",
      reason:
        `[MOCK] ${symbol} · ${timeframe}：趋势、结构、策略信号与执行条件同向，宏观与新闻面无重大风险，风控官弃权且硬风控过检——裁决执行做多 0.01 手（模拟盘），止损 2645.90 / 止盈 2665.40。（演示裁决）`,
    },
    ts: new Date().toISOString(),
    source: "MOCK",
  };
}

/**
 * MOCK 支持组简报：五席各一条顾问简报（演示专用，明确标注）。
 * 支持组只顾问不投票，简报内容不影响议会裁决。
 */
export function mockSupportNotes(): SupportNote[] {
  return [
    {
      agent: "data_qa",
      verdict: "数据正常",
      comment:
        "[MOCK] 会前质检：XAUUSD M5 最近 500 根 K 线时间单调递增、无缺口（周末休市除外），OHLC 关系合法，数据可用于本场议会。（演示简报）",
      flags: ["XAUUSD M5", "500 根", "无缺口"],
    },
    {
      agent: "position_manager",
      verdict: "建议保本",
      comment:
        "[MOCK] 1 号持仓（EMA 趋势 · 多 0.01 手）浮盈约 +1.2R，建议把止损上移到入场价保本，剩余仓位让利润继续跑。（演示简报）",
      flags: ["持仓 #1", "浮盈 +1.2R", "止损上移"],
    },
    {
      agent: "correlation_analyst",
      verdict: "暴露偏高",
      comment:
        "[MOCK] EURUSD 与 GBPUSD 近 20 日同向相关性偏高，两对同时同向持仓等于放大单一美元方向暴露，建议合并计风险、别当成两份分散。（演示简报）",
      flags: ["EURUSD", "GBPUSD", "同向暴露"],
    },
    {
      agent: "review_learner",
      verdict: "追单倾向",
      comment:
        "[MOCK] 复盘近 20 笔成交：连亏 3 笔之后出现两次追单加仓，追单的平均亏损明显更大；建议连亏满 3 笔自动进入冷静期再议。（演示简报）",
      flags: ["近 20 笔", "连亏后追单"],
    },
    {
      agent: "strategy_miner",
      verdict: "建议观察",
      comment:
        "[MOCK] 策略挖掘：EMA 10/100 组合全量回测 PF 1.08、最大回撤 2.32%，距部署门槛 PF 1.10 只差一步，建议列入观察名单、继续积累样本外数据。（演示简报）",
      flags: ["EMA 10/100", "PF 1.08", "观察名单"],
    },
  ];
}

// ---------------------------------------------------------------------------
// HTTP plumbing（镜像 auto.ts / ai.ts：超时 + JSON；仅网络层失败才走
// MOCK 兜底，HTTP 错误状态照常解析后端信封）
// ---------------------------------------------------------------------------

const REQUEST_TIMEOUT_MS = 15000;
/** 真实议会各席依次调 AI，一场可能数分钟，超时单独放宽。 */
const DISCUSS_TIMEOUT_MS = 300000;

async function callApi(
  path: string,
  init?: RequestInit,
  timeoutMs: number = REQUEST_TIMEOUT_MS,
): Promise<unknown> {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), timeoutMs);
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
  console.warn(`[agents] ${fnName}: backend unreachable, using MOCK fallback`, err);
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

/** 置信度 / 得分归一化：后端若给 0-100 百分数则折回 0-1，并钳制。 */
function normScore(v: unknown): number {
  let n = typeof v === "number" && Number.isFinite(v) ? v : 0;
  if (n > 1) n = n / 100;
  return Math.min(1, Math.max(0, n));
}

/** 支持组角色键集合：后端未上报 group 字段时，按角色键兜底分组。 */
const SUPPORT_ROLE_KEYS = new Set([
  "data_qa",
  "position_manager",
  "correlation_analyst",
  "review_learner",
  "strategy_miner",
]);

function normalizeGroup(rec: Record<string, unknown>, role: string): AgentGroup {
  const g = pickStr(rec, ["group", "team", "section"]);
  if (g) {
    const s = g.toLowerCase();
    if (s === "support" || s === "advisory") return "support";
    if (s === "council" || s === "voting") return "council";
  }
  return SUPPORT_ROLE_KEYS.has(role) ? "support" : "council";
}

function toAgentInfo(raw: unknown, idx: number): AgentInfo {
  const rec = asRecord(raw);
  const role = pickStr(rec, ["role", "key", "id"]) ?? `agent-${idx}`;
  const vetoRaw = rec.veto ?? rec.has_veto ?? rec.veto_power;
  return {
    ...rec,
    role,
    name_cn: pickStr(rec, ["name_cn", "name", "title"]) ?? `成员 ${idx + 1}`,
    provider: pickStr(rec, ["provider", "ai", "vendor"]) ?? "",
    model: pickStr(rec, ["model", "model_name"]) ?? "",
    available: Boolean(rec.available ?? rec.is_available ?? rec.enabled),
    duty: pickStr(rec, ["duty", "responsibility", "description", "desc"]) ?? "",
    group: normalizeGroup(rec, role),
    veto: typeof vetoRaw === "boolean" ? vetoRaw : role === "risk_officer",
    reason:
      pickStr(rec, ["reason", "unavailable_reason", "error"]) ?? undefined,
  };
}

function toSupportNote(raw: unknown): SupportNote {
  const rec = asRecord(raw);
  const flagsRaw = rec.flags ?? rec.tags ?? rec.labels;
  const flags = Array.isArray(flagsRaw)
    ? flagsRaw.filter((f): f is string => typeof f === "string")
    : [];
  return {
    ...rec,
    agent: pickStr(rec, ["agent", "role", "name_cn", "name"]) ?? "",
    verdict: pickStr(rec, ["verdict", "status", "conclusion", "level"]) ?? "",
    comment: pickStr(rec, ["comment", "note", "text", "detail"]) ?? "",
    flags,
  };
}

function normalizeStance(v: unknown): string {
  const s = typeof v === "string" ? v.toLowerCase().trim() : "";
  if (["long", "buy", "bullish", "up"].includes(s)) return "long";
  if (["short", "sell", "bearish", "down"].includes(s)) return "short";
  if (["wait", "hold", "neutral", "observe"].includes(s)) return "wait";
  if (["abstain", "skip", "pass"].includes(s)) return "abstain";
  if (["veto", "against", "oppose"].includes(s)) return "veto";
  return s || "wait";
}

function toOpinion(raw: unknown): AgentOpinion {
  const rec = asRecord(raw);
  const pointsRaw = rec.key_points ?? rec.points ?? rec.highlights;
  const key_points = Array.isArray(pointsRaw)
    ? pointsRaw.filter((p): p is string => typeof p === "string")
    : [];
  return {
    ...rec,
    agent: pickStr(rec, ["agent", "role", "name_cn", "name", "speaker"]) ?? "",
    provider: pickStr(rec, ["provider", "ai", "vendor"]) ?? "",
    stance: normalizeStance(rec.stance ?? rec.position ?? rec.view),
    confidence: normScore(rec.confidence ?? rec.confidence_score),
    comment: pickStr(rec, ["comment", "opinion", "text", "speech", "content"]) ?? "",
    key_points,
    latency_ms: pickNum(rec, ["latency_ms", "latency", "elapsed_ms"]),
  };
}

function normalizeAction(v: unknown): CouncilAction {
  const s = typeof v === "string" ? v.toLowerCase().trim() : "";
  if (["long", "buy", "execute_long", "open_long", "做多"].includes(s)) return "long";
  if (["short", "sell", "execute_short", "open_short", "做空"].includes(s)) return "short";
  return "skip";
}

function normalizeVeto(rec: Record<string, unknown>): boolean {
  const v = rec.veto ?? rec.vetoed;
  if (typeof v === "boolean") return v;
  if (v !== null && typeof v === "object") {
    const vr = v as Record<string, unknown>;
    const flag = vr.vetoed ?? vr.active ?? vr.is_veto;
    return typeof flag === "boolean" ? flag : true;
  }
  return false;
}

function toCouncilResult(data: unknown, source: DataSource): CouncilResult {
  const root = asRecord(data);
  const inner = asRecord(root.result ?? root.council ?? root.data ?? root);
  const rec = Object.keys(inner).length > 0 ? inner : root;

  const opinionsRaw = rec.opinions ?? rec.transcript ?? rec.speeches;
  const opinions = Array.isArray(opinionsRaw) ? opinionsRaw.map(toOpinion) : [];

  const cons = asRecord(rec.consensus ?? rec.scores ?? rec.votes);
  const consensus: CouncilConsensus = {
    long_score: normScore(cons.long_score ?? cons.long ?? cons.buy_score),
    short_score: normScore(cons.short_score ?? cons.short ?? cons.sell_score),
    wait_score: normScore(cons.wait_score ?? cons.wait ?? cons.hold_score),
  };

  const dec = asRecord(rec.decision ?? rec.verdict ?? rec.ruling);
  const decision: CouncilDecision = {
    action: normalizeAction(dec.action ?? dec.side ?? dec.decision),
    reason:
      pickStr(dec, ["reason", "rationale", "comment", "note"]) ??
      pickStr(rec, ["decision_reason"]) ??
      "",
  };

  return {
    opinions,
    consensus,
    veto: normalizeVeto(rec),
    decision,
    ts:
      pickStr(rec, ["ts", "time", "created_at", "timestamp"]) ??
      new Date().toISOString(),
    source,
  };
}

// ---------------------------------------------------------------------------
// 接口函数
// ---------------------------------------------------------------------------

/** 拉取议会成员名单与可用状态。后端不可达时返回明确标注的 MOCK 名单。 */
export async function fetchAgents(): Promise<{
  agents: AgentInfo[];
  source: DataSource;
}> {
  try {
    const data = await callApi("/agents");
    const root = asRecord(data);
    const list = Array.isArray(data)
      ? data
      : (root.agents ?? root.members ?? root.items);
    if (!Array.isArray(list)) {
      throw new Error("malformed /agents response");
    }
    return { agents: list.map(toAgentInfo), source: dataSourceOf(data) };
  } catch (err) {
    mockWarn("fetchAgents", err);
    return { agents: MOCK_AGENTS.map((a) => ({ ...a })), source: "MOCK" };
  }
}

/**
 * 召开一次议会：各席依次发言、加权投票、总指挥裁决。
 * 后端不可达时返回一整场带 source:"MOCK" 的演示实录，绝不冒充真实结论。
 * 真实调用可能持续数分钟（多个 AI 依次发言），超时 300 秒。
 */
export async function discuss(
  symbol: string,
  timeframe: string,
): Promise<{ result: CouncilResult; source: DataSource }> {
  try {
    const data = await callApi(
      "/agents/discuss",
      { method: "POST", body: JSON.stringify({ symbol, timeframe }) },
      DISCUSS_TIMEOUT_MS,
    );
    if (data === null || typeof data !== "object") {
      throw new Error("malformed /agents/discuss response");
    }
    return { result: toCouncilResult(data, dataSourceOf(data)), source: dataSourceOf(data) };
  } catch (err) {
    mockWarn("discuss", err);
    const result = mockCouncilResult(symbol, timeframe);
    return { result, source: "MOCK" };
  }
}

/** 拉取最近一次议会结果。后端不可达时返回 MOCK 演示实录。 */
export async function fetchLastCouncil(): Promise<{
  result: CouncilResult | null;
  source: DataSource;
}> {
  try {
    const data = await callApi("/agents/last");
    if (data === null || typeof data !== "object") {
      throw new Error("malformed /agents/last response");
    }
    const result = toCouncilResult(data, dataSourceOf(data));
    // 后端尚无任何议会记录时 opinions 为空：如实返回 null，页面显示空态
    if (result.opinions.length === 0 && !result.decision.reason) {
      return { result: null, source: dataSourceOf(data) };
    }
    return { result, source: dataSourceOf(data) };
  } catch (err) {
    mockWarn("fetchLastCouncil", err);
    return { result: mockCouncilResult(), source: "MOCK" };
  }
}

/**
 * 拉取支持组顾问简报（GET /agents/support）。
 *
 * 支持组接口可能尚未上线：拉取失败或响应格式不对时返回
 * { notes: null, source: "MOCK" }——这里的 MOCK 只表示「没拿到真实简报」，
 * 本函数绝不自己塞演示数据。是否用 mockSupportNotes() 的演示简报，
 * 由页面按整体状态决定：整页已在 MOCK 演示模式时才用；名单是真实
 * 数据时页面如实标注「支持组接口未接入」，不拿演示简报冒充真实简报。
 */
export async function fetchSupportNotes(): Promise<{
  notes: SupportNote[] | null;
  source: DataSource;
}> {
  try {
    const data = await callApi("/agents/support");
    const root = asRecord(data);
    const list = Array.isArray(data)
      ? data
      : (root.notes ?? root.support ?? root.items);
    if (!Array.isArray(list)) {
      throw new Error("malformed /agents/support response");
    }
    return { notes: list.map(toSupportNote), source: dataSourceOf(data) };
  } catch (err) {
    mockWarn("fetchSupportNotes", err);
    return { notes: null, source: "MOCK" };
  }
}
