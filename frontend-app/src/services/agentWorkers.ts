/** Autonomous crew client. Workers produce advice; execution stays behind trading-mode gates.
 * Contract: GET /agent-workers, GET /agent-workers/activity, GET /agent-workers/outbox,
 * POST /agent-workers/run with { key?: string } (omitted key runs the crew).
 * Reads may fall back to labelled fixtures. Failed real mutations NEVER become mock successes.
 */
import { API_BASE, dataSourceOf, type DataSource } from './api';
import { MOCK_AGENTS } from './agents';

export type WorkerStatus = 'working' | 'idle' | 'abstain';
export interface AgentWorker {
  key: string;
  name: string;
  job: string;
  trigger: string;
  status: WorkerStatus;
  last_run: string | null;
  last_result: string | null;
}
export interface WorkerActivity {
  id: string;
  worker_key: string;
  worker_name: string;
  timestamp: string;
  message: string;
  level: 'info' | 'success' | 'warning';
}
export interface WorkerProposal {
  id: string;
  worker_key: string;
  worker_name: string;
  created_at: string;
  title: string;
  summary: string;
  status: 'pending' | 'approved' | 'rejected';
  gates: string[];
}
export interface WorkersResult { source: DataSource; workers: AgentWorker[] }
export interface ActivityResult { source: DataSource; activity: WorkerActivity[] }
export interface OutboxResult { source: DataSource; outbox: WorkerProposal[] }
export interface RunWorkerResult {
  source: DataSource;
  ok: boolean;
  message: string;
}
export const WORKER_STATUS_LABELS: Record<WorkerStatus, string> = {
  working: '工作中', idle: '待命', abstain: '弃权',
};

const timestamp = Date.now();
const ago = (seconds: number) => new Date(timestamp - seconds * 1000).toISOString();
const outputs: Record<string, string> = {
  analyst: 'XAUUSD 多周期方向分歧，等待收线确认',
  strategist: '入场盈亏比不足，暂不提议开仓',
  news_officer: '事件窗口扫描完成，继续关注高影响公告',
  macro_economist: '美元与实际利率路径已整理为会前简报',
  structure_analyst: 'H1 结构区间已标记，等待突破确认',
  sentiment_analyst: '多空情绪接近中性，拥挤度未触发阈值',
  volatility_analyst: 'ATR 状态已更新，建议保留硬止损缓冲',
  liquidity_analyst: '伦敦与纽约重叠时段列入重点观察',
  risk_officer: 'AI 供应商未配置，本轮弃权；硬风控仍生效',
  executor: '执行条件预检待信号；未发送订单',
  commander: '已汇总议会意见，当前保持观望',
  data_qa: '数据正常',
  position_manager: '1号单建议保本',
  correlation_analyst: 'AI 供应商未配置，未生成相关性判断',
  review_learner: '最近成交复盘已归档：减少震荡区追单',
  strategy_miner: 'EMA 10/100 观察级',
  strategy_manager: '策略成绩单已更新，1 项衰减建议待审阅',
  strategy_hunter: '2 个候选待回测',
};
const triggers: Record<string, string> = {
  news_officer: '每 5 分钟', macro_economist: '每小时',
  risk_officer: '提案进入时', executor: '裁决通过时', commander: '议会结束时',
  data_qa: '新 K 线闭合', position_manager: '持仓变动时',
  correlation_analyst: '仓位变化时', review_learner: '成交结束时',
  strategy_miner: '每日收盘后', strategy_manager: '每日 / 成交后', strategy_hunter: '每日定时',
};
let mockWorkers: AgentWorker[] = [
  ...MOCK_AGENTS.map((agent, index): AgentWorker => ({
    key: agent.role, name: agent.name_cn, job: agent.duty || agent.role,
    trigger: triggers[agent.role] || '新 K 线闭合',
    status: !agent.available ? 'abstain' : index === 0 || agent.role === 'data_qa' ? 'working' : 'idle',
    last_run: ago((index + 1) * 23), last_result: outputs[agent.role],
  })),
  { key: 'strategy_manager', name: '策略总管', job: '管理策略成绩单、衰减与生命周期建议',
    trigger: triggers.strategy_manager, status: 'idle', last_run: ago(90), last_result: outputs.strategy_manager },
  { key: 'strategy_hunter', name: '策略猎手', job: '发现公开授权策略，归档规则并排队自家回测',
    trigger: triggers.strategy_hunter, status: 'working', last_run: ago(42), last_result: outputs.strategy_hunter },
];
const activityKeys = ['data_qa', 'position_manager', 'strategy_miner', 'strategy_hunter', 'strategy_manager', 'commander'];
let mockActivity: WorkerActivity[] = activityKeys.map((key, index) => ({
  id: `mock-activity-${index}`, worker_key: key,
  worker_name: mockWorkers.find(worker => worker.key === key)!.name,
  timestamp: ago(index * 31 + 8), message: outputs[key],
  level: index === 1 || index === 2 ? 'warning' : 'success',
}));
const mockOutbox: WorkerProposal[] = [
  { id: 'mock-proposal-breakeven', worker_key: 'position_manager', worker_name: '持仓管理',
    created_at: ago(39), title: '1号单保本建议', summary: '建议将保护位移至成本附近；等待持仓核验与风控复查。',
    status: 'pending', gates: ['交易模式闸门', '半自动模式需人工确认', '硬止损 / 点差 / 手数 / 日亏损限制'] },
  { id: 'mock-proposal-ema', worker_key: 'strategy_miner', worker_name: '策略挖掘',
    created_at: ago(70), title: 'EMA 10/100 纳入观察', summary: '观察级组合，等待自家数据回测与用户决定；未启用或注册策略。',
    status: 'pending', gates: ['自家回测验证', '用户批准策略生命周期变更', '交易模式与硬风控'] },
  { id: 'mock-proposal-hunter', worker_key: 'strategy_hunter', worker_name: '策略猎手',
    created_at: ago(101), title: '2 个公开候选排队回测', summary: '仅为演示候选；实际采用须核验出处、授权并完成独立回测。',
    status: 'pending', gates: ['公开来源与授权核验', '独立回测 / 参数验证', '用户采用决定'] },
];
const clone = <T,>(value: T): T => JSON.parse(JSON.stringify(value)) as T;
const record = (value: unknown): value is Record<string, unknown> =>
  value !== null && typeof value === 'object' && !Array.isArray(value);
const nullableString = (value: unknown) => value === null || typeof value === 'string';
function isWorker(value: unknown): value is AgentWorker {
  return record(value) && ['key', 'name', 'job', 'trigger'].every(key => typeof value[key] === 'string')
    && ['working', 'idle', 'abstain'].includes(String(value.status))
    && nullableString(value.last_run) && nullableString(value.last_result);
}
function isActivity(value: unknown): value is WorkerActivity {
  return record(value) && ['id', 'worker_key', 'worker_name', 'timestamp', 'message'].every(key => typeof value[key] === 'string')
    && ['info', 'success', 'warning'].includes(String(value.level));
}
function isProposal(value: unknown): value is WorkerProposal {
  return record(value) && ['id', 'worker_key', 'worker_name', 'created_at', 'title', 'summary'].every(key => typeof value[key] === 'string')
    && ['pending', 'approved', 'rejected'].includes(String(value.status))
    && Array.isArray(value.gates) && value.gates.every(gate => typeof gate === 'string');
}
class BackendRefusal extends Error {}
async function request(path: string, body?: { key?: string }): Promise<unknown> {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), 10000);
  try {
    const response = await fetch(`${API_BASE}/agent-workers${path}`, {
      method: body === undefined ? 'GET' : 'POST', signal: controller.signal,
      ...(body === undefined ? {} : { headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) }),
    });
    if (!response.ok) {
      if (response.status === 404 || response.status >= 500) throw new Error(`HTTP ${response.status}`);
      throw new BackendRefusal(`请求被拒绝（HTTP ${response.status}）`);
    }
    const payload: unknown = await response.json();
    if (record(payload) && payload.ok === false) {
      throw new BackendRefusal(String(payload.message || payload.reason || payload.error || '后端拒绝请求'));
    }
    return payload;
  } finally { clearTimeout(timer); }
}
async function readList<T>(path: string, key: string, guard: (item: unknown) => item is T,
  fixtures: T[], source?: DataSource): Promise<{ source: DataSource; items: T[] }> {
  if (source === 'MOCK') return { source: 'MOCK', items: clone(fixtures) };
  try {
    const payload = await request(path);
    const items: unknown = record(payload) ? payload[key] : payload;
    if (!Array.isArray(items) || !items.every(guard)) throw new Error('worker 接口数据格式不匹配');
    const mock = dataSourceOf(payload) === 'MOCK' || items.some(item => dataSourceOf(item) === 'MOCK');
    return { source: mock ? 'MOCK' : 'api', items };
  } catch (error) {
    if (error instanceof BackendRefusal) throw error;
    return { source: 'MOCK', items: clone(fixtures) };
  }
}
export async function fetchWorkers(source?: DataSource): Promise<WorkersResult> {
  const result = await readList('', 'workers', isWorker, mockWorkers, source);
  return { source: result.source, workers: result.items };
}
export async function fetchActivity(source?: DataSource): Promise<ActivityResult> {
  const result = await readList('/activity', 'activity', isActivity, mockActivity, source);
  return { source: result.source, activity: result.items.sort((a, b) => b.timestamp.localeCompare(a.timestamp)) };
}
export async function fetchOutbox(source?: DataSource): Promise<OutboxResult> {
  const result = await readList('/outbox', 'outbox', isProposal, mockOutbox, source);
  return { source: result.source, outbox: result.items.sort((a, b) => b.created_at.localeCompare(a.created_at)) };
}
export async function runWorker(key?: string, source: DataSource = 'api'): Promise<RunWorkerResult> {
  if (source === 'MOCK') {
    if (key && !mockWorkers.some(worker => worker.key === key)) {
      return { source: 'MOCK', ok: false, message: 'MOCK：未知 worker，未触发任何任务。' };
    }
    const now = new Date().toISOString();
    mockWorkers = mockWorkers.map(worker => {
      if (key && worker.key !== key) return worker;
      const message = worker.status === 'abstain' ? worker.last_result || '供应商不可用，本轮弃权'
        : outputs[worker.key] || '本地演示任务完成';
      mockActivity.unshift({ id: `mock-run-${++mockSequence}`, worker_key: worker.key,
        worker_name: worker.name, timestamp: now, message: `MOCK · ${message}`,
        level: worker.status === 'abstain' ? 'warning' : 'success' });
      return { ...worker, status: worker.status === 'abstain' ? 'abstain' : 'idle', last_run: now, last_result: message };
    });
    mockActivity = mockActivity.slice(0, 100);
    return { source: 'MOCK', ok: true, message: 'MOCK：仅更新本地演示流水，未调用真实 worker、未执行交易。' };
  }
  try {
    const payload = await request('/run', key ? { key } : {});
    if (!record(payload) || typeof payload.ok !== 'boolean') throw new Error('后端未返回有效的运行确认');
    const resultSource = dataSourceOf(payload);
    return { source: resultSource, ok: payload.ok,
      message: resultSource === 'MOCK' ? `MOCK：${String(payload.message || '后端演示响应，未确认真实任务执行')}`
        : String(payload.message || '后端已接受运行请求，进度请查看活动流水。') };
  } catch (error) {
    return { source: 'api', ok: false,
      message: `运行未确认：${error instanceof Error ? error.message : String(error)}。请刷新流水核查，勿重复提交。` };
  }
}
let mockSequence = 0;
