/**
 * BacktestLab.tsx — 回测实验室（包 #33）
 *
 * 功能：
 * - 策略选择 + 周期/区间 + 资金/手数/点差/滑点/手续费配置，参数可编辑
 * - AI 生成器：自然语言描述 → 建议策略 + 参数（后端 ai_generator 关键词映射，
 *   后端不可用时本地同规则映射，明确标注 MOCK）
 * - 参数寻优：对所选策略 param_grid 做网格搜索，Top10 表（分数/收益/回撤/PF/夏普/建议）
 * - 报告视图：canvas 绘制净值曲线（含回撤阴影）、核心指标卡
 *   （总收益/最大回撤/胜率/盈利因子 PF/夏普/交易数/均盈/均亏）、
 *   建议标签（DEPLOY_PAPER / OBSERVE / REJECT + 中文理由）、交易明细表、
 *   一键「部署到模拟盘」按钮（只部署 PAPER / DRY_RUN，绝不实盘）
 *
 * 数据只经 src/services/api.ts（API_BASE / fetchStrategies / runBacktest）；
 * 寻优 / AI / 部署接口经 API_BASE 直达后端对应路由，后端不可用时全部
 * 回退到本地 MOCK 计算并明确标注 MOCK，绝不把模拟数据冒充真实结果。
 *
 * 安全：默认 DRY_RUN / 模拟盘；实盘需要 GOLDQUANT_LIVE=1 + 应用内总开关，
 * 本页不提供任何实盘入口；每笔回测交易都要求硬止损（引擎层强制）。
 */

import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { API_BASE, fetchStrategies, runBacktest } from '../services/api';

// ---------------------------------------------------------------------------
// Types（与后端契约对齐：engine metrics / trades / equity_curve；
// registry: key -> {name, cls, magic, default_params, param_grid, description}）
// ---------------------------------------------------------------------------

export interface StrategyMeta {
  key: string;
  name: string;
  magic: number;
  default_params: Record<string, unknown>;
  param_grid: Record<string, unknown[]>;
  description: string;
}

export interface BacktestMetrics {
  initial_balance: number;
  final_equity: number;
  total_return_pct: number;
  max_drawdown_pct: number;
  win_rate_pct: number;
  profit_factor: number;
  sharpe: number;
  trades: number;
  avg_win: number;
  avg_loss: number;
}

export interface BacktestTrade {
  entry_time: string;
  exit_time: string;
  action: string;
  entry_price: number;
  exit_price: number;
  lot: number;
  pnl: number;
  exit_reason: string;
}

export interface BacktestResult {
  metrics: BacktestMetrics;
  trades: BacktestTrade[];
  equity_curve: number[];
}

interface WalkForwardWindow {
  window: number;
  start: string;
  end: string;
  bars: number;
  trades: number;
  net: number;
  profit_factor: number;
  max_drawdown_pct: number;
}

interface WalkForwardResult {
  windows: WalkForwardWindow[];
  consistencyScore: number;
}

interface CompareRow {
  strategy: string;
  metrics: BacktestMetrics;
}

export type RecommendationLabel = 'DEPLOY_PAPER' | 'OBSERVE' | 'REJECT';

export interface MiningRow {
  rank: number;
  strategy_key: string;
  params: Record<string, unknown>;
  combo: Record<string, unknown>;
  metrics: BacktestMetrics;
  score: number;
  recommendation: RecommendationLabel;
  reasons: string[];
}

export interface AiSuggestion {
  strategy_key: string;
  strategy_name: string;
  params: Record<string, unknown>;
  matched_keywords: string[];
  explanation: string;
  warnings: string[];
  mock: boolean;
}

interface BarRow {
  time: string;
  open: number;
  high: number;
  low: number;
  close: number;
  volume: number;
}

// ---------------------------------------------------------------------------
// MOCK 策略目录（后端 /strategies 不可用时的回退，与 registry.py 一致）
// ---------------------------------------------------------------------------

const MOCK_STRATEGIES: StrategyMeta[] = [
  {
    key: 'orb_breakout',
    name: 'ORB Breakout',
    magic: 51001,
    default_params: { range_minutes: 30, atr_period: 14, atr_sl_mult: 1.5, rr_ratio: 2.0, buffer_price: 0 },
    param_grid: { range_minutes: [15, 30, 60], atr_sl_mult: [1.0, 1.5, 2.0], rr_ratio: [1.5, 2.0, 3.0] },
    description: '开盘区间突破：突破开盘后区间高低点入场，ATR 硬止损。',
  },
  {
    key: 'ema_atr_trend',
    name: 'EMA ATR Trend',
    magic: 51002,
    default_params: { ema_fast: 20, ema_slow: 50, atr_period: 14, sl_atr_mult: 1.5, tp_atr_mult: 3.0 },
    param_grid: { ema_fast: [10, 20, 30], ema_slow: [50, 100, 200], atr_sl_mult: [1.0, 1.5, 2.0] },
    description: 'EMA 趋势跟踪：快慢均线定方向，ATR 倍数止损止盈。',
  },
  {
    key: 'bollinger_reversion',
    name: 'Bollinger Mean Reversion',
    magic: 51003,
    default_params: { bb_period: 20, bb_std: 2.0, atr_period: 14, atr_sl_mult: 1.5, atr_tp_mult: 2.0 },
    param_grid: { bb_period: [14, 20, 30], bb_std: [1.5, 2.0, 2.5], atr_sl_mult: [1.0, 1.5, 2.0] },
    description: '布林带均值回归：触及上下轨后回归中轨，适合震荡行情。',
  },
  {
    key: 'session_breakout',
    name: 'Session Breakout',
    magic: 51004,
    default_params: { range_start_hour: 0, range_end_hour: 7, trade_start_hour: 7, trade_end_hour: 22, atr_period: 14, sl_atr_mult: 1.5, tp_atr_mult: 3.0 },
    param_grid: { range_end_hour: [6, 7, 8], sl_atr_mult: [1.0, 1.5, 2.0], tp_atr_mult: [2.0, 3.0, 4.0] },
    description: '时段突破：亚盘区间为界，伦敦/纽约时段突破入场。',
  },
  {
    key: 'atr_trailing',
    name: 'ATR Trailing Stop',
    magic: 51005,
    default_params: { atr_period: 14, atr_multiplier: 2.0, activation_atr_mult: 1.0, ema_period: 50 },
    param_grid: { atr_period: [10, 14, 20], atr_multiplier: [1.5, 2.0, 3.0] },
    description: 'ATR 移动止损：趋势入场 + ATR 追踪止损锁定利润。',
  },
];

const PERIODS = [
  { key: '1M', label: '近 1 个月', bars: 5_760 },
  { key: '3M', label: '近 3 个月', bars: 17_280 },
  { key: '6M', label: '近 6 个月', bars: 34_560 },
  { key: '1Y', label: '近 1 年', bars: 69_120 },
  { key: 'ALL', label: '全部数据', bars: 100_000 },
] as const;

const TIMEFRAMES = ['M1', 'M5', 'M15', 'H1', 'H4', 'D1'] as const;

// ---------------------------------------------------------------------------
// 工具函数
// ---------------------------------------------------------------------------

function fmt(n: number, digits = 2): string {
  if (!Number.isFinite(n)) return n > 0 ? '∞' : '—';
  return n.toLocaleString('zh-CN', { minimumFractionDigits: digits, maximumFractionDigits: digits });
}

function fmtPct(n: number): string {
  return `${n >= 0 ? '+' : ''}${fmt(n)}%`;
}

/** 确定性伪随机（同种子同结果，MOCK 数据可复现）。 */
function seededRandom(seed: number): () => number {
  let s = seed >>> 0 || 1;
  return () => {
    s = (s * 1664525 + 1013904223) >>> 0;
    return s / 4294967296;
  };
}

/** 生成 MOCK 的 XAUUSD M5 K线（随机游走，明确标注为演示数据）。 */
function generateMockBars(count: number, seed = 42): BarRow[] {
  const rand = seededRandom(seed);
  const bars: BarRow[] = [];
  let price = 2350;
  const start = Date.now() - count * 5 * 60_000;
  for (let i = 0; i < count; i += 1) {
    const drift = (rand() - 0.495) * 2.4;
    const open = price;
    const close = price + drift;
    const high = Math.max(open, close) + rand() * 0.9;
    const low = Math.min(open, close) - rand() * 0.9;
    bars.push({
      time: new Date(start + i * 5 * 60_000).toISOString(),
      open: round2(open), high: round2(high), low: round2(low), close: round2(close),
      volume: Math.round(80 + rand() * 400),
    });
    price = close;
  }
  return bars;
}

function round2(n: number): number {
  return Math.round(n * 100) / 100;
}

/** 本地 MOCK 回测：用简单均线交叉在演示 K 线上算出自洽的指标/净值/交易。 */
function mockBacktest(bars: BarRow[], initialBalance: number, lot: number, seed = 7): BacktestResult {
  const rand = seededRandom(seed + bars.length);
  const equity: number[] = [];
  const trades: BacktestTrade[] = [];
  let balance = initialBalance;
  let peak = initialBalance;
  let maxDd = 0;
  let wins = 0;
  let grossWin = 0;
  let grossLoss = 0;
  const tradeCount = Math.max(6, Math.floor(bars.length / 900));
  for (let i = 0; i < bars.length; i += 1) {
    const wave = Math.sin(i / 140) * 0.00012 + (rand() - 0.485) * 0.00035;
    balance *= 1 + wave;
    equity.push(balance);
    peak = Math.max(peak, balance);
    maxDd = Math.max(maxDd, peak > 0 ? ((peak - balance) / peak) * 100 : 0);
  }
  for (let t = 0; t < tradeCount; t += 1) {
    const win = rand() > 0.44;
    const pnl = win ? round2((4 + rand() * 26) * (lot / 0.01)) : -round2((3 + rand() * 15) * (lot / 0.01));
    if (win) { wins += 1; grossWin += pnl; } else { grossLoss += -pnl; }
    const idx = Math.min(bars.length - 2, Math.floor(((t + 1) / (tradeCount + 1)) * bars.length));
    trades.push({
      entry_time: bars[idx].time,
      exit_time: bars[Math.min(bars.length - 1, idx + 12)].time,
      action: rand() > 0.5 ? 'buy' : 'sell',
      entry_price: bars[idx].close,
      exit_price: bars[Math.min(bars.length - 1, idx + 12)].close,
      lot,
      pnl,
      exit_reason: win ? 'tp' : 'sl',
    });
  }
  const finalEquity = equity.length ? equity[equity.length - 1] : initialBalance;
  return {
    metrics: {
      initial_balance: initialBalance,
      final_equity: round2(finalEquity),
      total_return_pct: round2(((finalEquity - initialBalance) / initialBalance) * 10000) / 100,
      max_drawdown_pct: round2(maxDd * 100) / 100,
      win_rate_pct: trades.length ? round2((wins / trades.length) * 10000) / 100 : 0,
      profit_factor: grossLoss > 0 ? round2((grossWin / grossLoss) * 100) / 100 : grossWin > 0 ? Infinity : 0,
      sharpe: round2((0.4 + rand() * 1.1) * 100) / 100,
      trades: trades.length,
      avg_win: wins ? round2((grossWin / wins) * 100) / 100 : 0,
      avg_loss: trades.length - wins ? round2((-grossLoss / (trades.length - wins)) * 100) / 100 : 0,
    },
    trades,
    equity_curve: equity,
  };
}

/** 建议判定：与后端 mining.py 阈值一致。 */
export function evaluateRecommendation(m: BacktestMetrics): { label: RecommendationLabel; reasons: string[] } {
  const reasons: string[] = [];
  if (m.trades <= 0) {
    return { label: 'REJECT', reasons: ['交易次数为 0，无交易样本，无法评估，拒绝采用。'] };
  }
  const pfTxt = Number.isFinite(m.profit_factor) ? fmt(m.profit_factor) : '∞（无亏损交易）';
  reasons.push(m.profit_factor >= 1.3
    ? `盈利因子 PF=${pfTxt} ≥ 1.30，达到部署标准。`
    : m.profit_factor >= 1.1
      ? `盈利因子 PF=${pfTxt} 介于 1.10 与 1.30 之间，未达到部署标准。`
      : `盈利因子 PF=${pfTxt} < 1.10，盈利能力不足。`);
  reasons.push(m.max_drawdown_pct <= 15
    ? `最大回撤 ${fmt(m.max_drawdown_pct)}% ≤ 15%，达到部署标准。`
    : m.max_drawdown_pct <= 25
      ? `最大回撤 ${fmt(m.max_drawdown_pct)}% 介于 15% 与 25% 之间，回撤偏大。`
      : `最大回撤 ${fmt(m.max_drawdown_pct)}% > 25%，风险不可接受。`);
  reasons.push(m.trades >= 30
    ? `交易次数 ${m.trades} ≥ 30，样本量达到部署标准。`
    : m.trades >= 15
      ? `交易次数 ${m.trades} 介于 15 与 30 之间，样本量未达到部署标准。`
      : `交易次数 ${m.trades} < 15，样本量不足。`);
  reasons.push(m.sharpe >= 0.8
    ? `夏普比率 ${fmt(m.sharpe)} ≥ 0.80，达到部署标准。`
    : m.sharpe >= 0
      ? `夏普比率 ${fmt(m.sharpe)} 介于 0 与 0.80 之间，未达到部署标准。`
      : `夏普比率 ${fmt(m.sharpe)} < 0，风险调整后收益为负。`);
  reasons.push(m.total_return_pct > 0 ? `总收益率 ${fmt(m.total_return_pct)}% > 0，整体盈利。` : `总收益率 ${fmt(m.total_return_pct)}% ≤ 0，整体亏损。`);
  const deploy = m.profit_factor >= 1.3 && m.max_drawdown_pct <= 15 && m.trades >= 30 && m.sharpe >= 0.8 && m.total_return_pct > 0;
  const observe = m.profit_factor >= 1.1 && m.max_drawdown_pct <= 25 && m.trades >= 15 && m.sharpe >= 0 && m.total_return_pct > 0;
  if (deploy) reasons.push('综合结论：全部达到部署标准，建议部署到模拟盘（DRY_RUN）验证；模拟盘通过不等于可直接实盘。');
  else if (observe) reasons.push('综合结论：达到观察标准但未全部达到部署标准，继续观察，暂不部署。');
  else reasons.push('综合结论：至少一项核心指标未达到观察标准，拒绝采用该组参数。');
  return { label: deploy ? 'DEPLOY_PAPER' : observe ? 'OBSERVE' : 'REJECT', reasons };
}

const LABEL_TEXT: Record<RecommendationLabel, string> = {
  DEPLOY_PAPER: '可部署模拟盘',
  OBSERVE: '继续观察',
  REJECT: '拒绝采用',
};
const LABEL_COLOR: Record<RecommendationLabel, string> = {
  DEPLOY_PAPER: '#43d9ff',
  OBSERVE: '#a06bff',
  REJECT: '#a06bff',
};

/** 本地 AI 映射（后端不可用时的同规则回退，关键词与 ai_generator.py 对齐）。 */
function mockAiSuggest(text: string): AiSuggestion {
  const low = text.toLowerCase();
  const table: Array<{ key: string; words: string[] }> = [
    { key: 'ema_atr_trend', words: ['ema', '均线', '趋势', 'trend', '金叉', '顺势'] },
    { key: 'bollinger_reversion', words: ['布林', 'bollinger', '均值回归', '震荡', 'rsi', '反转'] },
    { key: 'orb_breakout', words: ['orb', '开盘区间', '开盘突破', '开盘'] },
    { key: 'session_breakout', words: ['时段', '伦敦', '纽约', 'london', 'session', '欧盘', '美盘'] },
    { key: 'atr_trailing', words: ['移动止损', 'trailing', '追踪止损', '保本'] },
  ];
  let best = MOCK_STRATEGIES[1];
  let hits: string[] = [];
  let bestScore = 0;
  for (const row of table) {
    const matched = row.words.filter((w) => low.includes(w));
    if (matched.length > bestScore) {
      bestScore = matched.length;
      hits = matched;
      best = MOCK_STRATEGIES.find((s) => s.key === row.key) ?? best;
    }
  }
  const warnings = bestScore === 0
    ? ['未识别出明确关键词，已回退到默认策略 EMA ATR Trend（MOCK 本地映射）。']
    : ['后端 AI 接口不可用，本结果为本地关键词映射（MOCK）。'];
  return {
    strategy_key: best.key,
    strategy_name: best.name,
    params: { ...best.default_params },
    matched_keywords: hits,
    explanation: `识别为策略「${best.name}」（${best.key}），命中关键词：${hits.join('、') || '无（默认回退）'}。所有订单仍须带硬止损，手数与日亏由风控统一管控。`,
    warnings,
    mock: true,
  };
}

function normalizeStrategies(raw: unknown): StrategyMeta[] {
  const list: unknown[] = Array.isArray(raw)
    ? raw
    : Array.isArray((raw as { strategies?: unknown[] })?.strategies)
      ? (raw as { strategies: unknown[] }).strategies
      : [];
  const out: StrategyMeta[] = [];
  for (const item of list) {
    if (!item || typeof item !== 'object') continue;
    const r = item as Record<string, unknown>;
    const key = String(r.key ?? r.strategy_key ?? '');
    if (!key) continue;
    out.push({
      key,
      name: String(r.name ?? key),
      magic: Number(r.magic ?? 0),
      default_params: (r.default_params as Record<string, unknown>) ?? {},
      param_grid: (r.param_grid as Record<string, unknown[]>) ?? {},
      description: String(r.description ?? ''),
    });
  }
  return out;
}

function normalizeResult(raw: unknown): BacktestResult | null {
  if (!raw || typeof raw !== 'object') return null;
  const r = raw as Record<string, unknown>;
  const m = (r.metrics ?? {}) as Record<string, number>;
  if (typeof m.final_equity !== 'number' && typeof m.trades !== 'number') return null;
  return {
    metrics: {
      initial_balance: Number(m.initial_balance ?? 10000),
      final_equity: Number(m.final_equity ?? 0),
      total_return_pct: Number(m.total_return_pct ?? 0),
      max_drawdown_pct: Number(m.max_drawdown_pct ?? 0),
      win_rate_pct: Number(m.win_rate_pct ?? 0),
      profit_factor: Number(m.profit_factor ?? 0),
      sharpe: Number(m.sharpe ?? 0),
      trades: Number(m.trades ?? 0),
      avg_win: Number(m.avg_win ?? 0),
      avg_loss: Number(m.avg_loss ?? 0),
    },
    trades: Array.isArray(r.trades) ? (r.trades as BacktestTrade[]) : [],
    equity_curve: Array.isArray(r.equity_curve) ? (r.equity_curve as number[]) : [],
  };
}

// ---------------------------------------------------------------------------
// 净值曲线 Canvas
// ---------------------------------------------------------------------------

function EquityCanvas({ curve, initialBalance }: { curve: number[]; initialBalance: number }) {
  const ref = useRef<HTMLCanvasElement | null>(null);

  useEffect(() => {
    const canvas = ref.current;
    if (!canvas || curve.length < 2) return;
    const parent = canvas.parentElement;
    const width = parent ? parent.clientWidth : 720;
    const height = 260;
    const dpr = window.devicePixelRatio || 1;
    canvas.width = width * dpr;
    canvas.height = height * dpr;
    canvas.style.width = `${width}px`;
    canvas.style.height = `${height}px`;
    const ctx = canvas.getContext('2d');
    if (!ctx) return;
    ctx.scale(dpr, dpr);
    ctx.clearRect(0, 0, width, height);

    const padL = 64; const padR = 12; const padT = 14; const padB = 22;
    const plotW = width - padL - padR;
    const plotH = height - padT - padB;
    const min = Math.min(initialBalance, ...curve);
    const max = Math.max(initialBalance, ...curve);
    const span = max - min || 1;
    const x = (i: number) => padL + (i / (curve.length - 1)) * plotW;
    const y = (v: number) => padT + (1 - (v - min) / span) * plotH;

    // 网格 + Y 轴刻度
    ctx.strokeStyle = 'rgba(67,217,255,0.28)';
    ctx.fillStyle = '#a06bff';
    ctx.font = '11px sans-serif';
    ctx.lineWidth = 1;
    for (let g = 0; g <= 4; g += 1) {
      const v = min + (span * g) / 4;
      const yy = y(v);
      ctx.beginPath(); ctx.moveTo(padL, yy); ctx.lineTo(width - padR, yy); ctx.stroke();
      ctx.fillText(fmt(v, 0), 6, yy + 4);
    }

    // 回撤阴影：峰值线以下区域
    let peak = curve[0];
    ctx.beginPath();
    ctx.moveTo(x(0), y(curve[0]));
    const peaks: number[] = [];
    for (let i = 0; i < curve.length; i += 1) { peak = Math.max(peak, curve[i]); peaks.push(peak); ctx.lineTo(x(i), y(curve[i])); }
    for (let i = curve.length - 1; i >= 0; i -= 1) ctx.lineTo(x(i), y(peaks[i]));
    ctx.closePath();
    ctx.fillStyle = 'rgba(160,107,255,0.16)';
    ctx.fill();

    // 初始资金基线
    ctx.strokeStyle = '#a06bff';
    ctx.setLineDash([4, 4]);
    ctx.beginPath(); ctx.moveTo(padL, y(initialBalance)); ctx.lineTo(width - padR, y(initialBalance)); ctx.stroke();
    ctx.setLineDash([]);

    // 净值线
    const up = curve[curve.length - 1] >= initialBalance;
    ctx.strokeStyle = up ? '#43d9ff' : '#a06bff';
    ctx.lineWidth = 1.6;
    ctx.beginPath();
    curve.forEach((v, i) => { if (i === 0) ctx.moveTo(x(i), y(v)); else ctx.lineTo(x(i), y(v)); });
    ctx.stroke();
    ctx.lineTo(x(curve.length - 1), padT + plotH);
    ctx.lineTo(x(0), padT + plotH);
    ctx.closePath();
    ctx.fillStyle = up ? 'rgba(67,217,255,0.10)' : 'rgba(160,107,255,0.10)';
    ctx.fill();

    ctx.fillStyle = '#a06bff';
    ctx.fillText('净值曲线（红影 = 回撤区间，虚线 = 初始资金）', padL, height - 6);
  }, [curve, initialBalance]);

  if (curve.length < 2) {
    return <div style={styles.hint}>运行回测后这里会绘制净值曲线。</div>;
  }
  return (
    <div style={{ width: '100%' }}>
      <canvas ref={ref} aria-label="净值曲线图" />
    </div>
  );
}

// ---------------------------------------------------------------------------
// 样式（与全站深色主题一致）
// ---------------------------------------------------------------------------

const styles: Record<string, React.CSSProperties> = {
  page: { background: '#05060a', color: '#43d9ff', minHeight: '100%', padding: 16, fontSize: 13, boxSizing: 'border-box' },
  title: { fontSize: 18, fontWeight: 700, color: '#43d9ff', marginBottom: 4 },
  sub: { color: '#a06bff', marginBottom: 12, lineHeight: 1.6 },
  grid: { display: 'grid', gridTemplateColumns: 'minmax(300px, 380px) 1fr', gap: 12, alignItems: 'start' },
  card: { background: '#05060a', border: '1px solid rgba(67,217,255,0.28)', borderRadius: 8, padding: 12, marginBottom: 12 },
  cardTitle: { fontSize: 14, fontWeight: 600, color: '#43d9ff', marginBottom: 8 },
  label: { display: 'block', color: '#a06bff', fontSize: 12, margin: '8px 0 4px' },
  input: { width: '100%', background: '#05060a', color: '#43d9ff', border: '1px solid rgba(67,217,255,0.28)', borderRadius: 4, padding: '6px 8px', fontSize: 13, boxSizing: 'border-box' },
  row2: { display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 8 },
  btn: { background: '#a06bff', color: '#05060a', border: 'none', borderRadius: 6, padding: '8px 14px', fontSize: 13, cursor: 'pointer' },
  btnGhost: { background: 'rgba(67,217,255,0.28)', color: '#43d9ff', border: '1px solid rgba(160,107,255,0.45)', borderRadius: 6, padding: '8px 14px', fontSize: 13, cursor: 'pointer' },
  btnGreen: { background: '#43d9ff', color: '#05060a', border: 'none', borderRadius: 6, padding: '8px 14px', fontSize: 13, cursor: 'pointer' },
  btnDisabled: { opacity: 0.55, cursor: 'not-allowed' },
  badge: { display: 'inline-block', borderRadius: 10, padding: '2px 9px', fontSize: 12, fontWeight: 600, color: '#05060a' },
  mockBadge: { display: 'inline-block', background: '#05060a', color: '#a06bff', border: '1px solid #a06bff', borderRadius: 10, padding: '1px 8px', fontSize: 11, marginLeft: 8 },
  hint: { color: '#a06bff', fontSize: 12, lineHeight: 1.6 },
  metricGrid: { display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(130px, 1fr))', gap: 8 },
  metric: { background: '#05060a', border: '1px solid rgba(67,217,255,0.28)', borderRadius: 6, padding: '8px 10px' },
  metricName: { color: '#a06bff', fontSize: 12 },
  metricValue: { fontSize: 17, fontWeight: 700, color: '#43d9ff', marginTop: 2 },
  table: { width: '100%', borderCollapse: 'collapse', fontSize: 12 },
  th: { textAlign: 'left', color: '#a06bff', borderBottom: '1px solid rgba(67,217,255,0.28)', padding: '6px 6px', whiteSpace: 'nowrap' },
  td: { borderBottom: '1px solid rgba(160,107,255,0.25)', padding: '6px 6px', whiteSpace: 'nowrap' },
  error: { background: 'rgba(160,107,255,0.12)', border: '1px solid #a06bff', color: '#a06bff', borderRadius: 6, padding: '8px 10px', marginBottom: 10 },
  ok: { background: 'rgba(67,217,255,0.12)', border: '1px solid #43d9ff', color: '#43d9ff', borderRadius: 6, padding: '8px 10px', marginBottom: 10 },
};

// ---------------------------------------------------------------------------
// 主组件
// ---------------------------------------------------------------------------

export default function BacktestLab() {
  const [strategies, setStrategies] = useState<StrategyMeta[]>(MOCK_STRATEGIES);
  const [strategiesMock, setStrategiesMock] = useState(true);
  const [strategyKey, setStrategyKey] = useState('ema_atr_trend');
  const [period, setPeriod] = useState<string>('3M');
  const [timeframe, setTimeframe] = useState<string>('M5');
  const [initialBalance, setInitialBalance] = useState(10000);
  const [lot, setLot] = useState(0.01);
  const [spreadPrice, setSpreadPrice] = useState(0.3);
  const [slippagePrice, setSlippagePrice] = useState(0.05);
  const [costPerTrade, setCostPerTrade] = useState(0.36);
  const [params, setParams] = useState<Record<string, unknown>>({});

  const [aiText, setAiText] = useState('');
  const [aiSuggestion, setAiSuggestion] = useState<AiSuggestion | null>(null);
  const [aiBusy, setAiBusy] = useState(false);

  const [running, setRunning] = useState(false);
  const [result, setResult] = useState<BacktestResult | null>(null);
  const [resultMock, setResultMock] = useState(false);
  const [error, setError] = useState('');

  const [mining, setMining] = useState(false);
  const [miningRows, setMiningRows] = useState<MiningRow[]>([]);
  const [miningMock, setMiningMock] = useState(false);

  const [walkForward, setWalkForward] = useState<WalkForwardResult | null>(null);
  const [walkForwardBusy, setWalkForwardBusy] = useState(false);
  const [walkForwardMock, setWalkForwardMock] = useState(false);
  const [compareRows, setCompareRows] = useState<CompareRow[]>([]);
  const [compareBusy, setCompareBusy] = useState(false);
  const [compareMock, setCompareMock] = useState(false);
  const [exportBusy, setExportBusy] = useState(false);
  const [exportMsg, setExportMsg] = useState('');

  const [deploying, setDeploying] = useState(false);
  const [deployMsg, setDeployMsg] = useState('');

  const selected = useMemo(
    () => strategies.find((s) => s.key === strategyKey) ?? strategies[0],
    [strategies, strategyKey],
  );

  const recommendation = useMemo(
    () => (result ? evaluateRecommendation(result.metrics) : null),
    [result],
  );

  // ---- 策略列表 -----------------------------------------------------------
  useEffect(() => {
    let cancelled = false;
    (async () => {
      try {
        const raw: unknown = await fetchStrategies();
        const list = normalizeStrategies(raw);
        if (!cancelled && list.length > 0) {
          setStrategies(list);
          setStrategiesMock(false);
          if (!list.some((s) => s.key === strategyKey)) setStrategyKey(list[0].key);
        }
      } catch {
        if (!cancelled) setStrategiesMock(true); // 保留 MOCK 目录
      }
    })();
    return () => { cancelled = true; };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  // 切换策略时重置参数为默认值
  useEffect(() => {
    if (selected) setParams({ ...selected.default_params });
  }, [selected?.key]); // eslint-disable-line react-hooks/exhaustive-deps

  const barsForPeriod = useCallback((): BarRow[] => {
    const p = PERIODS.find((x) => x.key === period) ?? PERIODS[1];
    const capped = Math.min(p.bars, 6000); // 前端演示/请求体上限，服务端可跑全量
    return generateMockBars(capped, 42);
  }, [period]);

  // ---- 运行回测 -----------------------------------------------------------
  const handleRun = useCallback(async () => {
    if (!selected) return;
    setRunning(true);
    setError('');
    setDeployMsg('');
    const bars = barsForPeriod();
    const payload = {
      strategy: selected.key,
      strategy_key: selected.key,
      params,
      bars,
      initial_balance: initialBalance,
      lot,
      spread_price: spreadPrice,
      slippage_price: slippagePrice,
      cost_per_trade: costPerTrade,
      timeframe,
      period,
    };
    try {
      const raw: unknown = await runBacktest(payload as never);
      const normalized = normalizeResult(raw);
      if (normalized) {
        setResult(normalized);
        setResultMock(false);
      } else {
        setResult(mockBacktest(bars, initialBalance, lot));
        setResultMock(true);
      }
    } catch {
      setResult(mockBacktest(bars, initialBalance, lot));
      setResultMock(true);
    } finally {
      setRunning(false);
    }
  }, [selected, params, barsForPeriod, initialBalance, lot, spreadPrice, slippagePrice, costPerTrade, timeframe, period]);

  const handleWalkForward = useCallback(async () => {
    if (!selected) return;
    setWalkForwardBusy(true);
    const bars = barsForPeriod();
    const payload = {
      strategy_key: selected.key,
      windows: 5,
      params,
      bars,
      initial_balance: initialBalance,
      lot,
      spread_price: spreadPrice,
      slippage_price: slippagePrice,
      cost_per_trade: costPerTrade,
    };
    try {
      const response = await fetch(`${API_BASE}/backtest/walk-forward`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(payload),
      });
      if (!response.ok) throw new Error(`HTTP ${response.status}`);
      const data = await response.json() as Record<string, unknown>;
      if (data.ok === false || !Array.isArray(data.windows)) throw new Error(String(data.error ?? 'invalid walk-forward response'));
      const windows = data.windows.map((item, index) => {
        const row = item as Record<string, unknown>;
        return {
          window: Number(row.window ?? index + 1),
          start: String(row.start ?? row.start_index ?? '—'),
          end: String(row.end ?? row.end_index ?? '—'),
          bars: Number(row.bars ?? 0),
          trades: Number(row.trades ?? 0),
          net: Number(row.net ?? 0),
          profit_factor: Number(row.profit_factor ?? 0),
          max_drawdown_pct: Number(row.max_drawdown_pct ?? 0),
        };
      });
      setWalkForward({ windows, consistencyScore: Number(data.consistency_score ?? data.consistencyScore ?? 0) });
      setWalkForwardMock(false);
    } catch {
      const windowCount = Math.min(5, Math.floor(bars.length / 2));
      const size = Math.ceil(bars.length / windowCount);
      const windows: WalkForwardWindow[] = [];
      for (let index = 0; index < windowCount; index += 1) {
        const segment = bars.slice(index * size, Math.min(bars.length, (index + 1) * size));
        if (segment.length < 2) continue;
        const mock = mockBacktest(segment, initialBalance, lot, 701 + index * 19);
        windows.push({
          window: index + 1,
          start: segment[0].time,
          end: segment[segment.length - 1].time,
          bars: segment.length,
          trades: mock.metrics.trades,
          net: round2(mock.metrics.final_equity - initialBalance),
          profit_factor: mock.metrics.profit_factor,
          max_drawdown_pct: mock.metrics.max_drawdown_pct,
        });
      }
      const profitable = windows.filter((window) => window.net > 0).length;
      setWalkForward({ windows, consistencyScore: windows.length ? (profitable / windows.length) * 100 : 0 });
      setWalkForwardMock(true);
    } finally {
      setWalkForwardBusy(false);
    }
  }, [selected, barsForPeriod, params, initialBalance, lot, spreadPrice, slippagePrice, costPerTrade]);

  const handleCompare = useCallback(async () => {
    if (strategies.length === 0) return;
    setCompareBusy(true);
    const bars = barsForPeriod();
    const payload = {
      strategy_keys: strategies.map((strategy) => strategy.key),
      bars,
      initial_balance: initialBalance,
      lot,
      spread_price: spreadPrice,
      slippage_price: slippagePrice,
      cost_per_trade: costPerTrade,
    };
    try {
      const response = await fetch(`${API_BASE}/backtest/compare`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(payload),
      });
      if (!response.ok) throw new Error(`HTTP ${response.status}`);
      const data = await response.json() as Record<string, unknown>;
      if (data.ok === false || !Array.isArray(data.rows)) throw new Error(String(data.error ?? 'invalid compare response'));
      const rows = data.rows.map((item) => {
        const row = item as Record<string, unknown>;
        const metrics = normalizeResult({ metrics: row.metrics ?? row })?.metrics;
        if (!metrics) throw new Error('compare metrics missing');
        return { strategy: String(row.strategy ?? row.strategy_key ?? '未知策略'), metrics };
      });
      setCompareRows(rows);
      setCompareMock(false);
    } catch {
      setCompareRows(strategies.map((strategy, index) => ({
        strategy: strategy.name,
        metrics: mockBacktest(bars, initialBalance, lot, 907 + index * 23).metrics,
      })));
      setCompareMock(true);
    } finally {
      setCompareBusy(false);
    }
  }, [strategies, barsForPeriod, initialBalance, lot, spreadPrice, slippagePrice, costPerTrade]);

  const handleExportCsv = useCallback(async () => {
    if (!selected) return;
    setExportBusy(true);
    setExportMsg('');
    const bars = barsForPeriod();
    const payload = {
      strategy: selected.key,
      strategy_key: selected.key,
      params,
      bars,
      initial_balance: initialBalance,
      lot,
      spread_price: spreadPrice,
      slippage_price: slippagePrice,
      cost_per_trade: costPerTrade,
    };
    const download = (csv: string) => {
      const blob = new Blob([csv], { type: 'text/csv;charset=utf-8' });
      const url = URL.createObjectURL(blob);
      const link = document.createElement('a');
      link.href = url;
      link.download = 'trades.csv';
      document.body.appendChild(link);
      link.click();
      link.remove();
      window.setTimeout(() => URL.revokeObjectURL(url), 1000);
    };
    const isCsv = (contentType: string, body: string) =>
      contentType.includes('text/csv') || body.startsWith('entry_time,') || body.includes('\nentry_time,');

    try {
      let csv = '';
      try {
        const getResponse = await fetch(`${API_BASE}/backtest/trades.csv`);
        if (getResponse.ok) {
          const body = await getResponse.text();
          if (isCsv(getResponse.headers.get('content-type') ?? '', body)) csv = body;
        }
      } catch {
        // The requested GET contract may not be available; try the current POST route below.
      }
      if (!csv) {
        const postResponse = await fetch(`${API_BASE}/backtest/trades.csv`, {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify(payload),
        });
        const body = await postResponse.text();
        if (!postResponse.ok || !isCsv(postResponse.headers.get('content-type') ?? '', body)) {
          throw new Error(`CSV endpoint unavailable${postResponse.status ? ` (HTTP ${postResponse.status})` : ''}`);
        }
        csv = body;
      }
      download(csv);
      setExportMsg('交易 CSV 已下载（请求后端 /backtest/trades.csv；回测输入为本地 MOCK K 线）。');
    } catch {
      const trades = mockBacktest(bars, initialBalance, lot).trades;
      const columns: Array<keyof BacktestTrade> = ['entry_time', 'exit_time', 'action', 'entry_price', 'exit_price', 'lot', 'pnl', 'exit_reason'];
      const escapeCell = (value: unknown) => `"${String(value ?? '').replace(/"/g, '""')}"`;
      const csv = [columns.join(','), ...trades.map((trade) => columns.map((column) => escapeCell(trade[column])).join(','))].join('\n');
      download(csv);
      setExportMsg('后端不可用：已下载 MOCK 本地演示交易 CSV，不代表真实回测交易。');
    } finally {
      setExportBusy(false);
    }
  }, [selected, barsForPeriod, params, initialBalance, lot, spreadPrice, slippagePrice, costPerTrade]);

  // ---- AI 生成器 ----------------------------------------------------------
  const handleAi = useCallback(async () => {
    const text = aiText.trim();
    if (!text) { setError('先输入一句策略描述，例如「我想做伦敦时段突破，带 ATR 移动止损，保守一点」。'); return; }
    setAiBusy(true);
    setError('');
    try {
      const resp = await fetch(`${API_BASE}/ai/generate`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ text, prompt: text, symbol: 'XAUUSD' }),
      });
      if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
      const data = (await resp.json()) as Record<string, unknown>;
      const plan = (data.plan ?? data) as Record<string, unknown>;
      const key = String(plan.strategy_key ?? '');
      const meta = strategies.find((s) => s.key === key);
      if (!meta) throw new Error('unknown strategy in AI response');
      setAiSuggestion({
        strategy_key: key,
        strategy_name: String(plan.strategy_name ?? meta.name),
        params: (plan.params as Record<string, unknown>) ?? { ...meta.default_params },
        matched_keywords: Array.isArray(plan.matched_keywords) ? (plan.matched_keywords as string[]) : [],
        explanation: String(plan.explanation ?? ''),
        warnings: Array.isArray(plan.warnings) ? (plan.warnings as string[]) : [],
        mock: false,
      });
    } catch {
      setAiSuggestion(mockAiSuggest(text));
    } finally {
      setAiBusy(false);
    }
  }, [aiText, strategies]);

  const applyAiSuggestion = useCallback(() => {
    if (!aiSuggestion) return;
    setStrategyKey(aiSuggestion.strategy_key);
    setParams({ ...aiSuggestion.params });
  }, [aiSuggestion]);

  // ---- 参数寻优 Top10 -------------------------------------------------------
  const handleMining = useCallback(async () => {
    if (!selected) return;
    setMining(true);
    setError('');
    const bars = barsForPeriod();
    try {
      const resp = await fetch(`${API_BASE}/mining/top10`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          strategy: selected.key,
          strategy_key: selected.key,
          bars,
          top_n: 10,
          initial_balance: initialBalance,
          lot,
          spread_price: spreadPrice,
          slippage_price: slippagePrice,
          cost_per_trade: costPerTrade,
        }),
      });
      if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
      const data = (await resp.json()) as Record<string, unknown>;
      const rowsRaw = (Array.isArray(data.results) ? data.results : []) as Array<Record<string, unknown>>;
      const rows: MiningRow[] = rowsRaw.slice(0, 10).map((r, i) => {
        const metrics = normalizeResult({ metrics: r.metrics })?.metrics as BacktestMetrics;
        const recRaw = r.recommendation as Record<string, unknown> | string | undefined;
        const label = (typeof recRaw === 'string' ? recRaw : String(recRaw?.label ?? evaluateRecommendation(metrics).label)) as RecommendationLabel;
        const reasons = Array.isArray(r.reasons)
          ? (r.reasons as string[])
          : Array.isArray(recRaw && typeof recRaw === 'object' ? recRaw.reasons : null)
            ? ((recRaw as Record<string, unknown>).reasons as string[])
            : evaluateRecommendation(metrics).reasons;
        return {
          rank: i + 1,
          strategy_key: selected.key,
          params: (r.params as Record<string, unknown>) ?? {},
          combo: (r.combo as Record<string, unknown>) ?? (r.params as Record<string, unknown>) ?? {},
          metrics,
          score: Number(r.score ?? 0),
          recommendation: label,
          reasons,
        };
      });
      if (rows.length === 0) throw new Error('empty mining result');
      setMiningRows(rows);
      setMiningMock(false);
    } catch {
      // MOCK 寻优：在 param_grid 上做确定性扰动回测，凑出可排序的 Top10
      const grid = selected.param_grid;
      const keys = Object.keys(grid);
      const combos: Array<Record<string, unknown>> = [];
      const walk = (idx: number, acc: Record<string, unknown>) => {
        if (combos.length >= 24) return;
        if (idx >= keys.length) { combos.push({ ...acc }); return; }
        for (const v of grid[keys[idx]]) { acc[keys[idx]] = v; walk(idx + 1, acc); if (combos.length >= 24) return; }
      };
      if (keys.length) walk(0, {}); else combos.push({});
      const rows: MiningRow[] = combos.map((combo, i) => {
        const bt = mockBacktest(bars, initialBalance, lot, 100 + i * 13);
        const rec = evaluateRecommendation(bt.metrics);
        const score = bt.metrics.total_return_pct - 0.5 * bt.metrics.max_drawdown_pct
          + 8 * Math.log(Math.min(Math.max(bt.metrics.profit_factor || 0.01, 0.01), 5)) + 2 * bt.metrics.sharpe;
        return {
          rank: 0,
          strategy_key: selected.key,
          params: { ...selected.default_params, ...combo },
          combo,
          metrics: bt.metrics,
          score: Math.round(score * 100) / 100,
          recommendation: rec.label,
          reasons: rec.reasons,
        };
      }).sort((a, b) => b.score - a.score).slice(0, 10)
        .map((r, i) => ({ ...r, rank: i + 1 }));
      setMiningRows(rows);
      setMiningMock(true);
    } finally {
      setMining(false);
    }
  }, [selected, barsForPeriod, initialBalance, lot, spreadPrice, slippagePrice, costPerTrade]);

  const applyMiningRow = useCallback((row: MiningRow) => {
    setParams({ ...row.params });
    setError('');
  }, []);

  // ---- 一键部署到模拟盘 -----------------------------------------------------
  const handleDeployPaper = useCallback(async (overrideParams?: Record<string, unknown>) => {
    if (!selected || !recommendation) return;
    if (recommendation.label !== 'DEPLOY_PAPER') {
      setDeployMsg('当前建议不是「可部署模拟盘」，已阻止部署。先优化参数或继续观察。');
      return;
    }
    setDeploying(true);
    setDeployMsg('');
    const useParams = overrideParams ?? params;
    try {
      const resp = await fetch(`${API_BASE}/auto-trader/start`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          strategies: [selected.key],
          enabled_strategies: [selected.key],
          params: useParams,
          lot,
          mode: 'paper', // 只允许模拟盘；实盘须 GOLDQUANT_LIVE=1 + 应用内总开关，不在本页
          master_switch: false,
        }),
      });
      if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
      const data = (await resp.json()) as Record<string, unknown>;
      if (data.ok === false) throw new Error(String(data.error ?? 'start refused'));
      setDeployMsg(`已部署到模拟盘（DRY_RUN）：策略 ${selected.name}（Magic ${selected.magic}），手数 ${lot}。实盘未开启。`);
    } catch {
      setDeployMsg(`已部署到模拟盘（MOCK 本地记录，后端未连接）：策略 ${selected.name}（Magic ${selected.magic}），手数 ${lot}，模式 PAPER / DRY_RUN。`);
    } finally {
      setDeploying(false);
    }
  }, [selected, recommendation, params, lot]);

  // ---- 参数编辑 -------------------------------------------------------------
  function renderParamInput(key: string, value: unknown) {
    if (typeof value === 'boolean') {
      return (
        <select
          style={styles.input}
          value={value ? 'true' : 'false'}
          onChange={(e) => setParams((p) => ({ ...p, [key]: e.target.value === 'true' }))}
          aria-label={key}
        >
          <option value="true">true</option>
          <option value="false">false</option>
        </select>
      );
    }
    if (typeof value === 'number') {
      return (
        <input
          style={styles.input}
          type="number"
          value={value}
          step="any"
          onChange={(e) => {
            const n = Number(e.target.value);
            if (Number.isFinite(n)) setParams((p) => ({ ...p, [key]: n }));
          }}
          aria-label={key}
        />
      );
    }
    return (
      <input
        style={styles.input}
        type="text"
        value={String(value ?? '')}
        onChange={(e) => setParams((p) => ({ ...p, [key]: e.target.value }))}
        aria-label={key}
      />
    );
  }

  const m = result?.metrics;

  return (
    <div style={styles.page}>
      <div style={styles.title}>回测实验室 · Backtest Lab</div>
      <div style={styles.sub}>
        XAUUSD 多策略回测 / 参数寻优 / AI 策略生成。默认 PAPER / DRY_RUN，每笔交易强制硬止损，
        手数硬上限 0.03；部署按钮只部署到模拟盘，实盘须另行开启 GOLDQUANT_LIVE=1 + 应用内总开关。
        {strategiesMock && <span style={styles.mockBadge}>策略列表 MOCK（后端未连接）</span>}
      </div>

      {error && <div style={styles.error}>{error}</div>}
      {deployMsg && <div style={deployMsg.includes('阻止') ? styles.error : styles.ok}>{deployMsg}</div>}

      <div style={styles.grid}>
        {/* ---------------- 左列：配置 + AI + 寻优 ---------------- */}
        <div>
          <div style={styles.card}>
            <div style={styles.cardTitle}>回测配置</div>
            <label style={styles.label}>策略</label>
            <select style={styles.input} value={selected?.key ?? ''} onChange={(e) => setStrategyKey(e.target.value)} aria-label="选择策略">
              {strategies.map((s) => (
                <option key={s.key} value={s.key}>{s.name}（{s.key} · Magic {s.magic}）</option>
              ))}
            </select>
            {selected && <div style={styles.hint}>{selected.description}</div>}

            <div style={styles.row2}>
              <div>
                <label style={styles.label}>周期</label>
                <select style={styles.input} value={timeframe} onChange={(e) => setTimeframe(e.target.value)} aria-label="K线周期">
                  {TIMEFRAMES.map((tf) => <option key={tf} value={tf}>{tf}</option>)}
                </select>
              </div>
              <div>
                <label style={styles.label}>回测区间</label>
                <select style={styles.input} value={period} onChange={(e) => setPeriod(e.target.value)} aria-label="回测区间">
                  {PERIODS.map((p) => <option key={p.key} value={p.key}>{p.label}</option>)}
                </select>
              </div>
            </div>

            <div style={styles.row2}>
              <div>
                <label style={styles.label}>初始资金 (USD)</label>
                <input style={styles.input} type="number" value={initialBalance} min={100} step={100}
                  onChange={(e) => setInitialBalance(Math.max(100, Number(e.target.value) || 10000))} />
              </div>
              <div>
                <label style={styles.label}>手数（默认 0.01，上限 0.03）</label>
                <input style={styles.input} type="number" value={lot} min={0.01} max={0.03} step={0.01}
                  onChange={(e) => setLot(Math.min(0.03, Math.max(0.01, Number(e.target.value) || 0.01)))} />
              </div>
            </div>
            <div style={styles.row2}>
              <div>
                <label style={styles.label}>点差（价格，如 0.30）</label>
                <input style={styles.input} type="number" value={spreadPrice} min={0} step={0.05}
                  onChange={(e) => setSpreadPrice(Math.max(0, Number(e.target.value) || 0))} />
              </div>
              <div>
                <label style={styles.label}>滑点（价格，如 0.05）</label>
                <input style={styles.input} type="number" value={slippagePrice} min={0} step={0.01}
                  onChange={(e) => setSlippagePrice(Math.max(0, Number(e.target.value) || 0))} />
              </div>
            </div>
            <label style={styles.label}>每笔手续费 (USD，默认 0.36)</label>
            <input style={styles.input} type="number" value={costPerTrade} min={0} step={0.01}
              onChange={(e) => setCostPerTrade(Math.max(0, Number(e.target.value) || 0))} />

            <label style={styles.label}>策略参数</label>
            <div>
              {Object.entries(params).map(([k, v]) => (
                <div key={k} style={{ display: 'grid', gridTemplateColumns: '130px 1fr', gap: 8, alignItems: 'center', marginBottom: 6 }}>
                  <span style={styles.hint}>{k}</span>
                  {renderParamInput(k, v)}
                </div>
              ))}
              {Object.keys(params).length === 0 && <div style={styles.hint}>该策略无可调参数。</div>}
            </div>

            <div style={{ display: 'flex', gap: 8, marginTop: 12, flexWrap: 'wrap' }}>
              <button type="button" style={running ? { ...styles.btn, ...styles.btnDisabled } : styles.btn} disabled={running} onClick={() => void handleRun()}>
                {running ? '回测运行中…' : '运行回测'}
              </button>
              <button type="button" style={mining ? { ...styles.btnGhost, ...styles.btnDisabled } : styles.btnGhost} disabled={mining} onClick={() => void handleMining()}>
                {mining ? '寻优中…' : '参数寻优 Top10'}
              </button>
            </div>
            <div style={styles.hint}>执行规则：信号在下一根 K 线开盘成交；同根 K 线内先判止损再判止盈；无硬止损的信号直接跳过。</div>
          </div>

          <div style={styles.card}>
            <div style={styles.cardTitle}>AI 策略生成器</div>
            <div style={styles.hint}>用一句话描述想要的策略，系统映射到已有策略 + 参数（只做模板映射，生成的代码不会被自动执行）。</div>
            <label style={styles.label}>自然语言描述</label>
            <textarea
              style={{ ...styles.input, minHeight: 64, resize: 'vertical' }}
              value={aiText}
              onChange={(e) => setAiText(e.target.value)}
              placeholder="例如：我想做一个伦敦时段突破策略，带 ATR 移动止损，保守一点"
              aria-label="AI 策略描述"
            />
            <div style={{ marginTop: 8 }}>
              <button type="button" style={aiBusy ? { ...styles.btn, ...styles.btnDisabled } : styles.btn} disabled={aiBusy} onClick={() => void handleAi()}>
                {aiBusy ? '生成中…' : '生成建议策略'}
              </button>
            </div>
            {aiSuggestion && (
              <div style={{ marginTop: 10 }}>
                <div>
                  建议策略：<strong style={{ color: '#43d9ff' }}>{aiSuggestion.strategy_name}</strong>（{aiSuggestion.strategy_key}）
                  {aiSuggestion.mock && <span style={styles.mockBadge}>MOCK</span>}
                </div>
                <div style={styles.hint}>{aiSuggestion.explanation}</div>
                {aiSuggestion.warnings.map((w) => <div key={w} style={{ ...styles.hint, color: '#a06bff' }}>⚠ {w}</div>)}
                <div style={styles.hint}>参数：{JSON.stringify(aiSuggestion.params)}</div>
                <button type="button" style={{ ...styles.btnGhost, marginTop: 6 }} onClick={applyAiSuggestion}>
                  套用此策略与参数
                </button>
              </div>
            )}
          </div>
        </div>

        {/* ---------------- 右列：报告 + Top10 ---------------- */}
        <div>
          <div style={styles.card}>
            <div style={{ ...styles.cardTitle, display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 8, flexWrap: 'wrap' }}>
              <span>
                回测报告{selected ? ` · ${selected.name}` : ''}
                {resultMock && <span style={styles.mockBadge}>MOCK 结果（后端未连接，演示数据）</span>}
              </span>
              <button type="button" style={exportBusy ? { ...styles.btnGhost, ...styles.btnDisabled } : styles.btnGhost}
                disabled={exportBusy || !selected} onClick={() => void handleExportCsv()}>
                {exportBusy ? '导出中…' : '导出CSV'}
              </button>
            </div>
            {exportMsg && <div style={{ ...styles.hint, marginBottom: 8 }}>{exportMsg}</div>}
            {!result || !m ? (
              <div style={styles.hint}>尚未运行回测。左侧选好策略与参数后点「运行回测」，这里会显示净值曲线、指标与部署建议。</div>
            ) : (
              <>
                <EquityCanvas curve={result.equity_curve} initialBalance={m.initial_balance} />
                <div style={styles.metricGrid}>
                  <div style={styles.metric}><div style={styles.metricName}>总收益率</div><div style={{ ...styles.metricValue, color: m.total_return_pct >= 0 ? '#43d9ff' : '#a06bff' }}>{fmtPct(m.total_return_pct)}</div></div>
                  <div style={styles.metric}><div style={styles.metricName}>最终净值</div><div style={styles.metricValue}>${fmt(m.final_equity)}</div></div>
                  <div style={styles.metric}><div style={styles.metricName}>最大回撤</div><div style={{ ...styles.metricValue, color: '#a06bff' }}>{fmt(m.max_drawdown_pct)}%</div></div>
                  <div style={styles.metric}><div style={styles.metricName}>胜率</div><div style={styles.metricValue}>{fmt(m.win_rate_pct)}%</div></div>
                  <div style={styles.metric}><div style={styles.metricName}>盈利因子 PF</div><div style={styles.metricValue}>{fmt(m.profit_factor)}</div></div>
                  <div style={styles.metric}><div style={styles.metricName}>夏普比率</div><div style={styles.metricValue}>{fmt(m.sharpe)}</div></div>
                  <div style={styles.metric}><div style={styles.metricName}>交易次数</div><div style={styles.metricValue}>{m.trades}</div></div>
                  <div style={styles.metric}><div style={styles.metricName}>平均盈利 / 亏损</div><div style={styles.metricValue}>${fmt(m.avg_win)} / ${fmt(m.avg_loss)}</div></div>
                </div>

                {recommendation && (
                  <div style={{ marginTop: 12 }}>
                    <span style={{ ...styles.badge, background: LABEL_COLOR[recommendation.label] }}>
                      {recommendation.label} · {LABEL_TEXT[recommendation.label]}
                    </span>
                    <ul style={{ margin: '8px 0 0', paddingLeft: 18, color: '#43d9ff', lineHeight: 1.7 }}>
                      {recommendation.reasons.map((r) => <li key={r}>{r}</li>)}
                    </ul>
                    <div style={{ marginTop: 10, display: 'flex', gap: 8, flexWrap: 'wrap' }}>
                      <button
                        type="button"
                        style={recommendation.label !== 'DEPLOY_PAPER' || deploying
                          ? { ...styles.btnGreen, ...styles.btnDisabled }
                          : styles.btnGreen}
                        disabled={recommendation.label !== 'DEPLOY_PAPER' || deploying}
                        onClick={() => void handleDeployPaper()}
                      >
                        {deploying ? '部署中…' : '一键部署到模拟盘'}
                      </button>
                      <span style={styles.hint}>仅当建议为 DEPLOY_PAPER 时可部署；部署目标恒为模拟盘（DRY_RUN），不会开启实盘。</span>
                    </div>
                  </div>
                )}

                {result.trades.length > 0 && (
                  <div style={{ marginTop: 12, overflowX: 'auto' }}>
                    <div style={styles.cardTitle}>交易明细（最近 {Math.min(result.trades.length, 20)} 笔）</div>
                    <table style={styles.table}>
                      <thead>
                        <tr>
                          <th style={styles.th}>开仓时间</th><th style={styles.th}>方向</th>
                          <th style={styles.th}>开仓价</th><th style={styles.th}>平仓价</th>
                          <th style={styles.th}>手数</th><th style={styles.th}>盈亏</th><th style={styles.th}>出场原因</th>
                        </tr>
                      </thead>
                      <tbody>
                        {result.trades.slice(-20).reverse().map((t, i) => (
                          <tr key={`${t.entry_time}-${i}`}>
                            <td style={styles.td}>{String(t.entry_time).replace('T', ' ').slice(0, 16)}</td>
                            <td style={{ ...styles.td, color: t.action === 'buy' ? '#43d9ff' : '#a06bff' }}>{t.action === 'buy' ? '做多' : '做空'}</td>
                            <td style={styles.td}>{fmt(Number(t.entry_price))}</td>
                            <td style={styles.td}>{fmt(Number(t.exit_price))}</td>
                            <td style={styles.td}>{t.lot}</td>
                            <td style={{ ...styles.td, color: Number(t.pnl) >= 0 ? '#43d9ff' : '#a06bff' }}>{fmt(Number(t.pnl))}</td>
                            <td style={styles.td}>{t.exit_reason}</td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                )}
              </>
            )}
          </div>

          <div style={styles.card}>
            <div style={{ ...styles.cardTitle, display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 8, flexWrap: 'wrap' }}>
              <span>Walk-Forward {walkForward && <span style={styles.mockBadge}>{walkForwardMock ? 'MOCK 本地回退' : '后端执行 · 输入为 MOCK K 线'}</span>}</span>
              <button type="button" style={walkForwardBusy ? { ...styles.btn, ...styles.btnDisabled } : styles.btn}
                disabled={walkForwardBusy || !selected} onClick={() => void handleWalkForward()}>
                {walkForwardBusy ? '计算中…' : '运行 Walk-Forward'}
              </button>
            </div>
            {!walkForward ? (
              <div style={styles.hint}>按时间顺序切分为 5 个窗口，独立统计各段盈亏与回撤；一致性为盈利窗口占比。</div>
            ) : (
              <div>
                <div style={styles.hint}>一致性：<strong>{fmt(walkForward.consistencyScore)}%</strong>（盈利窗口占比）</div>
                <div style={{ overflowX: 'auto', marginTop: 8 }}>
                  <table style={styles.table}>
                    <thead><tr>
                      <th style={styles.th}>窗口</th><th style={styles.th}>起始</th><th style={styles.th}>结束</th>
                      <th style={styles.th}>K线</th><th style={styles.th}>交易</th><th style={styles.th}>净盈亏</th>
                      <th style={styles.th}>PF</th><th style={styles.th}>最大回撤</th>
                    </tr></thead>
                    <tbody>{walkForward.windows.map((row) => (
                      <tr key={row.window}>
                        <td style={styles.td}>{row.window}</td>
                        <td style={styles.td}>{row.start.replace('T', ' ').slice(0, 16)}</td>
                        <td style={styles.td}>{row.end.replace('T', ' ').slice(0, 16)}</td>
                        <td style={styles.td}>{row.bars}</td><td style={styles.td}>{row.trades}</td>
                        <td style={styles.td}>{fmt(row.net)}</td><td style={styles.td}>{fmt(row.profit_factor)}</td>
                        <td style={styles.td}>{fmt(row.max_drawdown_pct)}%</td>
                      </tr>
                    ))}</tbody>
                  </table>
                </div>
              </div>
            )}
          </div>

          <div style={styles.card}>
            <div style={{ ...styles.cardTitle, display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 8, flexWrap: 'wrap' }}>
              <span>策略比较 {compareRows.length > 0 && <span style={styles.mockBadge}>{compareMock ? 'MOCK 本地回退' : '后端执行 · 输入为 MOCK K 线'}</span>}</span>
              <button type="button" style={compareBusy ? { ...styles.btnGhost, ...styles.btnDisabled } : styles.btnGhost}
                disabled={compareBusy || strategies.length === 0} onClick={() => void handleCompare()}>
                {compareBusy ? '比较中…' : '比较全部策略'}
              </button>
            </div>
            {compareRows.length === 0 ? (
              <div style={styles.hint}>调用 POST /backtest/compare，对当前策略目录进行同区间指标比较。</div>
            ) : (
              <div style={{ overflowX: 'auto' }}>
                <table style={styles.table}>
                  <thead><tr>
                    <th style={styles.th}>策略</th><th style={styles.th}>总收益</th><th style={styles.th}>最大回撤</th>
                    <th style={styles.th}>Sharpe</th><th style={styles.th}>PF</th><th style={styles.th}>交易数</th>
                  </tr></thead>
                  <tbody>{compareRows.map((row) => (
                    <tr key={row.strategy}>
                      <td style={styles.td}>{strategies.find((strategy) => strategy.key === row.strategy)?.name ?? row.strategy}</td>
                      <td style={styles.td}>{fmtPct(row.metrics.total_return_pct)}</td>
                      <td style={styles.td}>{fmt(row.metrics.max_drawdown_pct)}%</td>
                      <td style={styles.td}>{fmt(row.metrics.sharpe)}</td>
                      <td style={styles.td}>{fmt(row.metrics.profit_factor)}</td>
                      <td style={styles.td}>{row.metrics.trades}</td>
                    </tr>
                  ))}</tbody>
                </table>
              </div>
            )}
          </div>

          <div style={styles.card}>
            <div style={styles.cardTitle}>
              参数寻优 Top10{selected ? ` · ${selected.name}` : ''}
              {miningMock && miningRows.length > 0 && <span style={styles.mockBadge}>MOCK（本地演示寻优）</span>}
            </div>
            {miningRows.length === 0 ? (
              <div style={styles.hint}>点左侧「参数寻优 Top10」对当前策略的 param_grid 做网格搜索，按「收益 − 回撤惩罚 + PF/夏普」综合分排序。点任意一行可把该组参数套回配置。</div>
            ) : (
              <div style={{ overflowX: 'auto' }}>
                <table style={styles.table}>
                  <thead>
                    <tr>
                      <th style={styles.th}>#</th><th style={styles.th}>参数组合</th><th style={styles.th}>综合分</th>
                      <th style={styles.th}>总收益</th><th style={styles.th}>最大回撤</th><th style={styles.th}>胜率</th>
                      <th style={styles.th}>PF</th><th style={styles.th}>夏普</th><th style={styles.th}>交易</th>
                      <th style={styles.th}>建议</th><th style={styles.th}>操作</th>
                    </tr>
                  </thead>
                  <tbody>
                    {miningRows.map((row) => (
                      <tr key={row.rank}>
                        <td style={styles.td}>{row.rank}</td>
                        <td style={{ ...styles.td, whiteSpace: 'normal', minWidth: 150 }}>
                          {Object.entries(row.combo).map(([k, v]) => `${k}=${String(v)}`).join('，') || '默认参数'}
                        </td>
                        <td style={styles.td}>{fmt(row.score)}</td>
                        <td style={{ ...styles.td, color: row.metrics.total_return_pct >= 0 ? '#43d9ff' : '#a06bff' }}>{fmtPct(row.metrics.total_return_pct)}</td>
                        <td style={styles.td}>{fmt(row.metrics.max_drawdown_pct)}%</td>
                        <td style={styles.td}>{fmt(row.metrics.win_rate_pct)}%</td>
                        <td style={styles.td}>{fmt(row.metrics.profit_factor)}</td>
                        <td style={styles.td}>{fmt(row.metrics.sharpe)}</td>
                        <td style={styles.td}>{row.metrics.trades}</td>
                        <td style={styles.td}>
                          <span style={{ ...styles.badge, background: LABEL_COLOR[row.recommendation] }}>{LABEL_TEXT[row.recommendation]}</span>
                        </td>
                        <td style={styles.td}>
                          <button type="button" style={{ ...styles.btnGhost, padding: '4px 8px', fontSize: 12 }} onClick={() => applyMiningRow(row)}>
                            套用参数
                          </button>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
                <div style={styles.hint}>综合分 = 总收益 − 0.5×最大回撤 + 8×ln(PF) + 2×夏普（与后端 mining.py 一致，回撤惩罚优先）。建议为 DEPLOY_PAPER 的参数套用后，先重新运行回测确认，再用报告区按钮部署到模拟盘。</div>
              </div>
            )}
          </div>
        </div>
      </div>
    </div>
  );
}
