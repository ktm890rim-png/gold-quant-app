/**
 * ManualTrade.tsx — 手动 / 半自动交易台（包 #65）
 *
 * 三种模式一键切换（后端 core/trading_mode.py）：
 * - 全自动 auto：策略信号过风控后直接下单；
 * - 半自动 semi：策略信号进「待确认」队列，用户点同意才下单，超时作废；
 * - 手动 manual：自动下单关闭，只有本页手动买卖才开仓。
 *
 * 本页功能：
 * - 账户来源卡：内置模拟盘（余额/净值/重置，两步确认）+ MT5 网关状态摘要；
 * - 下单票：品种 / 手数（默认 0.01，硬上限 0.03，超限行内红字警告）/
 *   止损 / 止盈 + 绿色买入、红色卖出大按钮，结果横幅逐字显示后端回执；
 * - 持仓表：逐单平仓、改止损止盈（行内编辑）、一键全平（两步确认）；
 * - 待确认区（半自动）：信号卡（策略/方向/入场/SL/TP/置信度）+
 *   同意开仓 / 拒绝 + 剩余秒数倒计时，每 5 秒自动刷新。
 *
 * 铁律（后端强制，本页同步提示）：手动单同样必须带硬止损，
 * 无止损的单系统直接拒绝；单笔手数硬上限 0.03。
 * 数据只经 src/services/* 获取；后端不可达时 services 层返回带
 * MOCK 标记的演示数据，本页顶部亮 MOCK 徽章，演示回执单独标注，
 * 绝不冒充真实成交。
 */

import { useCallback, useEffect, useRef, useState } from 'react';
import {
  approvePending,
  closeAllPositions,
  closePosition,
  fetchMode,
  fetchPaperAccount,
  fetchPaperPositions,
  fetchPending,
  modifyPosition,
  placeManualOrder,
  rejectPending,
  resetPaper,
  setMode,
  type PaperAccount,
  type PaperPosition,
  type PendingSignal,
  type TradingMode,
} from '../services/manual';
import { fetchGatewayStatus, type GatewayStatus } from '../services/gateway';

// ---------------------------------------------------------------------------
// 常量与展示 helpers（配色与 Dashboard 保持一致）
// ---------------------------------------------------------------------------

const SYMBOLS = ['XAUUSD', 'XAGUSD', 'EURUSD', 'GBPUSD', 'USDJPY', 'GBPJPY', 'AUDUSD', 'USDCAD'];
const HARD_MAX_LOT = 0.03;
const POLL_MS = 5000;

const MODE_DEFS: Array<{ key: TradingMode; label: string; desc: string }> = [
  { key: 'auto', label: '全自动', desc: '策略信号通过风控后自动下单，无需你确认，适合让系统全天候运行。' },
  { key: 'semi', label: '半自动', desc: '策略信号先进入下方待确认队列，你点「同意开仓」才下单，超时自动作废。' },
  { key: 'manual', label: '手动', desc: '自动下单已关闭，只有你在本页点买入/卖出才会开仓，策略只给信号参考。' },
];

const cardStyle: React.CSSProperties = {
  background: '#111827',
  border: '1px solid #1f2937',
  borderRadius: 12,
  padding: '14px 16px',
};

const labelStyle: React.CSSProperties = {
  fontSize: 12,
  color: '#9ca3af',
  textTransform: 'uppercase',
  letterSpacing: 0.6,
  marginBottom: 6,
};

const inputStyle: React.CSSProperties = {
  width: '100%',
  boxSizing: 'border-box',
  background: '#0b1220',
  border: '1px solid #374151',
  borderRadius: 8,
  color: '#f9fafb',
  fontSize: 15,
  padding: '9px 10px',
  fontVariantNumeric: 'tabular-nums',
};

function priceDigits(symbol: string): number {
  if (symbol.includes('JPY')) return 3;
  if (symbol === 'XAUUSD' || symbol === 'XAGUSD') return 2;
  return 5;
}

function fmtPrice(v: number | null | undefined, symbol = 'XAUUSD'): string {
  return v == null ? '—' : v.toFixed(priceDigits(symbol));
}

function fmtMoney(v: number, currency = ''): string {
  const sign = v < 0 ? '-' : '';
  const abs = Math.abs(v).toLocaleString('en-US', {
    minimumFractionDigits: 2,
    maximumFractionDigits: 2,
  });
  return currency ? `${sign}${abs} ${currency}` : `${sign}${abs}`;
}

function pnlColor(v: number): string {
  if (v > 0) return '#16a34a';
  if (v < 0) return '#dc2626';
  return '#6b7280';
}

function parseNum(s: string): number | null {
  if (s.trim() === '') return null;
  const n = Number(s);
  return Number.isFinite(n) ? n : null;
}

interface Banner {
  kind: 'success' | 'mock' | 'error';
  text: string;
}

// ---------------------------------------------------------------------------
// ManualTrade
// ---------------------------------------------------------------------------

export default function ManualTrade(): JSX.Element {
  // 模式
  const [mode, setModeState] = useState<TradingMode>('semi');
  const [modeNote, setModeNote] = useState<string | null>(null);
  const [modeBusy, setModeBusy] = useState(false);

  // 账户与持仓
  const [paper, setPaper] = useState<PaperAccount | null>(null);
  const [positions, setPositions] = useState<PaperPosition[]>([]);
  const [gateway, setGateway] = useState<GatewayStatus | null>(null);
  const [pending, setPending] = useState<PendingSignal[]>([]);

  const [usingMock, setUsingMock] = useState(false);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [banner, setBanner] = useState<Banner | null>(null);
  const [nowMs, setNowMs] = useState(() => Date.now());

  // 下单票
  const [symbol, setSymbol] = useState('XAUUSD');
  const [lotStr, setLotStr] = useState('0.01');
  const [slStr, setSlStr] = useState('');
  const [tpStr, setTpStr] = useState('');
  const [orderBusy, setOrderBusy] = useState<'buy' | 'sell' | null>(null);

  // 持仓行操作
  const [rowBusy, setRowBusy] = useState<number | 'all' | null>(null);
  const [editing, setEditing] = useState<{ ticket: number; sl: string; tp: string } | null>(null);
  const [closeAllStep, setCloseAllStep] = useState<0 | 1>(0);
  const closeAllTimer = useRef<number | null>(null);

  // 模拟盘重置两步确认
  const [resetStep, setResetStep] = useState<0 | 1>(0);
  const [resetBusy, setResetBusy] = useState(false);
  const resetTimer = useRef<number | null>(null);

  // 待确认操作
  const [pendingBusy, setPendingBusy] = useState<string | null>(null);

  const refresh = useCallback(async (includeMode: boolean) => {
    try {
      const [paperAcc, posRes, pendRes, gw] = await Promise.all([
        fetchPaperAccount(),
        fetchPaperPositions(),
        fetchPending(),
        fetchGatewayStatus(),
      ]);
      if (includeMode) {
        const m = await fetchMode();
        setModeState(m.mode);
        setModeNote(m.note ?? null);
        setUsingMock(
          m.source === 'MOCK' ||
            paperAcc.source === 'MOCK' ||
            posRes.source === 'MOCK' ||
            pendRes.source === 'MOCK',
        );
      } else {
        setUsingMock(
          paperAcc.source === 'MOCK' || posRes.source === 'MOCK' || pendRes.source === 'MOCK',
        );
      }
      setPaper(paperAcc);
      setPositions(posRes.positions);
      setPending(pendRes.pending);
      setGateway(gw);
      setLoadError(null);
    } catch (err) {
      setLoadError(err instanceof Error ? err.message : '数据加载失败');
    }
  }, []);

  useEffect(() => {
    void refresh(true);
    const id = window.setInterval(() => void refresh(false), POLL_MS);
    const tick = window.setInterval(() => setNowMs(Date.now()), 1000);
    return () => {
      window.clearInterval(id);
      window.clearInterval(tick);
      if (closeAllTimer.current != null) window.clearTimeout(closeAllTimer.current);
      if (resetTimer.current != null) window.clearTimeout(resetTimer.current);
    };
  }, [refresh]);

  // ------------------------------------------------------------------
  // 模式切换
  // ------------------------------------------------------------------

  const handleModeChange = useCallback(
    async (next: TradingMode) => {
      if (modeBusy || next === mode) return;
      setModeBusy(true);
      try {
        const res = await setMode(next);
        setModeState(res.mode);
        setModeNote(res.note ?? null);
        setBanner({
          kind: res.source === 'MOCK' ? 'mock' : 'success',
          text:
            res.source === 'MOCK'
              ? `已在本页本地切换为「${MODE_DEFS.find((d) => d.key === res.mode)?.label}」（MOCK 演示，后端未确认）`
              : `交易模式已切换为「${MODE_DEFS.find((d) => d.key === res.mode)?.label}」`,
        });
      } finally {
        setModeBusy(false);
      }
    },
    [mode, modeBusy],
  );

  // ------------------------------------------------------------------
  // 下单
  // ------------------------------------------------------------------

  const lot = parseNum(lotStr);
  const lotInvalid = lot == null || lot <= 0;
  const lotOverCap = lot != null && lot > HARD_MAX_LOT;
  const slPrice = parseNum(slStr);
  const tpPrice = parseNum(tpStr);
  const orderInvalid = lotInvalid || lotOverCap || slPrice == null;

  const handleOrder = useCallback(
    async (action: 'buy' | 'sell') => {
      if (orderBusy || orderInvalid || lot == null || slPrice == null) return;
      setOrderBusy(action);
      setBanner(null);
      try {
        const res = await placeManualOrder({
          symbol,
          action,
          lot,
          sl_price: slPrice,
          tp_price: tpPrice,
        });
        if (res.source === 'MOCK') {
          setBanner({ kind: 'mock', text: `${res.message}（演示回执，单号 #${res.ticket ?? '—'}，不是真实成交）` });
        } else if (res.ok) {
          setBanner({
            kind: 'success',
            text: `${res.message}${res.ticket != null ? ` · 单号 #${res.ticket}` : ''}${res.price != null ? ` · 成交价 ${fmtPrice(res.price, symbol)}` : ''}`,
          });
        } else {
          // 后端拒绝理由逐字显示
          setBanner({ kind: 'error', text: res.message });
        }
        await refresh(false);
      } finally {
        setOrderBusy(null);
      }
    },
    [orderBusy, orderInvalid, lot, slPrice, tpPrice, symbol, refresh],
  );

  // ------------------------------------------------------------------
  // 持仓操作
  // ------------------------------------------------------------------

  const handleClose = useCallback(
    async (ticket: number) => {
      if (rowBusy != null) return;
      setRowBusy(ticket);
      setBanner(null);
      try {
        const res = await closePosition(ticket);
        if (res.source === 'MOCK') {
          setBanner({ kind: 'mock', text: `${res.message}（演示回执，不是真实平仓）` });
        } else if (res.ok) {
          setBanner({ kind: 'success', text: res.message });
        } else {
          setBanner({ kind: 'error', text: res.message });
        }
        await refresh(false);
      } finally {
        setRowBusy(null);
      }
    },
    [rowBusy, refresh],
  );

  const handleCloseAll = useCallback(async () => {
    if (rowBusy != null) return;
    if (closeAllStep === 0) {
      setCloseAllStep(1);
      if (closeAllTimer.current != null) window.clearTimeout(closeAllTimer.current);
      closeAllTimer.current = window.setTimeout(() => setCloseAllStep(0), 3000);
      return;
    }
    if (closeAllTimer.current != null) window.clearTimeout(closeAllTimer.current);
    setCloseAllStep(0);
    setRowBusy('all');
    setBanner(null);
    try {
      const res = await closeAllPositions();
      setBanner({
        kind: res.source === 'MOCK' ? 'mock' : res.ok ? 'success' : 'error',
        text: res.message,
      });
      await refresh(false);
    } finally {
      setRowBusy(null);
    }
  }, [closeAllStep, rowBusy, refresh]);

  const handleModifySave = useCallback(async () => {
    if (!editing || rowBusy != null) return;
    const sl = parseNum(editing.sl);
    const tp = parseNum(editing.tp);
    if (sl == null) {
      setBanner({ kind: 'error', text: '止损价不能为空：无止损的持仓不允许保存（铁律）。' });
      return;
    }
    setRowBusy(editing.ticket);
    setBanner(null);
    try {
      const res = await modifyPosition(editing.ticket, sl, tp);
      setBanner({
        kind: res.source === 'MOCK' ? 'mock' : res.ok ? 'success' : 'error',
        text: res.message,
      });
      if (res.ok) setEditing(null);
      await refresh(false);
    } finally {
      setRowBusy(null);
    }
  }, [editing, rowBusy, refresh]);

  // ------------------------------------------------------------------
  // 模拟盘重置
  // ------------------------------------------------------------------

  const handleReset = useCallback(async () => {
    if (resetBusy) return;
    if (resetStep === 0) {
      setResetStep(1);
      if (resetTimer.current != null) window.clearTimeout(resetTimer.current);
      resetTimer.current = window.setTimeout(() => setResetStep(0), 3000);
      return;
    }
    if (resetTimer.current != null) window.clearTimeout(resetTimer.current);
    setResetStep(0);
    setResetBusy(true);
    setBanner(null);
    try {
      const res = await resetPaper();
      setBanner({
        kind: res.source === 'MOCK' ? 'mock' : res.ok ? 'success' : 'error',
        text: res.message,
      });
      await refresh(false);
    } finally {
      setResetBusy(false);
    }
  }, [resetBusy, resetStep, refresh]);

  // ------------------------------------------------------------------
  // 待确认信号
  // ------------------------------------------------------------------

  const handlePending = useCallback(
    async (p: PendingSignal, approve: boolean) => {
      if (pendingBusy) return;
      setPendingBusy(p.id);
      setBanner(null);
      try {
        const res = approve ? await approvePending(p.id) : await rejectPending(p.id);
        if (res.source === 'MOCK') {
          setBanner({ kind: 'mock', text: res.message });
        } else {
          setBanner({ kind: res.ok ? 'success' : 'error', text: res.message });
        }
        await refresh(false);
      } finally {
        setPendingBusy(null);
      }
    },
    [pendingBusy, refresh],
  );

  const floatingTotal = positions.reduce((s, p) => s + p.profit, 0);
  const activeModeDef = MODE_DEFS.find((d) => d.key === mode);

  const gatewayText = (() => {
    if (!gateway) return '状态加载中…';
    if (gateway.connected && gateway.account) {
      const a = gateway.account;
      return `已连接 · 账号 ${a.login} · ${a.server} · 余额 ${fmtMoney(a.balance, a.currency)} · 净值 ${fmtMoney(a.equity, a.currency)} · 杠杆 1:${a.leverage}${gateway.read_only ? ' · ⚠ 只读（投资者）密码：只能看盘，不能下单' : ''}`;
    }
    return `未连接${gateway.last_error ? `：${gateway.last_error}` : '（到「设置风控」页用 MT5 登录面板登录）'}`;
  })();

  return (
    <div style={{ padding: 20, fontFamily: 'system-ui, -apple-system, sans-serif', color: '#e5e7eb' }}>
      {/* 标题行 */}
      <div style={{ display: 'flex', alignItems: 'center', gap: 12, flexWrap: 'wrap' }}>
        <h1 style={{ fontSize: 24, margin: 0, color: '#f9fafb' }}>手动交易台</h1>
        {usingMock && (
          <span
            style={{
              background: '#f59e0b',
              color: '#111827',
              fontWeight: 800,
              fontSize: 12,
              padding: '3px 10px',
              borderRadius: 999,
              letterSpacing: 1,
            }}
            title="后端不可达，当前为 services 层 MOCK 演示数据与演示回执，不是真实账户/成交"
          >
            MOCK 演示数据
          </span>
        )}
        <span
          style={{
            background: '#1e3a5f',
            color: '#93c5fd',
            fontSize: 12,
            fontWeight: 700,
            padding: '3px 10px',
            borderRadius: 999,
          }}
        >
          当前模式：{activeModeDef?.label}
        </span>
      </div>

      {loadError && (
        <div
          style={{
            marginTop: 12,
            background: '#451a1a',
            border: '1px solid #7f1d1d',
            color: '#fca5a5',
            borderRadius: 8,
            padding: '10px 14px',
            fontSize: 13,
          }}
        >
          数据加载异常：{loadError}
        </div>
      )}

      {banner && (
        <div
          role={banner.kind === 'error' ? 'alert' : undefined}
          style={{
            marginTop: 12,
            borderRadius: 8,
            padding: '10px 14px',
            fontSize: 14,
            fontWeight: 600,
            background: banner.kind === 'error' ? '#451a1a' : banner.kind === 'mock' ? '#45300a' : '#052e16',
            border: `1px solid ${banner.kind === 'error' ? '#7f1d1d' : banner.kind === 'mock' ? '#92400e' : '#166534'}`,
            color: banner.kind === 'error' ? '#fca5a5' : banner.kind === 'mock' ? '#fcd34d' : '#86efac',
          }}
        >
          {banner.kind === 'mock' ? 'MOCK 演示回执 · ' : ''}
          {banner.text}
        </div>
      )}

      {/* 模式切换 */}
      <div style={{ ...cardStyle, marginTop: 16 }}>
        <div style={labelStyle}>交易模式 Trading Mode</div>
        <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap' }}>
          {MODE_DEFS.map((d) => {
            const active = d.key === mode;
            return (
              <button
                key={d.key}
                type="button"
                disabled={modeBusy}
                onClick={() => void handleModeChange(d.key)}
                style={{
                  flex: '1 1 110px',
                  padding: '12px 10px',
                  fontSize: 16,
                  fontWeight: 800,
                  borderRadius: 10,
                  cursor: modeBusy ? 'wait' : 'pointer',
                  border: active ? '2px solid #f0b90b' : '2px solid #374151',
                  background: active ? '#3a2f0a' : '#0b1220',
                  color: active ? '#f0b90b' : '#d1d5db',
                }}
              >
                {d.label}
                <span style={{ display: 'block', fontSize: 11, fontWeight: 400, color: '#9ca3af', marginTop: 2 }}>
                  {d.key.toUpperCase()}
                </span>
              </button>
            );
          })}
        </div>
        <div style={{ fontSize: 13, color: '#d1d5db', marginTop: 10 }}>{activeModeDef?.desc}</div>
        {modeNote && <div style={{ fontSize: 12, color: '#9ca3af', marginTop: 4 }}>{modeNote}</div>}
      </div>

      {/* 账户来源卡 */}
      <div style={{ display: 'flex', gap: 12, flexWrap: 'wrap', marginTop: 12 }}>
        <div style={{ ...cardStyle, flex: '1 1 300px' }}>
          <div style={labelStyle}>内置模拟盘 Paper（不连 MT5 也能全功能跑）</div>
          {paper ? (
            <>
              <div style={{ display: 'flex', gap: 18, flexWrap: 'wrap', fontVariantNumeric: 'tabular-nums' }}>
                <div>
                  <div style={{ fontSize: 12, color: '#9ca3af' }}>余额</div>
                  <div style={{ fontSize: 20, fontWeight: 700, color: '#f9fafb' }}>
                    {fmtMoney(paper.balance, paper.currency)}
                  </div>
                </div>
                <div>
                  <div style={{ fontSize: 12, color: '#9ca3af' }}>净值</div>
                  <div style={{ fontSize: 20, fontWeight: 700, color: '#f9fafb' }}>
                    {fmtMoney(paper.equity, paper.currency)}
                  </div>
                </div>
                <div>
                  <div style={{ fontSize: 12, color: '#9ca3af' }}>可用保证金</div>
                  <div style={{ fontSize: 16, fontWeight: 600, color: '#d1d5db', paddingTop: 3 }}>
                    {fmtMoney(paper.free_margin, paper.currency)}
                  </div>
                </div>
                <div>
                  <div style={{ fontSize: 12, color: '#9ca3af' }}>已实现盈亏</div>
                  <div style={{ fontSize: 16, fontWeight: 600, color: pnlColor(paper.realized_pnl), paddingTop: 3 }}>
                    {fmtMoney(paper.realized_pnl, paper.currency)}
                  </div>
                </div>
              </div>
              <button
                type="button"
                disabled={resetBusy}
                onClick={() => void handleReset()}
                style={{
                  marginTop: 10,
                  padding: '8px 14px',
                  fontSize: 13,
                  fontWeight: 700,
                  borderRadius: 8,
                  cursor: resetBusy ? 'wait' : 'pointer',
                  border: resetStep === 1 ? '2px solid #fca5a5' : '1px solid #4b5563',
                  background: resetStep === 1 ? '#991b1b' : '#1f2937',
                  color: '#f9fafb',
                }}
              >
                {resetBusy ? '重置中…' : resetStep === 1 ? '⚠ 再次点击确认重置（清仓+余额归零重开）' : '重置模拟盘'}
              </button>
              {resetStep === 1 && (
                <span style={{ fontSize: 12, color: '#fca5a5', marginLeft: 8 }}>3 秒内再次点击生效</span>
              )}
            </>
          ) : (
            <div style={{ color: '#9ca3af', fontSize: 14 }}>加载中…</div>
          )}
        </div>

        <div style={{ ...cardStyle, flex: '1 1 300px' }}>
          <div style={labelStyle}>MT5 账户 Gateway</div>
          <div style={{ display: 'flex', alignItems: 'flex-start', gap: 8 }}>
            <span
              aria-hidden="true"
              style={{
                width: 10,
                height: 10,
                borderRadius: '50%',
                marginTop: 5,
                flexShrink: 0,
                background: gateway?.connected ? '#4ade80' : '#6b7280',
                boxShadow: gateway?.connected ? '0 0 8px #4ade80' : 'none',
              }}
            />
            <div style={{ fontSize: 14, color: '#d1d5db', lineHeight: 1.6 }}>{gatewayText}</div>
          </div>
          <div style={{ fontSize: 12, color: '#9ca3af', marginTop: 8 }}>
            手动单走当前账户来源：网关已登录时可对接 MT5 账户，未登录时在内置模拟盘成交（仍过同一套风控）。
          </div>
        </div>
      </div>

      {/* 下单票 + 待确认 并排 */}
      <div style={{ display: 'flex', gap: 12, flexWrap: 'wrap', marginTop: 12, alignItems: 'flex-start' }}>
        {/* 下单票 */}
        <div style={{ ...cardStyle, flex: '1 1 320px' }}>
          <div style={labelStyle}>手动下单 Order Ticket</div>
          <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 10 }}>
            <label style={{ gridColumn: '1 / -1' }}>
              <span style={{ fontSize: 12, color: '#9ca3af' }}>品种 Symbol</span>
              <select value={symbol} onChange={(e) => setSymbol(e.target.value)} style={inputStyle}>
                {SYMBOLS.map((s) => (
                  <option key={s} value={s}>
                    {s}
                  </option>
                ))}
              </select>
            </label>
            <label>
              <span style={{ fontSize: 12, color: '#9ca3af' }}>手数 Lot（默认 0.01）</span>
              <input
                type="number"
                step="0.01"
                min="0.01"
                value={lotStr}
                onChange={(e) => setLotStr(e.target.value)}
                style={{ ...inputStyle, borderColor: lotOverCap ? '#dc2626' : '#374151' }}
              />
            </label>
            <label>
              <span style={{ fontSize: 12, color: '#9ca3af' }}>止损价 SL（必填）</span>
              <input
                type="number"
                step="0.01"
                placeholder="如 2643.35"
                value={slStr}
                onChange={(e) => setSlStr(e.target.value)}
                style={{ ...inputStyle, borderColor: slPrice == null && slStr !== '' ? '#dc2626' : '#374151' }}
              />
            </label>
            <label style={{ gridColumn: '1 / -1' }}>
              <span style={{ fontSize: 12, color: '#9ca3af' }}>止盈价 TP（可选）</span>
              <input
                type="number"
                step="0.01"
                placeholder="不设止盈可留空"
                value={tpStr}
                onChange={(e) => setTpStr(e.target.value)}
                style={inputStyle}
              />
            </label>
          </div>

          {lotOverCap && (
            <div style={{ fontSize: 13, color: '#f87171', fontWeight: 700, marginTop: 8 }}>
              ⚠ 手数 {lot?.toFixed(2)} 超过硬上限 {HARD_MAX_LOT.toFixed(2)} 手，系统会直接拒绝这笔订单。
            </div>
          )}
          {lotInvalid && !lotOverCap && (
            <div style={{ fontSize: 13, color: '#f87171', marginTop: 8 }}>手数无效：必须大于 0。</div>
          )}
          {slPrice == null && (
            <div style={{ fontSize: 13, color: '#f87171', marginTop: 8 }}>
              未填止损价：无止损的单系统会直接拒绝（铁律），先填 SL 才能下单。
            </div>
          )}
          <div style={{ fontSize: 12, color: '#9ca3af', marginTop: 8, lineHeight: 1.6 }}>
            按 ATR 设止损：止损距离 ≈ ATR(14) × 1.5 —— 做多 SL = 现价 − 距离，做空 SL = 现价 + 距离；
            ATR 当前读数可在「图表」页的指标工作室查看后填入。
          </div>

          <div style={{ display: 'flex', gap: 10, marginTop: 12 }}>
            <button
              type="button"
              disabled={orderBusy != null || orderInvalid}
              onClick={() => void handleOrder('buy')}
              style={{
                flex: 1,
                padding: '16px 10px',
                fontSize: 18,
                fontWeight: 800,
                letterSpacing: 1,
                color: '#fff',
                background: orderInvalid ? '#14532d' : '#16a34a',
                opacity: orderInvalid ? 0.55 : 1,
                border: 'none',
                borderRadius: 10,
                cursor: orderBusy != null || orderInvalid ? 'not-allowed' : 'pointer',
              }}
            >
              {orderBusy === 'buy' ? '下单中…' : '买入 BUY'}
            </button>
            <button
              type="button"
              disabled={orderBusy != null || orderInvalid}
              onClick={() => void handleOrder('sell')}
              style={{
                flex: 1,
                padding: '16px 10px',
                fontSize: 18,
                fontWeight: 800,
                letterSpacing: 1,
                color: '#fff',
                background: orderInvalid ? '#7f1d1d' : '#dc2626',
                opacity: orderInvalid ? 0.55 : 1,
                border: 'none',
                borderRadius: 10,
                cursor: orderBusy != null || orderInvalid ? 'not-allowed' : 'pointer',
              }}
            >
              {orderBusy === 'sell' ? '下单中…' : '卖出 SELL'}
            </button>
          </div>

          <div
            style={{
              marginTop: 12,
              background: '#1c1408',
              border: '1px solid #92400e',
              color: '#fcd34d',
              borderRadius: 8,
              padding: '9px 12px',
              fontSize: 13,
              lineHeight: 1.6,
            }}
          >
            ⚠ 铁律：手动单同样必须带止损 —— 无止损的单系统会直接拒绝；单笔手数硬上限 0.03 手；
            点差过大、触发日亏损熔断时手动单同样会被风控拦下。
          </div>
        </div>

        {/* 待确认信号（半自动） */}
        <div style={{ ...cardStyle, flex: '1 1 340px' }}>
          <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
            <div style={{ ...labelStyle, marginBottom: 0 }}>待确认信号 Pending（半自动）</div>
            <span
              style={{
                background: mode === 'semi' ? '#14532d' : '#374151',
                color: mode === 'semi' ? '#4ade80' : '#d1d5db',
                fontSize: 11,
                fontWeight: 700,
                padding: '2px 8px',
                borderRadius: 999,
              }}
            >
              {mode === 'semi' ? '生效中' : '仅半自动模式生效'}
            </span>
            <span style={{ fontSize: 12, color: '#6b7280', marginLeft: 'auto' }}>每 {POLL_MS / 1000}s 刷新</span>
          </div>

          {pending.length === 0 ? (
            <div style={{ color: '#9ca3af', fontSize: 14, marginTop: 12 }}>
              暂无待确认信号。半自动模式下，策略在新 K 线闭合出信号后会先进入这里，等你确认。
            </div>
          ) : (
            <div style={{ display: 'flex', flexDirection: 'column', gap: 10, marginTop: 12 }}>
              {pending.map((p) => {
                const expiresMs = Date.parse(p.expires_at);
                const secsLeft = Number.isFinite(expiresMs)
                  ? Math.max(0, Math.round((expiresMs - nowMs) / 1000))
                  : null;
                const busy = pendingBusy === p.id;
                return (
                  <div
                    key={p.id}
                    style={{
                      border: '1px solid #374151',
                      borderRadius: 10,
                      padding: '10px 12px',
                      background: '#0b1220',
                    }}
                  >
                    <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
                      <strong style={{ color: '#f9fafb', fontSize: 14 }}>
                        {p.strategy_name ?? p.strategy}
                      </strong>
                      <span style={{ color: '#6b7280', fontSize: 12 }}>#{p.magic || '—'}</span>
                      <span
                        style={{
                          fontWeight: 800,
                          fontSize: 12,
                          padding: '2px 8px',
                          borderRadius: 999,
                          background: p.action === 'buy' ? '#14532d' : '#7f1d1d',
                          color: p.action === 'buy' ? '#4ade80' : '#f87171',
                        }}
                      >
                        {p.action === 'buy' ? '做多 BUY' : '做空 SELL'}
                      </span>
                      <span style={{ color: '#d1d5db', fontSize: 13 }}>{p.symbol}</span>
                      <span
                        style={{
                          marginLeft: 'auto',
                          fontSize: 13,
                          fontWeight: 700,
                          fontVariantNumeric: 'tabular-nums',
                          color: secsLeft != null && secsLeft <= 10 ? '#f87171' : '#f0b90b',
                        }}
                      >
                        {secsLeft != null ? `剩余 ${secsLeft}s` : ''}
                      </span>
                    </div>

                    <div
                      style={{
                        display: 'grid',
                        gridTemplateColumns: 'repeat(auto-fit, minmax(96px, 1fr))',
                        gap: 6,
                        marginTop: 8,
                        fontSize: 13,
                        color: '#d1d5db',
                        fontVariantNumeric: 'tabular-nums',
                      }}
                    >
                      <div>入场 {fmtPrice(p.entry_price, p.symbol)}</div>
                      <div>
                        止损 <span style={{ color: '#f87171' }}>{fmtPrice(p.sl_price, p.symbol)}</span>
                      </div>
                      <div>
                        止盈 <span style={{ color: '#4ade80' }}>{fmtPrice(p.tp_price, p.symbol)}</span>
                      </div>
                      <div>手数 {p.lot.toFixed(2)}</div>
                    </div>

                    <div style={{ marginTop: 8 }}>
                      <div style={{ display: 'flex', justifyContent: 'space-between', fontSize: 12, color: '#9ca3af' }}>
                        <span>置信度</span>
                        <span>{Math.round(p.confidence * 100)}%</span>
                      </div>
                      <div style={{ height: 6, background: '#1f2937', borderRadius: 999, marginTop: 3 }}>
                        <div
                          style={{
                            height: '100%',
                            width: `${Math.round(p.confidence * 100)}%`,
                            background: 'linear-gradient(90deg, #b8860b, #f0b90b)',
                            borderRadius: 999,
                          }}
                        />
                      </div>
                    </div>

                    {p.reason && (
                      <div style={{ fontSize: 12, color: '#9ca3af', marginTop: 8, lineHeight: 1.6 }}>{p.reason}</div>
                    )}
                    {p.source === 'MOCK' && (
                      <div style={{ fontSize: 11, color: '#f59e0b', fontWeight: 700, marginTop: 4 }}>
                        MOCK 演示信号
                      </div>
                    )}

                    <div style={{ display: 'flex', gap: 8, marginTop: 10 }}>
                      <button
                        type="button"
                        disabled={busy || pendingBusy != null}
                        onClick={() => void handlePending(p, true)}
                        style={{
                          flex: 1,
                          padding: '10px 8px',
                          fontSize: 14,
                          fontWeight: 800,
                          color: '#fff',
                          background: '#16a34a',
                          border: 'none',
                          borderRadius: 8,
                          cursor: pendingBusy ? 'wait' : 'pointer',
                        }}
                      >
                        {busy ? '处理中…' : '同意开仓'}
                      </button>
                      <button
                        type="button"
                        disabled={busy || pendingBusy != null}
                        onClick={() => void handlePending(p, false)}
                        style={{
                          flex: 1,
                          padding: '10px 8px',
                          fontSize: 14,
                          fontWeight: 700,
                          color: '#fca5a5',
                          background: 'transparent',
                          border: '1px solid #7f1d1d',
                          borderRadius: 8,
                          cursor: pendingBusy ? 'wait' : 'pointer',
                        }}
                      >
                        拒绝
                      </button>
                    </div>
                  </div>
                );
              })}
            </div>
          )}
        </div>
      </div>

      {/* 持仓表 */}
      <div style={{ marginTop: 20 }}>
        <div style={{ display: 'flex', alignItems: 'center', gap: 12, flexWrap: 'wrap' }}>
          <h2 style={{ fontSize: 17, margin: 0, color: '#f9fafb' }}>持仓 Positions（{positions.length}）</h2>
          {positions.length > 0 && (
            <button
              type="button"
              disabled={rowBusy != null}
              onClick={() => void handleCloseAll()}
              style={{
                marginLeft: 'auto',
                padding: '9px 16px',
                fontSize: 13,
                fontWeight: 800,
                color: '#fff',
                background: closeAllStep === 1 ? '#991b1b' : '#b91c1c',
                border: closeAllStep === 1 ? '2px solid #fca5a5' : '2px solid transparent',
                borderRadius: 8,
                cursor: rowBusy != null ? 'wait' : 'pointer',
              }}
            >
              {rowBusy === 'all' ? '平仓中…' : closeAllStep === 1 ? '⚠ 再次点击确认全平' : '全部平仓'}
            </button>
          )}
        </div>

        {positions.length === 0 ? (
          <div
            style={{
              background: '#111827',
              border: '1px solid #1f2937',
              borderRadius: 10,
              padding: '18px 16px',
              color: '#9ca3af',
              fontSize: 14,
              marginTop: 10,
            }}
          >
            当前无持仓。用上方下单票手动开仓，或在半自动模式下同意一笔待确认信号。
          </div>
        ) : (
          <div style={{ overflowX: 'auto', border: '1px solid #1f2937', borderRadius: 10, marginTop: 10 }}>
            <table
              style={{
                width: '100%',
                borderCollapse: 'collapse',
                fontSize: 13,
                background: '#111827',
                fontVariantNumeric: 'tabular-nums',
              }}
            >
              <thead>
                <tr style={{ color: '#9ca3af', textAlign: 'left', borderBottom: '1px solid #1f2937' }}>
                  <th style={{ padding: '10px 12px' }}>单号</th>
                  <th style={{ padding: '10px 12px' }}>品种</th>
                  <th style={{ padding: '10px 12px' }}>方向</th>
                  <th style={{ padding: '10px 12px' }}>手数</th>
                  <th style={{ padding: '10px 12px' }}>开仓价</th>
                  <th style={{ padding: '10px 12px' }}>现价</th>
                  <th style={{ padding: '10px 12px' }}>止损 SL</th>
                  <th style={{ padding: '10px 12px' }}>止盈 TP</th>
                  <th style={{ padding: '10px 12px', textAlign: 'right' }}>盈亏</th>
                  <th style={{ padding: '10px 12px' }}>操作</th>
                </tr>
              </thead>
              <tbody>
                {positions.map((p) => {
                  const isEditing = editing?.ticket === p.ticket;
                  const busy = rowBusy === p.ticket;
                  return (
                    <tr key={p.ticket} style={{ borderBottom: '1px solid #1f2937' }}>
                      <td style={{ padding: '9px 12px', color: '#d1d5db' }}>
                        {p.ticket}
                        {p.source === 'MOCK' && (
                          <span style={{ color: '#f59e0b', fontSize: 11, fontWeight: 700, marginLeft: 4 }}>MOCK</span>
                        )}
                      </td>
                      <td style={{ padding: '9px 12px', color: '#d1d5db' }}>{p.symbol}</td>
                      <td
                        style={{
                          padding: '9px 12px',
                          fontWeight: 700,
                          color: p.action === 'buy' ? '#4ade80' : '#f87171',
                        }}
                      >
                        {p.action === 'buy' ? '买多' : '卖空'}
                        <span style={{ color: '#6b7280', fontWeight: 400, marginLeft: 4 }}>
                          {p.magic ? `Magic #${p.magic}` : '手动单'}
                        </span>
                      </td>
                      <td style={{ padding: '9px 12px', color: '#d1d5db' }}>{p.lot.toFixed(2)}</td>
                      <td style={{ padding: '9px 12px', color: '#d1d5db' }}>{fmtPrice(p.entry_price, p.symbol)}</td>
                      <td style={{ padding: '9px 12px', color: '#d1d5db' }}>{fmtPrice(p.current_price, p.symbol)}</td>
                      <td style={{ padding: '9px 12px', color: p.sl == null ? '#f87171' : '#d1d5db' }}>
                        {isEditing ? (
                          <input
                            type="number"
                            step="0.01"
                            value={editing.sl}
                            onChange={(e) => setEditing({ ...editing, sl: e.target.value })}
                            style={{ ...inputStyle, width: 110, padding: '5px 8px', fontSize: 13 }}
                          />
                        ) : p.sl == null ? (
                          '⚠ 无止损'
                        ) : (
                          fmtPrice(p.sl, p.symbol)
                        )}
                      </td>
                      <td style={{ padding: '9px 12px', color: '#d1d5db' }}>
                        {isEditing ? (
                          <input
                            type="number"
                            step="0.01"
                            value={editing.tp}
                            onChange={(e) => setEditing({ ...editing, tp: e.target.value })}
                            style={{ ...inputStyle, width: 110, padding: '5px 8px', fontSize: 13 }}
                          />
                        ) : (
                          fmtPrice(p.tp, p.symbol)
                        )}
                      </td>
                      <td
                        style={{
                          padding: '9px 12px',
                          textAlign: 'right',
                          fontWeight: 700,
                          color: pnlColor(p.profit),
                        }}
                      >
                        {fmtMoney(p.profit)}
                      </td>
                      <td style={{ padding: '9px 12px', whiteSpace: 'nowrap' }}>
                        {isEditing ? (
                          <>
                            <button
                              type="button"
                              disabled={busy}
                              onClick={() => void handleModifySave()}
                              style={{
                                padding: '6px 10px',
                                fontSize: 12,
                                fontWeight: 700,
                                color: '#111827',
                                background: '#f0b90b',
                                border: 'none',
                                borderRadius: 6,
                                cursor: busy ? 'wait' : 'pointer',
                                marginRight: 6,
                              }}
                            >
                              {busy ? '保存中…' : '保存'}
                            </button>
                            <button
                              type="button"
                              disabled={busy}
                              onClick={() => setEditing(null)}
                              style={{
                                padding: '6px 10px',
                                fontSize: 12,
                                color: '#d1d5db',
                                background: 'transparent',
                                border: '1px solid #4b5563',
                                borderRadius: 6,
                                cursor: 'pointer',
                              }}
                            >
                              取消
                            </button>
                          </>
                        ) : (
                          <>
                            <button
                              type="button"
                              disabled={rowBusy != null}
                              onClick={() =>
                                setEditing({
                                  ticket: p.ticket,
                                  sl: p.sl != null ? String(p.sl) : '',
                                  tp: p.tp != null ? String(p.tp) : '',
                                })
                              }
                              style={{
                                padding: '6px 10px',
                                fontSize: 12,
                                fontWeight: 700,
                                color: '#f0b90b',
                                background: 'transparent',
                                border: '1px solid #92400e',
                                borderRadius: 6,
                                cursor: 'pointer',
                                marginRight: 6,
                              }}
                            >
                              改止损
                            </button>
                            <button
                              type="button"
                              disabled={rowBusy != null}
                              onClick={() => void handleClose(p.ticket)}
                              style={{
                                padding: '6px 10px',
                                fontSize: 12,
                                fontWeight: 700,
                                color: '#fff',
                                background: '#b91c1c',
                                border: 'none',
                                borderRadius: 6,
                                cursor: rowBusy != null ? 'wait' : 'pointer',
                              }}
                            >
                              {busy ? '平仓中…' : '平仓'}
                            </button>
                          </>
                        )}
                      </td>
                    </tr>
                  );
                })}
              </tbody>
              <tfoot>
                <tr style={{ color: '#9ca3af' }}>
                  <td colSpan={8} style={{ padding: '9px 12px' }}>
                    合计浮动盈亏（{positions.length} 笔）
                  </td>
                  <td
                    style={{
                      padding: '9px 12px',
                      textAlign: 'right',
                      fontWeight: 700,
                      color: pnlColor(floatingTotal),
                    }}
                  >
                    {fmtMoney(floatingTotal)}
                  </td>
                  <td />
                </tr>
              </tfoot>
            </table>
          </div>
        )}
      </div>
    </div>
  );
}
