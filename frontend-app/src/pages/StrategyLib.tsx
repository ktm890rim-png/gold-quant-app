/**
 * StrategyLib.tsx — 策略库页面
 *
 * 功能：
 * - 内置策略卡片：数据来自 services/api.ts 的 fetchStrategies()
 *   （后端 /strategies，对应 backend 注册表 registry.py）；
 *   接口不可用时回退到本地 MOCK 数据并明确标注「MOCK」。
 * - 我的策略：克隆出来的副本（纯本地 state），可独立改名/改参/启停。
 * - 每个策略一张卡：
 *   · 自动交易开关（enable/disable）——只有开启的策略会被 AutoTrader 调度；
 *   · 参数热配置：策略自身参数（来自 default_params / param_grid）用
 *     滑杆 + 数字输入双向绑定，改完即生效于本地配置；
 *   · 交易热配置：手数 lot、止损点数 SL points、最大点差、时段过滤，
 *     全部带硬风控上限（见下方 SAFETY 常量，与后端 RiskConfig 对齐）。
 *   · 克隆按钮、恢复默认参数按钮。
 * - 顶部汇总：已启用策略数、启用策略名义总手数（超过风控总手数上限时标红）。
 *
 * 安全（与全项目一致）：
 * - 默认 DRY_RUN / 模拟盘；本页只改本地配置，不下单、不连 MT5。
 * - 手数硬上限 0.03（RiskConfig.hard_max_lot），滑杆与输入都会钳制；
 * - 每笔订单必须带硬止损：SL 点数最小 100 点，不允许为 0；
 * - 最大点差上限 350 点（RiskConfig.max_spread_points）；
 * - 启用策略名义总手数超过 0.03（max_total_lot）时给出红色警告。
 */

import { useEffect, useMemo, useState } from 'react';
import StrategyManagerPanel from '../components/StrategyManagerPanel';
import StrategyHunterPanel from '../components/StrategyHunterPanel';
import { paperTrader } from '../Strategy/paperTrader';
import { MODULES } from '../Strategy/dispatch/accounts';
import { strategyStats, SPOT_LABEL, BROKER_LABEL } from '../Strategy/liveRuntime';
import { fetchStrategies } from '../services/api';

// ---------------------------------------------------------------------------
// Safety limits — mirror backend/app/core/risk_manager.py RiskConfig
// ---------------------------------------------------------------------------

const HARD_MAX_LOT = 0.03; // RiskConfig.hard_max_lot
const MAX_TOTAL_LOT = 0.03; // RiskConfig.max_total_lot
const DEFAULT_LOT = 0.01; // RiskConfig.default_lot
const MAX_SPREAD_POINTS = 350; // RiskConfig.max_spread_points
const MIN_SL_POINTS = 100; // hard SL is mandatory: never 0
const MAX_SL_POINTS = 5000;

// ---------------------------------------------------------------------------
// Types
// ---------------------------------------------------------------------------

type ParamValue = number | string | boolean;

interface StrategyInfo {
  key: string;
  name: string;
  magic: number;
  description: string;
  default_params: Record<string, ParamValue>;
  param_grid?: Record<string, number[]>;
  metrics?: StrategyMetrics;
}

interface StrategyMetrics {
  sharpe?: number;
  annualizedReturnPct?: number;
  calmar?: number;
}

/** Per-strategy hot trading config (applies on top of strategy params). */
interface HotConfig {
  /** Lot size, hard-capped at HARD_MAX_LOT. */
  lot: number;
  /** Stop-loss distance in points (1 point = 0.01). Always >= MIN_SL_POINTS. */
  sl_points: number;
  /** Max spread in points; orders are refused above this. */
  max_spread_points: number;
  /** Session filter: only trade inside the chosen session(s). */
  session: SessionFilter;
}

type SessionFilter = 'all' | 'asia' | 'london' | 'newyork' | 'london_newyork';

const SESSION_OPTIONS: { value: SessionFilter; label: string }[] = [
  { value: 'all', label: '全部时段' },
  { value: 'asia', label: '亚盘 (00:00–09:00)' },
  { value: 'london', label: '伦敦盘 (08:00–17:00)' },
  { value: 'newyork', label: '纽约盘 (13:00–22:00)' },
  { value: 'london_newyork', label: '伦敦+纽约重叠' },
];

interface StrategyInstance {
  /** Local unique id (registry key for built-ins, key#n for clones). */
  id: string;
  key: string;
  name: string;
  magic: number;
  description: string;
  builtin: boolean;
  /** Auto-trading master toggle for this strategy. */
  enabled: boolean;
  params: Record<string, ParamValue>;
  defaults: Record<string, ParamValue>;
  paramGrid?: Record<string, number[]>;
  metrics?: StrategyMetrics;
  hot: HotConfig;
}

const DEFAULT_HOT: HotConfig = {
  lot: DEFAULT_LOT,
  sl_points: 1500,
  max_spread_points: MAX_SPREAD_POINTS,
  session: 'all',
};

// ---------------------------------------------------------------------------
// MOCK fallback — mirrors backend/app/strategies/registry.py.
// Used ONLY when the backend is unreachable; the page labels it MOCK.
// ---------------------------------------------------------------------------

const MOCK_STRATEGIES: StrategyInfo[] = [
  {
    key: 'orb_breakout',
    name: 'ORB Breakout',
    magic: 51001,
    description:
      '开盘区间突破策略：以开盘后一段时间（默认30分钟）形成的价格区间高低点为界，收盘价向上突破区间高点做多、向下突破区间低点做空，每个交易时段默认只取第一次突破，止损止盈按ATR或区间高度计算，每笔信号都带硬止损。',
    default_params: {
      range_minutes: 30,
      buffer_price: 0.0,
      atr_period: 14,
      atr_sl_mult: 1.5,
      rr_ratio: 2.0,
      one_trade_per_session: true,
    },
    param_grid: {
      range_minutes: [15, 30, 60],
      atr_sl_mult: [1.0, 1.5, 2.0],
      rr_ratio: [1.5, 2.0, 3.0],
      buffer_price: [0.0, 0.3],
    },
  },
  {
    key: 'ema_atr_trend',
    name: 'EMA ATR Trend',
    magic: 51002,
    description:
      'EMA趋势跟踪策略：快慢两条指数均线判断趋势方向，快线在慢线之上只做多、之下只做空，均线金叉/死叉或价格站上/跌破快线时入场，止损止盈按ATR倍数动态计算，适合黄金单边趋势行情，每笔信号都带硬止损。',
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
  },
  {
    key: 'bollinger_reversion',
    name: 'Bollinger Mean Reversion',
    magic: 51003,
    description:
      '布林带均值回归策略：价格触及或跌破布林带下轨视为超卖、反弹做多，触及上轨视为超买、回落做空，目标位看向中轨附近，止损按ATR倍数设置，适合黄金震荡行情，每笔信号都带硬止损。',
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
      atr_tp_mult: [1.5, 2.0, 3.0],
    },
  },
  {
    key: 'session_breakout',
    name: 'Session Breakout',
    magic: 51004,
    description:
      '时段突破策略：以亚盘时段高低点为参考区间，伦敦/纽约时段内价格突破区间高点做多、跌破低点做空，并带时段过滤避免在流动性差的时段开仓，止损止盈按ATR倍数计算，每笔信号都带硬止损。',
    default_params: {
      session_start_hour: 8,
      session_end_hour: 17,
      buffer_price: 0.0,
      atr_period: 14,
      atr_sl_mult: 1.5,
      atr_tp_mult: 3.0,
      one_trade_per_session: true,
    },
    param_grid: {
      session_start_hour: [7, 8, 13],
      atr_sl_mult: [1.0, 1.5, 2.0],
      atr_tp_mult: [2.0, 3.0, 4.0],
      buffer_price: [0.0, 0.3],
    },
  },
  {
    key: 'atr_trailing',
    name: 'ATR Trailing Stop',
    magic: 51005,
    description:
      'ATR移动止损策略组件：入场逻辑跟随趋势信号，持仓后通过on_tick按ATR倍数动态上移/下移止损，盈利达到激活距离后启动追踪，让利润奔跑同时锁定已有盈利；也可作为独立策略使用，初始止损同样为硬止损，绝不无止损持仓。',
    default_params: {
      atr_period: 14,
      atr_mult: 2.0,
      activation_atr_mult: 1.0,
      ema_period: 50,
      atr_sl_mult: 1.5,
      atr_tp_mult: 3.0,
    },
    param_grid: {
      atr_period: [10, 14, 20],
      atr_mult: [1.5, 2.0, 3.0],
      atr_sl_mult: [1.0, 1.5, 2.0],
    },
  },
];

// ---------------------------------------------------------------------------
// Helpers
// ---------------------------------------------------------------------------

function clamp(n: number, min: number, max: number): number {
  return Math.min(max, Math.max(min, n));
}

function toInstance(info: StrategyInfo): StrategyInstance {
  return {
    id: info.key,
    key: info.key,
    name: info.name,
    magic: info.magic,
    description: info.description,
    builtin: true,
    enabled: false,
    params: { ...info.default_params },
    defaults: { ...info.default_params },
    paramGrid: info.param_grid,
    metrics: info.metrics,
    hot: { ...DEFAULT_HOT },
  };
}

function metricValue(value: unknown): number | undefined {
  const parsed = typeof value === 'number' ? value : typeof value === 'string' ? Number(value) : NaN;
  return Number.isFinite(parsed) ? parsed : undefined;
}

function normalizeMetrics(raw: Record<string, unknown>): StrategyMetrics | undefined {
  const metrics = raw.metrics && typeof raw.metrics === 'object'
    ? raw.metrics as Record<string, unknown>
    : {};
  const sharpe = metricValue(metrics.sharpe ?? metrics.sharpe_ratio ?? metrics.sharpeRatio ?? raw.sharpe ?? raw.sharpe_ratio);
  const annualizedReturnPct = metricValue(
    metrics.annualized_return_pct ?? metrics.annualizedReturnPct ?? metrics.annualized_return ??
    metrics.annual_return_pct ?? metrics.annual_return ?? metrics.cagr_pct ??
    raw.annualized_return_pct ?? raw.annualizedReturnPct ?? raw.annualized_return ??
    raw.annual_return_pct ?? raw.annual_return ?? raw.cagr_pct,
  );
  const calmar = metricValue(metrics.calmar ?? metrics.calmar_ratio ?? metrics.calmarRatio ?? raw.calmar ?? raw.calmar_ratio);
  return sharpe === undefined && annualizedReturnPct === undefined && calmar === undefined
    ? undefined
    : { sharpe, annualizedReturnPct, calmar };
}

/** Normalise whatever fetchStrategies() returns into StrategyInfo[]. */
function normaliseStrategies(raw: unknown): StrategyInfo[] | null {
  const list: unknown = Array.isArray(raw)
    ? raw
    : (raw as { strategies?: unknown })?.strategies;
  if (!Array.isArray(list)) return null;
  const out: StrategyInfo[] = [];
  for (const item of list) {
    if (!item || typeof item !== 'object') continue;
    const r = item as Record<string, unknown>;
    const key = typeof r.key === 'string' ? r.key : '';
    if (!key) continue;
    const params =
      r.default_params && typeof r.default_params === 'object'
        ? (r.default_params as Record<string, ParamValue>)
        : {};
    const grid =
      r.param_grid && typeof r.param_grid === 'object'
        ? (r.param_grid as Record<string, number[]>)
        : undefined;
    out.push({
      key,
      name: typeof r.name === 'string' ? r.name : key,
      magic: typeof r.magic === 'number' ? r.magic : 0,
      description: typeof r.description === 'string' ? r.description : '',
      default_params: params,
      param_grid: grid,
      metrics: normalizeMetrics(r),
    });
  }
  return out.length > 0 ? out : null;
}

/** Slider range for a numeric strategy param: from param_grid when known. */
function paramRange(
  grid: Record<string, number[]> | undefined,
  key: string,
  value: number,
): { min: number; max: number; step: number } {
  const candidates = grid?.[key];
  if (candidates && candidates.length > 0) {
    const lo = Math.min(...candidates);
    const hi = Math.max(...candidates);
    const step =
      candidates.some((c) => !Number.isInteger(c)) || !Number.isInteger(value)
        ? 0.1
        : 1;
    return { min: lo, max: Math.max(hi, value), step };
  }
  if (!Number.isInteger(value) || value < 10) {
    return { min: 0, max: Math.max(5, value * 2), step: 0.1 };
  }
  return {
    min: 1,
    max: Math.max(10, Math.ceil(value * 3)),
    step: 1,
  };
}

// ---------------------------------------------------------------------------
// Small controls
// ---------------------------------------------------------------------------

function Toggle(props: {
  checked: boolean;
  onChange: (next: boolean) => void;
  label: string;
}) {
  return (
    <label style={styles.toggleWrap} title={props.label}>
      <button
        type="button"
        role="switch"
        aria-checked={props.checked}
        aria-label={props.label}
        onClick={() => props.onChange(!props.checked)}
        style={{
          ...styles.toggleTrack,
          background: props.checked ? '#43d9ff' : '#a06bff',
        }}
      >
        <span
          style={{
            ...styles.toggleKnob,
            transform: props.checked ? 'translateX(20px)' : 'translateX(2px)',
          }}
        />
      </button>
      <span style={styles.toggleLabel}>
        自动交易 {props.checked ? '开' : '关'}
      </span>
    </label>
  );
}

function SliderRow(props: {
  label: string;
  value: number;
  min: number;
  max: number;
  step: number;
  unit?: string;
  hint?: string;
  onChange: (next: number) => void;
}) {
  const { label, value, min, max, step, unit, hint, onChange } = props;
  return (
    <div style={styles.sliderRow}>
      <span style={styles.sliderLabel}>{label}</span>
      <input
        type="range"
        min={min}
        max={max}
        step={step}
        value={value}
        onChange={(e) => onChange(clamp(Number(e.target.value), min, max))}
        style={styles.slider}
      />
      <input
        type="number"
        min={min}
        max={max}
        step={step}
        value={value}
        onChange={(e) => {
          const n = Number(e.target.value);
          if (Number.isFinite(n)) onChange(clamp(n, min, max));
        }}
        style={styles.numberInput}
      />
      {unit ? <span style={styles.unit}>{unit}</span> : null}
      {hint ? <span style={styles.hint}>{hint}</span> : null}
    </div>
  );
}

// ---------------------------------------------------------------------------
// Strategy card
// ---------------------------------------------------------------------------

function StrategyCard(props: {
  instance: StrategyInstance;
  onToggle: (id: string, enabled: boolean) => void;
  onParam: (id: string, key: string, value: ParamValue) => void;
  onHot: (id: string, patch: Partial<HotConfig>) => void;
  onClone: (id: string) => void;
  onReset: (id: string) => void;
  onRemove: (id: string) => void;
}) {
  const s = props.instance;
  const [expanded, setExpanded] = useState(false);
  const dirty = useMemo(
    () =>
      Object.keys(s.defaults).some((k) => s.params[k] !== s.defaults[k]) ||
      s.hot.lot !== DEFAULT_HOT.lot ||
      s.hot.sl_points !== DEFAULT_HOT.sl_points ||
      s.hot.max_spread_points !== DEFAULT_HOT.max_spread_points ||
      s.hot.session !== DEFAULT_HOT.session,
    [s],
  );

  return (
    <div
      style={{
        ...styles.card,
        borderColor: s.enabled ? '#43d9ff' : '#a06bff',
        opacity: s.enabled ? 1 : 0.92,
      }}
    >
      <div style={styles.cardHead}>
        <div>
          <div style={styles.cardTitle}>
            {s.name}
            <span style={styles.magicBadge}>Magic {s.magic}</span>
            <span style={s.builtin ? styles.builtinBadge : styles.cloneBadge}>
              {s.builtin ? '内置' : '我的克隆'}
            </span>
          </div>
          <div style={styles.cardKey}>{s.key}</div>
        </div>
        <Toggle
          checked={s.enabled}
          label={`${s.name} 自动交易开关`}
          onChange={(next) => props.onToggle(s.id, next)}
        />
      </div>

      <p style={styles.description}>{s.description}</p>

      {s.metrics && (
        <div style={styles.performanceMetrics} aria-label={`${s.name} 策略表现指标`}>
          {s.metrics.sharpe !== undefined && <span>Sharpe <b>{s.metrics.sharpe.toFixed(2)}</b></span>}
          {s.metrics.annualizedReturnPct !== undefined && <span>年化 <b>{s.metrics.annualizedReturnPct.toFixed(2)}%</b></span>}
          {s.metrics.calmar !== undefined && <span>Calmar <b>{s.metrics.calmar.toFixed(2)}</b></span>}
        </div>
      )}

      <div style={styles.statusLine}>
        状态：
        <span style={{ color: s.enabled ? '#43d9ff' : '#a06bff' }}>
          {s.enabled ? '已启用（AutoTrader 将调度）' : '未启用'}
        </span>
        {dirty ? <span style={styles.dirtyTag}>参数已修改</span> : null}
      </div>

      {/* ---- hot trading config (always visible) ---- */}
      <div style={styles.sectionTitle}>交易热配置</div>
      <SliderRow
        label="手数 lot"
        value={s.hot.lot}
        min={0.01}
        max={HARD_MAX_LOT}
        step={0.01}
        hint={`硬上限 ${HARD_MAX_LOT}`}
        onChange={(lot) => props.onHot(s.id, { lot })}
      />
      <SliderRow
        label="止损 SL"
        value={s.hot.sl_points}
        min={MIN_SL_POINTS}
        max={MAX_SL_POINTS}
        step={50}
        unit="点"
        hint="硬止损必填"
        onChange={(sl_points) => props.onHot(s.id, { sl_points })}
      />
      <SliderRow
        label="最大点差"
        value={s.hot.max_spread_points}
        min={0}
        max={MAX_SPREAD_POINTS}
        step={10}
        unit="点"
        hint={`上限 ${MAX_SPREAD_POINTS}`}
        onChange={(max_spread_points) =>
          props.onHot(s.id, { max_spread_points })
        }
      />
      <div style={styles.sliderRow}>
        <span style={styles.sliderLabel}>时段过滤</span>
        <select
          value={s.hot.session}
          onChange={(e) =>
            props.onHot(s.id, { session: e.target.value as SessionFilter })
          }
          style={styles.select}
        >
          {SESSION_OPTIONS.map((o) => (
            <option key={o.value} value={o.value}>
              {o.label}
            </option>
          ))}
        </select>
      </div>

      {/* ---- strategy params (collapsible) ---- */}
      <button
        type="button"
        onClick={() => setExpanded((v) => !v)}
        style={styles.expandBtn}
      >
        {expanded ? '收起策略参数 ▲' : '策略参数 ▼'}
      </button>
      {expanded && (
        <div>
          {Object.entries(s.params).map(([key, value]) => {
            if (typeof value === 'boolean') {
              return (
                <div key={key} style={styles.sliderRow}>
                  <span style={styles.sliderLabel}>{key}</span>
                  <input
                    type="checkbox"
                    checked={value}
                    onChange={(e) => props.onParam(s.id, key, e.target.checked)}
                  />
                </div>
              );
            }
            if (typeof value === 'number') {
              const range = paramRange(s.paramGrid, key, value);
              return (
                <SliderRow
                  key={key}
                  label={key}
                  value={value}
                  min={range.min}
                  max={range.max}
                  step={range.step}
                  onChange={(n) => props.onParam(s.id, key, n)}
                />
              );
            }
            return (
              <div key={key} style={styles.sliderRow}>
                <span style={styles.sliderLabel}>{key}</span>
                <input
                  type="text"
                  value={String(value)}
                  onChange={(e) => props.onParam(s.id, key, e.target.value)}
                  style={styles.textInput}
                />
              </div>
            );
          })}
        </div>
      )}

      <div style={styles.cardActions}>
        <button
          type="button"
          onClick={() => props.onClone(s.id)}
          style={styles.actionBtn}
        >
          克隆
        </button>
        <button
          type="button"
          onClick={() => props.onReset(s.id)}
          style={styles.actionBtn}
          disabled={!dirty}
        >
          恢复默认
        </button>
        {!s.builtin && (
          <button
            type="button"
            onClick={() => props.onRemove(s.id)}
            style={{ ...styles.actionBtn, color: '#a06bff' }}
          >
            删除克隆
          </button>
        )}
      </div>
    </div>
  );
}

// ---------------------------------------------------------------------------
// Page
// ---------------------------------------------------------------------------

export default function StrategyLib() {
  const [, refreshPaper] = useState(0);
  useEffect(() => paperTrader.subscribe(() => refreshPaper(n => n+1)), []);
  const [instances, setInstances] = useState<StrategyInstance[]>([]);
  const [dataSource, setDataSource] = useState<'api' | 'MOCK' | 'loading'>(
    'loading',
  );
  const [loadError, setLoadError] = useState<string>('');
  const [cloneSeq, setCloneSeq] = useState(0);

  useEffect(() => {
    let cancelled = false;
    (async () => {
      try {
        const raw: unknown = await fetchStrategies();
        const infos = normaliseStrategies(raw);
        if (cancelled) return;
        if (infos) {
          setInstances(infos.map(toInstance));
          setDataSource('api');
        } else {
          setInstances(MOCK_STRATEGIES.map(toInstance));
          setDataSource('MOCK');
          setLoadError('接口返回为空，已回退到本地 MOCK 数据');
        }
      } catch (err) {
        if (cancelled) return;
        setInstances(MOCK_STRATEGIES.map(toInstance));
        setDataSource('MOCK');
        setLoadError(
          err instanceof Error ? err.message : '无法连接后端，已回退到 MOCK',
        );
      }
    })();
    return () => {
      cancelled = true;
    };
  }, []);

  const builtins = instances.filter((s) => s.builtin);
  const clones = instances.filter((s) => !s.builtin);
  const enabledCount = instances.filter((s) => s.enabled).length;
  const enabledLot = instances
    .filter((s) => s.enabled)
    .reduce((sum, s) => sum + s.hot.lot, 0);
  const lotOverCap = enabledLot > MAX_TOTAL_LOT + 1e-9;

  const patch = (id: string, fn: (s: StrategyInstance) => StrategyInstance) =>
    setInstances((prev) => prev.map((s) => (s.id === id ? fn(s) : s)));

  const handleToggle = (id: string, enabled: boolean) =>
    patch(id, (s) => ({ ...s, enabled }));

  const handleParam = (id: string, key: string, value: ParamValue) =>
    patch(id, (s) => ({ ...s, params: { ...s.params, [key]: value } }));

  const handleHot = (id: string, hotPatch: Partial<HotConfig>) =>
    patch(id, (s) => ({
      ...s,
      hot: {
        ...s.hot,
        ...hotPatch,
        // Re-clamp on every write: the caps are hard risk limits.
        lot: clamp(hotPatch.lot ?? s.hot.lot, 0.01, HARD_MAX_LOT),
        sl_points: clamp(
          hotPatch.sl_points ?? s.hot.sl_points,
          MIN_SL_POINTS,
          MAX_SL_POINTS,
        ),
        max_spread_points: clamp(
          hotPatch.max_spread_points ?? s.hot.max_spread_points,
          0,
          MAX_SPREAD_POINTS,
        ),
      },
    }));

  const handleClone = (id: string) => {
    const src = instances.find((s) => s.id === id);
    if (!src) return;
    const seq = cloneSeq + 1;
    setCloneSeq(seq);
    // Local clones get a locally-assigned magic in the 511xx block so they
    // never collide with the built-in registry magics (51001+).
    const usedMagics = new Set(instances.map((s) => s.magic));
    let magic = 51100 + seq;
    while (usedMagics.has(magic)) magic += 1;
    const clone: StrategyInstance = {
      ...src,
      id: `${src.key}#clone${seq}`,
      name: `${src.name} 副本${seq > 1 ? ` ${seq}` : ''}`,
      magic,
      builtin: false,
      enabled: false,
      params: { ...src.params },
      defaults: { ...src.defaults },
      hot: { ...src.hot },
    };
    setInstances((prev) => [...prev, clone]);
  };

  const handleReset = (id: string) =>
    patch(id, (s) => ({
      ...s,
      params: { ...s.defaults },
      hot: { ...DEFAULT_HOT },
    }));

  const handleRemove = (id: string) =>
    setInstances((prev) => prev.filter((s) => s.id !== id || s.builtin));

  return (
    <div style={styles.page}>
      <h1 style={styles.h1}>策略库</h1>
      <p>{SPOT_LABEL}<br />{BROKER_LABEL}</p>
      <div style={{display:'grid',gridTemplateColumns:'repeat(auto-fit,minmax(260px,1fr))',gap:16}}>
      {MODULES.map(s => {const stats=strategyStats(s.key);return <article key={s.magic} style={{padding:20,border:'1px solid #43d9ff',borderRadius:12}}><h2>{s.name}</h2><strong>{s.magic} · 运行中 (SIM)</strong><p>初始 $500 · 权益 ${stats.equity.toFixed(2)}</p><p>PnL {(stats.pnl+stats.floating).toFixed(2)} U · 胜率 {stats.winRate===null?'—':stats.winRate.toFixed(1)+'%'} · {stats.trades} 笔</p><small>{s.magic>=52005?'闭合 H1 → 次根开盘 · 硬 SL · 分数手 .005 起 · AI 调度页查看':'闭合 M5 → 次根开盘 · 硬 SL/TP · 0.02/0.03 手 · gold-api.com'}</small></article>;})}
      </div>

      <div style={styles.safetyBanner}>
        52001 / 52002 为浏览器双策略 SIM；下方其它策略仅本地配置/演示，不参与模拟成交。
        本构建无 MT5 或实盘开关。每笔模拟订单强制硬 SL/TP；手数硬上限{' '}
        {HARD_MAX_LOT}，点差上限 {MAX_SPREAD_POINTS} 点。
        {dataSource === 'MOCK' && (
          <span style={styles.mockTag}>
            {' '}
            其它策略配置来源：MOCK（后端未连接{loadError ? `：${loadError}` : ''}）
          </span>
        )}
        {dataSource === 'loading' && <span> 正在加载策略…</span>}
      </div>

      <div style={styles.summary}>
        <span>
          策略总数 <b>{instances.length}</b>（内置 {builtins.length} / 我的{' '}
          {clones.length}）
        </span>
        <span>
          已启用自动交易 <b>{enabledCount}</b>
        </span>
        <span style={lotOverCap ? styles.summaryWarn : undefined}>
          启用策略名义总手数 <b>{enabledLot.toFixed(2)}</b>
          {lotOverCap
            ? ` ⚠ 超过风控总手数上限 ${MAX_TOTAL_LOT}，下单将被风控拒绝`
            : ` / 上限 ${MAX_TOTAL_LOT}`}
        </span>
      </div>

      <div style={{ marginTop: 20 }}>
        <StrategyManagerPanel />
      </div>

      <h2 style={styles.h2}>内置策略</h2>
      <div style={styles.grid}>
        {builtins.map((s) => (
          <StrategyCard
            key={s.id}
            instance={s}
            onToggle={handleToggle}
            onParam={handleParam}
            onHot={handleHot}
            onClone={handleClone}
            onReset={handleReset}
            onRemove={handleRemove}
          />
        ))}
      </div>

      <h2 style={styles.h2}>我的策略（克隆）</h2>
      {clones.length === 0 ? (
        <p style={styles.empty}>
          还没有克隆策略。点任意内置策略卡上的「克隆」，即可复制一份独立改参、
          独立启停的副本（本地 state，Magic 自动分配 511xx 段，不与内置冲突）。
        </p>
      ) : (
        <div style={styles.grid}>
          {clones.map((s) => (
            <StrategyCard
              key={s.id}
              instance={s}
              onToggle={handleToggle}
              onParam={handleParam}
              onHot={handleHot}
              onClone={handleClone}
              onReset={handleReset}
              onRemove={handleRemove}
            />
          ))}
        </div>
      )}

      <div style={{ marginTop: 20 }}>
        <StrategyHunterPanel />
      </div>
    </div>
  );
}

// ---------------------------------------------------------------------------
// Styles (self-contained; global stylesheet belongs to the app shell package)
// ---------------------------------------------------------------------------

const styles: Record<string, React.CSSProperties> = {
  page: {
    padding: 16,
    color: '#43d9ff',
    background: '#05060a',
    minHeight: '100vh',
    fontFamily: 'system-ui, -apple-system, sans-serif',
  },
  h1: { fontSize: 22, margin: '4px 0 12px' },
  h2: { fontSize: 17, margin: '20px 0 10px', color: '#43d9ff' },
  safetyBanner: {
    background: '#05060a',
    border: '1px solid #43d9ff',
    borderRadius: 8,
    padding: '10px 12px',
    fontSize: 13,
    lineHeight: 1.6,
  },
  mockTag: { color: '#a06bff', fontWeight: 600 },
  summary: {
    display: 'flex',
    flexWrap: 'wrap',
    gap: 18,
    marginTop: 12,
    fontSize: 14,
  },
  summaryWarn: { color: '#a06bff', fontWeight: 600 },
  grid: {
    display: 'grid',
    gridTemplateColumns: 'repeat(auto-fill, minmax(340px, 1fr))',
    gap: 14,
  },
  card: {
    background: '#05060a',
    border: '1px solid #43d9ff',
    borderRadius: 10,
    padding: 14,
  },
  cardHead: {
    display: 'flex',
    justifyContent: 'space-between',
    alignItems: 'flex-start',
    gap: 8,
  },
  cardTitle: { fontSize: 16, fontWeight: 700, display: 'flex', gap: 6, flexWrap: 'wrap', alignItems: 'center' },
  cardKey: { fontSize: 12, color: '#a06bff', marginTop: 2 },
  magicBadge: {
    fontSize: 11,
    background: '#05060a',
    color: '#43d9ff',
    borderRadius: 4,
    padding: '2px 6px',
    fontWeight: 400,
  },
  builtinBadge: {
    fontSize: 11,
    background: '#a06bff',
    color: '#43d9ff',
    borderRadius: 4,
    padding: '2px 6px',
    fontWeight: 400,
  },
  cloneBadge: {
    fontSize: 11,
    background: '#05060a',
    color: '#a06bff',
    borderRadius: 4,
    padding: '2px 6px',
    fontWeight: 400,
  },
  description: { fontSize: 13, color: '#43d9ff', lineHeight: 1.6, margin: '10px 0' },
  performanceMetrics: {
    display: 'flex',
    flexWrap: 'wrap',
    gap: 12,
    margin: '8px 0 10px',
    padding: '8px 10px',
    border: '1px solid #a06bff',
    borderRadius: 6,
    background: '#05060a',
    color: '#a06bff',
    fontSize: 12,
  },
  statusLine: { fontSize: 13, marginBottom: 8 },
  dirtyTag: { marginLeft: 8, color: '#a06bff', fontSize: 12 },
  sectionTitle: {
    fontSize: 13,
    fontWeight: 600,
    color: '#43d9ff',
    margin: '10px 0 6px',
  },
  sliderRow: {
    display: 'flex',
    alignItems: 'center',
    gap: 8,
    marginBottom: 6,
    fontSize: 13,
  },
  sliderLabel: { width: 110, flexShrink: 0, color: '#43d9ff' },
  slider: { flex: 1, minWidth: 80 },
  numberInput: {
    width: 76,
    background: '#05060a',
    border: '1px solid #43d9ff',
    borderRadius: 4,
    color: '#43d9ff',
    padding: '3px 6px',
  },
  textInput: {
    flex: 1,
    background: '#05060a',
    border: '1px solid #43d9ff',
    borderRadius: 4,
    color: '#43d9ff',
    padding: '3px 6px',
  },
  select: {
    background: '#05060a',
    border: '1px solid #43d9ff',
    borderRadius: 4,
    color: '#43d9ff',
    padding: '4px 6px',
  },
  unit: { color: '#a06bff', fontSize: 12 },
  hint: { color: '#a06bff', fontSize: 11 },
  toggleWrap: { display: 'flex', alignItems: 'center', gap: 8, cursor: 'pointer' },
  toggleTrack: {
    width: 42,
    height: 24,
    borderRadius: 12,
    border: 'none',
    position: 'relative',
    cursor: 'pointer',
    padding: 0,
    flexShrink: 0,
  },
  toggleKnob: {
    position: 'absolute',
    top: 2,
    left: 0,
    width: 20,
    height: 20,
    borderRadius: '50%',
    background: '#05060a',
    transition: 'transform 0.15s ease',
  },
  toggleLabel: { fontSize: 13 },
  expandBtn: {
    background: 'none',
    border: 'none',
    color: '#43d9ff',
    cursor: 'pointer',
    fontSize: 13,
    padding: '6px 0',
  },
  cardActions: { display: 'flex', gap: 8, marginTop: 10 },
  actionBtn: {
    background: '#05060a',
    border: '1px solid #43d9ff',
    borderRadius: 6,
    color: '#43d9ff',
    padding: '5px 12px',
    cursor: 'pointer',
    fontSize: 13,
  },
  empty: { color: '#a06bff', fontSize: 14, lineHeight: 1.7 },
};
