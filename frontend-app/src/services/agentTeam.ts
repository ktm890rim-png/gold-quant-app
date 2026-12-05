/** Colleague console contract (relative to API_BASE).
 * GET /agent-team/{profiles,messages,tasks,memory,routines,permissions}
 * returns { items: T[], source?: 'api'|'MOCK', mock?: boolean }.
 * POST /tasks {agent_id,text}; POST /messages {from,to,kind,text};
 * PATCH /routines/:id {enabled}; POST /permissions/:id/decision {decision}.
 * Writes require {ok:true}; never retry a write or pretend offline success.
 * A snapshot uses one provenance: any unavailable resource selects labelled MOCK.
 */
import { API_BASE, dataSourceOf, type DataSource } from './api';

export type ColleagueStatus = 'working' | 'idle' | 'awaiting_approval';
export type MessageKind = 'report' | 'handoff' | 'question' | 'alert';
export type TaskState = 'queued' | 'working' | 'awaiting_approval' | 'done' | 'blocked';
export interface Colleague { id: string; name: string; role: string; persona: string; status: ColleagueStatus }
export interface TeamMessage {
  id: string; from: string; to: string; kind: MessageKind; text: string; created_at: string;
  acceptance?: 'pending' | 'accepted' | 'declined';
}
export interface TeamTask { id: string; agent_id: string; text: string; state: TaskState }
export interface TeamMemory { id: string; agent_id: string; kind: 'note' | 'learning'; text: string }
export interface TeamRoutine { id: string; agent_id: string; title: string; schedule: string; enabled: boolean }
export interface TeamPermission {
  id: string; agent_id: string; rule: string; flags: string[];
  status: 'rule' | 'pending' | 'approved' | 'rejected';
}
export interface TeamResult<T> { items: T[]; source: DataSource; reason?: string }
export interface TeamSnapshot {
  profiles: Colleague[]; messages: TeamMessage[]; tasks: TeamTask[]; memory: TeamMemory[];
  routines: TeamRoutine[]; permissions: TeamPermission[]; source: DataSource; reason?: string;
}
export interface TeamActionResult { ok: boolean; source: DataSource; message: string }
export const COLLEAGUE_STATUS: Record<ColleagueStatus, string> = {
  working: '工作中', idle: '待命', awaiting_approval: '等批复',
};
export const TASK_STATUS: Record<TaskState, string> = {
  queued: '待处理', working: '进行中', awaiting_approval: '待批复', done: '已完成', blocked: '已拦截',
};

const roster: [string, string, string, string][] = [
  ['sentinel', '望川', '行情哨兵', '盯紧每根收线，先报事实，再说判断。'],
  ['risk', '守衡', '风控官', '宁可错过，也不让没有硬止损的订单过关。'],
  ['manager', '知序', '策略总管', '用成绩单说话，把合适的工作交给合适的人。'],
  ['hunter', '寻锋', '策略猎手', '追根溯源，公开策略必须经过自家回测。'],
  ['analyst', '观澜', '趋势分析师', '先看大周期，再讨论眼前的波动。'],
  ['strategist', '弈辰', '策略师', '把直觉写成可以验证的规则。'],
  ['news', '闻笛', '新闻官', '大事发生前先敲钟，事件窗口不抢跑。'],
  ['macro', '远山', '宏观研究员', '从利率与美元寻找黄金的长线坐标。'],
  ['structure', '见微', '结构研究员', '耐心等待结构确认，不追影线。'],
  ['sentiment', '听潮', '情绪观察员', '越是热闹，越要观察拥挤的方向。'],
  ['volatility', '量衡', '波动率研究员', '用波动校准尺度，不用情绪放大风险。'],
  ['liquidity', '流光', '流动性观察员', '时段和深度，比漂亮的价格更重要。'],
  ['quality', '明鉴', '数据质检员', '一处异常也要留下证据。'],
  ['positions', '持安', '持仓管理员', '开仓只是开始，退出也要有章法。'],
  ['portfolio', '合璧', '组合研究员', '别让看似分散的仓位押同一个方向。'],
  ['review', '拾忆', '复盘学习官', '记住失误，保留证据，不用一次盈利证明自己。'],
  ['executor', '行简', '执行官', '只执行已放行的指令，每一步都可追踪。'],
  ['commander', '统筹', '总指挥', '让不同意见被听见，让最后的决定有依据。'],
];

export function createMockTeam(reason = '演示数据，不代表真实同事活动'): TeamSnapshot {
  const profiles = roster.map(([id, name, role, persona], i): Colleague => ({
    id, name, role, persona, status: i === 3 ? 'awaiting_approval' : i % 3 === 0 ? 'idle' : 'working',
  }));
  const messages: TeamMessage[] = [
    { id: 'm1', from: 'sentinel', to: 'team', kind: 'report', text: '【演示】黄金 M5 收线回到区间上沿，波动放大；等待结构确认，不追价。', created_at: '2026-12-05T09:30:00Z' },
    { id: 'm2', from: 'risk', to: 'executor', kind: 'alert', text: '【演示】已拦下一单：缺少硬止损。请补齐风控参数后重新提交审核。', created_at: '2026-12-05T09:31:00Z' },
    { id: 'm3', from: 'manager', to: 'hunter', kind: 'handoff', text: '【演示】请研究公开来源的伦敦时段突破规则，标注出处，先回测，再给采用建议。', created_at: '2026-12-05T09:32:00Z', acceptance: 'accepted' },
    { id: 'm4', from: 'hunter', to: 'manager', kind: 'question', text: '【演示】已整理候选规则。是否允许启动参数寻优？等你批复后再继续。', created_at: '2026-12-05T09:33:00Z' },
    { id: 'm5', from: 'commander', to: 'review', kind: 'handoff', text: '【演示】请归档本轮拦截原因，加入下次执行检查清单。', created_at: '2026-12-05T09:34:00Z', acceptance: 'pending' },
  ];
  return {
    source: 'MOCK', reason, profiles, messages,
    tasks: [
      { id: 't1', agent_id: 'sentinel', text: '跟踪黄金收线并汇报结构', state: 'working' },
      { id: 't2', agent_id: 'hunter', text: '候选规则参数寻优', state: 'awaiting_approval' },
      { id: 't3', agent_id: 'executor', text: '缺少硬止损的候选订单', state: 'blocked' },
      { id: 't4', agent_id: 'quality', text: '完成行情缺口检查', state: 'done' },
      { id: 't5', agent_id: 'review', text: '归档本轮风控复盘', state: 'queued' },
    ],
    memory: profiles.flatMap(p => [
      { id: `note-${p.id}`, agent_id: p.id, kind: 'note' as const, text: '【演示笔记】默认 PAPER / DRY_RUN，研究意见不等于执行授权。' },
      { id: `learn-${p.id}`, agent_id: p.id, kind: 'learning' as const, text: `【演示经验】${p.persona}` },
    ]),
    routines: profiles.map(p => ({ id: `routine-${p.id}`, agent_id: p.id, title: `${p.role}例行检查`, schedule: '每根 M5 收线后', enabled: p.id !== 'hunter' })),
    permissions: profiles.flatMap(p => [
      { id: `rule-${p.id}`, agent_id: p.id, rule: '可以读取行情与提交建议；不得绕过风控或自行开启实盘。每单必须有硬止损，手数不得超过 0.03。', flags: ['只读行情', '允许建议', '禁止自行实盘', '服务端强制风控'], status: 'rule' as const },
      ...(p.id === 'hunter' ? [{ id: 'approval-hunter', agent_id: p.id, rule: '申请对公开来源候选策略进行参数寻优；结果仅用于研究，不启用策略。', flags: ['研究计算', '需人工批准'], status: 'pending' as const }] : []),
    ]),
  };
}

async function request(path: string, init?: RequestInit): Promise<unknown> {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), 10000);
  try {
    const response = await fetch(`${API_BASE}/agent-team${path}`, {
      ...init, signal: controller.signal, headers: { 'Content-Type': 'application/json', ...init?.headers },
    });
    if (!response.ok) throw new Error(`HTTP ${response.status}`);
    return await response.json();
  } finally { clearTimeout(timer); }
}

type Resource = 'profiles' | 'messages' | 'tasks' | 'memory' | 'routines' | 'permissions';
type ResourceItem<K extends Resource> = TeamSnapshot[K][number];
const strings = (item: Record<string, unknown>, keys: string[]) => keys.every(k => typeof item[k] === 'string');
const oneOf = (value: unknown, choices: string[]) => typeof value === 'string' && choices.includes(value);
function validItem(resource: Resource, value: unknown): boolean {
  if (!value || typeof value !== 'object') return false;
  const v = value as Record<string, unknown>;
  if (!strings(v, ['id'])) return false;
  switch (resource) {
    case 'profiles': return strings(v, ['name', 'role', 'persona']) && oneOf(v.status, Object.keys(COLLEAGUE_STATUS));
    case 'messages': return strings(v, ['from', 'to', 'text', 'created_at']) && oneOf(v.kind, ['report', 'handoff', 'question', 'alert']) && (v.acceptance === undefined || oneOf(v.acceptance, ['pending', 'accepted', 'declined']));
    case 'tasks': return strings(v, ['agent_id', 'text']) && oneOf(v.state, Object.keys(TASK_STATUS));
    case 'memory': return strings(v, ['agent_id', 'text']) && oneOf(v.kind, ['note', 'learning']);
    case 'routines': return strings(v, ['agent_id', 'title', 'schedule']) && typeof v.enabled === 'boolean';
    case 'permissions': return strings(v, ['agent_id', 'rule']) && Array.isArray(v.flags) && v.flags.every(f => typeof f === 'string') && oneOf(v.status, ['rule', 'pending', 'approved', 'rejected']);
  }
}

async function read<K extends Resource>(resource: K): Promise<TeamResult<ResourceItem<K>>> {
  try {
    const raw = await request(`/${resource}`);
    if (!raw || typeof raw !== 'object') throw new Error('响应格式不正确');
    const data = raw as { items?: unknown; ok?: boolean };
    if (data.ok === false || !Array.isArray(data.items) || !data.items.every(item => validItem(resource, item))) throw new Error('响应字段不完整');
    return { items: data.items as ResourceItem<K>[], source: dataSourceOf(raw) };
  } catch (error) {
    const reason = `${resource}：${error instanceof Error ? error.message : '读取失败'}`;
    return { items: createMockTeam()[resource] as ResourceItem<K>[], source: 'MOCK', reason };
  }
}
export const fetchTeamProfiles = () => read('profiles');
export const fetchTeamMessages = () => read('messages');
export const fetchTeamTasks = () => read('tasks');
export const fetchTeamMemory = () => read('memory');
export const fetchTeamRoutines = () => read('routines');
export const fetchTeamPermissions = () => read('permissions');

export async function fetchTeamSnapshot(): Promise<TeamSnapshot> {
  const [profiles, messages, tasks, memory, routines, permissions] = await Promise.all([
    fetchTeamProfiles(), fetchTeamMessages(), fetchTeamTasks(), fetchTeamMemory(), fetchTeamRoutines(), fetchTeamPermissions(),
  ]);
  const resources = [profiles, messages, tasks, memory, routines, permissions];
  if (resources.some(r => r.source === 'MOCK')) return createMockTeam(resources.map(r => r.reason).filter(Boolean).join('；') || '接口返回演示数据');
  return { source: 'api', profiles: profiles.items, messages: messages.items, tasks: tasks.items,
    memory: memory.items, routines: routines.items, permissions: permissions.items };
}

async function write(path: string, body: unknown, source: DataSource, method = 'POST'): Promise<TeamActionResult> {
  if (source === 'MOCK') return { ok: false, source, message: 'MOCK 演示：未调用 API，未交办真实任务、修改例程或处理审批。' };
  try {
    const raw = await request(path, { method, body: JSON.stringify(body) });
    if (!raw || typeof raw !== 'object') throw new Error('接口未返回确认');
    const data = raw as { ok?: boolean; message?: unknown };
    const actualSource = dataSourceOf(raw);
    const ok = data.ok === true && actualSource === 'api';
    return { ok, source: actualSource, message: typeof data.message === 'string' ? data.message : ok ? '后端已确认请求。' : '未获得后端确认，请刷新核查；未自动重试。' };
  } catch (error) {
    return { ok: false, source: 'api', message: `请求未确认：${error instanceof Error ? error.message : '网络异常'}。请刷新核查，避免重复提交。` };
  }
}
export function assignTeamTask(agent_id: string, text: string, source: DataSource) {
  if (!agent_id || !text.trim()) return Promise.resolve<TeamActionResult>({ ok: false, source, message: '请选择同事并填写任务。' });
  return write('/tasks', { agent_id, text: text.trim() }, source);
}
export const sendTeamMessage = (message: Pick<TeamMessage, 'from' | 'to' | 'kind' | 'text'>, source: DataSource) => write('/messages', message, source);
export const setTeamRoutine = (id: string, enabled: boolean, source: DataSource) => write(`/routines/${encodeURIComponent(id)}`, { enabled }, source, 'PATCH');
export const decideTeamApproval = (id: string, decision: 'approve' | 'reject', source: DataSource) => write(`/permissions/${encodeURIComponent(id)}/decision`, { decision }, source);
