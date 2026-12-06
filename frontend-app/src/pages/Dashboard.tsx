import { RollingPrice, TweenNumber, useMotionAllowed } from '../components/LivingMotion';
import LivePricePanel from '../components/LivePricePanel';
import EquityCurve from '../components/EquityCurve';
/**
 * Dashboard.tsx — 总览看板（包 #30）
 *
 * 功能：
 * - 账户概览卡片：净值 Equity / 余额 Balance / 可用保证金 Free Margin /
 *   今日盈亏 Today PnL / 浮动盈亏 Floating PnL
 * - 自动交易总开关（Master Switch）：默认关闭；开启只代表 App 层允许，
 *   实盘仍须后端环境变量 GOLDQUANT_LIVE=1（双保险，见 CODEX_TASK 安全规则）。
 * - 红色紧急平仓按钮（Panic Button）：两步确认 → 调用 services 的 panicCloseAll。
 * - 实时持仓表：magic 号映射到策略名（来自 fetchStrategies 注册表）。
 * - 自动交易状态：运行/暂停、风控熔断状态、启用策略数、持仓数。
 *
 * 数据只经 src/services/api.ts 获取（契约函数：fetchAccount / fetchPositions /
 * fetchStrategies / fetchRiskConfig / panicCloseAll）。后端不可达时 services
 * 层会返回带 MOCK 标记的兜底数据，本页顶部显示醒目的 MOCK 徽章。
 */

import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  fetchAccount,
  fetchPositions,
  fetchRiskConfig,
  fetchStrategies,
  panicCloseAll,
} from '../services/api';
import { GlowStat } from '../fx/FutureFx';
import FeedStatusPanel from '../components/FeedStatusPanel';
import DualPrice from '../components/DualPrice';

// ---------------------------------------------------------------------------
// 本地类型（对 services 返回做防御式归一化，避免后端字段微调导致整页崩溃）
// ---------------------------------------------------------------------------

interface AccountInfo {
  balance: number;
  equity: number;
  margin: number;
  freeMargin: number;
  marginLevel: number | null;
  todayPnl: number;
  floatingPnl: number;
  currency: string;
  leverage: number | null;
  isMock: boolean;
}

interface PositionInfo {
  ticket: number | string;
  symbol: string;
  side: 'BUY' | 'SELL';
  lot: number;
  openPrice: number;
  currentPrice: number | null;
  sl: number | null;
  tp: number | null;
  profit: number;
  magic: number;
  openTime: string;
}

interface StrategyInfo {
  key: string;
  name: string;
  magic: number;
  enabled: boolean;
  description: string;
}

interface RiskInfo {
  dailyLossLimitPct: number | null;
  maxPositions: number | null;
  maxTotalLot: number | null;
  defaultLot: number | null;
  hardMaxLot: number | null;
  halted: boolean;
  isMock: boolean;
}

// ---------------------------------------------------------------------------
// 归一化 helpers
// ---------------------------------------------------------------------------

function num(v: unknown, fallback = 0): number {
  const n = typeof v === 'string' ? Number(v) : (v as number);
  return typeof n === 'number' && Number.isFinite(n) ? n : fallback;
}

function isMockPayload(raw: unknown): boolean {
  if (!raw || typeof raw !== 'object') return false;
  const r = raw as Record<string, unknown>;
  return r.mock === true || r.is_mock === true || r.source === 'MOCK' || r.source === 'mock';
}

function unwrap(raw: unknown): Record<string, unknown> {
  if (raw && typeof raw === 'object') {
    const r = raw as Record<string, unknown>;
    if (r.data && typeof r.data === 'object') return r.data as Record<string, unknown>;
    return r;
  }
  return {};
}

function normalizeAccount(raw: unknown): AccountInfo {
  const a = unwrap(raw);
  const balance = num(a.balance);
  const equity = num(a.equity, balance);
  const margin = num(a.margin ?? a.used_margin);
  const freeMargin = num(a.free_margin ?? a.freeMargin, equity - margin);
  const positionsFloating = num(a.floating_pnl ?? a.floatingPnl ?? a.profit);
  return {
    balance,
    equity,
    margin,
    freeMargin,
    marginLevel:
      a.margin_level != null || a.marginLevel != null
        ? num(a.margin_level ?? a.marginLevel)
        : margin > 0
          ? (equity / margin) * 100
          : null,
    todayPnl: num(a.today_pnl ?? a.todayPnl ?? a.daily_pnl),
    floatingPnl: positionsFloating,
    currency: typeof a.currency === 'string' ? a.currency : 'USD',
    leverage: a.leverage != null ? num(a.leverage) : null,
    isMock: isMockPayload(raw),
  };
}

function normalizePositions(raw: unknown): { positions: PositionInfo[]; isMock: boolean } {
  const isMock = isMockPayload(raw);
  const list: unknown[] = Array.isArray(raw)
    ? raw
    : Array.isArray((raw as Record<string, unknown>)?.positions)
      ? ((raw as Record<string, unknown>).positions as unknown[])
      : Array.isArray((raw as Record<string, unknown>)?.data)
        ? ((raw as Record<string, unknown>).data as unknown[])
        : [];
  const positions = list.map((item, idx) => {
    const p = (item ?? {}) as Record<string, unknown>;
    const typeRaw = String(p.type ?? p.side ?? p.action ?? '').toUpperCase();
    const side: 'BUY' | 'SELL' =
      typeRaw.includes('SELL') || typeRaw === '1' || typeRaw === '-1' ? 'SELL' : 'BUY';
    return {
      ticket: (p.ticket ?? p.id ?? idx) as number | string,
      symbol: typeof p.symbol === 'string' ? p.symbol : 'XAUUSD',
      side,
      lot: num(p.volume ?? p.lot),
      openPrice: num(p.price_open ?? p.open_price ?? p.entry_price),
      currentPrice:
        p.price_current != null || p.current_price != null
          ? num(p.price_current ?? p.current_price)
          : null,
      sl: p.sl != null && num(p.sl as number) !== 0 ? num(p.sl as number) : null,
      tp: p.tp != null && num(p.tp as number) !== 0 ? num(p.tp as number) : null,
      profit: num(p.profit ?? p.pnl),
      magic: num(p.magic),
      openTime: typeof p.time === 'string' ? p.time : typeof p.open_time === 'string' ? p.open_time : '',
    };
  });
  return { positions, isMock };
}

function normalizeStrategies(raw: unknown): StrategyInfo[] {
  const list: unknown[] = Array.isArray(raw)
    ? raw
    : raw && typeof raw === 'object'
      ? Object.entries(raw as Record<string, unknown>).map(([key, v]) => ({
          key,
          ...((v ?? {}) as Record<string, unknown>),
        }))
      : [];
  return list.map((item, idx) => {
    const s = (item ?? {}) as Record<string, unknown>;
    return {
      key: typeof s.key === 'string' ? s.key : `strategy_${idx}`,
      name: typeof s.name === 'string' ? s.name : `策略 ${idx + 1}`,
      magic: num(s.magic ?? s.magic_number),
      enabled: s.enabled !== false,
      description: typeof s.description === 'string' ? s.description : '',
    };
  });
}

function normalizeRisk(raw: unknown): RiskInfo {
  const r = unwrap(raw);
  const cfg =
    r.config && typeof r.config === 'object' ? (r.config as Record<string, unknown>) : r;
  return {
    dailyLossLimitPct:
      cfg.daily_loss_limit_pct != null || cfg.dailyLossLimitPct != null
        ? num(cfg.daily_loss_limit_pct ?? cfg.dailyLossLimitPct)
        : null,
    maxPositions:
      cfg.max_positions != null || cfg.maxPositions != null
        ? num(cfg.max_positions ?? cfg.maxPositions)
        : null,
    maxTotalLot:
      cfg.max_total_lot != null || cfg.maxTotalLot != null
        ? num(cfg.max_total_lot ?? cfg.maxTotalLot)
        : null,
    defaultLot:
      cfg.default_lot != null || cfg.defaultLot != null
        ? num(cfg.default_lot ?? cfg.defaultLot)
        : null,
    hardMaxLot:
      cfg.hard_max_lot != null || cfg.hardMaxLot != null
        ? num(cfg.hard_max_lot ?? cfg.hardMaxLot)
        : null,
    halted: r.halted === true || cfg.halted === true,
    isMock: isMockPayload(raw),
  };
}

// ---------------------------------------------------------------------------
// 展示 helpers
// ---------------------------------------------------------------------------

function fmtMoney(v: number, currency = ''): string {
  const sign = v < 0 ? '-' : '';
  const abs = Math.abs(v).toLocaleString('en-US', {
    minimumFractionDigits: 2,
    maximumFractionDigits: 2,
  });
  return currency ? `${sign}${abs} ${currency}` : `${sign}${abs}`;
}

function fmtPrice(v: number | null): string {
  return v == null ? '—' : v.toFixed(2);
}

function pnlColor(v: number): string {
  if (v > 0) return '#43d9ff';
  if (v < 0) return '#a06bff';
  return '#a06bff';
}

const cardStyle: React.CSSProperties = {
  background: '#05060a',
  border: '1px solid rgba(67,217,255,0.28)',
  borderRadius: 12,
  padding: '14px 16px',
  minWidth: 150,
  flex: '1 1 150px',
};

const labelStyle: React.CSSProperties = {
  fontSize: 12,
  color: '#a06bff',
  textTransform: 'uppercase',
  letterSpacing: 0.6,
  marginBottom: 6,
};

const valueStyle: React.CSSProperties = {
  fontSize: 22,
  fontWeight: 700,
  color: '#43d9ff',
  fontVariantNumeric: 'tabular-nums',
};

// ---------------------------------------------------------------------------
// Dashboard
// ---------------------------------------------------------------------------

const POLL_MS = 5000;

export default function Dashboard(): JSX.Element {
  const motion = useMotionAllowed();
  const [equityHistory, setEquityHistory] = useState<{ mock: boolean; currency: string; points: { ts: number; equity: number }[] } | null>(null);
  const [account, setAccount] = useState<AccountInfo | null>(null);
  const [positions, setPositions] = useState<PositionInfo[]>([]);
  const [strategies, setStrategies] = useState<StrategyInfo[]>([]);
  const [risk, setRisk] = useState<RiskInfo | null>(null);
  const [usingMock, setUsingMock] = useState(false);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [lastUpdated, setLastUpdated] = useState<Date | null>(null);

  // 自动交易总开关：默认关闭（安全默认）。仅 App 层开关，实盘还须 GOLDQUANT_LIVE=1。
  const [masterOn, setMasterOn] = useState(false);

  // Panic 两步确认状态
  const [panicStep, setPanicStep] = useState<0 | 1>(0);
  const [panicBusy, setPanicBusy] = useState(false);
  const [panicMsg, setPanicMsg] = useState<string | null>(null);
  const panicTimer = useRef<number | null>(null);

  const refresh = useCallback(async () => {
    if (document.hidden) return;
    try {
      const [accRaw, posRaw, stratRaw, riskRaw] = await Promise.all([
        fetchAccount(),
        fetchPositions(),
        fetchStrategies(),
        fetchRiskConfig(),
      ]);
      if (document.hidden) return;
      const acc = normalizeAccount(accRaw);
      const pos = normalizePositions(posRaw);
      // 浮动盈亏优先用持仓合计（与持仓表口径一致），账户接口没给时兜底
      if (acc.floatingPnl === 0 && pos.positions.length > 0) {
        acc.floatingPnl = pos.positions.reduce((s, p) => s + p.profit, 0);
      }
      const rk = normalizeRisk(riskRaw);
      setAccount(acc);
      setEquityHistory(previous => ({ mock: acc.isMock, currency: acc.currency, points: [...(previous?.mock === acc.isMock && previous.currency === acc.currency ? previous.points.slice(-119) : []), { ts: Date.now(), equity: acc.equity }] }));
      setPositions(pos.positions);
      setStrategies(normalizeStrategies(stratRaw));
      setRisk(rk);
      setUsingMock(acc.isMock || pos.isMock || rk.isMock || isMockPayload(stratRaw));
      setLoadError(null);
      setLastUpdated(new Date());
    } catch (err) {
      setLoadError(err instanceof Error ? err.message : '数据加载失败');
    }
  }, []);

  useEffect(() => {
    const resume = () => { if (!document.hidden) void refresh(); };
    document.addEventListener('visibilitychange', resume);
    void refresh();
    const id = window.setInterval(() => void refresh(), POLL_MS);
    return () => { window.clearInterval(id); document.removeEventListener('visibilitychange', resume); };
  }, [refresh]);

  useEffect(() => {
    return () => {
      if (panicTimer.current != null) window.clearTimeout(panicTimer.current);
    };
  }, []);

  const magicToName = useMemo(() => {
    const map = new Map<number, string>();
    for (const s of strategies) {
      if (s.magic) map.set(s.magic, s.name);
    }
    return map;
  }, [strategies]);

  const enabledCount = useMemo(() => strategies.filter((s) => s.enabled).length, [strategies]);
  const floatingTotal = useMemo(
    () => positions.reduce((s, p) => s + p.profit, 0),
    [positions],
  );
  const totalLot = useMemo(() => positions.reduce((s, p) => s + p.lot, 0), [positions]);

  const traderRunning = masterOn && !(risk?.halted ?? false);

  const handlePanicClick = useCallback(async () => {
    if (panicBusy) return;
    if (panicStep === 0) {
      setPanicStep(1);
      setPanicMsg(null);
      if (panicTimer.current != null) window.clearTimeout(panicTimer.current);
      // 3 秒内不确认自动回退，防止误触后长期处于待确认状态
      panicTimer.current = window.setTimeout(() => setPanicStep(0), 3000);
      return;
    }
    if (panicTimer.current != null) window.clearTimeout(panicTimer.current);
    setPanicBusy(true);
    try {
      const res = (await panicCloseAll()) as unknown as Record<string, unknown> | null;
      const closed =
        res && typeof res === 'object'
          ? num(res.closed ?? res.closed_count ?? res.count, NaN)
          : NaN;
      setPanicMsg(
        Number.isFinite(closed)
          ? `紧急平仓完成：已平 ${closed} 笔持仓，自动交易已熔断。`
          : '紧急平仓指令已发送，自动交易已熔断。请刷新确认持仓已清零。',
      );
      setMasterOn(false);
      setPanicStep(0);
      await refresh();
    } catch (err) {
      setPanicMsg(
        `紧急平仓失败：${err instanceof Error ? err.message : '未知错误'}，请立即在 MT5 终端手动平仓！`,
      );
    } finally {
      setPanicBusy(false);
    }
  }, [panicBusy, panicStep, refresh]);

  return (
    <div className="ld-desk" data-motion={motion} data-feed-live={!!account && !loadError} style={{ padding: 20, fontFamily: 'system-ui, -apple-system, sans-serif', color: '#43d9ff' }}>
      {/* 标题行 + MOCK 徽章 */}
      <div style={{ display: 'flex', alignItems: 'center', gap: 12, flexWrap: 'wrap' }}>
        <h1 style={{ fontSize: 24, margin: 0, color: '#43d9ff' }}>总览看板 · XAUUSD</h1>
        {usingMock && (
          <span
            style={{
              background: '#a06bff',
              color: '#05060a',
              fontWeight: 800,
              fontSize: 12,
              padding: '3px 10px',
              borderRadius: 999,
              letterSpacing: 1,
            }}
            title="后端不可达，当前显示 services 层 MOCK 兜底数据，不是真实账户"
          >
            MOCK 演示数据
          </span>
        )}
        <span
          style={{
            background: traderRunning ? '#05060a' : '#05060a',
            color: traderRunning ? '#43d9ff' : '#43d9ff',
            fontSize: 12,
            fontWeight: 700,
            padding: '3px 10px',
            borderRadius: 999,
          }}
        >
          {risk?.halted ? '⛔ 风控熔断 HALTED' : traderRunning ? '● 自动交易运行中' : '○ 自动交易已暂停'}
        </span>
        {lastUpdated && (
          <span style={{ fontSize: 12, color: '#a06bff', marginLeft: 'auto' }}>
            更新于 {lastUpdated.toLocaleTimeString('zh-CN', { hour12: false })}（每 {POLL_MS / 1000}s 刷新）
          </span>
        )}
      </div>

      <DualPrice />
      <LivePricePanel />
      <section className="ld-scan" data-feed-live={!!account && !loadError} style={{ marginTop: 12, ...cardStyle }}>
        <div style={labelStyle}>PAPER EQUITY · 本页采样 {equityHistory?.mock ? 'MOCK' : account ? 'API' : '等待账户'}</div>
        <EquityCurve points={equityHistory?.points ?? []} height={130} live={!!account && !loadError} />
      </section>
      <FeedStatusPanel />

      {loadError && (
        <div
          style={{
            marginTop: 12,
            background: '#05060a',
            border: '1px solid #a06bff',
            color: '#a06bff',
            borderRadius: 8,
            padding: '10px 14px',
            fontSize: 13,
          }}
        >
          数据加载异常：{loadError}
        </div>
      )}

      {/* 账户概览卡片（关键数字用 GlowStat 光晕卡，数据来源不变） */}
      <div style={{ display: 'flex', gap: 12, flexWrap: 'wrap', marginTop: 16 }}>
        <GlowStat
          label="净值 Equity"
          value={account?.equity ?? 0}
          suffix={account ? ` ${account.currency}` : ''}
          sub={account ? undefined : '数据未加载'}
          style={cardStyle}
        />
        <GlowStat
          label="余额 Balance"
          value={account?.balance ?? 0}
          suffix={account ? ` ${account.currency}` : ''}
          sub={account ? undefined : '数据未加载'}
          style={cardStyle}
        />
        <div style={cardStyle}>
          <div style={labelStyle}>可用保证金 Free Margin</div>
          <div style={valueStyle}>{account ? <><TweenNumber value={account.freeMargin} digits={2} /> {account.currency}</> : '—'}</div>
        </div>
        {account?.marginLevel != null ? (
          <GlowStat
            label="保证金水平 Margin Level"
            value={account.marginLevel}
            digits={0}
            suffix="%"
            sub={
              <>
                可用保证金 {fmtMoney(account.freeMargin, account.currency)}
                {account.leverage != null ? ` · 杠杆 1:${account.leverage}` : ''}
              </>
            }
            style={cardStyle}
          />
        ) : (
          <div style={cardStyle}>
            <div style={labelStyle}>保证金水平 Margin Level</div>
            <div style={valueStyle}>—</div>
            <div style={{ fontSize: 12, color: '#a06bff', marginTop: 4 }}>当前无保证金占用</div>
          </div>
        )}
        <GlowStat
          label="今日盈亏 Today PnL"
          value={account?.todayPnl ?? 0}
          suffix={account ? ` ${account.currency}` : ''}
          tone={
            (account?.todayPnl ?? 0) > 0 ? 'up' : (account?.todayPnl ?? 0) < 0 ? 'down' : 'flat'
          }
          sub={
            risk?.dailyLossLimitPct != null
              ? `日亏损熔断线 -${risk.dailyLossLimitPct}%`
              : undefined
          }
          style={cardStyle}
        />
        <div style={cardStyle}>
          <div style={labelStyle}>浮动盈亏 Floating PnL</div>
          <div
            style={{
              ...valueStyle,
              color: pnlColor(account?.floatingPnl ?? floatingTotal),
            }}
          >
            {account ? <><TweenNumber value={account.floatingPnl || floatingTotal} digits={2} /> {account.currency}</> : '—'}
          </div>
          <div style={{ fontSize: 12, color: '#a06bff', marginTop: 4 }}>
            {positions.length} 笔持仓 · 共 {totalLot.toFixed(2)} 手
          </div>
        </div>
      </div>

      {/* 控制区：总开关 + 自动交易状态 + Panic */}
      <div
        style={{
          display: 'flex',
          gap: 16,
          flexWrap: 'wrap',
          marginTop: 16,
          alignItems: 'stretch',
        }}
      >
        <div style={{ ...cardStyle, flex: '2 1 320px' }}>
          <div style={labelStyle}>自动交易总开关 Master Switch</div>
          <div style={{ display: 'flex', alignItems: 'center', gap: 14 }}>
            <button
              type="button"
              role="switch"
              aria-checked={masterOn}
              onClick={() => setMasterOn((v) => !v)}
              style={{
                width: 64,
                height: 34,
                borderRadius: 999,
                border: 'none',
                cursor: 'pointer',
                background: masterOn ? '#43d9ff' : '#a06bff',
                position: 'relative',
                flexShrink: 0,
              }}
              title={masterOn ? '点击暂停自动交易' : '点击开启自动交易'}
            >
              <span
                style={{
                  position: 'absolute',
                  top: 3,
                  left: 3,
                  transform: masterOn ? 'translateX(30px)' : 'translateX(0)',
                  width: 28,
                  height: 28,
                  borderRadius: '50%',
                  background: '#05060a',
                  transition: 'transform 0.15s ease',
                }}
              />
            </button>
            <div>
              <div style={{ fontWeight: 700, color: masterOn ? '#43d9ff' : '#43d9ff' }}>
                {masterOn ? '已开启（自动信号 → 风控 → 下单）' : '已关闭（仅监控，不下单）'}
              </div>
              <div style={{ fontSize: 12, color: '#a06bff', marginTop: 2 }}>
                默认 DRY_RUN 模拟盘；实盘还须后端 GOLDQUANT_LIVE=1，两者缺一不可。
              </div>
            </div>
          </div>
          <div
            style={{
              display: 'grid',
              gridTemplateColumns: 'repeat(auto-fit, minmax(130px, 1fr))',
              gap: 8,
              marginTop: 14,
              fontSize: 13,
              color: '#43d9ff',
            }}
          >
            <div>
              启用策略：<strong><TweenNumber value={enabledCount} /></strong> / {strategies.length}
            </div>
            <div>
              当前持仓：<strong><TweenNumber value={positions.length} /></strong>
              {risk?.maxPositions != null ? ` / 上限 ${risk.maxPositions}` : ''}
            </div>
            <div>
              总手数：<strong>{totalLot.toFixed(2)}</strong>
              {risk?.maxTotalLot != null ? ` / 上限 ${risk.maxTotalLot.toFixed(2)}` : ''}
            </div>
            <div>
              单笔默认：<strong>{risk?.defaultLot != null ? risk.defaultLot.toFixed(2) : '0.01'}</strong> 手
              （硬上限 {risk?.hardMaxLot != null ? risk.hardMaxLot.toFixed(2) : '0.03'}，每单必带硬止损）
            </div>
          </div>
        </div>

        <div
          style={{
            ...cardStyle,
            flex: '1 1 260px',
            border: '1px solid #a06bff',
            background: '#05060a',
          }}
        >
          <div style={{ ...labelStyle, color: '#a06bff' }}>紧急平仓 Panic</div>
          <button
            type="button"
            onClick={() => void handlePanicClick()}
            disabled={panicBusy}
            style={{
              width: '100%',
              padding: '14px 12px',
              fontSize: 16,
              fontWeight: 800,
              color: '#05060a',
              background: panicStep === 1 ? '#a06bff' : '#a06bff',
              border: panicStep === 1 ? '2px solid #a06bff' : '2px solid transparent',
              borderRadius: 10,
              cursor: panicBusy ? 'wait' : 'pointer',
              letterSpacing: 1,
            }}
          >
            {panicBusy
              ? '正在平仓…'
              : panicStep === 1
                ? '⚠ 再次点击确认：全部平仓 + 熔断'
                : '🛑 PANIC 全部平仓'}
          </button>
          <div style={{ fontSize: 12, color: '#a06bff', marginTop: 8 }}>
            {panicStep === 1
              ? '第一步已确认，3 秒内再次点击将平掉全部持仓并熔断自动交易。'
              : '两步确认防误触。触发后平掉全部持仓并熔断，需人工检查后才能恢复。'}
          </div>
          {panicMsg && (
            <div style={{ fontSize: 13, color: '#a06bff', marginTop: 8, fontWeight: 600 }}>
              {panicMsg}
            </div>
          )}
        </div>
      </div>

      {/* 实时持仓表 */}
      <div style={{ marginTop: 20 }}>
        <h2 style={{ fontSize: 17, margin: '0 0 10px', color: '#43d9ff' }}>
          实时持仓 Positions（{positions.length}）
        </h2>
        {positions.length === 0 ? (
          <div
            style={{
              background: '#05060a',
              border: '1px solid rgba(67,217,255,0.28)',
              borderRadius: 10,
              padding: '18px 16px',
              color: '#a06bff',
              fontSize: 14,
            }}
          >
            当前无持仓。自动交易开启后，策略在新 K 线闭合出信号、通过风控即会自动开仓（同策略同品种不重复开仓）。
          </div>
        ) : (
          <div style={{ overflowX: 'auto', border: '1px solid rgba(67,217,255,0.28)', borderRadius: 10 }}>
            <table
              style={{
                width: '100%',
                borderCollapse: 'collapse',
                fontSize: 13,
                background: '#05060a',
                fontVariantNumeric: 'tabular-nums',
              }}
            >
              <thead>
                <tr style={{ color: '#a06bff', textAlign: 'left', borderBottom: '1px solid rgba(67,217,255,0.28)' }}>
                  <th style={{ padding: '10px 12px' }}>单号</th>
                  <th style={{ padding: '10px 12px' }}>策略（Magic）</th>
                  <th style={{ padding: '10px 12px' }}>品种</th>
                  <th style={{ padding: '10px 12px' }}>方向</th>
                  <th style={{ padding: '10px 12px' }}>手数</th>
                  <th style={{ padding: '10px 12px' }}>开仓价</th>
                  <th style={{ padding: '10px 12px' }}>现价</th>
                  <th style={{ padding: '10px 12px' }}>止损 SL</th>
                  <th style={{ padding: '10px 12px' }}>止盈 TP</th>
                  <th style={{ padding: '10px 12px' }}>开仓时间</th>
                  <th style={{ padding: '10px 12px', textAlign: 'right' }}>盈亏</th>
                </tr>
              </thead>
              <tbody>
                {positions.map((p) => (
                  <tr className="ld-enter" key={String(p.ticket)} style={{ borderBottom: '1px solid rgba(67,217,255,0.28)' }}>
                    <td style={{ padding: '9px 12px', color: '#43d9ff' }}>{String(p.ticket)}</td>
                    <td style={{ padding: '9px 12px', color: '#43d9ff' }}>
                      {magicToName.get(p.magic) ?? '手动/未知'}
                      <span style={{ color: '#a06bff', marginLeft: 6 }}>#{p.magic || '—'}</span>
                    </td>
                    <td style={{ padding: '9px 12px', color: '#43d9ff' }}>{p.symbol}</td>
                    <td
                      style={{
                        padding: '9px 12px',
                        fontWeight: 700,
                        color: p.side === 'BUY' ? '#43d9ff' : '#a06bff',
                      }}
                    >
                      {p.side === 'BUY' ? '买多 BUY' : '卖空 SELL'}
                    </td>
                    <td style={{ padding: '9px 12px', color: '#43d9ff' }}>{p.lot.toFixed(2)}</td>
                    <td style={{ padding: '9px 12px', color: '#43d9ff' }}>{fmtPrice(p.openPrice)}</td>
                    <td style={{ padding: '9px 12px', color: '#43d9ff' }}><RollingPrice value={p.currentPrice} /></td>
                    <td style={{ padding: '9px 12px', color: p.sl == null ? '#a06bff' : '#43d9ff' }}>
                      {p.sl == null ? '⚠ 无止损' : fmtPrice(p.sl)}
                    </td>
                    <td style={{ padding: '9px 12px', color: '#43d9ff' }}>{fmtPrice(p.tp)}</td>
                    <td style={{ padding: '9px 12px', color: '#a06bff' }}>{p.openTime || '—'}</td>
                    <td
                      style={{
                        padding: '9px 12px',
                        textAlign: 'right',
                        fontWeight: 700,
                        color: pnlColor(p.profit),
                      }}
                    >
                      <TweenNumber value={p.profit} digits={2} />
                    </td>
                  </tr>
                ))}
              </tbody>
              <tfoot>
                <tr style={{ color: '#a06bff' }}>
                  <td colSpan={10} style={{ padding: '9px 12px' }}>
                    合计浮动盈亏（{positions.length} 笔 · {totalLot.toFixed(2)} 手）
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
                </tr>
              </tfoot>
            </table>
          </div>
        )}
      </div>

      {/* 策略运行一览 */}
      {strategies.length > 0 && (
        <div style={{ marginTop: 20 }}>
          <h2 style={{ fontSize: 17, margin: '0 0 10px', color: '#43d9ff' }}>策略运行状态</h2>
          <div style={{ display: 'flex', gap: 10, flexWrap: 'wrap' }}>
            {strategies.map((s) => {
              const openHere = positions.filter((p) => p.magic === s.magic).length;
              return (
                <div
                  key={s.key}
                  style={{
                    background: '#05060a',
                    border: '1px solid rgba(67,217,255,0.28)',
                    borderRadius: 10,
                    padding: '10px 14px',
                    fontSize: 13,
                    minWidth: 180,
                    flex: '1 1 180px',
                  }}
                >
                  <div style={{ fontWeight: 700, color: '#43d9ff' }}>
                    {s.name}
                    <span style={{ color: '#a06bff', fontWeight: 400, marginLeft: 6 }}>
                      Magic #{s.magic || '—'}
                    </span>
                  </div>
                  <div style={{ color: s.enabled && traderRunning ? '#43d9ff' : '#a06bff', marginTop: 4 }}>
                    {risk?.halted
                      ? '⛔ 已熔断'
                      : s.enabled
                        ? traderRunning
                          ? '● 运行中'
                          : '○ 已启用（总开关关）'
                        : '— 未启用'}
                    {openHere > 0 ? ` · 持仓 ${openHere} 笔` : ''}
                  </div>
                  {s.description && (
                    <div style={{ color: '#a06bff', marginTop: 4, fontSize: 12 }}>{s.description}</div>
                  )}
                </div>
              );
            })}
          </div>
        </div>
      )}
    </div>
  );
}
