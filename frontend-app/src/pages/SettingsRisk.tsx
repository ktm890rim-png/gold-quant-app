/**
 * SettingsRisk.tsx — Settings & risk page (package #34).
 *
 * Three sections:
 *   1. MT5 gateway binding — broker server, login, symbol mapping and a
 *      live heartbeat status light (polled via fetchHealth). The password
 *      field is type="password", held ONLY in component state (memory):
 *      it is never written to localStorage, never sent anywhere except a
 *      future gateway bind call, and is cleared on unmount / after bind.
 *      Real MT5 credentials belong in backend env vars, never in code.
 *   2. Account circuit breakers — daily loss %, max positions, max total
 *      lot (plus default lot, hard lot cap and max spread), loaded from
 *      and saved to the backend via fetchRiskStatus / updateRiskConfig
 *      (mirrors RiskConfig in backend/app/core/risk_manager.py).
 *   3. Notification toggles — Telegram / push switches for trade
 *      open/close, risk alerts and gateway disconnect. These are plain
 *      UI preferences (no secrets), so they may persist in localStorage.
 *
 * Safety (shared contract):
 *   - Default mode is PAPER / DRY_RUN. Live trading requires backend env
 *     GOLDQUANT_LIVE=1 AND the app master switch; this page never enables
 *     live trading by itself — it only displays the backend-reported mode.
 *   - Every order MUST have a hard SL and lot is hard-capped at 0.03;
 *     the form clamps/validates to those ceilings and the backend
 *     re-validates on save.
 *   - Pages import only from src/services/* (no direct fetch here).
 */

import { useCallback, useEffect, useRef, useState } from "react";
import {
  fetchAccount,
  fetchHealth,
  fetchRiskStatus,
  panicCloseAll,
  updateRiskConfig,
  type Account,
  type HealthStatus,
  type RiskConfig,
  type RiskStatus,
} from "../services/api";

// ---------------------------------------------------------------------------
// Local types & storage keys
// ---------------------------------------------------------------------------

/** Non-secret gateway binding fields (safe to persist locally). */
interface GatewayBinding {
  server: string;
  login: string;
  /** App symbol -> broker symbol, e.g. XAUUSD -> XAUUSD.s */
  symbolApp: string;
  symbolBroker: string;
  terminalPath: string;
}

interface NotificationPrefs {
  telegramEnabled: boolean;
  pushEnabled: boolean;
  onTradeOpen: boolean;
  onTradeClose: boolean;
  onRiskAlert: boolean;
  onDisconnect: boolean;
}

const GATEWAY_STORAGE_KEY = "goldquant.gateway.binding.v1";
const NOTIFY_STORAGE_KEY = "goldquant.notifications.v1";

const DEFAULT_GATEWAY: GatewayBinding = {
  server: "",
  login: "",
  symbolApp: "XAUUSD",
  symbolBroker: "XAUUSD",
  terminalPath: "",
};

const DEFAULT_NOTIFY: NotificationPrefs = {
  telegramEnabled: false,
  pushEnabled: false,
  onTradeOpen: true,
  onTradeClose: true,
  onRiskAlert: true,
  onDisconnect: true,
};

type HeartbeatState = "online" | "degraded" | "offline" | "checking";

function loadJson<T>(key: string, fallback: T): T {
  try {
    const raw = window.localStorage.getItem(key);
    if (!raw) return fallback;
    return { ...fallback, ...(JSON.parse(raw) as Partial<T>) };
  } catch {
    return fallback;
  }
}

function saveJson(key: string, value: unknown): void {
  try {
    window.localStorage.setItem(key, JSON.stringify(value));
  } catch {
    // Storage unavailable (private mode etc.) — preferences stay in memory.
  }
}

// ---------------------------------------------------------------------------
// Small presentational helpers (inline styles: no global CSS dependency)
// ---------------------------------------------------------------------------

const styles: Record<string, React.CSSProperties> = {
  page: { maxWidth: 880, margin: "0 auto", padding: 16, fontFamily: "system-ui, sans-serif" },
  card: {
    border: "1px solid #d9d9d9",
    borderRadius: 8,
    padding: 16,
    marginBottom: 16,
    background: "#fff",
  },
  title: { margin: "0 0 4px", fontSize: 20 },
  sectionTitle: { margin: "0 0 8px", fontSize: 16 },
  hint: { color: "#666", fontSize: 13, margin: "0 0 12px" },
  grid: { display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(220px, 1fr))", gap: 12 },
  field: { display: "flex", flexDirection: "column", gap: 4, fontSize: 13 },
  input: { padding: "8px 10px", border: "1px solid #bbb", borderRadius: 6, fontSize: 14 },
  row: { display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" },
  toggleRow: {
    display: "flex",
    alignItems: "center",
    justifyContent: "space-between",
    padding: "8px 0",
    borderBottom: "1px solid #eee",
    fontSize: 14,
  },
  button: {
    padding: "8px 16px",
    borderRadius: 6,
    border: "1px solid #1677ff",
    background: "#1677ff",
    color: "#fff",
    cursor: "pointer",
    fontSize: 14,
  },
  buttonGhost: {
    padding: "8px 16px",
    borderRadius: 6,
    border: "1px solid #bbb",
    background: "#fff",
    color: "#333",
    cursor: "pointer",
    fontSize: 14,
  },
  buttonDanger: {
    padding: "8px 16px",
    borderRadius: 6,
    border: "1px solid #cf1322",
    background: "#cf1322",
    color: "#fff",
    cursor: "pointer",
    fontSize: 14,
  },
  badge: {
    display: "inline-block",
    padding: "2px 8px",
    borderRadius: 999,
    fontSize: 12,
    border: "1px solid #bbb",
  },
  error: { color: "#cf1322", fontSize: 13 },
  ok: { color: "#389e0d", fontSize: 13 },
};

function heartbeatColor(state: HeartbeatState): string {
  switch (state) {
    case "online":
      return "#52c41a";
    case "degraded":
      return "#faad14";
    case "offline":
      return "#f5222d";
    default:
      return "#bfbfbf";
  }
}

function heartbeatLabel(state: HeartbeatState): string {
  switch (state) {
    case "online":
      return "网关在线（心跳正常）";
    case "degraded":
      return "网关降级（演示/Stub 模式）";
    case "offline":
      return "网关离线（后端不可达）";
    default:
      return "检测中…";
  }
}

interface ToggleProps {
  label: string;
  description?: string;
  checked: boolean;
  disabled?: boolean;
  onChange: (next: boolean) => void;
}

function Toggle({ label, description, checked, disabled, onChange }: ToggleProps) {
  return (
    <div style={styles.toggleRow}>
      <span>
        {label}
        {description ? (
          <span style={{ display: "block", color: "#888", fontSize: 12 }}>{description}</span>
        ) : null}
      </span>
      <label style={{ display: "inline-flex", alignItems: "center", gap: 6, cursor: disabled ? "not-allowed" : "pointer" }}>
        <input
          type="checkbox"
          checked={checked}
          disabled={disabled}
          onChange={(e) => onChange(e.target.checked)}
        />
        <span style={{ fontSize: 12, color: "#666" }}>{checked ? "开" : "关"}</span>
      </label>
    </div>
  );
}

// ---------------------------------------------------------------------------
// Page
// ---------------------------------------------------------------------------

export default function SettingsRisk() {
  // --- Gateway binding (password lives ONLY in this state, never stored) ---
  const [gateway, setGateway] = useState<GatewayBinding>(() =>
    typeof window === "undefined" ? DEFAULT_GATEWAY : loadJson(GATEWAY_STORAGE_KEY, DEFAULT_GATEWAY),
  );
  const [password, setPassword] = useState("");
  const [gatewayMsg, setGatewayMsg] = useState<string | null>(null);

  // --- Heartbeat ---
  const [heartbeat, setHeartbeat] = useState<HeartbeatState>("checking");
  const [health, setHealth] = useState<HealthStatus | null>(null);
  const [lastBeatAt, setLastBeatAt] = useState<string | null>(null);
  const beatTimer = useRef<number | null>(null);

  // --- Account snapshot (read-only context for the breakers) ---
  const [account, setAccount] = useState<Account | null>(null);

  // --- Risk / circuit breakers ---
  const [risk, setRisk] = useState<RiskConfig | null>(null);
  const [riskStatus, setRiskStatus] = useState<RiskStatus | null>(null);
  const [riskMsg, setRiskMsg] = useState<string | null>(null);
  const [riskError, setRiskError] = useState<string | null>(null);
  const [savingRisk, setSavingRisk] = useState(false);

  // --- Notifications ---
  const [notify, setNotify] = useState<NotificationPrefs>(() =>
    typeof window === "undefined" ? DEFAULT_NOTIFY : loadJson(NOTIFY_STORAGE_KEY, DEFAULT_NOTIFY),
  );

  // --- Panic ---
  const [panicMsg, setPanicMsg] = useState<string | null>(null);
  const [panicking, setPanicking] = useState(false);

  const pollHeartbeat = useCallback(async () => {
    const h = await fetchHealth();
    setHealth(h);
    setLastBeatAt(new Date().toLocaleTimeString());
    if (h.source === "MOCK") setHeartbeat("offline");
    else if (h.mode === "LIVE") setHeartbeat("online");
    else setHeartbeat(h.status && h.status !== "ok" ? "degraded" : "online");
  }, []);

  useEffect(() => {
    void pollHeartbeat();
    beatTimer.current = window.setInterval(() => void pollHeartbeat(), 15000);
    return () => {
      if (beatTimer.current !== null) window.clearInterval(beatTimer.current);
      // Never leave the password behind in memory longer than the page lives.
      setPassword("");
    };
  }, [pollHeartbeat]);

  useEffect(() => {
    let cancelled = false;
    void (async () => {
      const [status, acct] = await Promise.all([fetchRiskStatus(), fetchAccount()]);
      if (cancelled) return;
      setRiskStatus(status);
      setRisk(status.config);
      setAccount(acct);
      if (status.source === "MOCK") {
        setRiskMsg("后端未连接：显示 MOCK 默认风控值，保存不会真正生效，请先启动后端。");
      }
    })();
    return () => {
      cancelled = true;
    };
  }, []);

  // --- Gateway handlers ---
  const handleGatewayField = (field: keyof GatewayBinding) => (e: React.ChangeEvent<HTMLInputElement>) => {
    setGateway((prev) => ({ ...prev, [field]: e.target.value }));
    setGatewayMsg(null);
  };

  const handleSaveGateway = () => {
    // Persist ONLY the non-secret fields. The password is deliberately
    // excluded: real credentials are read by the backend/gateway from
    // environment variables (e.g. MT5_PASSWORD), never from the browser.
    saveJson(GATEWAY_STORAGE_KEY, gateway);
    setPassword("");
    setGatewayMsg(
      "绑定信息已保存到本机（不含密码）。密码未保存、未写入 localStorage——网关实际登录请在后端环境变量中配置 MT5 登录密码，保存后请重新输入密码再点「测试连接」。",
    );
  };

  const handleTestConnection = () => {
    // There is no credential-accepting bind endpoint in the API contract;
    // a "test" here only re-checks the backend/gateway heartbeat and is
    // labelled as such, so it never fakes an MT5 login.
    setGatewayMsg("正在检测后端/网关心跳（不发送密码）…");
    void pollHeartbeat().then(() => {
      setGatewayMsg("心跳检测完成，见上方状态灯。注意：本页不会把密码发送或保存到任何地方。");
    });
  };

  // --- Risk handlers ---
  const handleRiskNumber = (field: keyof RiskConfig) => (e: React.ChangeEvent<HTMLInputElement>) => {
    const value = Number(e.target.value);
    setRisk((prev) => (prev ? { ...prev, [field]: Number.isNaN(value) ? 0 : value } : prev));
    setRiskError(null);
  };

  const validateRisk = (cfg: RiskConfig): string | null => {
    if (!(cfg.daily_loss_limit_pct > 0) || cfg.daily_loss_limit_pct > 100)
      return "单日亏损熔断必须在 (0, 100]% 之间。";
    if (!Number.isFinite(cfg.max_positions) || cfg.max_positions < 1 || cfg.max_positions > 20)
      return "最大持仓数必须在 1–20 之间。";
    if (!(cfg.max_total_lot > 0) || cfg.max_total_lot > 0.03)
      return "最大总手数必须在 (0, 0.03] 之间（硬上限 0.03 手）。";
    if (!(cfg.default_lot > 0) || cfg.default_lot > 0.03)
      return "默认手数必须在 (0, 0.03] 之间。";
    if (cfg.hard_max_lot > 0.03) return "单笔硬上限不能超过 0.03 手。";
    if (cfg.default_lot > cfg.hard_max_lot) return "默认手数不能大于单笔硬上限。";
    if (cfg.max_total_lot < cfg.default_lot) return "最大总手数不能小于默认手数。";
    if (!(cfg.max_spread_points > 0)) return "最大点差必须大于 0 点。";
    return null;
  };

  const handleSaveRisk = async () => {
    if (!risk) return;
    const err = validateRisk(risk);
    if (err) {
      setRiskError(err);
      return;
    }
    setSavingRisk(true);
    setRiskError(null);
    try {
      const status = await updateRiskConfig(risk);
      setRiskStatus(status);
      setRisk(status.config);
      setRiskMsg(
        status.source === "MOCK"
          ? "后端未连接：风控值仅在本地 MOCK 回显，未真正保存到后端！"
          : "风控设置已保存到后端并生效。",
      );
    } finally {
      setSavingRisk(false);
    }
  };

  // --- Notification handlers ---
  const handleNotify = (field: keyof NotificationPrefs) => (next: boolean) => {
    setNotify((prev) => {
      const merged = { ...prev, [field]: next };
      saveJson(NOTIFY_STORAGE_KEY, merged);
      return merged;
    });
  };

  // --- Panic ---
  const handlePanic = async () => {
    if (!window.confirm("确认紧急停止？将触发风控熔断、暂停自动交易并生成全部平仓计划。")) return;
    setPanicking(true);
    try {
      const result = await panicCloseAll();
      setPanicMsg(
        result.ok
          ? `${result.message}（发现持仓 ${result.positions_found} 笔）`
          : `未得到后端确认：${result.message}`,
      );
      const status = await fetchRiskStatus();
      setRiskStatus(status);
      setRisk(status.config);
    } finally {
      setPanicking(false);
    }
  };

  const isLive = (riskStatus?.mode ?? health?.mode ?? "paper") === "live" || health?.mode === "LIVE";
  const notifyChannelsOff = !notify.telegramEnabled && !notify.pushEnabled;

  return (
    <div style={styles.page}>
      <h1 style={styles.title}>设置与风控</h1>
      <p style={styles.hint}>
        默认模式为 <strong>模拟盘 / DRY_RUN</strong>。实盘需要后端环境变量 <code>GOLDQUANT_LIVE=1</code>{" "}
        且 App 内总开关同时打开，本页不会单独开启实盘。所有订单必须带硬止损，单笔手数硬上限 0.03 手。
      </p>
      <div style={styles.row}>
        <span style={styles.badge}>当前模式：{isLive ? "LIVE（实盘）" : "PAPER / DRY_RUN（模拟）"}</span>
        <span style={styles.badge}>
          风控状态：{riskStatus?.halted ? "已熔断（交易暂停）" : "正常"}
        </span>
        {account ? (
          <span style={styles.badge}>
            账户 {account.login || "—"} · 净值 {account.equity.toFixed(2)} {account.currency}
            {account.mock ? " · MOCK" : ""}
          </span>
        ) : null}
      </div>

      {/* ---------------- MT5 gateway binding ---------------- */}
      <section style={{ ...styles.card, marginTop: 16 }} aria-label="MT5 网关绑定">
        <h2 style={styles.sectionTitle}>MT5 网关绑定</h2>
        <div style={{ ...styles.row, marginBottom: 12 }}>
          <span
            aria-label={`心跳状态：${heartbeatLabel(heartbeat)}`}
            style={{
              width: 12,
              height: 12,
              borderRadius: "50%",
              background: heartbeatColor(heartbeat),
              display: "inline-block",
              boxShadow: `0 0 6px ${heartbeatColor(heartbeat)}`,
            }}
          />
          <span style={{ fontSize: 14 }}>{heartbeatLabel(heartbeat)}</span>
          {lastBeatAt ? <span style={{ fontSize: 12, color: "#888" }}>最近心跳 {lastBeatAt}（每 15 秒刷新）</span> : null}
          <button type="button" style={styles.buttonGhost} onClick={() => void pollHeartbeat()}>
            立即检测
          </button>
        </div>
        <div style={styles.grid}>
          <label style={styles.field}>
            经纪商服务器（Server）
            <input
              style={styles.input}
              value={gateway.server}
              onChange={handleGatewayField("server")}
              placeholder="例如 Broker-Server / MT5 服务器名"
              autoComplete="off"
            />
          </label>
          <label style={styles.field}>
            MT5 登录账号（Login）
            <input
              style={styles.input}
              value={gateway.login}
              onChange={handleGatewayField("login")}
              placeholder="数字账号"
              inputMode="numeric"
              autoComplete="off"
            />
          </label>
          <label style={styles.field}>
            MT5 密码（Password）
            <input
              style={styles.input}
              type="password"
              value={password}
              onChange={(e) => setPassword(e.target.value)}
              placeholder="仅保存在内存，不写入任何存储"
              autoComplete="new-password"
            />
            <span style={{ color: "#888" }}>安全规则：密码绝不存 localStorage、不写代码；网关实际登录从后端环境变量读取。</span>
          </label>
          <label style={styles.field}>
            MT5 终端路径（可选）
            <input
              style={styles.input}
              value={gateway.terminalPath}
              onChange={handleGatewayField("terminalPath")}
              placeholder="例如 C:\\Program Files\\MetaTrader 5\\terminal64.exe"
              autoComplete="off"
            />
          </label>
          <label style={styles.field}>
            品种映射 — App 品种
            <input
              style={styles.input}
              value={gateway.symbolApp}
              onChange={handleGatewayField("symbolApp")}
              placeholder="XAUUSD"
              autoComplete="off"
            />
          </label>
          <label style={styles.field}>
            品种映射 — 经纪商品种名
            <input
              style={styles.input}
              value={gateway.symbolBroker}
              onChange={handleGatewayField("symbolBroker")}
              placeholder="例如 XAUUSD / XAUUSD.s / GOLD"
              autoComplete="off"
            />
          </label>
        </div>
        <div style={{ ...styles.row, marginTop: 12 }}>
          <button type="button" style={styles.button} onClick={handleSaveGateway}>
            保存绑定（不含密码）
          </button>
          <button type="button" style={styles.buttonGhost} onClick={handleTestConnection}>
            测试连接（心跳）
          </button>
        </div>
        {gatewayMsg ? <p style={{ fontSize: 13, color: "#555" }}>{gatewayMsg}</p> : null}
      </section>

      {/* ---------------- Circuit breakers ---------------- */}
      <section style={styles.card} aria-label="账户熔断与风控">
        <h2 style={styles.sectionTitle}>账户熔断与风控</h2>
        <p style={styles.hint}>
          与后端 RiskConfig 一一对应（backend/app/core/risk_manager.py）。触发单日亏损熔断后自动交易立即暂停；
          每笔订单必须带硬止损，无止损直接拒单。
        </p>
        {risk ? (
          <>
            <div style={styles.grid}>
              <label style={styles.field}>
                单日亏损熔断（% 当日初始净值）
                <input
                  style={styles.input}
                  type="number"
                  min={0.1}
                  max={100}
                  step={0.1}
                  value={risk.daily_loss_limit_pct}
                  onChange={handleRiskNumber("daily_loss_limit_pct")}
                />
              </label>
              <label style={styles.field}>
                最大同时持仓数
                <input
                  style={styles.input}
                  type="number"
                  min={1}
                  max={20}
                  step={1}
                  value={risk.max_positions}
                  onChange={handleRiskNumber("max_positions")}
                />
              </label>
              <label style={styles.field}>
                最大总手数（全部持仓合计，≤ 0.03）
                <input
                  style={styles.input}
                  type="number"
                  min={0.01}
                  max={0.03}
                  step={0.01}
                  value={risk.max_total_lot}
                  onChange={handleRiskNumber("max_total_lot")}
                />
              </label>
              <label style={styles.field}>
                默认手数
                <input
                  style={styles.input}
                  type="number"
                  min={0.01}
                  max={0.03}
                  step={0.01}
                  value={risk.default_lot}
                  onChange={handleRiskNumber("default_lot")}
                />
              </label>
              <label style={styles.field}>
                单笔硬上限（手，绝不超过 0.03）
                <input
                  style={styles.input}
                  type="number"
                  min={0.01}
                  max={0.03}
                  step={0.01}
                  value={risk.hard_max_lot}
                  onChange={handleRiskNumber("hard_max_lot")}
                />
              </label>
              <label style={styles.field}>
                最大点差（点，超过拒单）
                <input
                  style={styles.input}
                  type="number"
                  min={1}
                  step={1}
                  value={risk.max_spread_points}
                  onChange={handleRiskNumber("max_spread_points")}
                />
              </label>
            </div>
            {riskError ? <p style={styles.error}>{riskError}</p> : null}
            {riskMsg ? <p style={styles.ok}>{riskMsg}</p> : null}
            <div style={{ ...styles.row, marginTop: 12 }}>
              <button type="button" style={styles.button} onClick={() => void handleSaveRisk()} disabled={savingRisk}>
                {savingRisk ? "保存中…" : "保存风控设置"}
              </button>
              <button type="button" style={styles.buttonDanger} onClick={() => void handlePanic()} disabled={panicking}>
                {panicking ? "触发中…" : "紧急停止 / 全部平仓（Panic）"}
              </button>
            </div>
            {panicMsg ? <p style={{ fontSize: 13, color: "#555" }}>{panicMsg}</p> : null}
          </>
        ) : (
          <p style={styles.hint}>正在加载风控配置…</p>
        )}
      </section>

      {/* ---------------- Notifications ---------------- */}
      <section style={styles.card} aria-label="通知设置">
        <h2 style={styles.sectionTitle}>通知设置</h2>
        <p style={styles.hint}>
          通知偏好只保存在本机浏览器。Telegram Bot Token 等凭证不在本页填写、绝不写进代码——请在后端环境变量中配置。
        </p>
        <Toggle
          label="Telegram 通知"
          description="通过后端配置的 Telegram Bot 推送"
          checked={notify.telegramEnabled}
          onChange={handleNotify("telegramEnabled")}
        />
        <Toggle
          label="推送通知（Push）"
          description="PWA / 浏览器推送"
          checked={notify.pushEnabled}
          onChange={handleNotify("pushEnabled")}
        />
        <Toggle
          label="开仓通知"
          description="任一策略自动开仓时通知"
          checked={notify.onTradeOpen}
          disabled={notifyChannelsOff}
          onChange={handleNotify("onTradeOpen")}
        />
        <Toggle
          label="平仓通知"
          description="止盈 / 止损 / 手动平仓时通知（含盈亏）"
          checked={notify.onTradeClose}
          disabled={notifyChannelsOff}
          onChange={handleNotify("onTradeClose")}
        />
        <Toggle
          label="风控告警"
          description="熔断触发、拒单、点差过大、接近日亏损上限时告警"
          checked={notify.onRiskAlert}
          disabled={notifyChannelsOff}
          onChange={handleNotify("onRiskAlert")}
        />
        <Toggle
          label="掉线告警"
          description="MT5 网关心跳丢失 / 后端断开时告警"
          checked={notify.onDisconnect}
          disabled={notifyChannelsOff}
          onChange={handleNotify("onDisconnect")}
        />
        {notifyChannelsOff ? (
          <p style={{ fontSize: 12, color: "#888" }}>先打开 Telegram 或推送总开关，下面的事件通知才会生效。</p>
        ) : null}
      </section>
    </div>
  );
}
