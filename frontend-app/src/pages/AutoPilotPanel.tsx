/**
 * AutoPilotPanel.tsx — 全自动 AI 交易「自动驾驶」控制台（包 #68）
 *
 * 对接 services/auto.ts（后端包 #67：core/ai_auto_loop.py + api/auto_routes.py）。
 *
 * 页面结构：
 * - 状态主视觉：运行中 / 已停止大状态 + 执行器徽章（模拟盘 / 实盘网关）
 *   + AI 门模式徽章 + 启动 / 停止按钮；
 * - 实时计数行：信号 / AI研判 / 新闻拦截 / AI拦截 / 风控拦截 / 已执行 /
 *   管仓动作，全部用 fx/FutureFx 的 GlowStat 光晕卡；
 * - 管线图：信号 → 新闻 → AI研判 → 确认门 → 风控 → 执行 → 管仓 七个阶段，
 *   下方标注本轮配置（启用策略数 / 品种 / 周期 / AI 门模式）；
 * - 决策流水：闭环每一轮每个阶段的放行 / 拦截与理由（中文），5 秒自动刷新；
 * - 安全说明：默认在模拟盘全自动运行；切实盘三重门缺一不可；
 *   AI 只能拦截，不能绕过风控。
 *
 * 诚实原则：数据来自 MOCK 兜底时页顶亮 MOCK 徽章；离线点启动 / 停止
 * 绝不假装成功，后端理由逐字展示（见 services/auto.ts）。
 */

import { useCallback, useEffect, useRef, useState } from 'react';
import { GlowStat } from '../fx/FutureFx';
import {
  fetchAutoStatus,
  fetchDecisions,
  startAuto,
  stopAuto,
  GATE_MODE_LABELS,
  PIPELINE_STAGES,
  STAGE_LABELS,
  type AutoDecision,
  type AutoStatus,
  type DecisionOutcome,
} from '../services/auto';

const REFRESH_MS = 5000;

/** 结果 → 徽章样式与中文名。 */
const OUTCOME_META: Record<DecisionOutcome, { label: string; cls: string }> = {
  pass: { label: '放行', cls: 'badge badge-green' },
  executed: { label: '已执行', cls: 'badge badge-green' },
  block: { label: '拦截', cls: 'badge badge-red' },
  info: { label: '记录', cls: 'badge' },
};

function fmtTime(iso: string | null): string {
  if (!iso) return '—';
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso;
  return d.toLocaleString('zh-CN', { hour12: false });
}

function directionLabel(dir?: string): string {
  if (!dir) return '';
  const s = dir.toLowerCase();
  if (s === 'buy' || s === 'long' || s === '1') return '做多';
  if (s === 'sell' || s === 'short' || s === '-1') return '做空';
  return dir;
}

export default function AutoPilotPanel() {
  const [status, setStatus] = useState<AutoStatus | null>(null);
  const [decisions, setDecisions] = useState<AutoDecision[]>([]);
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState<'start' | 'stop' | null>(null);
  const [actionMsg, setActionMsg] = useState<string | null>(null);
  const timerRef = useRef<number | null>(null);

  const loadAll = useCallback(async () => {
    const [s, d] = await Promise.all([fetchAutoStatus(), fetchDecisions(100)]);
    setStatus(s);
    setDecisions(d);
    setLoading(false);
  }, []);

  useEffect(() => {
    void loadAll();
    timerRef.current = window.setInterval(() => void loadAll(), REFRESH_MS);
    return () => {
      if (timerRef.current !== null) window.clearInterval(timerRef.current);
    };
  }, [loadAll]);

  const onStart = useCallback(async () => {
    setBusy('start');
    setActionMsg(null);
    const s = await startAuto();
    setStatus(s);
    if (s.source === 'MOCK') {
      setActionMsg(s.error ?? '后端不可达，未真正启动。');
    } else if (!s.ok || !s.running) {
      setActionMsg(s.error ?? s.note ?? '后端未确认启动成功，请查看状态。');
    } else {
      setActionMsg(null);
      void loadAll();
    }
    setBusy(null);
  }, [loadAll]);

  const onStop = useCallback(async () => {
    setBusy('stop');
    setActionMsg(null);
    const s = await stopAuto();
    setStatus(s);
    if (s.source === 'MOCK') {
      setActionMsg(s.error ?? '后端不可达，停止未得到确认。');
    } else if (!s.ok) {
      setActionMsg(s.error ?? s.note ?? '后端未确认停止，请查看状态。');
    } else {
      setActionMsg(null);
      void loadAll();
    }
    setBusy(null);
  }, [loadAll]);

  const anyMock =
    status?.source === 'MOCK' || decisions.some((d) => d.source === 'MOCK');
  const c = status?.counters;
  const running = Boolean(status?.running);
  const isLive = status?.executor === 'live';

  return (
    <div className="page">
      <div className="row row-between" style={{ alignItems: 'center' }}>
        <h2 style={{ margin: 0 }}>自动驾驶 · 全自动 AI 交易</h2>
        <div className="row" style={{ gap: 8, alignItems: 'center' }}>
          {anyMock && <span className="mock-badge">MOCK 演示数据</span>}
          <button type="button" className="btn" onClick={() => void loadAll()}>
            刷新
          </button>
        </div>
      </div>
      <p className="muted" style={{ fontSize: 13 }}>
        闭环流水线：每根 K 线闭合后依次走 信号引擎 → 新闻过滤 → AI 研判 → AI
        确认门 → 风控 → 执行 → 订单编排管仓，全程留痕，下方流水逐条可查。
      </p>

      {loading && !status ? (
        <div className="loading">加载中…</div>
      ) : (
        <>
          {/* ---------- 状态主视觉 ---------- */}
          <div className="card fx-glass" style={{ marginTop: 12 }}>
            <div
              className="row row-between"
              style={{ alignItems: 'center', gap: 12, flexWrap: 'wrap' }}
            >
              <div className="row" style={{ alignItems: 'center', gap: 12 }}>
                <span
                  className={`fx-dot${running ? '' : ' off'}`}
                  aria-hidden="true"
                  style={{
                    width: 16,
                    height: 16,
                    borderRadius: '50%',
                    background: running ? '#43a673' : '#8a7f6a',
                    boxShadow: running
                      ? '0 0 14px rgba(67,166,115,0.8)'
                      : 'none',
                    display: 'inline-block',
                  }}
                />
                <div>
                  <div style={{ fontSize: 26, fontWeight: 700, lineHeight: 1.1 }}>
                    {running ? '运行中' : '已停止'}
                  </div>
                  <div className="muted" style={{ fontSize: 12, marginTop: 2 }}>
                    {status?.started_at
                      ? `启动于 ${fmtTime(status.started_at)}`
                      : '尚未启动'}
                    {status?.last_cycle_at
                      ? ` · 最近一轮 ${fmtTime(status.last_cycle_at)}`
                      : ''}
                  </div>
                </div>
              </div>
              <div className="row" style={{ gap: 8, alignItems: 'center' }}>
                {running ? (
                  <button
                    type="button"
                    className="btn btn-danger"
                    disabled={busy !== null}
                    onClick={() => void onStop()}
                  >
                    {busy === 'stop' ? '停止中…' : '停止闭环'}
                  </button>
                ) : (
                  <button
                    type="button"
                    className="btn btn-primary"
                    disabled={busy !== null}
                    onClick={() => void onStart()}
                  >
                    {busy === 'start' ? '启动中…' : '启动闭环'}
                  </button>
                )}
              </div>
            </div>

            <div
              className="row"
              style={{ gap: 8, marginTop: 12, flexWrap: 'wrap', alignItems: 'center' }}
            >
              <span className={isLive ? 'badge badge-red' : 'badge badge-green'}>
                执行器：{isLive ? '实盘网关' : '模拟盘'}
              </span>
              <span className="badge">
                AI 门：{GATE_MODE_LABELS[status?.ai_gate_mode ?? 'confirm']}
              </span>
              <span className="badge">
                {status?.symbol ?? 'XAUUSD'} · {status?.timeframe ?? 'M5'}
              </span>
              {status?.halted && (
                <span className="badge badge-red">风控熔断已触发 · 已停机</span>
              )}
              {isLive && (
                <span className="badge badge-red">
                  实盘三重门：环境开关 {status?.live_env_enabled ? '开' : '关'} /
                  总开关 {status?.master_switch ? '开' : '关'}
                </span>
              )}
            </div>

            {actionMsg && (
              <p className="error-text" style={{ fontSize: 13, marginTop: 10 }}>
                {actionMsg}
              </p>
            )}
            {!actionMsg && status?.error && (
              <p className="error-text" style={{ fontSize: 13, marginTop: 10 }}>
                {status.error}
              </p>
            )}
            {status?.note && (
              <p className="muted" style={{ fontSize: 13, marginTop: 8 }}>
                {status.note}
              </p>
            )}
          </div>

          {/* ---------- 实时计数 ---------- */}
          {c && (
            <div
              style={{
                display: 'grid',
                gridTemplateColumns: 'repeat(auto-fit, minmax(128px, 1fr))',
                gap: 10,
                marginTop: 14,
              }}
            >
              <GlowStat label="信号数" value={c.signals} digits={0} />
              <GlowStat label="AI 研判" value={c.ai_reviews} digits={0} />
              <GlowStat label="新闻拦截" value={c.news_blocks} digits={0} />
              <GlowStat label="AI 拦截" value={c.ai_blocks} digits={0} />
              <GlowStat label="风控拦截" value={c.risk_blocks} digits={0} />
              <GlowStat
                label="已执行"
                value={c.executed}
                digits={0}
                tone={c.executed > 0 ? 'up' : 'flat'}
              />
              <GlowStat label="管仓动作" value={c.managed} digits={0} />
            </div>
          )}

          {/* ---------- 管线图 ---------- */}
          <div className="card" style={{ marginTop: 14 }}>
            <div className="card-title" style={{ margin: 0 }}>
              决策管线
            </div>
            <div
              className="row"
              style={{
                gap: 6,
                marginTop: 12,
                flexWrap: 'wrap',
                alignItems: 'center',
              }}
            >
              {PIPELINE_STAGES.map((stage, i) => (
                <span
                  key={stage}
                  className="row"
                  style={{ gap: 6, alignItems: 'center' }}
                >
                  <span
                    className="badge"
                    style={{
                      fontSize: 13,
                      padding: '6px 10px',
                      borderColor: 'var(--gq-gold, #c9a227)',
                    }}
                  >
                    {i + 1}. {STAGE_LABELS[stage]}
                  </span>
                  {i < PIPELINE_STAGES.length - 1 && (
                    <span className="muted" aria-hidden="true">
                      →
                    </span>
                  )}
                </span>
              ))}
            </div>
            <p className="muted" style={{ fontSize: 13, marginTop: 10 }}>
              当前配置：已启用策略 {status?.strategies_enabled ?? 0} 个
              {status && status.strategy_keys.length > 0
                ? `（${status.strategy_keys.join('、')}）`
                : ''}
              {' · '}品种 {status?.symbol ?? 'XAUUSD'}
              {' · '}周期 {status?.timeframe ?? 'M5'}
              {' · '}AI 门模式：
              {GATE_MODE_LABELS[status?.ai_gate_mode ?? 'confirm']}
              {status?.ai_gate_mode === 'confirm'
                ? '（AI 明确反对可拦下这一单）'
                : status?.ai_gate_mode === 'advisory'
                  ? '（AI 只给建议，不拦截）'
                  : '（AI 门关闭，AI 判断仅记录）'}
            </p>
          </div>

          {/* ---------- 决策流水 ---------- */}
          <div className="card" style={{ marginTop: 14 }}>
            <div className="row row-between" style={{ alignItems: 'center' }}>
              <span className="card-title" style={{ margin: 0 }}>
                决策流水
              </span>
              <span className="muted" style={{ fontSize: 12 }}>
                每 5 秒自动刷新 · 共 {decisions.length} 条
              </span>
            </div>
            {decisions.length === 0 ? (
              <p className="muted" style={{ fontSize: 13, marginTop: 10 }}>
                暂无决策记录。闭环运行后，每一轮的信号、AI 判断与放行 /
                拦截原因都会记在这里。
              </p>
            ) : (
              <div style={{ marginTop: 10 }}>
                {decisions.map((d) => {
                  const meta = OUTCOME_META[d.outcome] ?? OUTCOME_META.info;
                  return (
                    <div
                      key={d.id}
                      style={{
                        padding: '9px 0',
                        borderTop: '1px solid var(--gq-border, #3d3323)',
                      }}
                    >
                      <div
                        className="row"
                        style={{ gap: 8, alignItems: 'center', flexWrap: 'wrap' }}
                      >
                        <span className="badge">{STAGE_LABELS[d.stage]}</span>
                        <span className={meta.cls}>{meta.label}</span>
                        {d.symbol && (
                          <span style={{ fontSize: 13, fontWeight: 600 }}>
                            {d.symbol}
                          </span>
                        )}
                        {d.direction && (
                          <span
                            style={{
                              fontSize: 13,
                              color:
                                directionLabel(d.direction) === '做多'
                                  ? '#43a673'
                                  : directionLabel(d.direction) === '做空'
                                    ? '#d9534f'
                                    : undefined,
                            }}
                          >
                            {directionLabel(d.direction)}
                          </span>
                        )}
                        {d.strategy && (
                          <span className="muted" style={{ fontSize: 12 }}>
                            {d.strategy}
                          </span>
                        )}
                        <span
                          className="muted"
                          style={{ fontSize: 12, marginLeft: 'auto' }}
                        >
                          {fmtTime(d.ts)}
                        </span>
                        {d.source === 'MOCK' && (
                          <span className="mock-badge">MOCK</span>
                        )}
                      </div>
                      <div style={{ fontSize: 13, marginTop: 4 }}>{d.reason}</div>
                    </div>
                  );
                })}
              </div>
            )}
          </div>

          {/* ---------- 安全说明 ---------- */}
          <div
            className="card"
            style={{
              marginTop: 14,
              borderColor: 'var(--gq-gold, #c9a227)',
            }}
          >
            <div className="card-title" style={{ margin: 0 }}>
              安全边界（写死，不可绕）
            </div>
            <ul
              className="muted"
              style={{ fontSize: 13, marginTop: 8, paddingLeft: 18, lineHeight: 1.7 }}
            >
              <li>默认在内置模拟盘上全自动运行，不碰真实资金。</li>
              <li>
                切实盘需要三者同时成立：后端环境开关 GOLDQUANT_LIVE=1 +
                应用内实盘总开关 + 本人明确确认，缺一不可，任何一环不开就只在模拟盘跑。
              </li>
              <li>
                AI 只能「拦截」信号、永远不能绕过风控，更不能自己下单；每笔订单仍必须过
                风控（硬止损、手数上限 0.03、日亏 3% 熔断）。
              </li>
              <li>没有硬止损的信号一律作废，不会变成订单。</li>
            </ul>
          </div>
        </>
      )}
    </div>
  );
}
