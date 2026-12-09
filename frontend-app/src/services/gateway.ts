import { refuseRemoteTrading } from './browserPaperOnly';
/**
 * gateway.ts — MT5 broker-login client for gold-quant-app (package #61).
 *
 * Talks to the backend gateway routes (package #60,
 * backend/app/api/gateway_routes.py + mt5-gateway/login_manager.py):
 *
 *   POST {API_BASE}/gateway/login      { login, server, password }
 *   POST {API_BASE}/gateway/logout     {}
 *   GET  {API_BASE}/gateway/status     -> GatewayStatus
 *   POST {API_BASE}/gateway/reconnect  {}
 *
 * HONESTY RULES (this module is deliberately different from api.ts):
 *   - MOCK fallback is disconnected and never claims success. If the backend is
 *     unreachable or refuses, the returned status is connected:false and
 *     `last_error` carries the backend's reason (or the network error)
 *     verbatim, so the UI can show exactly what happened. A "logged in"
 *     state is only ever reported when the backend itself says so.
 *   - These functions never throw for backend/network failures; they
 *     resolve to a disconnected GatewayStatus with last_error set.
 *     Callers MUST surface last_error to the user.
 *
 * PASSWORD HYGIENE:
 *   - The password is used exactly once: as a field of the JSON body of
 *     the /gateway/login request. This module keeps no copy of it after
 *     the request settles, logs nothing, and never persists anything to
 *     any browser storage (no storage writes of any kind in this file).
 *   - Callers must clear their own copy of the password right after
 *     submitting (Mt5LoginPanel does setPassword("") before awaiting).
 *   - On the server side the password likewise lives only in gateway
 *     process memory (see package #60); it is never written to disk,
 *     config files, code, or logs.
 */

import { API_BASE, type DataSource } from "./api";

// ---------------------------------------------------------------------------
// Types
// ---------------------------------------------------------------------------

/** Login form as typed by the user. `login` is the raw account-number text. */
export interface Mt5LoginForm {
  login: string;
  server: string;
  password: string;
}

/** Account snapshot reported by the gateway after a successful login. */
export interface GatewayAccountInfo {
  /** MT5 account number. */
  login: number;
  /** Broker server name the terminal is logged in to. */
  server: string;
  balance: number;
  equity: number;
  /** Account currency, e.g. "USD". */
  currency: string;
  /** Leverage denominator, e.g. 100 means 1:100. */
  leverage: number;
}

/**
 * Gateway connection status. `connected:false` + `last_error` is the one
 * and only failure representation — there is no mock/pretend state.
 */
export interface GatewayStatus {
  /** MOCK denotes an unavailable or explicitly simulated gateway response. */
  source?: DataSource;
  connected: boolean;
  /**
   * True when the terminal logged in with the read-only (investor)
   * password: account and positions are visible but trading is
   * impossible. Detected and reported by the backend gateway.
   */
  read_only: boolean;
  account?: GatewayAccountInfo;
  /** Backend's refusal reason or the network error, verbatim. */
  last_error?: string;
}

// ---------------------------------------------------------------------------
// HTTP plumbing (mirrors api.ts: AbortController timeout + JSON)
// ---------------------------------------------------------------------------

/** MT5 login through a remote gateway can take a while — allow 45 s. */
const LOGIN_TIMEOUT_MS = 45000;
const DEFAULT_TIMEOUT_MS = 15000;

interface RawBody {
  [key: string]: unknown;
}

function isRecord(value: unknown): value is RawBody {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function toFiniteNumber(value: unknown): number | null {
  if (typeof value === "number" && Number.isFinite(value)) return value;
  if (typeof value === "string") {
    // Tolerate forms like "1:100" for leverage or "123456" for login.
    const cleaned = value.startsWith("1:") ? value.slice(2) : value;
    if (cleaned !== "") {
      const n = Number(cleaned);
      if (Number.isFinite(n)) return n;
    }
  }
  return null;
}

/** Pull the human-readable refusal reason out of a backend body, verbatim. */
function firstReason(body: RawBody | null): string | undefined {
  if (body) {
    for (const key of ["last_error", "error", "reason", "message", "detail"]) {
      const v = body[key];
      if (typeof v === "string" && v.trim() !== "") return v;
    }
  }
  return undefined;
}

/** Unwrap { status: {...} } / { gateway: {...} } / { data: {...} } envelopes. */
function unwrapRoot(body: RawBody): RawBody {
  for (const key of ["status", "gateway", "data", "result"]) {
    const v = body[key];
    if (isRecord(v) && ("connected" in v || "account" in v || "ok" in v)) {
      return v;
    }
  }
  return body;
}

function normalizeAccount(raw: unknown): GatewayAccountInfo | undefined {
  if (!isRecord(raw)) return undefined;
  const login = toFiniteNumber(raw.login ?? raw.account_login ?? raw.number);
  if (login === null) return undefined;
  return {
    login,
    server: typeof raw.server === "string" ? raw.server : "",
    balance: toFiniteNumber(raw.balance) ?? 0,
    equity: toFiniteNumber(raw.equity) ?? 0,
    currency: typeof raw.currency === "string" ? raw.currency : "",
    leverage: toFiniteNumber(raw.leverage) ?? 0,
  };
}

/**
 * Normalize whatever the gateway returned into a GatewayStatus.
 * `httpError` is set when the HTTP layer itself failed (non-2xx); the
 * backend's own reason always wins over a generic HTTP message.
 */
function normalizeStatus(
  body: RawBody | null,
  httpError: string | null,
): GatewayStatus {
  if (!body) {
    return {
      connected: false,
      read_only: false,
      source: "MOCK",
      last_error: `MOCK：${httpError ?? "后端网关接口无响应"}`,
    };
  }
  const root = unwrapRoot(body);
  const account = normalizeAccount(root.account ?? root.account_info);
  const okField = root.ok;
  const connectedField = root.connected;
  // Trust an explicit `connected` flag first. Without one, only claim
  // "connected" when the envelope says ok AND an account payload backs
  // the claim — a bare ok is never enough to fake a logged-in state.
  const mock = root.mock === true || root.source === "MOCK" || body.mock === true || body.source === "MOCK";
  const connected = !httpError && !mock && root.ok !== false && body.ok !== false && (
    typeof connectedField === "boolean"
      ? connectedField
      : okField === true && account !== undefined);
  const modeStr =
    typeof root.mode === "string" ? root.mode.toLowerCase() : "";
  const readOnly =
    root.read_only === true ||
    root.readonly === true ||
    root.is_read_only === true ||
    modeStr === "readonly" ||
    modeStr === "read_only" ||
    modeStr === "investor";
  if (!connected) {
    // Only attach a last_error when the backend actually gave a reason
    // (or the HTTP layer failed). A plain "not logged in" status is a
    // normal state, not an error, and must not be dressed up as one.
    const reason =
      firstReason(root) ?? firstReason(body) ?? httpError ?? undefined;
    return { connected: false, read_only: false, source: mock ? "MOCK" : "api", last_error: reason };
  }
  return {
    source: "api",
    connected: true,
    read_only: readOnly,
    account,
    last_error:
      typeof root.last_error === "string" && root.last_error.trim() !== ""
        ? root.last_error
        : undefined,
  };
}

async function gatewayRequest(
  path: string,
  init: RequestInit | undefined,
  timeoutMs: number,
): Promise<GatewayStatus> {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), timeoutMs);
  try {
    refuseRemoteTrading();
    const res = await fetch(`${API_BASE}${path}`, {
      headers: { "Content-Type": "application/json" },
      ...init,
      signal: controller.signal,
    });
    let body: RawBody | null = null;
    try {
      const parsed: unknown = await res.json();
      if (isRecord(parsed)) body = parsed;
    } catch {
      body = null; // Non-JSON body — fall through with the HTTP status.
    }
    if (!res.ok) {
      return normalizeStatus(
        body,
        `HTTP ${res.status} ${res.statusText} for ${path}`,
      );
    }
    return normalizeStatus(body, null);
  } catch (err) {
    // Network error / timeout / abort: report disconnected + the error.
    // NEVER a pretend success.
    const msg =
      err instanceof DOMException && err.name === "AbortError"
        ? `请求超时（${Math.round(timeoutMs / 1000)} 秒未响应）：${path}`
        : err instanceof Error
          ? err.message
          : String(err);
    return {
      connected: false,
      read_only: false,
      source: "MOCK",
      last_error: `MOCK：无法连接后端网关接口：${msg}`,
    };
  } finally {
    clearTimeout(timer);
  }
}

// ---------------------------------------------------------------------------
// Public API
// ---------------------------------------------------------------------------

/**
 * Log the MT5 terminal in to a broker account via the backend gateway.
 *
 * The password travels only inside this one request body. A numeric
 * account number is sent as a JSON number (MT5 logins are integers);
 * anything else is sent as the trimmed string the user typed.
 *
 * Resolves to the post-login GatewayStatus: connected:true only when the
 * backend confirms the terminal is logged in; otherwise connected:false
 * with the broker/backend reason in last_error, verbatim.
 */
export async function loginMt5(form: Mt5LoginForm): Promise<GatewayStatus> {
  const loginText = form.login.trim();
  const payload: { login: string | number; server: string; password: string } =
    {
      login: /^\d+$/.test(loginText) ? Number(loginText) : loginText,
      server: form.server.trim(),
      password: form.password,
    };
  return gatewayRequest(
    "/gateway/login",
    { method: "POST", body: JSON.stringify(payload) },
    LOGIN_TIMEOUT_MS,
  );
}

/**
 * Log the MT5 terminal out on the backend gateway.
 * If the request cannot be confirmed, the returned status carries the
 * reason in last_error — read it before telling the user it worked.
 */
export async function logoutMt5(): Promise<GatewayStatus> {
  return gatewayRequest(
    "/gateway/logout",
    { method: "POST", body: JSON.stringify({}) },
    DEFAULT_TIMEOUT_MS,
  );
}

/** Fetch the current gateway connection status (no side effects). */
export async function fetchGatewayStatus(): Promise<GatewayStatus> {
  return gatewayRequest("/gateway/status", undefined, DEFAULT_TIMEOUT_MS);
}

/**
 * Ask the gateway to reconnect / re-login with the credentials it already
 * holds in server-side memory (the browser never re-sends a password).
 */
export async function reconnectMt5(): Promise<GatewayStatus> {
  return gatewayRequest(
    "/gateway/reconnect",
    { method: "POST", body: JSON.stringify({}) },
    LOGIN_TIMEOUT_MS,
  );
}
