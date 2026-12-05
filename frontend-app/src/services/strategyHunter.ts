/** Strategy-hunter research client. MOCK operations only change local demo data. */
import { API_BASE, type DataSource } from './api';

export type CandidateStage = 'discovered' | 'specced' | 'pending_code' | 'backtested' | 'optimized' | 'recommended' | 'adopted' | 'rejected';
export const STAGE_LABELS: Record<CandidateStage, string> = {
  discovered: '发现', specced: '规格', pending_code: '待编写', backtested: '已回测',
  optimized: '已优化', recommended: '建议', adopted: '已采用', rejected: '已淘汰',
};
export const STAGES = Object.keys(STAGE_LABELS) as CandidateStage[];
export type SourceType = 'pine' | 'github' | 'article' | 'paste' | 'paid_public';
export const SOURCE_LABELS: Record<SourceType, string> = {
  pine: '开源 Pine', github: 'GitHub', article: '公开文章', paste: '原文粘贴', paid_public: '付费产品·公开介绍',
};
export type Rule = string | string[] | null;
export interface StrategySpec {
  name: string | null;
  market: string | null;
  timeframe: string | null;
  indicators: (string | Record<string, unknown>)[];
  entry_long: Rule;
  entry_short: Rule;
  exit_rules: Rule;
  stop_loss: Rule;
  take_profit: Rule;
  filters: Rule;
  undefined_terms: string[];
}
export interface HunterMetrics {
  profit_factor: number | 'inf';
  max_drawdown_pct: number;
  trades: number;
  sharpe?: number;
  total_return_pct?: number;
}
export interface HunterRecommendation {
  verdict: 'adopt_candidate' | 'observe' | 'reject';
  reasons: string[];
  metrics?: HunterMetrics;
  backtest_ref?: string;
  created_at?: string;
}
export interface Candidate {
  id: string;
  title: string;
  source_url: string;
  source_type: SourceType;
  license_note: string;
  raw_excerpt: string;
  stage: CandidateStage;
  spec: StrategySpec | null;
  backtest_ref: string | null;
  backtest_metrics: HunterMetrics | null;
  optimization_ref: string | null;
  optimization_metrics?: HunterMetrics | null;
  recommendation: HunterRecommendation | null;
  notes?: string | string[];
  created_at?: string;
  source?: DataSource;
}
export interface AddCandidateInput {
  title: string;
  source_url: string;
  source_type: SourceType;
  license_note: string;
  raw_text: string;
}
export interface HunterResult {
  ok: boolean;
  source: DataSource;
  message?: string;
  error?: string;
  reason?: string;
}
export interface CandidatesResult extends HunterResult { candidates: Candidate[] }
export interface CandidateResult extends HunterResult { candidate?: Candidate }
export interface FetchSourceResult extends HunterResult {
  url?: string;
  source_url?: string;
  raw_text?: string;
  bytes?: number;
  content_type?: string;
}

const demoSpec: StrategySpec = {
  name: '[MOCK] EMA + ATR 趋势', market: 'XAUUSD', timeframe: 'M15',
  indicators: ['EMA(20)', 'EMA(50)', 'ATR(14)'],
  entry_long: 'EMA20 上穿 EMA50，且趋势强劲', entry_short: 'EMA20 下穿 EMA50',
  exit_rules: ['反向交叉离场'], stop_loss: '2 × ATR', take_profit: null,
  filters: ['趋势强劲'], undefined_terms: ['趋势强劲'],
};
function demoCandidate(id: string, title: string, source_type: SourceType, source_url: string, license_note: string): Candidate {
  return { id, title, source_type, source_url, license_note, stage: 'discovered',
    raw_excerpt: '[MOCK] 演示原文，非链接内容抓取结果。', spec: null, backtest_ref: null,
    backtest_metrics: null, optimization_ref: null, optimization_metrics: null, recommendation: null, source: 'MOCK' };
}
// These are illustrative fixtures, not assertions about the linked sources' rules or performance.
let mockCandidates: Candidate[] = [
  { ...demoCandidate('mock-pine', '[MOCK] 开源 Pine 趋势候选', 'pine', 'https://www.tradingview.com/scripts/',
    '[MOCK] 开源 Pine 示例；实际复用前须核对脚本作者授权与署名要求。'), stage: 'specced', spec: demoSpec },
  { ...demoCandidate('mock-bollinger', '[MOCK] GitHub 布林回归', 'github', 'https://github.com/topics/bollinger-bands',
    '[MOCK] GitHub 公开仓库示例；公开不代表授权，须逐仓核验 LICENSE。'), stage: 'backtested',
    spec: { ...demoSpec, name: '[MOCK] 布林回归', indicators: ['Bollinger(20, 2)'], entry_long: '收盘价低于下轨',
      entry_short: '收盘价高于上轨', exit_rules: '回到中轨', filters: [], undefined_terms: [], stop_loss: '2 × ATR(14)' },
    backtest_ref: 'MOCK-own-data/bollinger-demo', backtest_metrics: { profit_factor: 0.82, max_drawdown_pct: 31, trades: 48, total_return_pct: -8.4, sharpe: -0.3 } },
  demoCandidate('mock-article', '[MOCK] 公开文章突破思路', 'article', 'https://www.investopedia.com/terms/b/breakout.asp',
    '[MOCK] 公开文章仅供提取思路、独立实现；保留出处，不复制受保护正文或代码。'),
];
const copy = <T,>(value: T): T => JSON.parse(JSON.stringify(value)) as T;
class BackendRefusal extends Error {}
async function request<T extends HunterResult>(path: string, body?: unknown): Promise<T> {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), 15000);
  try {
    const response = await fetch(`${API_BASE}/strategy-hunter${path}`, {
      method: body === undefined ? 'GET' : 'POST', headers: { 'Content-Type': 'application/json' },
      body: body === undefined ? undefined : JSON.stringify(body), signal: controller.signal,
    });
    const payload = await response.json() as T;
    if (!response.ok || payload.ok === false) {
      throw new BackendRefusal(payload.reason || payload.error || `HTTP ${response.status}`);
    }
    if (payload.ok !== true) throw new Error('Invalid strategy-hunter response');
    return { ...payload, source: 'api' };
  } finally { clearTimeout(timer); }
}
function fallback(error: unknown): void {
  if (error instanceof BackendRefusal) throw error;
  console.warn('[strategyHunter] Backend unavailable; MOCK preview only.', error);
}
export async function listCandidates(stage?: CandidateStage): Promise<CandidatesResult> {
  try {
    const result = await request<CandidatesResult>(`/candidates${stage ? `?stage=${stage}` : ''}`);
    return { ...result, candidates: result.candidates.map(c => ({ ...c, source: result.source })) };
  } catch (error) {
    fallback(error);
    return { ok: true, source: 'MOCK', candidates: copy(mockCandidates.filter(c => !stage || c.stage === stage)), message: 'MOCK 演示数据，未连接后端。' };
  }
}
export async function addCandidate(input: AddCandidateInput, mode: DataSource = 'api'): Promise<CandidateResult> {
  if (!input.title.trim() || !input.license_note.trim() || (!input.source_url.trim() && !input.raw_text.trim())) {
    throw new Error('请填写标题、授权说明，以及来源链接或原文。');
  }
  if (mode === 'api') {
    const result = await request<CandidateResult>('/candidates', input);
    return { ...result, candidate: result.candidate && { ...result.candidate, source: 'api' } };
  }
  const candidate = { ...demoCandidate(`mock-${crypto.randomUUID()}`, input.title, input.source_type, input.source_url, input.license_note), raw_excerpt: input.raw_text };
  mockCandidates = [...mockCandidates, candidate];
  return { ok: true, source: 'MOCK', candidate: copy(candidate), message: 'MOCK：仅添加到本地演示，未写入后端、未核验来源授权。' };
}
export async function fetchFromUrl(url: string, mode: DataSource = 'api'): Promise<FetchSourceResult> {
  if (!/^https?:\/\//i.test(url)) throw new Error('来源链接必须使用 HTTP 或 HTTPS。');
  if (mode === 'MOCK') return { ok: false, source: 'MOCK', message: 'MOCK：无法抓取网页，请自行粘贴有权使用的公开原文。' };
  return request<FetchSourceResult>('/fetch', { url });
}
async function mutate(id: string, action: string, mode: DataSource, update: (c: Candidate) => void, body = {}): Promise<CandidateResult> {
  if (mode === 'api') {
    // Never turn a rejected/uncertain real write into a successful demo write.
    const result = await request<CandidateResult>(`/${encodeURIComponent(id)}/${action}`, body);
    return { ...result, candidate: result.candidate && { ...result.candidate, source: 'api' } };
  }
  const original = mockCandidates.find(c => c.id === id);
  if (!original) throw new Error('MOCK 候选不存在，请刷新。');
  const candidate = copy(original);
  if (candidate.stage === 'adopted' || candidate.stage === 'rejected') throw new Error('候选已关闭。');
  update(candidate);
  mockCandidates = mockCandidates.map(c => c.id === id ? candidate : c);
  return { ok: true, source: 'MOCK', candidate: copy(candidate), message: 'MOCK：仅本地演示；未写入后端、未执行编写/回测/优化。' };
}
export function extractSpec(id: string, mode: DataSource = 'api'): Promise<CandidateResult> {
  return mutate(id, 'extract-spec', mode, c => {
    if (c.stage !== 'discovered') throw new Error('仅发现阶段可提取规格。');
    c.spec = { name: c.title, market: null, timeframe: null, indicators: [], entry_long: null,
      entry_short: null, exit_rules: null, stop_loss: null, take_profit: null, filters: [],
      undefined_terms: c.raw_excerpt ? [c.raw_excerpt] : ['未提供原文，待用户补充'] };
    c.stage = 'specced';
  });
}
export function queueIntake(id: string, mode: DataSource = 'api'): Promise<CandidateResult> {
  return mutate(id, 'queue-intake', mode, c => {
    if (c.stage !== 'specced' || !c.spec) throw new Error('需要先提取规格。');
    c.stage = 'pending_code';
  });
}
function validateMetrics(metrics: HunterMetrics): void {
  if (!(metrics.profit_factor === 'inf' || (Number.isFinite(metrics.profit_factor) && metrics.profit_factor >= 0)) ||
    !Number.isFinite(metrics.max_drawdown_pct) || metrics.max_drawdown_pct < 0 || metrics.max_drawdown_pct > 100 ||
    !Number.isInteger(metrics.trades) || metrics.trades < 0 ||
    (metrics.sharpe !== undefined && !Number.isFinite(metrics.sharpe)) ||
    (metrics.total_return_pct !== undefined && !Number.isFinite(metrics.total_return_pct))) throw new Error('回测指标无效。');
}
export function recordBacktest(id: string, backtest_ref: string, metrics: HunterMetrics, mode: DataSource = 'api'): Promise<CandidateResult> {
  validateMetrics(metrics);
  if (!backtest_ref.trim()) throw new Error('必须填写自家回测报告引用。');
  return mutate(id, 'record-backtest', mode, c => {
    c.backtest_ref = backtest_ref; c.backtest_metrics = copy(metrics); c.stage = 'backtested';
    c.optimization_ref = null; c.optimization_metrics = null; c.recommendation = null;
  }, { backtest_ref, metrics });
}
export function recordOptimization(id: string, optimization_ref: string, metrics: HunterMetrics, mode: DataSource = 'api'): Promise<CandidateResult> {
  validateMetrics(metrics);
  if (!optimization_ref.trim()) throw new Error('必须填写优化报告引用。');
  return mutate(id, 'record-optimization', mode, c => {
    if (!c.backtest_ref || !c.backtest_metrics) throw new Error('需要先记录自家回测。');
    c.optimization_ref = optimization_ref; c.optimization_metrics = copy(metrics); c.stage = 'optimized'; c.recommendation = null;
  }, { optimization_ref, metrics });
}
export function recommend(id: string, mode: DataSource = 'api'): Promise<CandidateResult> {
  return mutate(id, 'recommend', mode, c => {
    const m = c.backtest_metrics;
    if (!m || !c.backtest_ref) throw new Error('必须先记录自家回测，原文收益不作依据。');
    const pf = m.profit_factor === 'inf' ? Infinity : m.profit_factor;
    const strong = pf >= 1.3 && m.max_drawdown_pct <= 15 && m.trades >= 30 && (m.sharpe === undefined || m.sharpe >= 0.8) && (m.total_return_pct === undefined || m.total_return_pct > 0);
    const observe = pf >= 1.1 && m.max_drawdown_pct <= 25 && m.trades >= 15 && (m.sharpe === undefined || m.sharpe >= 0) && (m.total_return_pct === undefined || m.total_return_pct > 0);
    c.recommendation = { verdict: strong ? 'adopt_candidate' : observe ? 'observe' : 'reject',
      reasons: [`[MOCK] 自家演示回测 PF=${m.profit_factor}、回撤=${m.max_drawdown_pct}%、${m.trades} 笔。`,
        strong ? '达到采用候选线，最终由用户拍板。' : observe ? '达到观察线，继续验证。' : '至少一项未达到观察线，建议淘汰。'], metrics: copy(m), backtest_ref: c.backtest_ref };
    c.stage = 'recommended';
  });
}
