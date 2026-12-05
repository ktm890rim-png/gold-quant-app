/**
 * StrategyManagerPanel.tsx — 策略总管面板（包 #76）
 *
 * 挂载位置：策略库页（pages/StrategyLib.tsx）顶部，由总装步骤接入，
 * 本组件自包含、不依赖页面 props。
 *
 * 功能：
 * - 成绩单：每个策略一张卡——笔数 / 胜率 / PF / 净盈亏 / 最大回撤 /
 *   近期 PF / 衰减标记 / 最近成交，成绩按 Magic 归集（后端包 #75）。
 * - 生命周期：启用 / 观察 / 暂停 / 退役四态徽章；用户可人工改态
 *   （点按钮 → 卡内二次确认 → 调 set-state 接口）。上新与退役的
 *   最终决定权在用户，策略总管只有建议权。
 * - 建议清单：总管的软信号建议（衰减、样本不足等）逐条列出，
 *   采纳与否由用户决定——点建议不会自动改任何状态。
 * - 自动暂停记录：纸交易里硬规则触发（回撤 / PF 跌破红线）被总管
 *   自动暂停的策略及原因，全部留痕展示。
 * - 立即巡检：手动触发总管巡检一轮，巡检完自动刷新成绩单。
 *
 * 数据只经 services/strategyManager.ts 获取。后端不可达时该层返回
 * 带 MOCK 标记的演示数据，本面板顶部亮 MOCK 徽章；离线改态只做
 * 本地预览并明示「未写入后端」，绝不冒充已生效。
 */

import { useCallback, useEffect, useState, type CSSProperties } from "react";
import {
  LIFECYCLE_LABELS,
  LIFECYCLE_STATES,
  fetchStrategyManagerStatus,
  runStrategyReview,
  setStrategyState,
  type LifecycleState,
  type RecommendationSeverity,
  type StrategyManagerStatus,
  type StrategyScorecard,
} from "../services/strategyManager";

// ---------------------------------------------------------------------------
// 小工具
// ---------------------------------------------------------------------------

function fmtNum(v: number, digits = 2): string {
  return Number.isFinite(v) ? v.toFixed(digits) : "—";
}

function fmtPct(v: number): string {
  return Number.isFinite(v) ? `${v.toFixed(2)}%` : "—";
}

function fmtMoney(v: number): string {
  if (!Number.isFinite(v)) return "—";
  const sign = v > 0 ? "+" : "";
  return `${sign}${v.toFixed(2)}`;
}

function fmtTime(iso: string | null): string {
  if (!iso) return "—";
  const d = new Date(iso);
  return Number.isNaN(d.getTime()) ? iso : d.toLocaleString();
}

/** 生命周期徽章样式：启用绿 / 观察紫 / 暂停红 / 退役灰。 */
function lifecycleBadgeStyle(state: LifecycleState): {
  className: string;
  style?: CSSProperties;
} {
  switch (state) {
    case "active":
      return { className: "badge badge-green" };
    case "paused":
      return { className: "badge badge-red" };
    case "observe":
      return {
        className: "badge",
        style: {
          background: "rgba(160, 107, 255, 0.14)",
          borderColor: "var(--blue, #a06bff)",
          color: "var(--blue, #a06bff)",
        },
      };
    default:
      return { className: "badge" };
  }
}

const SEVERITY_META: Record<
  RecommendationSeverity,
  { label: string; color: string; soft: string }
> = {
  info: { label: "提示", color: "var(--accent)", soft: "var(--accent-soft)" },
  warning: { label: "警告", color: "#ff5ea8", soft: "rgba(255, 94, 168, 0.14)" },
  critical: { label: "严重", color: "var(--red)", soft: "var(--red-soft)" },
};

interface PendingConfirm {
  key: string;
  state: LifecycleState;
}

// ---------------------------------------------------------------------------
// 组件
// ---------------------------------------------------------------------------

export default function StrategyManagerPanel() {
  const [status, setStatus] = useState<StrategyManagerStatus | null>(null);
  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [reviewBusy, setReviewBusy] = useState(false);
  const [reviewNote, setReviewNote] = useState<string | null>(null);
  const [pending, setPending] = useState<PendingConfirm | null>(null);
  const [setBusyKey, setSetBusyKey] = useState<string | null>(null);
  const [setNote, setSetNote] = useState<string | null>(null);
  /** 本地状态预览（离线改态 / 接口未回读前），覆盖成绩单上的状态。 */
  const [overrides, setOverrides] = useState<Record<string, LifecycleState>>(
    {},
  );

  const reload = useCallback(async () => {
    try {
      const s = await fetchStrategyManagerStatus();
      setStatus(s);
      setLoadError(null);
    } catch (err) {
      setLoadError(
        err instanceof Error ? err.message : "策略总管状态加载失败",
      );
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void reload();
  }, [reload]);

  const isMock = status?.source === "MOCK";

  const handleReview = useCallback(async () => {
    setReviewBusy(true);
    setReviewNote(null);
    try {
      const result = await runStrategyReview();
      setReviewNote(result.message);
      if (result.source === "api") {
        await reload();
      }
    } finally {
      setReviewBusy(false);
    }
  }, [reload]);

  const handleConfirmSetState = useCallback(async () => {
    if (!pending) return;
    const { key, state } = pending;
    setPending(null);
    setSetBusyKey(key);
    setSetNote(null);
    try {
      const result = await setStrategyState(key, state);
      setSetNote(result.message);
      // 无论后端确认还是离线预览，都先把本地显示切过去；
      // 离线时 result.message 已明示「未写入后端」。
      setOverrides((prev) => ({ ...prev, [key]: result.state }));
      if (result.source === "api" && result.ok) {
        await reload();
      }
    } finally {
      setSetBusyKey(null);
    }
  }, [pending, reload]);

  const effectiveState = useCallback(
    (card: StrategyScorecard): LifecycleState =>
      overrides[card.key] ?? card.state,
    [overrides],
  );

  const nameOf = useCallback(
    (key: string): string =>
      status?.scorecards.find((c) => c.key === key)?.name ?? key,
    [status],
  );

  // -------------------------------------------------------------------------

  return (
    <section style={{ display: "flex", flexDirection: "column", gap: 14 }}>
      {/* ------------------------------ 头部 ------------------------------ */}
      <div className="card">
        <div
          style={{
            display: "flex",
            alignItems: "center",
            gap: 8,
            flexWrap: "wrap",
          }}
        >
          <span style={{ fontSize: 16, fontWeight: 700, color: "var(--text-strong)" }}>
            策略总管
          </span>
          <span className="badge" style={{ borderColor: "var(--accent)", color: "var(--accent)" }}>
            智能体
          </span>
          {isMock && <span className="mock-badge">MOCK 演示数据 · 后端未连接</span>}
          <span style={{ flex: 1 }} />
          <button
            type="button"
            className="btn btn-primary"
            onClick={() => void handleReview()}
            disabled={reviewBusy || loading}
          >
            {reviewBusy ? "巡检中…" : "立即巡检"}
          </button>
        </div>
        <p className="muted" style={{ margin: "8px 0 0", fontSize: 13, lineHeight: 1.6 }}>
          我是策略总管智能体：给每个策略记成绩单、盯近期衰减、管生命周期。
          软信号我只出建议，采纳与否由你决定；只有纸交易里回撤 / PF 跌破硬红线时，
          我才会自动暂停并在这里留痕。上线新策略、退役策略，最终都由你拍板。
        </p>
        <div
          style={{
            display: "flex",
            gap: 12,
            flexWrap: "wrap",
            marginTop: 8,
            fontSize: 12,
          }}
          className="muted"
        >
          <span>
            最近巡检：{status ? fmtTime(status.last_review_at) : "—"}
          </span>
          {status?.note && <span>{status.note}</span>}
        </div>
        {reviewNote && (
          <p style={{ margin: "8px 0 0", fontSize: 13, color: "var(--accent)" }}>
            巡检结果：{reviewNote}
          </p>
        )}
        {setNote && (
          <p style={{ margin: "8px 0 0", fontSize: 13 }} className="muted">
            状态设置：{setNote}
          </p>
        )}
        {loadError && (
          <p className="error-text" style={{ margin: "8px 0 0" }}>
            {loadError}
          </p>
        )}
      </div>

      {/* ---------------------------- 成绩单 ---------------------------- */}
      <div>
        <div className="card-title">策略成绩单（按 Magic 归集）</div>
        {loading && <div className="loading">加载中…</div>}
        {!loading && status && status.scorecards.length === 0 && (
          <div className="empty">暂无策略成绩单。</div>
        )}
        <div
          style={{
            display: "grid",
            gridTemplateColumns: "repeat(auto-fill, minmax(280px, 1fr))",
            gap: 10,
          }}
        >
          {status?.scorecards.map((card) => {
            const state = effectiveState(card);
            const badge = lifecycleBadgeStyle(state);
            const isPending = pending?.key === card.key;
            return (
              <div key={card.key} className="card">
                <div
                  style={{
                    display: "flex",
                    alignItems: "center",
                    gap: 8,
                    flexWrap: "wrap",
                  }}
                >
                  <span
                    style={{
                      fontWeight: 700,
                      color: "var(--text-strong)",
                      fontSize: 14,
                    }}
                  >
                    {card.name || card.key}
                  </span>
                  <span className="muted" style={{ fontSize: 12 }}>
                    Magic {card.magic}
                  </span>
                  <span style={{ flex: 1 }} />
                  <span className={badge.className} style={badge.style}>
                    {LIFECYCLE_LABELS[state]}
                  </span>
                  {card.decay_flag && (
                    <span
                      className="badge"
                      style={{
                        background: "var(--red-soft)",
                        borderColor: "var(--red)",
                        color: "var(--red)",
                      }}
                      title="近期表现显著衰减"
                    >
                      ⚠ 衰减中
                    </span>
                  )}
                </div>

                <div
                  style={{
                    display: "grid",
                    gridTemplateColumns: "repeat(3, 1fr)",
                    gap: "8px 6px",
                    marginTop: 10,
                    fontVariantNumeric: "tabular-nums",
                  }}
                >
                  <div>
                    <div className="stat-value" style={{ fontSize: 16 }}>
                      {card.trades}
                    </div>
                    <div className="stat-label">成交笔数</div>
                  </div>
                  <div>
                    <div className="stat-value" style={{ fontSize: 16 }}>
                      {fmtNum(card.profit_factor)}
                    </div>
                    <div className="stat-label">PF</div>
                  </div>
                  <div>
                    <div
                      className="stat-value"
                      style={{
                        fontSize: 16,
                        color:
                          card.net_pnl > 0
                            ? "var(--green)"
                            : card.net_pnl < 0
                              ? "var(--red)"
                              : undefined,
                      }}
                    >
                      {fmtMoney(card.net_pnl)}
                    </div>
                    <div className="stat-label">净盈亏</div>
                  </div>
                  <div>
                    <div className="stat-value" style={{ fontSize: 16 }}>
                      {fmtPct(card.win_rate_pct)}
                    </div>
                    <div className="stat-label">胜率</div>
                  </div>
                  <div>
                    <div className="stat-value" style={{ fontSize: 16 }}>
                      {fmtPct(card.max_drawdown_pct)}
                    </div>
                    <div className="stat-label">最大回撤</div>
                  </div>
                  <div>
                    <div
                      className="stat-value"
                      style={{
                        fontSize: 16,
                        color:
                          card.decay_flag
                            ? "var(--red)"
                            : undefined,
                      }}
                    >
                      {fmtNum(card.recent_pf)}
                    </div>
                    <div className="stat-label">近期 PF</div>
                  </div>
                </div>

                <div className="muted" style={{ fontSize: 12, marginTop: 8 }}>
                  最近成交：{fmtTime(card.last_trade_at)}
                </div>

                {/* 人工改态：先点目标状态，再卡内二次确认 */}
                <div
                  style={{
                    display: "flex",
                    gap: 6,
                    flexWrap: "wrap",
                    marginTop: 10,
                  }}
                >
                  {LIFECYCLE_STATES.map((s) => (
                    <button
                      key={s}
                      type="button"
                      className="btn"
                      style={{
                        minHeight: 30,
                        padding: "4px 10px",
                        fontSize: 12,
                        ...(s === state
                          ? {
                              borderColor: "var(--accent)",
                              color: "var(--accent)",
                            }
                          : {}),
                      }}
                      disabled={
                        s === state ||
                        setBusyKey === card.key ||
                        (isPending && pending.state !== s)
                      }
                      onClick={() =>
                        setPending(
                          isPending && pending.state === s
                            ? null
                            : { key: card.key, state: s },
                        )
                      }
                    >
                      {LIFECYCLE_LABELS[s]}
                    </button>
                  ))}
                </div>
                {isPending && (
                  <div
                    style={{
                      marginTop: 8,
                      padding: "8px 10px",
                      border: "1px solid var(--accent)",
                      borderRadius: 8,
                      background: "var(--accent-soft)",
                      fontSize: 13,
                      display: "flex",
                      alignItems: "center",
                      gap: 8,
                      flexWrap: "wrap",
                    }}
                  >
                    <span>
                      确认将「{card.name || card.key}」设为「
                      {LIFECYCLE_LABELS[pending.state]}」？
                    </span>
                    <span style={{ flex: 1 }} />
                    <button
                      type="button"
                      className="btn btn-primary"
                      style={{ minHeight: 30, padding: "4px 12px", fontSize: 12 }}
                      disabled={setBusyKey === card.key}
                      onClick={() => void handleConfirmSetState()}
                    >
                      {setBusyKey === card.key ? "提交中…" : "确认"}
                    </button>
                    <button
                      type="button"
                      className="btn"
                      style={{ minHeight: 30, padding: "4px 12px", fontSize: 12 }}
                      onClick={() => setPending(null)}
                    >
                      取消
                    </button>
                  </div>
                )}
              </div>
            );
          })}
        </div>
      </div>

      {/* -------------------------- 自动暂停记录 -------------------------- */}
      <div className="card">
        <div className="card-title">自动暂停记录（纸交易 · 硬规则触发）</div>
        {status && status.auto_paused.length === 0 && (
          <p className="muted" style={{ margin: 0, fontSize: 13 }}>
            暂无自动暂停记录。回撤 / PF 跌破硬红线时，总管会在模拟盘自动暂停
            对应策略，并在这里留下原因。
          </p>
        )}
        <div style={{ display: "flex", flexDirection: "column", gap: 8 }}>
          {status?.auto_paused.map((notice, i) => (
            <div
              key={`${notice.key}-${i}`}
              style={{
                border: "1px solid var(--red)",
                background: "var(--red-soft)",
                borderRadius: 8,
                padding: "8px 10px",
                fontSize: 13,
              }}
            >
              <div style={{ display: "flex", gap: 8, flexWrap: "wrap" }}>
                <strong style={{ color: "var(--text-strong)" }}>
                  {notice.name || nameOf(notice.key)}
                </strong>
                <span className="badge badge-red">已自动暂停</span>
                <span style={{ flex: 1 }} />
                <span className="muted" style={{ fontSize: 12 }}>
                  {fmtTime(notice.paused_at)}
                </span>
              </div>
              <p style={{ margin: "6px 0 0", lineHeight: 1.6 }}>
                {notice.reason}
              </p>
            </div>
          ))}
        </div>
      </div>

      {/* ---------------------------- 建议清单 ---------------------------- */}
      <div>
        <div className="card-title">
          总管建议（仅供参考，采纳与否由你决定）
        </div>
        {!loading && status && status.recommendations.length === 0 && (
          <div className="empty">暂无建议。点「立即巡检」让总管看一轮。</div>
        )}
        <div style={{ display: "flex", flexDirection: "column", gap: 8 }}>
          {status?.recommendations.map((rec, i) => {
            const meta = SEVERITY_META[rec.severity];
            return (
              <div
                key={`${rec.key}-${i}`}
                className="card"
                style={{
                  borderLeft: `3px solid ${meta.color}`,
                  padding: "10px 14px",
                }}
              >
                <div
                  style={{
                    display: "flex",
                    alignItems: "center",
                    gap: 8,
                    flexWrap: "wrap",
                  }}
                >
                  <span
                    className="badge"
                    style={{
                      background: meta.soft,
                      borderColor: meta.color,
                      color: meta.color,
                    }}
                  >
                    {meta.label}
                  </span>
                  <strong style={{ color: "var(--text-strong)", fontSize: 14 }}>
                    {nameOf(rec.key)}
                  </strong>
                  <span style={{ color: "var(--accent)", fontWeight: 600, fontSize: 13 }}>
                    {rec.action}
                  </span>
                </div>
                <p
                  className="muted"
                  style={{ margin: "6px 0 0", fontSize: 13, lineHeight: 1.6 }}
                >
                  {rec.reason}
                </p>
              </div>
            );
          })}
        </div>
        <p className="muted" style={{ fontSize: 12, margin: "8px 0 0" }}>
          注：以上全部是建议，不会自动改动任何策略状态；要采纳，请在上方
          成绩单卡片里手动切换生命周期状态。
        </p>
      </div>
    </section>
  );
}

export { StrategyManagerPanel };
