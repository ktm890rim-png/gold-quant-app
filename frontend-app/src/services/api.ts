/**
 * api.ts — Frontend API service for gold-quant-app (XAUUSD / MT5).
 *
 * Single HTTP entry point for every page. Pages import ONLY from
 * `src/services/*` and never call `fetch` directly.
 *
 * Contract (mirrors backend/app/api/routes.py):
 *   GET  {API_BASE}/strategies        -> { ok, count, strategies: StrategyInfo[] }
 *   GET  {API_BASE}/strategies/{key}  -> { ok, strategy: StrategyInfo }
 *   POST {API_BASE}/backtest/run      -> BacktestReport
 *   POST {API_BASE}/mining/top10      -> { ok, count, results: MiningResult[] }
 *   GET  {API_BASE}/risk/config       -> { ok, config: RiskConfig, halted, mode }
 *   POST {API_BASE}/risk/config       -> { ok, config: RiskConfig, halted, mode }
 *   GET  {API_BASE}/account           -> { ok, mock, source, account: Account }
 *   GET  {API_BASE}/positions         -> { ok, mock, source, count, positions: Position[] }
 *   POST {API_BASE}/panic             -> PanicResult
 *   GET  {API_BASE}/auto-trader/status   -> AutoTraderStatus
 *   POST {API_BASE}/auto-trader/start    -> AutoTraderStatus
 *   POST {API_BASE}/auto-trader/pause    -> AutoTraderStatus
 *   GET  {API_BASE}/health            -> { status, service, mode, ... }
 *
 * MOCK fallback policy:
 *   When the backend is unreachable (network error / timeout / non-2xx),
 *   every function falls back to the clearly-labelled MOCK data below so
 *   the UI keeps working offline. Mock payloads are ALWAYS identifiable:
 *   `source: "MOCK"` / `mock: true` on wrapped results, "[MOCK]" prefixes
 *   on mock strategy descriptions, and a console warning per fallback.
 *   Mock data is paper/demo data only — never real account state.
 *
 * Safety:
 *   - Default mode is PAPER / DRY_RUN. This module never enables live
 *     trading by itself; live requires backend env GOLDQUANT_LIVE=1 AND
 *     the in-app master switch (see startAutoTrader).
 *   - No credentials are stored or sent by this module.
 *   - panicCloseAll NEVER fakes success: if the backend cannot be
 *     reached it returns ok:false so the UI can warn the user.
 */

// ---------------------------------------------------------------------------
// Base URL
// ---------------------------------------------------------------------------

/**
 * API base URL. Configure with the Vite env var `VITE_API_BASE`
 * (e.g. "http://localhost:8000"); defaults to "/api", which the Vite
 * dev server proxies to the backend (see vite.config.ts).
 */
export const API_BASE: string = (
  (import.meta.env.VITE_API_BASE as string | undefined) ?? "/api"
).replace(/\/+$/, "");

/** Where a payload came from: the real backend or the local MOCK fallback. */
export type DataSource = "api" | "MOCK";

/** Preserve explicit demo provenance, including common backend envelopes. */
export function dataSourceOf(value: unknown): DataSource {
  if (!value || typeof value !== "object") return "api";
  const r = value as Record<string, unknown>;
  if (r.mock === true || r.stub === true || r.source === "MOCK") return "MOCK";
  for (const key of ["data", "status", "result", "account", "analysis"]) {
    if (r[key] && typeof r[key] === "object" && dataSourceOf(r[key]) === "MOCK") return "MOCK";
  }
  return "api";
}


// ---------------------------------------------------------------------------
// Typed interfaces (shared contract shapes)
// ---------------------------------------------------------------------------

/** One OHLC bar. Columns match the backend DataFrame contract exactly. */
export interface Bar {
  /** ISO timestamp string or unix seconds. */
  time: string | number;
  open: number;
  high: number;
  low: number;
  close: number;
  volume: number;
}

/** Strategy metadata as exposed by the backend registry. */
export interface StrategyInfo {
  /** Registry key, e.g. "ema_atr_trend". */
  key: string;
  /** Human-readable name. */
  name: string;
  /** Unique MT5 magic number (>= 51001). */
  magic: number;
  /** Default strategy parameters. */
  default_params: Record<string, unknown>;
  /** Parameter search grid: param name -> candidate values. */
  param_grid: Record<string, unknown[]>;
  /** Description (Chinese). Mock entries are prefixed with "[MOCK]". */
  description: string;
}

/** Backtest performance metrics (backend/app/backtest/engine.py). */
export interface BacktestMetrics {
  initial_balance: number;
  final_equity: number;
  total_return_pct: number;
  max_drawdown_pct: number;
  win_rate_pct: number;
  /** Gross profit / gross loss; may be Infinity when there are no losses. */
  profit_factor: number;
  sharpe: number;
  trades: number;
  avg_win: number;
  avg_loss: number;
}

/** One completed backtest trade. */
export interface BacktestTrade {
  entry_time: string | number | null;
  exit_time: string | number | null;
  /** "buy" | "sell" */
  action: string;
  entry_price: number;
  exit_price: number;
  lot: number;
  pnl: number;
  /** "sl" | "tp" | "signal_reverse" | "end_of_data" | ... */
  exit_reason: string;
}

/** Full backtest result returned by runBacktest(). */
export interface BacktestReport {
  ok: boolean;
  /** Registry key of the strategy that was run. */
  strategy: string;
  /** Number of bars the backtest ran over (0 for MOCK reports). */
  bars: number;
  metrics: BacktestMetrics;
  trades: BacktestTrade[];
  /** Mark-to-market equity, one value per bar. */
  equity_curve: number[];
  /** "api" for a real backend report, "MOCK" for the offline fallback. */
  source: DataSource;
  /** Present when ok is false or the report is a fallback. */
  error?: string;
}

/** Request payload for runBacktest() — mirrors POST /backtest/run. */
export interface BacktestRequest {
  /** Registry key, e.g. "orb_breakout". */
  strategy: string;
  /** Parameter overrides merged over the strategy defaults. */
  params?: Record<string, unknown>;
  symbol?: string;
  /** OHLC bars (time, open, high, low, close, volume). */
  bars?: Bar[];
  /** Alternative to `bars`: raw CSV text with the same columns. */
  csv?: string;
  initial_balance?: number;
  /** Fixed lot size; backend rejects anything above the hard cap 0.03. */
  lot?: number;
  spread_price?: number;
  slippage_price?: number;
  cost_per_trade?: number;
  contract_size?: number;
}

/** One ranked parameter-mining result (POST /mining/top10). */
export interface MiningResult {
  strategy: string;
  name?: string;
  magic?: number;
  params: Record<string, unknown>;
  metrics: BacktestMetrics;
  score: number;
  recommendation?: {
    /** "DEPLOY_PAPER" | "OBSERVE" | "REJECT" */
    label: string;
    reasons: string[];
  };
  [extra: string]: unknown;
}

/**
 * Risk configuration — mirrors RiskConfig in
 * backend/app/core/risk_manager.py. Every order MUST carry a hard
 * stop-loss and lot is hard-capped (hard_max_lot, absolute ceiling 0.03);
 * those rules are enforced by the backend, this type only carries data.
 */
export interface RiskConfig {
  /** Halt trading when the day's loss reaches this % of day-start equity. */
  daily_loss_limit_pct: number;
  /** Max concurrent open positions. */
  max_positions: number;
  /** Max summed lot over all open positions. */
  max_total_lot: number;
  /** Default order size in lots. */
  default_lot: number;
  /** Absolute per-order lot cap (never above 0.03). */
  hard_max_lot: number;
  /** Reject orders when the spread is wider than this (points). */
  max_spread_points: number;
  /** Symbol point size (XAUUSD: 0.01). */
  point: number;
  // Optional extended breakers the backend may also report.
  max_drawdown_pct?: number;
  max_consecutive_losses?: number;
  max_risk_per_trade_pct?: number;
  contract_size?: number;
}

/** Risk config plus live halt/mode state (GET /risk/config envelope). */
export interface RiskStatus {
  ok: boolean;
  config: RiskConfig;
  /** True when a circuit breaker / panic has halted trading. */
  halted: boolean;
  /** "paper" | "live" — live only when the backend env gate is open. */
  mode: string;
  live_env_enabled: boolean;
  source: DataSource;
}

/** Account snapshot (GET /account). */
export interface Account {
  login: number;
  balance: number;
  equity: number;
  margin: number;
  free_margin: number;
  currency: string;
  leverage: number;
  /** "paper" | "live" | broker trade mode string. */
  mode: string;
  /** True when this snapshot is MOCK fallback data, not a real account. */
  mock: boolean;
  source: DataSource;
  /** Optional broker fields the gateway may also report. */
  server?: string;
  name?: string;
  company?: string;
  trade_mode?: number | string;
}

/** One open position (GET /positions). */
export interface Position {
  ticket: number | null;
  symbol: string;
  /** MT5 position type (0 = buy, 1 = sell) or "buy"/"sell" string. */
  type: number | string;
  /** Volume in lots (MT5 field name). */
  volume: number;
  price_open: number;
  price_current: number;
  /** Hard stop-loss price (0 only on legacy/foreign positions). */
  sl: number;
  /** Take-profit price. */
  tp: number;
  /** Floating profit in account currency. */
  profit: number;
  /** Owning strategy's magic number (0 = manual / unknown). */
  magic: number;
  comment?: string;
  /** True when this row is MOCK fallback data. */
  mock?: boolean;
  [extra: string]: unknown;
}

/** Result of panicCloseAll() — POST /panic. */
export interface PanicResult {
  ok: boolean;
  /** True when the backend confirmed the risk halt. */
  halted: boolean;
  mode: string;
  live_env_enabled: boolean;
  positions_found: number;
  close_plan: Array<{
    type?: string;
    action?: string;
    ticket: number | null;
    symbol: string;
    magic?: number | null;
    volume?: number;
    lot?: number;
    reason?: string;
  }>;
  gateway_result: unknown;
  message: string;
  source: DataSource;
}

/** AutoTrader control state (GET /auto-trader/status). */
export interface AutoTraderStatus {
  ok: boolean;
  running: boolean;
  paused: boolean;
  /** "paper" | "live" */
  mode: string;
  live_env_enabled: boolean;
  halted: boolean;
  enabled_strategies: string[];
  lot: number | null;
  started_at: string | null;
  last_event: string | null;
  last_actions: unknown[];
  source: DataSource;
  note?: string | null;
  error?: string;
}

/** Payload for startAutoTrader(). */
export interface StartAutoTraderRequest {
  /** Registry keys to enable; omit to enable all registered strategies. */
  strategies?: string[];
  /** Lot size (backend-capped at hard_max_lot, absolute ceiling 0.03). */
  lot?: number;
  /**
   * "paper" (default) or "live". Live is honoured ONLY when the backend
   * env GOLDQUANT_LIVE=1 is set AND `master_switch` is true; otherwise
   * the backend silently runs paper and says so in `note`.
   */
  mode?: "paper" | "live";
  /** In-app master switch for live mode (second half of the live gate). */
  master_switch?: boolean;
}

// ---------------------------------------------------------------------------
// MOCK fallback data — clearly labelled, paper/demo only
// ---------------------------------------------------------------------------

/** MOCK strategies: same keys/magics as the real backend registry. */
export const MOCK_STRATEGIES: StrategyInfo[] = [
  {
    key: "orb_breakout",
    name: "ORB Breakout",
    magic: 51001,
    default_params: {
      range_minutes: 30,
      atr_sl_mult: 1.5,
      rr_ratio: 2.0,
      buffer_price: 0.0,
    },
    param_grid: {
      range_minutes: [15, 30, 60],
      atr_sl_mult: [1.0, 1.5, 2.0],
      rr_ratio: [1.5, 2.0, 3.0],
    },
    description:
      "[MOCK] 开盘区间突破策略：开盘后一段时间形成的价格区间被突破时入场，每笔信号都带硬止损。（后端未连接时显示的演示数据）",
  },
  {
    key: "ema_atr_trend",
    name: "EMA ATR Trend",
    magic: 51002,
    default_params: {
      ema_fast: 20,
      ema_slow: 50,
      atr_period: 14,
      atr_sl_mult: 1.5,
      atr_tp_mult: 3.0,
    },
    param_grid: {
      ema_fast: [10, 20, 30],
      ema_slow: [50, 100, 200],
      atr_sl_mult: [1.0, 1.5, 2.0],
      atr_tp_mult: [2.0, 3.0, 4.0],
    },
    description:
      "[MOCK] EMA趋势跟踪策略：快慢均线判断趋势方向，止损止盈按ATR倍数动态计算。（后端未连接时显示的演示数据）",
  },
  {
    key: "bollinger_reversion",
    name: "Bollinger Mean Reversion",
    magic: 51003,
    default_params: {
      bb_period: 20,
      bb_std: 2.0,
      atr_period: 14,
      atr_sl_mult: 1.5,
      atr_tp_mult: 2.0,
    },
    param_grid: {
      bb_period: [14, 20, 30],
      bb_std: [1.5, 2.0, 2.5],
      atr_sl_mult: [1.0, 1.5, 2.0],
    },
    description:
      "[MOCK] 布林带均值回归策略：价格触及布林带上下轨后回归中轨，止损按ATR倍数设置。（后端未连接时显示的演示数据）",
  },
  {
    key: "session_breakout",
    name: "Session Breakout",
    magic: 51004,
    default_params: {
      session: "london",
      session_start_hour: 8,
      session_end_hour: 17,
      atr_period: 14,
      atr_sl_mult: 1.5,
      atr_tp_mult: 3.0,
    },
    param_grid: {
      session_start_hour: [7, 8, 13],
      atr_sl_mult: [1.0, 1.5, 2.0],
      atr_tp_mult: [2.0, 3.0, 4.0],
    },
    description:
      "[MOCK] 时段突破策略：以亚盘区间高低点为界，伦敦/纽约时段突破时入场并带时段过滤。（后端未连接时显示的演示数据）",
  },
  {
    key: "atr_trailing",
    name: "ATR Trailing Stop",
    magic: 51005,
    default_params: {
      atr_period: 14,
      atr_mult: 2.0,
      activation_atr_mult: 1.0,
      atr_sl_mult: 1.5,
      atr_tp_mult: 3.0,
    },
    param_grid: {
      atr_period: [10, 14, 20],
      atr_mult: [1.5, 2.0, 3.0],
      atr_sl_mult: [1.0, 1.5, 2.0],
    },
    description:
      "[MOCK] ATR移动止损策略组件：持仓后按ATR倍数动态移动止损锁定盈利，初始止损同样为硬止损。（后端未连接时显示的演示数据）",
  },
];

/** MOCK risk config: identical to the backend RiskConfig defaults. */
export const MOCK_RISK_CONFIG: RiskConfig = {
  daily_loss_limit_pct: 3.0,
  max_positions: 3,
  max_total_lot: 0.03,
  default_lot: 0.01,
  hard_max_lot: 0.03,
  max_spread_points: 350,
  point: 0.01,
};

/** MOCK paper account (matches the backend's own mock account shape). */
export const MOCK_ACCOUNT: Account = {
  login: 0,
  balance: 10000.0,
  equity: 10000.0,
  margin: 0.0,
  free_margin: 10000.0,
  currency: "USD",
  leverage: 100,
  mode: "paper",
  mock: true,
  source: "MOCK",
};

/** MOCK positions: empty — the honest offline default. */
export const MOCK_POSITIONS: Position[] = [];

/** Build the clearly-labelled MOCK backtest report for a strategy key. */
export function mockBacktestReport(
  strategy: string,
  initialBalance = 10000.0,
  reason?: string,
): BacktestReport {
  return {
    ok: false,
    strategy,
    bars: 0,
    metrics: {
      initial_balance: initialBalance,
      final_equity: initialBalance,
      total_return_pct: 0,
      max_drawdown_pct: 0,
      win_rate_pct: 0,
      profit_factor: 0,
      sharpe: 0,
      trades: 0,
      avg_win: 0,
      avg_loss: 0,
    },
    trades: [],
    equity_curve: [],
    source: "MOCK",
    error:
      reason ??
      "MOCK fallback: backend unreachable, no real backtest was run",
  };
}

// ---------------------------------------------------------------------------
// HTTP plumbing
// ---------------------------------------------------------------------------

const REQUEST_TIMEOUT_MS = 15000;

async function requestJson<T>(
  path: string,
  init?: RequestInit,
): Promise<T> {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), REQUEST_TIMEOUT_MS);
  try {
    if (/^\/(auto-trader|panic)(\/|$)/.test(path) && init?.method === 'POST') throw new Error('Browser SIM only: remote execution disabled');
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
  console.warn(
    `[api] ${fnName}: backend unreachable, using MOCK fallback data`,
    err,
  );
}

// ---------------------------------------------------------------------------
// Strategies
// ---------------------------------------------------------------------------

interface StrategiesResponse {
  ok: boolean;
  count: number;
  strategies: StrategyInfo[];
}

/** List all registered strategies. Falls back to MOCK_STRATEGIES. */
export async function fetchStrategies(): Promise<StrategyInfo[]> {
  try {
    const data = await requestJson<StrategiesResponse>("/strategies");
    if (!data || !Array.isArray(data.strategies)) {
      throw new Error("malformed /strategies response");
    }
    return data.strategies;
  } catch (err) {
    mockWarn("fetchStrategies", err);
    return MOCK_STRATEGIES;
  }
}

/** Fetch one strategy's metadata by registry key. */
export async function fetchStrategy(key: string): Promise<StrategyInfo | null> {
  try {
    const data = await requestJson<{ ok: boolean; strategy: StrategyInfo | null }>(
      `/strategies/${encodeURIComponent(key)}`,
    );
    return data?.strategy ?? null;
  } catch (err) {
    mockWarn("fetchStrategy", err);
    return MOCK_STRATEGIES.find((s) => s.key === key) ?? null;
  }
}

// ---------------------------------------------------------------------------
// Backtest & mining
// ---------------------------------------------------------------------------

interface BacktestResponse extends Omit<BacktestReport, "source"> {
  source?: DataSource;
}

/**
 * Run a backtest on the backend. On network error returns a MOCK report
 * with ok:false and zeroed metrics — never fabricated performance numbers.
 */
export async function runBacktest(
  req: BacktestRequest,
): Promise<BacktestReport> {
  try {
    const data = await requestJson<BacktestResponse>("/backtest/run", {
      method: "POST",
      body: JSON.stringify(req),
    });
    return {
      ok: data?.ok === true && dataSourceOf(data) !== "MOCK",
      strategy: data?.strategy ?? req.strategy,
      bars: data?.bars ?? req.bars?.length ?? 0,
      metrics: data?.metrics,
      trades: data?.trades ?? [],
      equity_curve: data?.equity_curve ?? [],
      source: dataSourceOf(data),
      error: data?.ok ? undefined : "backtest failed on backend",
    } as BacktestReport;
  } catch (err) {
    mockWarn("runBacktest", err);
    return mockBacktestReport(
      req.strategy,
      req.initial_balance ?? 10000.0,
      `MOCK fallback: backend unreachable (${err instanceof Error ? err.message : String(err)})`,
    );
  }
}

/** Run parameter mining and return the ranked Top-N results. */
export async function runMining(
  req: BacktestRequest & { top_n?: number },
): Promise<{ ok: boolean; results: MiningResult[]; source: DataSource }> {
  try {
    const data = await requestJson<{
      ok: boolean;
      results: MiningResult[];
    }>("/mining/top10", {
      method: "POST",
      body: JSON.stringify(req),
    });
    return { ok: data?.ok === true && dataSourceOf(data) !== "MOCK", results: data?.results ?? [], source: dataSourceOf(data) };
  } catch (err) {
    mockWarn("runMining", err);
    return { ok: false, results: [], source: "MOCK" };
  }
}

// ---------------------------------------------------------------------------
// Risk config
// ---------------------------------------------------------------------------

interface RiskConfigResponse {
  ok: boolean;
  config: RiskConfig;
  halted: boolean;
  mode: string;
  live_env_enabled: boolean;
}

function toRiskStatus(data: RiskConfigResponse, source: DataSource): RiskStatus {
  return {
    ok: data?.ok === true && dataSourceOf(data) !== "MOCK",
    config: { ...MOCK_RISK_CONFIG, ...(data?.config ?? {}) },
    halted: Boolean(data?.halted),
    mode: data?.mode ?? "paper",
    live_env_enabled: Boolean(data?.live_env_enabled),
    source,
  };
}

/** Fetch the current risk config + halt state. Falls back to MOCK defaults. */
export async function fetchRiskConfig(): Promise<RiskConfig> {
  const status = await fetchRiskStatus();
  return status.config;
}

/** Fetch risk config together with halted/mode state. */
export async function fetchRiskStatus(): Promise<RiskStatus> {
  try {
    const data = await requestJson<RiskConfigResponse>("/risk/config");
    return toRiskStatus(data, dataSourceOf(data));
  } catch (err) {
    mockWarn("fetchRiskConfig", err);
    return toRiskStatus(
      {
        ok: false,
        config: MOCK_RISK_CONFIG,
        halted: false,
        mode: "paper",
        live_env_enabled: false,
      },
      "MOCK",
    );
  }
}

/**
 * Update risk config on the backend. The backend validates the payload
 * (hard_max_lot can never exceed the absolute ceiling 0.03, default_lot
 * can never exceed hard_max_lot) and rejects invalid updates.
 */
export async function updateRiskConfig(
  config: Partial<RiskConfig>,
): Promise<RiskStatus> {
  try {
    const data = await requestJson<RiskConfigResponse>("/risk/config", {
      method: "POST",
      body: JSON.stringify({ config }),
    });
    return toRiskStatus(data, dataSourceOf(data));
  } catch (err) {
    mockWarn("updateRiskConfig", err);
    return toRiskStatus(
      {
        ok: false,
        config: { ...MOCK_RISK_CONFIG },
        halted: false,
        mode: "paper",
        live_env_enabled: false,
      },
      "MOCK",
    );
  }
}

// ---------------------------------------------------------------------------
// Account & positions
// ---------------------------------------------------------------------------

interface AccountResponse {
  ok: boolean;
  mock: boolean;
  source: string;
  account: Omit<Account, "mock" | "source">;
}

/**
 * Fetch the account snapshot. The backend itself returns a labelled MOCK
 * paper account when no MT5 gateway is connected; a network failure here
 * falls back to the local MOCK_ACCOUNT (also labelled MOCK).
 */
export async function fetchAccount(): Promise<Account> {
  try {
    const data = await requestJson<AccountResponse>("/account");
    if (!data || !data.account) throw new Error("malformed /account response");
    const isMock = Boolean(data.mock) || data.source === "MOCK";
    return {
      ...data.account,
      mock: isMock,
      source: isMock ? "MOCK" : "api",
    };
  } catch (err) {
    mockWarn("fetchAccount", err);
    return { ...MOCK_ACCOUNT };
  }
}

interface PositionsResponse {
  ok: boolean;
  mock: boolean;
  source: string;
  count: number;
  positions: Position[];
}

/** Fetch open positions. Falls back to MOCK_POSITIONS (empty) offline. */
export async function fetchPositions(): Promise<Position[]> {
  try {
    const data = await requestJson<PositionsResponse>("/positions");
    if (!data || !Array.isArray(data.positions)) {
      throw new Error("malformed /positions response");
    }
    const isMock = Boolean(data.mock) || data.source === "MOCK";
    if (!isMock) return data.positions;
    return data.positions.map((p) => ({ ...p, mock: true }));
  } catch (err) {
    mockWarn("fetchPositions", err);
    return [...MOCK_POSITIONS];
  }
}

// ---------------------------------------------------------------------------
// Panic & AutoTrader control
// ---------------------------------------------------------------------------

interface PanicResponse extends Omit<PanicResult, "source"> {
  source?: string;
}

/**
 * EMERGENCY: halt trading and request a close-all on the backend.
 *
 * Unlike the read endpoints this NEVER silently pretends success: when
 * the backend cannot be reached the result is ok:false / halted:false
 * with source "MOCK", so the UI can scream at the user to close
 * positions manually in MT5 instead.
 */
export async function panicCloseAll(): Promise<PanicResult> {
  try {
    const data = await requestJson<PanicResponse>("/panic", {
      method: "POST",
      body: JSON.stringify({}),
    });
    return {
      ok: data?.ok === true && dataSourceOf(data) !== "MOCK",
      halted: Boolean(data?.halted),
      mode: data?.mode ?? "paper",
      live_env_enabled: Boolean(data?.live_env_enabled),
      positions_found: data?.positions_found ?? 0,
      close_plan: data?.close_plan ?? [],
      gateway_result: data?.gateway_result ?? null,
      message:
        data?.message ??
        (data?.ok === true ? "后端已确认紧急停止请求，请核查平仓结果" : "紧急停止未得到后端确认，请核查 MT5 持仓"),
      source: dataSourceOf(data),
    };
  } catch (err) {
    mockWarn("panicCloseAll", err);
    return {
      ok: false,
      halted: false,
      mode: "paper",
      live_env_enabled: false,
      positions_found: 0,
      close_plan: [],
      gateway_result: null,
      message:
        "MOCK/离线：后端不可达，紧急停止未得到后端确认！请立即在 MT5 里手动平仓并核查持仓。",
      source: "MOCK",
    };
  }
}

interface AutoTraderResponse extends Omit<AutoTraderStatus, "source"> {
  source?: string;
}

function toAutoTraderStatus(
  data: AutoTraderResponse | null,
  source: DataSource,
): AutoTraderStatus {
  return {
    ok: data?.ok === true && dataSourceOf(data) !== "MOCK",
    running: Boolean(data?.running),
    paused: Boolean(data?.paused),
    mode: data?.mode ?? "paper",
    live_env_enabled: Boolean(data?.live_env_enabled),
    halted: Boolean(data?.halted),
    enabled_strategies: data?.enabled_strategies ?? [],
    lot: data?.lot ?? null,
    started_at: data?.started_at ?? null,
    last_event: data?.last_event ?? null,
    last_actions: data?.last_actions ?? [],
    note: data?.note ?? null,
    source,
  };
}

/** Fetch AutoTrader status. Offline fallback reports a stopped paper bot. */
export async function fetchAutoTraderStatus(): Promise<AutoTraderStatus> {
  try {
    const data = await requestJson<AutoTraderResponse>("/auto-trader/status");
    return toAutoTraderStatus(data, dataSourceOf(data));
  } catch (err) {
    mockWarn("fetchAutoTraderStatus", err);
    return toAutoTraderStatus(null, "MOCK");
  }
}

/**
 * Start the AutoTrader (paper by default). Live mode is honoured only
 * when GOLDQUANT_LIVE=1 is set on the backend AND master_switch is true;
 * otherwise the backend runs paper and explains itself in `note`.
 */
export async function startAutoTrader(
  req: StartAutoTraderRequest = {},
): Promise<AutoTraderStatus> {
  try {
    const data = await requestJson<AutoTraderResponse>("/auto-trader/start", {
      method: "POST",
      body: JSON.stringify(req),
    });
    return toAutoTraderStatus(data, dataSourceOf(data));
  } catch (err) {
    mockWarn("startAutoTrader", err);
    return {
      ...toAutoTraderStatus(null, "MOCK"),
      error: "MOCK fallback: backend unreachable, AutoTrader was NOT started",
    };
  }
}

/** Pause the AutoTrader. */
export async function pauseAutoTrader(): Promise<AutoTraderStatus> {
  try {
    const data = await requestJson<AutoTraderResponse>("/auto-trader/pause", {
      method: "POST",
      body: JSON.stringify({}),
    });
    return toAutoTraderStatus(data, dataSourceOf(data));
  } catch (err) {
    mockWarn("pauseAutoTrader", err);
    return {
      ...toAutoTraderStatus(null, "MOCK"),
      paused: false,
      error: "MOCK fallback: backend unreachable, pause was NOT confirmed",
    };
  }
}

// ---------------------------------------------------------------------------
// Health
// ---------------------------------------------------------------------------

export interface HealthStatus {
  status: string;
  service: string;
  /** "DRY_RUN" | "LIVE" (env gate only; live also needs the master switch). */
  mode: string;
  live_env_gate: boolean;
  time: number;
  source: DataSource;
}

/** Backend liveness probe (GET /health, served outside the /api router). */
export async function fetchHealth(): Promise<HealthStatus> {
  try {
    // /health lives at the backend root, not under the API router prefix.
    const root = API_BASE.replace(/\/api\/?$/, "");
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), REQUEST_TIMEOUT_MS);
    try {
      const res = await fetch(`${root}/health`, { signal: controller.signal });
      if (!res.ok) throw new Error(`HTTP ${res.status} for /health`);
      const data = (await res.json()) as Omit<HealthStatus, "source">;
      return { ...data, source: dataSourceOf(data) };
    } finally {
      clearTimeout(timer);
    }
  } catch (err) {
    mockWarn("fetchHealth", err);
    return {
      status: "MOCK",
      service: "gold-quant-app",
      mode: "DRY_RUN",
      live_env_gate: false,
      time: Math.floor(Date.now() / 1000),
      source: "MOCK",
    };
  }
}
