/** App.tsx wiring: import AgentTeam; tab key 'team', label '智能体团队'. */
import { useCallback, useEffect, useRef, useState, type FormEvent } from 'react';
import {
  assignTeamTask, COLLEAGUE_STATUS, decideTeamApproval, fetchTeamSnapshot, setTeamRoutine, TASK_STATUS,
  type Colleague, type MessageKind, type TeamActionResult, type TeamSnapshot,
} from '../services/agentTeam';

const kindLabels: Record<MessageKind, string> = { report: '汇报', handoff: '交接', question: '提问', alert: '警报' };
const acceptanceLabels = { pending: '待接受', accepted: '已接受', declined: '已拒绝' };
const palette = ['#43d9ff', '#2ee6a8', '#a06bff', '#ff5ea8', '#ff5e7a'];
function Avatar({ colleague }: { colleague?: Colleague }) {
  const name = colleague?.name || '团队';
  const color = palette[Array.from(name).reduce((n, c) => n + c.charCodeAt(0), 0) % palette.length];
  return <span className="at-avatar" aria-hidden="true" style={{ color, background: `${color}15`, borderColor: `${color}45` }}>{name.slice(0, 1)}</span>;
}
function timestamp(value: string) {
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? value : date.toLocaleString('zh-CN', { month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', hour12: false });
}

export default function AgentTeam() {
  const [team, setTeam] = useState<TeamSnapshot>();
  const [selected, setSelected] = useState('hunter');
  const [assignee, setAssignee] = useState('');
  const [text, setText] = useState('');
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState('');
  const [search, setSearch] = useState('');
  const mounted = useRef(false);
  const locked = useRef(false);
  const refresh = useCallback(async () => {
    setLoading(true);
    try {
      const result = await fetchTeamSnapshot();
      if (!mounted.current) return;
      setTeam(result);
      setSelected(id => result.profiles.some(p => p.id === id) ? id : result.profiles[0]?.id || '');
      setAssignee(id => result.profiles.some(p => p.id === id) ? id : result.profiles[0]?.id || '');
    } catch (error) {
      if (mounted.current) setNotice(`刷新失败：${error instanceof Error ? error.message : '未知错误'}`);
    } finally { if (mounted.current) setLoading(false); }
  }, []);
  useEffect(() => {
    mounted.current = true;
    void refresh();
    return () => { mounted.current = false; };
  }, [refresh]);

  const act = async (operation: () => Promise<TeamActionResult>, clearInput = false) => {
    if (locked.current || loading) return;
    locked.current = true;
    setBusy(true);
    try {
      const result = await operation();
      if (!mounted.current) return;
      setNotice(`[${result.source === 'MOCK' ? 'MOCK' : 'API'}] ${result.ok ? '已确认' : '未执行或未确认'} · ${result.message}`);
      if (result.ok) {
        if (clearInput) setText('');
        await refresh();
      }
    } catch (error) {
      if (mounted.current) setNotice(`操作未确认：${error instanceof Error ? error.message : '未知错误'}，请刷新核查。`);
    } finally {
      locked.current = false;
      if (mounted.current) setBusy(false);
    }
  };
  const submit = (event: FormEvent) => {
    event.preventDefault();
    if (team && text.trim()) void act(() => assignTeamTask(assignee, text, team.source), true);
  };
  const profiles = team?.profiles || [];
  const colleague = profiles.find(p => p.id === selected);
  const nameOf = (id: string) => id === 'team' ? '全体同事' : id === 'user' ? '我' : profiles.find(p => p.id === id)?.name || id;
  const disabled = busy || loading;
  const ownTasks = team?.tasks.filter(t => t.agent_id === selected) || [];
  const approvals = team?.permissions.filter(p => p.agent_id === selected && p.status === 'pending') || [];
  const messages = [...(team?.messages || [])].sort((a, b) => Date.parse(a.created_at) - Date.parse(b.created_at));

  return <div className="agent-team">
    <style>{`
      .agent-team { --at-gold:var(--gq-gold); --at-muted:var(--gq-muted); color:var(--gq-text); display:grid; gap:14px; }
      .agent-team * { box-sizing:border-box; }
      .agent-team .at-muted { color:var(--at-muted); font-size:12px; }
      .agent-team .at-panel { border:1px solid var(--gq-border-strong); border-radius:14px; background:linear-gradient(135deg,var(--gq-surface-2),var(--gq-surface)); box-shadow:inset 0 1px rgba(140,180,255,0.10),0 10px 35px rgba(0,0,0,0.2); min-width:0; }
      .agent-team .at-header { display:flex; align-items:center; justify-content:space-between; flex-wrap:wrap; gap:14px; padding:20px 24px; }
      .agent-team h2 { margin:7px 0; font-size:24px; }
      .agent-team h3 { font-size:14px; margin:0; }
      .agent-team p { line-height:1.7; overflow-wrap:anywhere; }
      .agent-team button,.agent-team input,.agent-team select { font:inherit; }
      .agent-team button { cursor:pointer; color:inherit; border:1px solid var(--gq-border-strong); border-radius:8px; background:var(--gq-surface-2); padding:8px 12px; min-height:38px; }
      .agent-team button:disabled { cursor:wait; opacity:.5; }
      .agent-team button:hover:not(:disabled) { background:var(--gq-gold-dim); }
      .agent-team :is(button,input,select):focus-visible { outline:2px solid var(--gq-gold); outline-offset:3px; }
      .agent-team input:not([type=checkbox]),.agent-team select { background:var(--gq-surface-2); color:var(--gq-text); border:1px solid var(--gq-border-strong); border-radius:8px; padding:10px; min-width:0; }
      .agent-team input[type=checkbox] { accent-color:var(--gq-gold); width:18px; height:18px; }
      .agent-team .at-chip { display:inline-flex; border:1px solid currentColor; border-radius:5px; padding:2px 6px; font-size:10px; line-height:1.5; color:var(--at-muted); }
      .agent-team .at-layout { display:grid; grid-template-columns:224px minmax(280px,1fr) 312px; gap:12px; align-items:start; }
      .agent-team .at-roster { padding:16px 10px; }
      .agent-team .at-roster-list { max-height:720px; overflow:auto; margin-top:10px; }
      .agent-team .at-person { display:flex; gap:10px; text-align:left; width:100%; border-color:transparent; padding:10px 8px; margin-bottom:3px; }
      .agent-team .at-person[aria-pressed=true] { background:var(--gq-gold-dim); border-color:var(--gq-gold-dim); }
      .agent-team .at-avatar { width:36px; height:36px; flex-shrink:0; display:grid; place-items:center; border:1px solid; border-radius:10px; font-size:17px; font-weight:600; }
      .agent-team .at-dot { display:inline-block; width:6px; height:6px; border-radius:50%; margin-right:5px; background:var(--gq-muted); }
      .agent-team .at-dot.working { background:var(--gq-up); box-shadow:0 0 7px rgba(46,230,168,0.33); }
      .agent-team .at-dot.awaiting_approval { background:#a06bff; }
      .agent-team .at-center { overflow:hidden; }
      .agent-team .at-channel-head { padding:18px; border-bottom:1px solid var(--gq-border); }
      .agent-team .at-feed { height:485px; overflow:auto; padding:8px 18px; }
      .agent-team .at-message { display:flex; align-items:flex-start; gap:10px; padding:16px 0; border-bottom:1px solid var(--gq-border); }
      .agent-team .at-message-body { min-width:0; flex:1; }
      .agent-team .at-message p { font-size:13px; margin:9px 0 0; white-space:pre-wrap; }
      .agent-team .at-meta { display:flex; gap:7px; align-items:center; flex-wrap:wrap; font-size:12px; }
      .agent-team .at-kind-report { color:var(--gq-up); }.agent-team .at-kind-handoff { color:var(--gq-gold); }
      .agent-team .at-kind-question { color:#a06bff; }.agent-team .at-kind-alert { color:#ff5ea8; }
      .agent-team .at-handoff { margin-top:10px; padding:12px; background:var(--gq-surface-2); border:1px solid var(--gq-border-strong); border-left:3px solid var(--gq-gold); border-radius:8px; }
      .agent-team .at-task-strip { border-top:1px solid var(--gq-border); padding:14px 18px; max-height:180px; overflow:auto; }
      .agent-team .at-task { display:flex; gap:8px; align-items:baseline; margin-top:9px; font-size:12px; }
      .agent-team .at-compose { padding:16px 18px; border-top:1px solid var(--gq-border-strong); background:var(--gq-surface); }
      .agent-team .at-compose-row { display:grid; grid-template-columns:110px minmax(0,1fr) auto; gap:8px; margin-top:10px; }
      .agent-team .at-primary { background:var(--gq-gold); color:var(--gq-bg); font-weight:600; }
      .agent-team .at-detail { padding:18px; }
      .agent-team .at-detail-section { border-top:1px solid var(--gq-border); padding-top:16px; margin-top:18px; }
      .agent-team .at-note { border:1px solid var(--gq-border); border-radius:8px; padding:10px; margin-top:10px; font-size:12px; }
      .agent-team .at-note p { margin:6px 0; }
      .agent-team .at-flags { display:flex; gap:5px; flex-wrap:wrap; margin-top:8px; }
      .agent-team .at-notice { border:1px solid var(--gq-gold-dim); background:var(--gq-surface-2); padding:12px 16px; border-radius:10px; font-size:12px; overflow-wrap:anywhere; }
      @media(max-width:1150px) { .agent-team .at-layout { grid-template-columns:200px minmax(0,1fr); }.agent-team .at-detail { grid-column:1/-1; } }
      @media(max-width:640px) { .agent-team .at-layout { grid-template-columns:minmax(0,1fr); }.agent-team .at-roster-list { max-height:220px; display:grid; grid-template-columns:repeat(2,minmax(0,1fr)); gap:4px; }.agent-team .at-person { padding:7px 3px; }.agent-team .at-avatar { width:30px; height:30px; }.agent-team .at-compose-row { grid-template-columns:minmax(0,1fr) auto; }.agent-team .at-compose-row select { grid-column:1/-1; }.agent-team .at-feed { height:410px; }.agent-team .at-header { padding:16px; } }
    `}</style>
    <header className="at-panel at-header">
      <div><div className="at-muted" style={{ color: 'var(--gq-gold)', letterSpacing: '.15em' }}>GOLD QUANT / TEAM SPACE</div>
        <h2>智能体团队</h2><div className="at-muted">让同事协作，让每一次交接都有回音。</div></div>
      <div className="at-meta"><span className="at-chip" style={{ color: team?.source === 'api' ? 'var(--gq-up)' : 'var(--gq-gold)' }}>{team ? team.source === 'api' ? 'API · 接口数据' : 'MOCK · 演示团队' : '连接中'}</span>
        <button disabled={disabled} onClick={() => void refresh()}>{loading ? '连接中…' : '刷新 / 重连'}</button></div>
    </header>
    {team?.source === 'MOCK' && <div className="at-notice" role="note">MOCK · 名册、消息、任务与权限均为演示数据，所有操作仅说明结果，不提交真实请求。<details><summary>连接说明</summary>{team.reason}</details></div>}
    {notice && <div className="at-notice" role="status" aria-live="polite">{notice}</div>}
    <div className="at-layout" aria-busy={loading}>
      <nav className="at-panel at-roster" aria-label="同事名册">
        <div style={{ padding: '0 8px' }}><h3>同事 <span className="at-muted">/ {profiles.length}</span></h3>
          <input style={{ width: '100%', marginTop: 12 }} aria-label="搜索姓名或岗位" placeholder="搜索姓名、岗位" value={search} onChange={e => setSearch(e.target.value)} /></div>
        <div className="at-roster-list">{profiles.filter(p => `${p.name}${p.role}`.includes(search.trim())).map(p => <button className="at-person" key={p.id} aria-pressed={selected === p.id} onClick={() => setSelected(p.id)}>
          <Avatar colleague={p} /><span style={{ minWidth: 0 }}><strong style={{ fontSize: 13 }}>{p.name}</strong><span className="at-muted" style={{ display: 'block', fontSize: 11 }}>{p.role}</span>
            <span className="at-muted" style={{ fontSize: 10 }}><span className={`at-dot ${p.status}`} />{COLLEAGUE_STATUS[p.status]}</span></span>
        </button>)}</div>
        {!profiles.length && <p className="at-muted">{loading ? '正在连接同事…' : '暂无同事'}</p>}
        {!!profiles.length && !profiles.some(p => `${p.name}${p.role}`.includes(search.trim())) && <p className="at-muted">没有匹配的同事</p>}
      </nav>
      <main className="at-panel at-center">
        <div className="at-channel-head"><h3><span style={{ color: 'var(--gq-gold)' }}>＃</span> 团队频道</h3><p className="at-muted" style={{ margin: '7px 0 0' }}>汇报 · 交接 · 提问 · 警报 <span> / 按时间顺序</span></p></div>
        <div className="at-feed" role="log" aria-label="团队频道消息" tabIndex={0}>
          {!messages.length && <p className="at-muted">{loading ? '正在读取团队频道…' : '频道暂无消息，等待同事汇报。'}</p>}
          {messages.map(m => <article className="at-message" key={m.id}>
            <Avatar colleague={profiles.find(p => p.id === m.from)} />
            <div className="at-message-body"><div className="at-meta"><strong>{nameOf(m.from)}</strong><span className="at-chip">发自 {nameOf(m.from)}</span><span className="at-chip">致 {nameOf(m.to)}</span><span className={`at-chip at-kind-${m.kind}`}>{kindLabels[m.kind]}</span><time className="at-muted" dateTime={m.created_at}>{timestamp(m.created_at)}</time></div>
              {m.kind === 'handoff' ? <div className="at-handoff"><div className="at-meta"><strong style={{ color: 'var(--gq-gold)' }}>工作交接</strong><span className="at-chip">接受状态 · {m.acceptance ? acceptanceLabels[m.acceptance] : '未提供'}</span></div><p>{m.text}</p></div> : <p>{m.text}</p>}
            </div>
          </article>)}
        </div>
        <section className="at-task-strip" aria-label="团队任务"><h3>任务轨道 <span className="at-muted">/ {team?.tasks.length || 0}</span></h3>
          {team?.tasks.map(t => <div className="at-task" key={t.id}><span className="at-chip" style={{ color: t.state === 'blocked' ? '#ff5ea8' : t.state === 'done' ? 'var(--gq-up)' : 'var(--gq-gold)' }}>{TASK_STATUS[t.state]}</span><span>{nameOf(t.agent_id)} · {t.text}</span></div>)}
          {team?.tasks.length === 0 && <p className="at-muted">暂无任务</p>}
        </section>
        <form className="at-compose" onSubmit={submit}><label htmlFor="at-task-text" style={{ fontSize: 12, color: 'var(--gq-gold)' }}>像给同事发消息一样派活</label>
          <div className="at-compose-row"><select aria-label="选择交办同事" value={assignee} onChange={e => setAssignee(e.target.value)} disabled={disabled || !profiles.length}>{profiles.map(p => <option key={p.id} value={p.id}>{p.name} · {p.role}</option>)}</select>
            <input id="at-task-text" placeholder="一句话说清你想让同事做什么…" maxLength={1000} value={text} onChange={e => setText(e.target.value)} disabled={disabled} />
            <button className="at-primary" type="submit" disabled={disabled || !assignee || !text.trim()}>{busy ? '处理中…' : '交办'}</button></div>
          <p className="at-muted" style={{ marginBottom: 0 }}>{team?.source === 'MOCK' ? 'MOCK：点击仅说明未执行，不会创建真实任务。' : '任务以服务端确认为准；交办任务不等于授权实盘交易。'}</p>
        </form>
      </main>
      <aside className="at-panel at-detail" aria-label="所选同事详情">
        {!colleague ? <p className="at-muted">{loading ? '正在读取同事档案…' : '从名册选择一位同事'}</p> : <>
          <div className="at-meta"><Avatar colleague={colleague} /><div><h3>{colleague.name}</h3><span className="at-muted">{colleague.role} · {COLLEAGUE_STATUS[colleague.status]}</span></div></div>
          <section className="at-detail-section"><h3>岗位与性格</h3><p style={{ fontSize: 13 }}>{colleague.persona}</p>
            <span className="at-muted">当前负责 {ownTasks.length} 项任务</span></section>
          <section className="at-detail-section"><h3>记忆</h3>{team?.memory.filter(m => m.agent_id === selected).map(m => <div className="at-note" key={m.id}><span className="at-chip">{m.kind === 'note' ? '笔记' : '学习经验'}</span><p>{m.text}</p></div>)}
            {!team?.memory.some(m => m.agent_id === selected) && <p className="at-muted">暂无记忆记录</p>}</section>
          <section className="at-detail-section"><h3>例程</h3>{team?.routines.filter(r => r.agent_id === selected).map(r => <label className="at-note" key={r.id} style={{ display: 'flex', gap: 10, justifyContent: 'space-between' }}>
            <span>{r.title}<span className="at-muted" style={{ display: 'block', marginTop: 5 }}>{r.schedule} · {r.enabled ? '已启用' : '已停用'}</span></span>
            <input type="checkbox" role="switch" aria-label={`${r.title}启用开关`} checked={r.enabled} disabled={disabled} onChange={e => { const enabled = e.target.checked; void act(() => setTeamRoutine(r.id, enabled, team.source)); }} />
          </label>)}{!team?.routines.some(r => r.agent_id === selected) && <p className="at-muted">暂无例程</p>}</section>
          <section className="at-detail-section"><h3>权限规则</h3>{team?.permissions.filter(p => p.agent_id === selected && p.status !== 'pending').map(p => <div className="at-note" key={p.id}><p>{p.rule}</p>
            <div className="at-flags">{p.flags.map((flag, index) => <span className="at-chip" key={`${index}-${flag}`}>{flag}</span>)}</div>{p.status !== 'rule' && <p className="at-muted">审批结果：{p.status === 'approved' ? '已批准' : '已拒绝'}</p>}</div>)}
            {!team?.permissions.some(p => p.agent_id === selected && p.status !== 'pending') && <p className="at-muted">暂无权限规则记录，不代表已授权</p>}</section>
          <section className="at-detail-section"><h3>待批复 <span className="at-muted">/ {approvals.length}</span></h3>
            {!approvals.length && <p className="at-muted">暂无待审批请求</p>}
            {approvals.map(p => <div className="at-note" key={p.id} style={{ borderColor: 'var(--gq-gold-dim)' }}><p>{p.rule}</p><div className="at-flags">{p.flags.map((flag, index) => <span className="at-chip" key={`${index}-${flag}`}>{flag}</span>)}</div>
              <div className="at-meta" style={{ marginTop: 12 }}><button disabled={disabled} onClick={() => team && void act(() => decideTeamApproval(p.id, 'approve', team.source))}>批准</button><button disabled={disabled} onClick={() => team && void act(() => decideTeamApproval(p.id, 'reject', team.source))}>拒绝</button></div></div>)}
          </section>
        </>}
      </aside>
    </div>
  </div>;
}
