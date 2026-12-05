/**
 * Mt5LoginPanel.tsx — MT5 broker-account login panel (package #61).
 *
 * Complements SettingsRisk.tsx: that page only *records* non-secret
 * binding fields locally and never sends a password anywhere; THIS panel
 * performs the real login through the backend gateway
 * (src/services/gateway.ts -> POST /gateway/login, package #60), which
 * calls mt5.login() on the Windows VPS terminal.
 *
 * Password rules (hard):
 *   - The password lives only in this component's state and in the one
 *     login request. It is cleared from state IMMEDIATELY after submit
 *     (before the request resolves), cleared again on unmount, and is
 *     never written to any browser storage or log.
 *   - Login success is never faked: the status card shows only what the
 *     backend gateway reports, and failures show the backend's reason
 *     verbatim in the error banner.
 *   - A successful login does NOT enable live trading by itself: the
 *     backend GOLDQUANT_LIVE=1 env gate AND the app master switch still
 *     apply (default remains PAPER / DRY_RUN).
 *
 * Wiring (integration): render <Mt5LoginPanel /> at the top of the
 * SettingsRisk page (above its "MT5 网关绑定" section) or as its own tab
 * in App.tsx (add a TabKey + TABS entry and mount it in .app-main).
 * The panel is self-contained: no props, all state internal.
 */

import { useCallback, useEffect, useState, type CSSProperties, type FormEvent } from "react";
import {
  fetchGatewayStatus,
  loginMt5,
  logoutMt5,
  reconnectMt5,
  type GatewayStatus,
  type Mt5LoginForm,
} from "../services/gateway";

// ---------------------------------------------------------------------------
// Styles (inline, theme-var based — same approach as SettingsRisk.tsx)
// ---------------------------------------------------------------------------

const styles: Record<string, CSSProperties> = {
  card: {
    border: "1px solid var(--border, #2a2e39)",
    borderRadius: 10,
    padding: 16,
    marginBottom: 16,
    background: "var(--surface, #1c2233)",
    color: "var(--text, #d1d4dc)",
  },
  sectionTitle: { margin: "0 0 8px", fontSize: 16 },
  hint: { color: "var(--muted, #9aa0ae)", fontSize: 13, margin: "0 0 12px", lineHeight: 1.6 },
  grid: {
    display: "grid",
    gridTemplateColumns: "repeat(auto-fit, minmax(220px, 1fr))",
    gap: 12,
  },
  field: { display: "flex", flexDirection: "column", gap: 4, fontSize: 13 },
  input: {
    padding: "8px 10px",
    border: "1px solid var(--border-strong, #363c4e)",
    borderRadius: 6,
    fontSize: 14,
    background: "var(--surface-2, #232a3d)",
    color: "var(--text-strong, #f0f3fa)",
    width: "100%",
    boxSizing: "border-box",
  },
  row: { display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" },
  button: {
    padding: "8px 16px",
    borderRadius: 6,
    border: "1px solid var(--blue, #2962ff)",
    background: "var(--blue, #2962ff)",
    color: "#fff",
    cursor: "pointer",
    fontSize: 14,
  },
  buttonGhost: {
    padding: "8px 16px",
    borderRadius: 6,
    border: "1px solid var(--border-strong, #363c4e)",
    background: "transparent",
    color: "var(--text, #d1d4dc)",
    cursor: "pointer",
    fontSize: 14,
  },
  buttonDanger: {
    padding: "8px 16px",
    borderRadius: 6,
    border: "1px solid var(--red, #ef5350)",
    background: "transparent",
    color: "var(--red, #ef5350)",
    cursor: "pointer",
    fontSize: 14,
  },
  eyeButton: {
    padding: "8px 10px",
    borderRadius: 6,
    border: "1px solid var(--border-strong, #363c4e)",
    background: "transparent",
    color: "var(--muted, #9aa0ae)",
    cursor: "pointer",
    fontSize: 13,
    whiteSpace: "nowrap",
  },
  errorBanner: {
    border: "1px solid var(--red, #ef5350)",
    background: "var(--red-soft, rgba(239,83,80,0.14))",
    color: "var(--text-strong, #f0f3fa)",
    borderRadius: 8,
    padding: "10px 12px",
    fontSize: 13,
    lineHeight: 1.6,
    marginTop: 12,
    wordBreak: "break-word",
  },
  warnBanner: {
    border: "1px solid #faad14",
    background: "rgba(250,173,20,0.12)",
    color: "var(--text-strong, #f0f3fa)",
    borderRadius: 8,
    padding: "10px 12px",
    fontSize: 13,
    lineHeight: 1.6,
    marginTop: 12,
  },
  infoBox: {
    border: "1px solid var(--border, #2a2e39)",
    background: "var(--surface-muted, #171c2a)",
    borderRadius: 8,
    padding: "10px 12px",
    fontSize: 13,
    lineHeight: 1.7,
    marginBottom: 12,
  },
  statGrid: {
    display: "grid",
    gridTemplateColumns: "repeat(auto-fit, minmax(140px, 1fr))",
    gap: 12,
    marginTop: 12,
  },
  statLabel: { fontSize: 12, color: "var(--muted, #9aa0ae)" },
  statValue: { fontSize: 16, fontWeight: 600, color: "var(--text-strong, #f0f3fa)" },
};

type BusyAction = "login" | "logout" | "reconnect" | "refresh" | null;

/**
 * Server-name FORMAT examples for the datalist only. These are generic
 * patterns ("<经纪商名>-<用途>"), NOT any specific broker's real server:
 * the field stays fully editable and the user must use the exact server
 * name their broker gave them (account-opening email / MT5 itself).
 */
const SERVER_PATTERN_EXAMPLES: string[] = [
  "经纪商名-MT5Real",
  "经纪商名-MT5Demo",
  "经纪商名-Live",
  "经纪商名-Demo",
  "经纪商名-Real",
  "经纪商名-Server",
];

function formatMoney(value: number): string {
  return value.toLocaleString("en-US", {
    minimumFractionDigits: 2,
    maximumFractionDigits: 2,
  });
}

// ---------------------------------------------------------------------------
// Panel
// ---------------------------------------------------------------------------

export default function Mt5LoginPanel() {
  const [server, setServer] = useState("");
  const [login, setLogin] = useState("");
  const [password, setPassword] = useState("");
  const [showPassword, setShowPassword] = useState(false);
  const [busy, setBusy] = useState<BusyAction>(null);
  const [status, setStatus] = useState<GatewayStatus | null>(null);
  const [error, setError] = useState<string | null>(null);

  const applyStatus = useCallback((next: GatewayStatus) => {
    setStatus(next);
    // Surface the backend's reason verbatim whenever it reports one for a
    // disconnected state; clear the banner on a clean connected status.
    if (!next.connected && next.last_error) setError(next.last_error);
    else if (next.connected) setError(null);
  }, []);

  const refreshStatus = useCallback(async () => {
    setBusy("refresh");
    try {
      applyStatus(await fetchGatewayStatus());
    } finally {
      setBusy(null);
    }
  }, [applyStatus]);

  useEffect(() => {
    let cancelled = false;
    void (async () => {
      const s = await fetchGatewayStatus();
      if (!cancelled) {
        setStatus(s);
        if (!s.connected && s.last_error) setError(s.last_error);
      }
    })();
    return () => {
      cancelled = true;
      // Never leave the password sitting in state after the panel goes away.
      setPassword("");
    };
  }, []);

  const handleLogin = async (e: FormEvent) => {
    e.preventDefault();
    if (busy) return;
    const form: Mt5LoginForm = {
      login: login.trim(),
      server: server.trim(),
      password,
    };
    if (!form.server) {
      setError("请先填写经纪商服务器名（以经纪商给你的服务器名为准）。");
      return;
    }
    if (!form.login) {
      setError("请先填写 MT5 账号（数字）。");
      return;
    }
    if (!form.password) {
      setError("请先填写密码（交易密码或只读投资者密码）。");
      return;
    }
    // Clear the password from component state IMMEDIATELY after submit —
    // before the request resolves — so it never lingers in the page.
    // `form` above is the only remaining copy, used for this one request.
    setPassword("");
    setShowPassword(false);
    setBusy("login");
    setError(null);
    try {
      const s = await loginMt5(form);
      applyStatus(s);
      if (!s.connected && !s.last_error) {
        setError("登录失败：后端未给出具体原因，请检查服务器名、账号和密码后重试。");
      }
    } finally {
      setBusy(null);
    }
  };

  const handleLogout = async () => {
    if (busy) return;
    setBusy("logout");
    try {
      const s = await logoutMt5();
      applyStatus(s);
      // logoutMt5 reports connected:false on success too; only a real
      // last_error (unconfirmed request) belongs in the error banner.
      if (s.last_error) setError(s.last_error);
      else setError(null);
    } finally {
      setBusy(null);
    }
  };

  const handleReconnect = async () => {
    if (busy) return;
    setBusy("reconnect");
    setError(null);
    try {
      applyStatus(await reconnectMt5());
    } finally {
      setBusy(null);
    }
  };

  const connected = status?.connected === true;
  const account = status?.account;
  const anyBusy = busy !== null;

  return (
    <>
      {/* ---------------- Login form ---------------- */}
      <section style={styles.card} aria-label="MT5 交易商账号登录">
        <h2 style={styles.sectionTitle}>MT5 交易商账号登录</h2>
        <div style={styles.infoBox}>
          <strong>两种密码的区别（填哪个，App 的行为完全不同）：</strong>
          <br />
          · <strong>交易密码（主密码）</strong>：经纪商开户时设的主密码。登录后能看账户、
          也能真正下单交易。
          <br />
          · <strong>只读密码（投资者密码 / Investor Password）</strong>：只能看账户和
          持仓，<strong>不能下单</strong>。如果你填的是只读密码，App 会自动识别并在
          下方状态卡里给出警告——那不是登录失败，是这个密码本身没有交易权限。
        </div>
        <form onSubmit={(e) => void handleLogin(e)}>
          <div style={styles.grid}>
            <label style={styles.field}>
              经纪商服务器（Server）
              <input
                style={styles.input}
                value={server}
                onChange={(e) => setServer(e.target.value)}
                placeholder="例如：经纪商名-MT5Real（格式示例，以经纪商给的为准）"
                list="gq-mt5-server-patterns"
                autoComplete="off"
                spellCheck={false}
              />
              <datalist id="gq-mt5-server-patterns">
                {SERVER_PATTERN_EXAMPLES.map((p) => (
                  <option key={p} value={p}>
                    格式示例
                  </option>
                ))}
              </datalist>
              <span style={{ color: "var(--muted, #9aa0ae)", fontSize: 12 }}>
                下拉里只是命名格式示例，可直接改。请填经纪商开户邮件或 MT5
                登录窗口里显示的准确服务器名，写错一个字都登录不上。
              </span>
            </label>
            <label style={styles.field}>
              MT5 账号（Login）
              <input
                style={styles.input}
                value={login}
                onChange={(e) => setLogin(e.target.value)}
                placeholder="数字账号"
                inputMode="numeric"
                autoComplete="username"
                spellCheck={false}
              />
            </label>
            <label style={styles.field}>
              密码（Password）
              <span style={{ display: "flex", gap: 8 }}>
                <input
                  style={{ ...styles.input, flex: 1 }}
                  type={showPassword ? "text" : "password"}
                  value={password}
                  onChange={(e) => setPassword(e.target.value)}
                  placeholder="交易密码或只读投资者密码"
                  autoComplete="current-password"
                />
                <button
                  type="button"
                  style={styles.eyeButton}
                  onClick={() => setShowPassword((v) => !v)}
                  aria-label={showPassword ? "隐藏密码" : "显示密码"}
                >
                  {showPassword ? "隐藏" : "显示"}
                </button>
              </span>
            </label>
          </div>
          <div style={{ ...styles.row, marginTop: 12 }}>
            <button type="submit" style={styles.button} disabled={anyBusy}>
              {busy === "login" ? "登录中…（正在连接交易商服务器）" : "登录 MT5"}
            </button>
            <button
              type="button"
              style={styles.buttonGhost}
              onClick={() => void refreshStatus()}
              disabled={anyBusy}
            >
              {busy === "refresh" ? "刷新中…" : "刷新状态"}
            </button>
          </div>
        </form>
        <p style={{ ...styles.hint, marginTop: 12, marginBottom: 0 }}>
          安全说明：密码只在你点「登录 MT5」时，经加密连接（HTTPS）发给你自己服务器上的
          MT5 网关，用完即弃——<strong>不保存在手机里、不保存在 App 里、不写进日志</strong>；
          提交后输入框会立即清空。网关那边的密码也只存在服务器内存中，不落盘。
        </p>
        {error ? (
          <div style={styles.errorBanner} role="alert">
            {error}
          </div>
        ) : null}
      </section>

      {/* ---------------- Connection status ---------------- */}
      <section style={styles.card} aria-label="MT5 连接状态">
        <h2 style={styles.sectionTitle}>连接状态</h2>
        <div style={styles.row}>
          <span
            aria-label={connected ? "已连接" : "未连接"}
            style={{
              width: 12,
              height: 12,
              borderRadius: "50%",
              background: connected ? "#26a69a" : "#787b86",
              display: "inline-block",
              boxShadow: connected ? "0 0 6px #26a69a" : "none",
            }}
          />
          <span style={{ fontSize: 14 }}>
            {status === null
              ? "正在查询网关状态…"
              : connected
                ? "已连接（MT5 已登录）"
                : "未连接"}
          </span>
          {connected && status?.read_only ? (
            <span
              style={{
                padding: "2px 8px",
                borderRadius: 999,
                fontSize: 12,
                border: "1px solid #faad14",
                color: "#faad14",
              }}
            >
              只读登录
            </span>
          ) : null}
        </div>

        {connected && account ? (
          <div style={styles.statGrid}>
            <div>
              <div style={styles.statLabel}>账号</div>
              <div style={styles.statValue}>{account.login}</div>
            </div>
            <div>
              <div style={styles.statLabel}>服务器</div>
              <div style={styles.statValue}>{account.server || "—"}</div>
            </div>
            <div>
              <div style={styles.statLabel}>余额（Balance）</div>
              <div style={styles.statValue}>
                {formatMoney(account.balance)} {account.currency}
              </div>
            </div>
            <div>
              <div style={styles.statLabel}>净值（Equity）</div>
              <div style={styles.statValue}>
                {formatMoney(account.equity)} {account.currency}
              </div>
            </div>
            <div>
              <div style={styles.statLabel}>杠杆</div>
              <div style={styles.statValue}>
                {account.leverage > 0 ? `1:${account.leverage}` : "—"}
              </div>
            </div>
          </div>
        ) : null}

        {connected && status?.read_only ? (
          <div style={styles.warnBanner} role="alert">
            警告：当前是用<strong>只读（投资者）密码</strong>登录的，只能查看账户和
            持仓，<strong>不能下单交易</strong>，自动交易也不会真正开单。如需交易，
            请先登出，改用<strong>交易密码（主密码）</strong>重新登录。
          </div>
        ) : null}

        {connected && !status?.read_only ? (
          <p style={{ ...styles.hint, marginTop: 12, marginBottom: 0 }}>
            当前是交易密码登录，具备交易权限。注意：登录成功不等于开启实盘——
            自动交易仍受后端 <code>GOLDQUANT_LIVE=1</code> 环境开关和 App
            内总开关约束，默认仍是模拟 / DRY_RUN。
          </p>
        ) : null}

        <div style={{ ...styles.row, marginTop: 12 }}>
          <button
            type="button"
            style={styles.buttonGhost}
            onClick={() => void handleReconnect()}
            disabled={anyBusy}
          >
            {busy === "reconnect" ? "重连中…" : "重新连接"}
          </button>
          <button
            type="button"
            style={styles.buttonDanger}
            onClick={() => void handleLogout()}
            disabled={anyBusy || !connected}
          >
            {busy === "logout" ? "登出中…" : "登出"}
          </button>
        </div>
      </section>
    </>
  );
}
