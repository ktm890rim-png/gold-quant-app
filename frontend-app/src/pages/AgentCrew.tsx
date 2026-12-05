/** App wiring: tab key `crew`, label `智能体工作台`, render <AgentCrew />. */
import { useCallback, useEffect, useMemo, useRef, useState, type CSSProperties } from 'react';
import {
  fetchWorkers, fetchActivity, fetchOutbox, runWorker, WORKER_STATUS_LABELS,
  type WorkersResult, type ActivityResult, type OutboxResult,
} from '../services/agentWorkers';
import type { DataSource } from '../services/api';

const colors = ['#43d9ff', '#2ee6a8', '#a06bff', '#ff5ea8', '#ff5e7a', '#e9ecf5'];
function agentColor(key: string): string {
  return colors[Array.from(key).reduce((hash, char) => hash + char.charCodeAt(0), 0) % colors.length];
}
function time(value: string | null, short = false): string {
  if (!value) return '暂无记录';
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? value : short ? date.toLocaleTimeString('zh-CN', { hour12: false })
    : date.toLocaleString('zh-CN', { hour12: false });
}
function Source({ source }: { source?: DataSource }) {
  return <span className="badge" style={{ color: source === 'api' ? 'var(--gq-up)' : 'var(--gq-gold)' }}>
    {source === 'api' ? 'API · 真实接口' : source === 'MOCK' ? 'MOCK · 演示' : '连接中'}
  </span>;
}
const panel: CSSProperties = {
  padding: 20, border: '1px solid var(--gq-border-strong)', borderRadius: 14,
  background: 'linear-gradient(135deg, var(--gq-surface-2), var(--gq-surface))',
  boxShadow: 'inset 0 1px rgba(140,180,255,0.10), 0 8px 32px rgba(0,0,0,.15)',
};
const row: CSSProperties = { display: 'flex', alignItems: 'center', flexWrap: 'wrap', gap: 10 };

export default function AgentCrew() {
  const [roster, setRoster] = useState<WorkersResult>();
  const [activity, setActivity] = useState<ActivityResult>();
  const [outbox, setOutbox] = useState<OutboxResult>();
  const [live, setLive] = useState(true);
  const [loading, setLoading] = useState(true);
  const [pending, setPending] = useState<string | null>(null);
  const [notice, setNotice] = useState('');
  const [errors, setErrors] = useState<string[]>([]);
  const [updated, setUpdated] = useState<string | null>(null);
  const mounted = useRef(false);
  const refreshing = useRef(false);
  const running = useRef(false);

  const refresh = useCallback(async (source?: DataSource) => {
    if (refreshing.current) return;
    refreshing.current = true;
    try {
      const results = await Promise.allSettled([fetchWorkers(source), fetchActivity(source), fetchOutbox(source)]);
      if (!mounted.current) return;
      const [workersResult, activityResult, outboxResult] = results;
      if (workersResult.status === 'fulfilled') setRoster(workersResult.value);
      if (activityResult.status === 'fulfilled') setActivity(activityResult.value);
      if (outboxResult.status === 'fulfilled') setOutbox(outboxResult.value);
      const labels = ['名册', '活动流水', '提案箱'];
      setErrors(results.flatMap((result, index) => result.status === 'rejected'
        ? [`${labels[index]}刷新失败：${result.reason instanceof Error ? result.reason.message : String(result.reason)}；已有数据可能过期。`] : []));
      if (results.every(result => result.status === 'fulfilled')) setUpdated(new Date().toISOString());
    } finally {
      refreshing.current = false;
      if (mounted.current) setLoading(false);
    }
  }, []);

  useEffect(() => {
    mounted.current = true;
    void refresh();
    return () => { mounted.current = false; };
  }, [refresh]);
  useEffect(() => {
    if (!live) return;
    const interval = window.setInterval(() => {
      if (!running.current) void refresh();
    }, 5000);
    return () => window.clearInterval(interval);
  }, [live, refresh]);

  const run = async (key?: string) => {
    if (running.current || refreshing.current || !roster) return;
    running.current = true;
    setPending(key || '*');
    setNotice('');
    try {
      const result = await runWorker(key, roster.source);
      if (!mounted.current) return;
      setNotice(`${result.source === 'MOCK' ? '[MOCK] ' : '[API] '}${result.ok ? '' : '未完成 · '}${result.message}`);
      await refresh(result.source === 'MOCK' ? 'MOCK' : undefined);
    } catch (error) {
      if (mounted.current) setNotice(`运行失败：${error instanceof Error ? error.message : String(error)}`);
    } finally {
      running.current = false;
      if (mounted.current) setPending(null);
    }
  };

  const feed = useMemo(() => [...(activity?.activity || [])]
    .sort((a, b) => Date.parse(b.timestamp) - Date.parse(a.timestamp)), [activity]);
  const proposals = useMemo(() => (outbox?.outbox || []).filter(item => item.status === 'pending'), [outbox]);
  const workers = roster?.workers || [];
  const working = workers.filter(worker => worker.status === 'working').length;
  const hasMock = [roster?.source, activity?.source, outbox?.source].includes('MOCK');
  const disabled = loading || pending !== null;

  return (
    <div className="agent-crew" style={{ display: 'grid', gap: 20, color: 'var(--gq-text)' }}>
      <style>{`
        .agent-crew button:focus-visible, .agent-crew input:focus-visible { outline: 2px solid var(--gq-gold); outline-offset: 4px; }
        .agent-crew .crew-workers { display: grid; grid-template-columns: repeat(auto-fit, minmax(min(100%, 270px), 1fr)); gap: 14px; }
        .agent-crew .crew-feed-line { display: grid; grid-template-columns: 82px minmax(90px, 125px) minmax(0, 1fr); gap: 12px; padding: 13px 0; border-bottom: 1px solid var(--gq-border); align-items: baseline; }
        .agent-crew button { min-height: 38px; }
        .agent-crew .crew-output { overflow-wrap: anywhere; }
        @media (max-width: 560px) {
          .agent-crew .crew-feed-line { grid-template-columns: 72px minmax(0, 1fr); gap: 8px; }
          .agent-crew .crew-feed-message { grid-column: 1 / -1; }
        }
      `}</style>
      <header className="fx-glass" style={panel}>
        <div style={{ ...row, justifyContent: 'space-between' }}>
          <div>
            <div style={{ color: 'var(--gq-gold)', fontSize: 11, letterSpacing: '.2em' }}>GOLD QUANT / AUTONOMOUS CREW</div>
            <h2 style={{ margin: '8px 0' }}>智能体工作台</h2>
            <p className="muted" style={{ margin: 0 }}>从数据质检到策略猎手，让每一项工作留下可追踪的产出。</p>
          </div>
          <div style={row}>
            <Source source={roster?.source} />
            <button className="btn btn-primary" disabled={disabled || !roster} onClick={() => void run()}>
              {pending === '*' ? '正在触发…' : '全部运行'}
            </button>
          </div>
        </div>
        <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(min(100%, 180px), 1fr))', gap: 16, marginTop: 24 }}>
          <div>
            <span className="muted">运行中 worker {roster?.source === 'MOCK' ? '· 演示状态' : ''}</span>
            <div style={{ fontFamily: 'var(--fx-font-mono, monospace)', color: 'var(--gq-gold)', fontSize: 32 }}>
              {roster ? working : '—'} <span style={{ fontSize: 14, color: 'var(--gq-muted)' }}>/ {roster ? workers.length : '—'}</span>
            </div>
          </div>
          <div><span className="muted">最近产出</span><Source source={activity?.source} />
            <p className="crew-output" style={{ margin: '8px 0 0' }}>{feed[0] ? `${feed[0].worker_name}：${feed[0].message}` : loading ? '正在获取流水…' : '暂无产出'}</p>
          </div>
          <div><span className="muted">待过闸门提案</span><Source source={outbox?.source} />
            <div style={{ color: 'var(--gq-gold)', fontSize: 28 }}>{outbox ? proposals.length : '—'}</div>
          </div>
        </div>
      </header>

      {hasMock && <div className="card" role="note" style={{ borderColor: 'var(--gq-gold-dim)', color: 'var(--gq-gold)' }}>
        MOCK 演示已标注在对应区域。演示中的工作状态、流水和提案均为虚构；运行按钮只更新本地演示。
      </div>}
      {notice && <div className="card crew-output" role="status">{notice}</div>}
      {errors.length > 0 && <div className="card" role="alert" style={{ color: '#ff5ea8' }}>{errors.map(error => <p key={error}>{error}</p>)}</div>}

      <section aria-labelledby="crew-activity" style={panel}>
        <div style={{ ...row, justifyContent: 'space-between' }}>
          <div style={row}><span aria-hidden="true" style={{ color: live ? 'var(--gq-up)' : 'var(--gq-muted)' }}>●</span>
            <h3 id="crew-activity" style={{ margin: 0, letterSpacing: '.08em' }}>ACTIVITY STREAM <span style={{ fontSize: 13 }}>活动流水</span></h3>
            <Source source={activity?.source} />
          </div>
          <div style={row}>
            <label style={{ ...row, fontSize: 13, cursor: 'pointer' }}><input type="checkbox" checked={live} onChange={event => setLive(event.target.checked)} />实时 · 每 5 秒</label>
            <button className="btn" disabled={disabled} onClick={() => void refresh()}>刷新 / 重连</button>
          </div>
        </div>
        <div className="muted" style={{ fontSize: 12, marginTop: 10 }}>最新在前 · 最近完整刷新 {time(updated)}{!live ? ' · 自动刷新已暂停' : ''}</div>
        <div role="log" aria-label="智能体活动流水，最新在前" aria-live="off" tabIndex={0}
          style={{ background: 'var(--gq-surface-2)', borderRadius: 10, padding: '0 14px', marginTop: 14, maxHeight: 380, overflow: 'auto', fontFamily: 'var(--fx-font-mono, monospace)', fontSize: 13 }}>
          {feed.length === 0 && <p className="muted">{loading ? '连接 worker 活动流…' : '暂无活动，等待下一次触发。'}</p>}
          {feed.slice(0, 100).map(entry => <div key={entry.id} className="crew-feed-line">
            <time title={time(entry.timestamp)} style={{ color: 'var(--gq-muted)' }}>{time(entry.timestamp, true)}</time>
            <span style={{ color: agentColor(entry.worker_key), borderLeft: `2px solid ${agentColor(entry.worker_key)}`, paddingLeft: 8 }}>{entry.worker_name}</span>
            <span className="crew-feed-message crew-output" style={{ color: entry.level === 'warning' ? '#ff5ea8' : 'var(--gq-text)' }}>
              <span aria-hidden="true" style={{ opacity: .5 }}>&gt; </span>{entry.message}
            </span>
          </div>)}
        </div>
      </section>

      <section aria-labelledby="crew-workers">
        <div style={{ ...row, marginBottom: 14 }}><h3 id="crew-workers" style={{ margin: 0 }}>Worker 名册</h3><Source source={roster?.source} /><span className="muted">议会 16 席 + 策略总管 + 策略猎手</span></div>
        {workers.length === 0 && <p className="muted">{loading ? '正在载入名册…' : '暂无 worker。'}</p>}
        <div className="crew-workers">
          {workers.map(worker => {
            const color = agentColor(worker.key);
            return <article key={worker.key} className="fx-glass" style={{ ...panel, padding: 16, display: 'flex', flexDirection: 'column', gap: 12 }}>
              <div style={{ ...row, justifyContent: 'space-between' }}>
                <strong style={{ color }}>{worker.name}</strong>
                <span className="badge" style={{ color: worker.status === 'working' ? 'var(--gq-up)' : worker.status === 'abstain' ? 'var(--gq-muted)' : 'var(--gq-gold)' }}>
                  {worker.status === 'working' ? '● ' : ''}{WORKER_STATUS_LABELS[worker.status]}
                </span>
              </div>
              <div className="muted" title={worker.job} style={{ fontSize: 13, whiteSpace: 'nowrap', overflow: 'hidden', textOverflow: 'ellipsis' }}>{worker.job}</div>
              <div><span className="badge">触发 · {worker.trigger}</span></div>
              <div className="crew-output" style={{ flex: 1, fontSize: 13, lineHeight: 1.7, borderLeft: `2px solid ${color}55`, paddingLeft: 10 }}>{worker.last_result || '尚无产出'}</div>
              <div className="muted" style={{ fontSize: 11 }}>最近运行 · {time(worker.last_run)}</div>
              <button className="btn" disabled={disabled || worker.status === 'working'} aria-label={`立即运行${worker.name}`} onClick={() => void run(worker.key)}>
                {pending === worker.key ? '正在触发…' : worker.status === 'working' ? '工作中…' : '立即运行'}
              </button>
            </article>;
          })}
        </div>
      </section>

      <section aria-labelledby="crew-outbox" style={panel}>
        <div style={row}><h3 id="crew-outbox" style={{ margin: 0 }}>提案箱</h3><Source source={outbox?.source} /><span className="badge">{proposals.length} 项待过闸门</span></div>
        <p className="muted" style={{ fontSize: 13, lineHeight: 1.8 }}>Worker 只产出建议。提案仍须经过交易模式、AI / 新闻确认与硬风控；半自动需人工确认，实盘需显式双开关。此处不直接下单或批准提案。</p>
        <div style={{ display: 'grid', gap: 12 }}>
          {proposals.length === 0 && <p className="muted">{loading ? '正在读取提案箱…' : '提案箱为空，等待 worker 产出。'}</p>}
          {proposals.map(proposal => <article key={proposal.id} style={{ padding: 16, border: '1px solid var(--gq-border-strong)', borderRadius: 10 }}>
            <div style={{ ...row, justifyContent: 'space-between' }}>
              <strong>{proposal.title}</strong><span className="badge" style={{ color: 'var(--gq-gold)' }}>待闸门确认</span>
            </div>
            <div style={{ ...row, marginTop: 8, fontSize: 12 }}><span style={{ color: agentColor(proposal.worker_key) }}>{proposal.worker_name}</span><time className="muted">{time(proposal.created_at)}</time></div>
            <p className="crew-output" style={{ fontSize: 13, lineHeight: 1.8 }}>{proposal.summary}</p>
            <div style={row}>{proposal.gates.map((gate, index) => <span className="badge" key={`${gate}-${index}`}>待检 · {gate}</span>)}</div>
          </article>)}
        </div>
      </section>
    </div>
  );
}
