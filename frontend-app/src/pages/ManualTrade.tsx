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

import { useCallback, useEffect, useRef, useState, useSyncExternalStore } from 'react';
import { useDualQuotes } from '../components/DualPrice';
import { getPrimaryPrice, getQuotes, subscribe } from '../services/quotes';
import './manual-trade-terminal.css';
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

const inputStyle: React.CSSProperties = {
  width: '100%',
  boxSizing: 'border-box',
  background: '#05060a',
  border: '1px solid #303042',
  borderRadius: 3,
  color: '#e7e6ee',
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
  if (v > 0) return '#51efba';
  if (v < 0) return '#ff5289';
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
  const dual = useDualQuotes();
  const quotes = useSyncExternalStore(subscribe, getQuotes, getQuotes);
  const [side, setSide] = useState<'buy' | 'sell'>('buy');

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

  // Read-only presentation from the shared quote services; never used for execution.
  const quote = quotes.find(q => q.symbol === symbol);
  const marketPrice = symbol === 'XAUUSD' ? getPrimaryPrice(dual) : quote?.mid ?? null;
  const feed = symbol === 'XAUUSD' ? dual[dual.primarySource] : null;
  const feedLabel = feed ? `${feed.status === 'demo' ? 'MOCK · 演示' : feed.status.toUpperCase()}${feed.stale ? ' / STALE' : ''}`
    : quote ? quote.source === 'reference' ? 'MOCK · UNDATED' : quote.stale ? 'STALE' : 'LIVE' : 'NO FEED';
  const spread = symbol === 'XAUUSD' ? dual.broker.spread : quote?.source === 'live' ? quote.ask - quote.bid : null;
  const date = new Date(nowMs), hour = date.getUTCHours(), day = date.getUTCDay();
  const session = day === 0 || day === 6 ? 'WEEKEND' : hour < 7 ? 'ASIA' : hour < 13 ? 'LONDON' : hour < 17 ? 'LONDON / NY' : hour < 22 ? 'NEW YORK' : 'ROLLOVER';
  const displayTime = (value: string) => Number.isFinite(Date.parse(value)) ? new Date(value).toISOString().slice(11, 19) : '—';
  // Gold uses the same indicative 100 oz/lot convention as the chart terminal.
  // Other symbols lack contract metadata here, so do not fabricate a cash amount.
  const riskReadout = (target: number | null) => symbol === 'XAUUSD' && marketPrice !== null && target !== null && lot !== null && lot > 0
    ? `≈ ${fmtMoney((target - marketPrice) * (side === 'buy' ? 1 : -1) * lot * 100, 'USD')}` : '—';
  const stateRows = [
    ...pending.map(p => ({ id: `pending-${p.id}`, ts: p.created_at, tag: 'PENDING', symbol: p.symbol, text: `${p.action.toUpperCase()} · ${p.strategy_name ?? p.strategy} · ${p.lot.toFixed(2)} LOT`, mock: p.source === 'MOCK' })),
    ...positions.map(p => ({ id: `position-${p.ticket}`, ts: p.open_time, tag: 'POSITION', symbol: p.symbol, text: `#${p.ticket} · ${p.action.toUpperCase()} · ${p.lot.toFixed(2)} LOT`, mock: p.source === 'MOCK' })),
  ].sort((a, b) => (Date.parse(a.ts) || 0) - (Date.parse(b.ts) || 0)).slice(banner ? -7 : -8);

  return (
    <main className="trade-terminal" aria-label="手动交易台">
      <header className="td-header">
        <div><span className="td-eyebrow">GOLD TERMINAL / EXECUTION DESK</span><h1>手动交易台 <small>TRADE DESK</small></h1></div>
        <div className="td-header-chips">
          {usingMock && <span className="td-chip td-mock" title="后端不可达，当前为 services 层 MOCK 演示数据与演示回执，不是真实账户/成交">MOCK 演示数据</span>}
          <span className="td-chip">当前模式：{activeModeDef?.label}</span>
        </div>
      </header>
      <div className="td-market" aria-label="交易台行情">
        <strong>{symbol}</strong><b className="td-price">{fmtPrice(marketPrice, symbol)}</b><span className="td-chip">{feedLabel}</span>
        <span>SPREAD <b>{fmtPrice(spread, symbol)}</b></span><span>SESSION <b>{session}</b></span><time>{date.toISOString().slice(11, 19)} UTC</time>
      </div>
      {loadError && <div className="td-notice td-error">数据加载异常：{loadError}</div>}
      {banner && <div role={banner.kind === 'error' ? 'alert' : undefined} className={`td-notice td-${banner.kind}`}>
        {banner.kind === 'mock' ? 'MOCK 演示回执 · ' : ''}{banner.text}
      </div>}

      <section className="td-panel td-mode">
        <div className="td-panel-head"><h2>交易模式 <span>TRADING MODE</span></h2><span>MAX 0.03 LOT / HARD SL</span></div>
        <div className="td-mode-options">{MODE_DEFS.map(d => <button key={d.key} type="button" disabled={modeBusy} aria-pressed={d.key === mode} onClick={() => void handleModeChange(d.key)}>
          {d.label} <small>{d.key.toUpperCase()}</small>
        </button>)}</div>
        <p>{activeModeDef?.desc}</p>{modeNote && <p className="td-muted">{modeNote}</p>}
      </section>

      <div className="td-accounts">
        <section className="td-panel">
          <div className="td-panel-head"><h2>内置模拟盘 <span>Paper（不连 MT5 也能全功能跑）</span></h2></div>
          {paper ? <div className="td-account-body"><dl className="td-account-numbers">
            <div><dt>余额</dt><dd>{fmtMoney(paper.balance, paper.currency)}</dd></div>
            <div><dt>净值</dt><dd>{fmtMoney(paper.equity, paper.currency)}</dd></div>
            <div><dt>可用保证金</dt><dd>{fmtMoney(paper.free_margin, paper.currency)}</dd></div>
            <div><dt>已实现盈亏</dt><dd style={{ color: pnlColor(paper.realized_pnl) }}>{fmtMoney(paper.realized_pnl, paper.currency)}</dd></div>
          </dl><button type="button" className={resetStep === 1 ? 'td-danger' : ''} disabled={resetBusy} onClick={() => void handleReset()}>
            {resetBusy ? '重置中…' : resetStep === 1 ? '⚠ 再次点击确认重置（清仓+余额归零重开）' : '重置模拟盘'}
          </button>{resetStep === 1 && <span className="td-down"> 3 秒内再次点击生效</span>}</div> : <p className="td-empty">加载中…</p>}
        </section>
        <section className="td-panel">
          <div className="td-panel-head"><h2>MT5 账户 <span>GATEWAY</span></h2><span className={`td-chip ${gateway?.connected ? 'td-buy' : ''}`}>{gateway?.connected ? 'CONNECTED' : 'OFFLINE'}</span></div>
          <div className="td-account-body"><p>{gatewayText}</p><p className="td-muted">手动单走当前账户来源：网关已登录时可对接 MT5 账户，未登录时在内置模拟盘成交（仍过同一套风控）。</p></div>
        </section>
      </div>

      <div className="td-workspace">
        <section className="td-panel td-order">
          <div className="td-panel-head"><h2>手动下单 <span>ORDER TICKET</span></h2><span>01 / EXECUTE</span></div>
          <div className="td-order-body">
            <div className="td-side-toggle" aria-label="下单方向">{(['buy', 'sell'] as const).map(action => <button key={action} type="button" className={`td-side td-${action}`} aria-pressed={side === action} onClick={() => setSide(action)}>{action === 'buy' ? '买入 BUY' : '卖出 SELL'}</button>)}</div>
            <div className="td-fields">
              <label className="td-wide">品种 Symbol<select value={symbol} onChange={e => setSymbol(e.target.value)}>{SYMBOLS.map(s => <option key={s} value={s}>{s}</option>)}</select></label>
              <div className="td-wide"><label htmlFor="td-lot">手数 Lot（默认 0.01）</label><div className="td-stepper">
                <button type="button" aria-label="减少手数" disabled={lot == null || lot <= 0.01} onClick={() => setLotStr(Math.max(0.01, (lot ?? 0.01) - 0.01).toFixed(2))}>−</button>
                <input id="td-lot" type="number" step="0.01" min="0.01" value={lotStr} aria-invalid={lotInvalid || lotOverCap} onChange={e => setLotStr(e.target.value)} />
                <button type="button" aria-label="增加手数" disabled={lot == null || lot >= HARD_MAX_LOT} onClick={() => setLotStr(Math.min(HARD_MAX_LOT, (lot ?? 0.01) + 0.01).toFixed(2))}>+</button>
              </div></div>
              <label>止损价 SL（必填）<input type="number" step="0.01" placeholder="如 2643.35" value={slStr} onChange={e => setSlStr(e.target.value)} /><small className="td-down">SL P&amp;L {riskReadout(slPrice)}</small></label>
              <label>止盈价 TP（可选）<input type="number" step="0.01" placeholder="不设止盈可留空" value={tpStr} onChange={e => setTpStr(e.target.value)} /><small className="td-up">TP P&amp;L {riskReadout(tpPrice)}</small></label>
            </div>
            <p className="td-muted td-risk-note">金额仅为估算 · XAUUSD 100 oz / lot · 不含费用{feedLabel.includes('MOCK') ? ' · MOCK' : ''}；其他品种未提供合约规格。</p>
            {lotOverCap && <p className="td-validation">⚠ 手数 {lot?.toFixed(2)} 超过硬上限 {HARD_MAX_LOT.toFixed(2)} 手，系统会直接拒绝这笔订单。</p>}
            {lotInvalid && !lotOverCap && <p className="td-validation">手数无效：必须大于 0。</p>}
            {slPrice == null && <p className="td-validation">未填止损价：无止损的单系统会直接拒绝（铁律），先填 SL 才能下单。</p>}
            <p className="td-muted">按 ATR 设止损：止损距离 ≈ ATR(14) × 1.5 —— 做多 SL = 现价 − 距离，做空 SL = 现价 + 距离；ATR 当前读数可在「图表」页的指标工作室查看后填入。</p>
            <button type="button" className={`td-execute td-${side}`} disabled={orderBusy != null || orderInvalid} onClick={() => void handleOrder(side)}>{orderBusy ? '下单中…' : `EXECUTE / ${side === 'buy' ? '买入 BUY' : '卖出 SELL'}`}</button>
            <p className="td-rule">⚠ 铁律：手动单同样必须带止损 —— 无止损的单系统会直接拒绝；单笔手数硬上限 0.03 手；点差过大、触发日亏损熔断时手动单同样会被风控拦下。</p>
          </div>
        </section>

        <section className="td-panel td-queue">
          <div className="td-panel-head"><h2>待确认信号 <span>PENDING（半自动）</span></h2><span className={`td-chip ${mode === 'semi' ? 'td-buy' : ''}`}>{mode === 'semi' ? '生效中' : '仅半自动模式生效'}</span><span>每 {POLL_MS / 1000}s 刷新</span></div>
          <div className="td-queue-labels"><span>UTC / SYMBOL / SIDE</span><span>STRATEGY / CONFIDENCE / ACTION</span></div>
          {!pending.length ? <p className="td-empty">暂无待确认信号。半自动模式下，策略在新 K 线闭合出信号后会先进入这里，等你确认。</p> : pending.map(p => {
            const expiresMs = Date.parse(p.expires_at);
            const secsLeft = Number.isFinite(expiresMs) ? Math.max(0, Math.round((expiresMs - nowMs) / 1000)) : null;
            const busy = pendingBusy === p.id;
            return <article className="td-queue-row" key={p.id}>
              <div className="td-queue-main"><time>{displayTime(p.created_at)}</time><strong>{p.symbol}</strong><span className={`td-chip td-${p.action}`}>{p.action === 'buy' ? '做多 BUY' : '做空 SELL'}</span><strong>{p.strategy_name ?? p.strategy}</strong><span className="td-muted">#{p.magic || '—'}</span><b className="td-confidence">{Math.round(p.confidence * 100)}%</b><span className={secsLeft != null && secsLeft <= 10 ? 'td-down' : 'td-warn'}>{secsLeft != null ? `剩余 ${secsLeft}s` : ''}</span></div>
              <div className="td-queue-detail"><span>入场 {fmtPrice(p.entry_price, p.symbol)}</span><span>止损 <b className="td-down">{fmtPrice(p.sl_price, p.symbol)}</b></span><span>止盈 <b className="td-up">{fmtPrice(p.tp_price, p.symbol)}</b></span><span>手数 {p.lot.toFixed(2)}</span></div>
              {p.reason && <p className="td-muted">{p.reason}</p>}
              <div className="td-queue-actions">{p.source === 'MOCK' && <span className="td-mock">MOCK 演示信号</span>}<button type="button" className="td-approve" disabled={busy || pendingBusy != null} onClick={() => void handlePending(p, true)}>{busy ? '处理中…' : '同意开仓'}</button><button type="button" className="td-danger" disabled={busy || pendingBusy != null} onClick={() => void handlePending(p, false)}>拒绝</button></div>
            </article>;
          })}
        </section>
      </div>
      {/* 持仓表 */}
      <section className="td-panel td-positions">
        <div style={{ display: 'flex', alignItems: 'center', gap: 12, flexWrap: 'wrap' }}>
          <h2 style={{ fontSize: 17, margin: 0, color: '#e7e6ee' }}>持仓 Positions（{positions.length}）</h2>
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
                borderRadius: 3,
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
              background: '#08090f',
              border: '1px solid #252534',
              borderRadius: 3,
              padding: '18px 16px',
              color: '#9292aa',
              fontSize: 14,
              marginTop: 10,
            }}
          >
            当前无持仓。用上方下单票手动开仓，或在半自动模式下同意一笔待确认信号。
          </div>
        ) : (
          <div style={{ overflowX: 'auto', border: '1px solid #252534', borderRadius: 3, marginTop: 10 }}>
            <table
              style={{
                width: '100%',
                borderCollapse: 'collapse',
                fontSize: 13,
                background: '#08090f',
                fontVariantNumeric: 'tabular-nums',
              }}
            >
              <thead>
                <tr style={{ color: '#9292aa', textAlign: 'left', borderBottom: '1px solid #252534' }}>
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
                    <tr key={p.ticket} style={{ borderBottom: '1px solid #252534' }}>
                      <td style={{ padding: '9px 12px', color: '#c3c3d2' }}>
                        {p.ticket}
                        {p.source === 'MOCK' && (
                          <span style={{ color: '#f59e0b', fontSize: 11, fontWeight: 700, marginLeft: 4 }}>MOCK</span>
                        )}
                      </td>
                      <td style={{ padding: '9px 12px', color: '#c3c3d2' }}>{p.symbol}</td>
                      <td
                        style={{
                          padding: '9px 12px',
                          fontWeight: 700,
                          color: p.action === 'buy' ? '#51efba' : '#ff5289',
                        }}
                      >
                        <span className={`td-chip td-${p.action}`}>{p.action === 'buy' ? '买多' : '卖空'}</span>
                        <span style={{ color: '#6b7280', fontWeight: 400, marginLeft: 4 }}>
                          {p.magic ? `Magic #${p.magic}` : '手动单'}
                        </span>
                      </td>
                      <td style={{ padding: '9px 12px', color: '#c3c3d2' }}>{p.lot.toFixed(2)}</td>
                      <td style={{ padding: '9px 12px', color: '#c3c3d2' }}>{fmtPrice(p.entry_price, p.symbol)}</td>
                      <td style={{ padding: '9px 12px', color: '#c3c3d2' }}>{fmtPrice(p.current_price, p.symbol)}</td>
                      <td style={{ padding: '9px 12px', color: p.sl == null ? '#ff5289' : '#c3c3d2' }}>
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
                      <td style={{ padding: '9px 12px', color: '#c3c3d2' }}>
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
                                color: '#08090f',
                                background: '#f0b90b',
                                border: 'none',
                                borderRadius: 3,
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
                                color: '#c3c3d2',
                                background: 'transparent',
                                border: '1px solid #4b5563',
                                borderRadius: 3,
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
                                borderRadius: 3,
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
                                borderRadius: 3,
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
                <tr style={{ color: '#9292aa' }}>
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
      </section>

      <section className="td-panel td-log-panel" aria-label="交易台状态记录">
        <div className="td-panel-head"><h2>LOG <span>当前回执 / 队列与持仓记录</span></h2><span>UTC · LAST {stateRows.length + (banner ? 1 : 0)} / 8</span></div>
        <div className="td-log" role="log" aria-live="off">
          {!stateRows.length && !banner && <p className="td-empty">等待回执、待确认信号或持仓记录…</p>}
          {stateRows.map(row => <div className="td-log-row" key={row.id}><time>{displayTime(row.ts)}</time><span className="td-log-tag">{row.tag}</span><strong>{row.symbol}</strong><span>{row.text}</span>{row.mock && <span className="td-mock">{row.tag === 'PENDING' ? 'MOCK 演示信号' : 'MOCK'}</span>}</div>)}
          {banner && <div className={`td-log-row td-${banner.kind}`}><time>—</time><span className="td-log-tag">RECEIPT</span><span>{banner.kind === 'mock' ? 'MOCK 演示回执 · ' : ''}{banner.text}</span></div>}
        </div>
        <div className="td-log-foot">现有状态快照 · 按信号 / 开仓时间排列 · 回执无时间戳 · 不保留历史</div>
      </section>
      <footer className="td-footer"><span>GOLD TERMINAL / TRADE DESK</span><span>HARD SL REQUIRED · MAX 0.03 LOT</span></footer>
    </main>
  );
}
