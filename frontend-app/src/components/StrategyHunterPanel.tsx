import { useEffect, useState, type CSSProperties, type FormEvent } from 'react';
import {
  STAGES, STAGE_LABELS, SOURCE_LABELS, listCandidates, addCandidate, fetchFromUrl,
  extractSpec, queueIntake, recordBacktest, recordOptimization, recommend,
  type Candidate, type CandidateResult, type CandidatesResult, type HunterMetrics,
  type SourceType, type StrategySpec,
} from '../services/strategyHunter';

const stack: CSSProperties = { display: 'flex', flexDirection: 'column', gap: 12 };
const row: CSSProperties = { display: 'flex', flexWrap: 'wrap', alignItems: 'center', gap: 8 };
const field: CSSProperties = { ...stack, gap: 5, fontSize: 13 };
const sourceRule = '欢迎公开与开源来源，须保留出处并核验授权。付费产品仅收公开介绍，只提取思路、独立重新实现，不收原始付费代码；泄露、破解、盗版内容不接受（破解盗版不收）。';
const verdicts = { adopt_candidate: '建议采用', observe: '观察', reject: '淘汰' };
function message(error: unknown): string { return error instanceof Error ? error.message : '操作失败，请重试。'; }
function safeLink(url: string): string | undefined {
  try { const parsed = new URL(url); return ['https:', 'http:'].includes(parsed.protocol) ? parsed.href : undefined; }
  catch { return undefined; }
}
function show(value: unknown): string {
  if (value === null || value === undefined || (Array.isArray(value) && !value.length)) return '原文未定义';
  if (Array.isArray(value)) return value.map(v => typeof v === 'string' ? v : JSON.stringify(v)).join('；');
  return typeof value === 'string' || typeof value === 'number' ? String(value) : JSON.stringify(value);
}
function SpecView({ spec }: { spec: StrategySpec }) {
  const fields: [string, unknown][] = [
    ['名称 / 市场 / 周期', [spec.name, spec.market, spec.timeframe].map(v => v || '未定义')],
    ['指标', spec.indicators], ['多头入场', spec.entry_long], ['空头入场', spec.entry_short],
    ['离场', spec.exit_rules], ['止损 SL', spec.stop_loss], ['止盈 TP', spec.take_profit], ['过滤条件', spec.filters],
  ];
  return <div style={stack}>
    <dl style={{ margin: 0, fontSize: 12 }}>
      {fields.map(([label, value]) => <div key={label} style={{ marginBottom: 8 }}>
        <dt className="muted">{label}</dt><dd style={{ margin: '2px 0', whiteSpace: 'pre-wrap', overflowWrap: 'anywhere' }}>{show(value)}</dd>
      </div>)}
    </dl>
    {!!spec.undefined_terms?.length && <div style={{ padding: 10, border: '1px solid var(--red)', background: 'var(--red-soft)', borderRadius: 8, color: 'var(--red)' }}>
      <strong>这些词原文没定义、等用户拍板</strong>
      <ul style={{ paddingLeft: 18 }}>{spec.undefined_terms.map((term, i) => <li key={i}>{term}</li>)}</ul>
    </div>}
  </div>;
}
function MetricsView({ title, metrics, reference }: { title: string; metrics: HunterMetrics; reference: string | null }) {
  return <div style={{ fontSize: 12 }}>
    <strong>{title}</strong><p className="muted" style={{ overflowWrap: 'anywhere' }}>报告：{reference || '未提供'}</p>
    <div style={row}>
      <span>PF {metrics.profit_factor}</span><span>最大回撤 {metrics.max_drawdown_pct}%</span><span>{metrics.trades} 笔</span>
      {metrics.sharpe !== undefined && <span>夏普 {metrics.sharpe}</span>}
      {metrics.total_return_pct !== undefined && <span>收益 {metrics.total_return_pct}%</span>}
    </div>
  </div>;
}
function RecordForm({ optimization, busy, onCancel, onSave }: {
  optimization: boolean; busy: boolean; onCancel: () => void;
  onSave: (reference: string, metrics: HunterMetrics) => Promise<void>;
}) {
  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const data = new FormData(event.currentTarget);
    const metrics: HunterMetrics = { profit_factor: Number(data.get('pf')), max_drawdown_pct: Number(data.get('dd')), trades: Number(data.get('trades')) };
    if (String(data.get('sharpe')).trim()) metrics.sharpe = Number(data.get('sharpe'));
    if (String(data.get('returns')).trim()) metrics.total_return_pct = Number(data.get('returns'));
    await onSave(String(data.get('reference')).trim(), metrics);
  }
  return <form onSubmit={e => void submit(e)} style={stack}>
    <strong>{optimization ? '记录优化结果' : '记录自家回测'}</strong>
    <p className="muted" style={{ fontSize: 12, margin: 0 }}>仅归档已有结果，不会启动计算。请使用自家数据，勿填写来源宣称的收益。</p>
    <label style={field}>报告引用 / 文件路径<input name="reference" required placeholder="报告 ID 或报告路径" /></label>
    <label style={field}>Profit Factor<input name="pf" type="number" min="0" step="any" required /></label>
    <label style={field}>最大回撤（%，0–100）<input name="dd" type="number" min="0" max="100" step="any" required /></label>
    <label style={field}>交易笔数<input name="trades" type="number" min="0" step="1" required /></label>
    <label style={field}>夏普（选填）<input name="sharpe" type="number" step="any" /></label>
    <label style={field}>总收益（%，选填）<input name="returns" type="number" step="any" /></label>
    <div style={row}><button className="btn btn-primary" disabled={busy}>保存记录</button><button type="button" className="btn" disabled={busy} onClick={onCancel}>取消</button></div>
  </form>;
}
function CandidateCard({ candidate: c, busy, onAction }: {
  candidate: Candidate; busy: boolean; onAction: (operation: () => Promise<CandidateResult>) => Promise<boolean>;
}) {
  const [expanded, setExpanded] = useState(false);
  const [record, setRecord] = useState<'backtest' | 'optimization' | null>(null);
  const mode = c.source ?? 'api';
  const terminal = c.stage === 'adopted' || c.stage === 'rejected';
  const link = safeLink(c.source_url);
  const rec = c.recommendation;
  const execute = (operation: () => Promise<CandidateResult>) => { void onAction(operation); };
  return <article className="card" style={{ ...stack, padding: 12, minWidth: 0, overflowWrap: 'anywhere' }}>
    <strong style={{ color: 'var(--text-strong)' }}>{c.title}</strong>
    <div style={row}><span className="badge">{SOURCE_LABELS[c.source_type] || c.source_type}</span>{mode === 'MOCK' && <span className="mock-badge">MOCK</span>}</div>
    {link ? <a href={link} target="_blank" rel="noopener noreferrer" style={{ fontSize: 12 }}>查看来源 ↗</a> : <span className="muted" style={{ fontSize: 12 }}>来源：{c.source_url || '用户粘贴原文'}</span>}
    <span className="badge" title={c.license_note} style={{ whiteSpace: 'normal', alignSelf: 'flex-start', lineHeight: 1.6 }}>授权说明 · {c.license_note || '待核验'}</span>
    <div style={row}>
      {c.stage === 'discovered' && <button className="btn" disabled={busy} onClick={() => execute(() => extractSpec(c.id, mode))}>提取规格</button>}
      {c.stage === 'specced' && <button className="btn" disabled={busy} onClick={() => execute(() => queueIntake(c.id, mode))}>送去编写</button>}
      {!terminal && ['pending_code', 'backtested', 'optimized'].includes(c.stage) && <button className="btn" disabled={busy} onClick={() => { setExpanded(true); setRecord('backtest'); }}>记录回测</button>}
      {!terminal && ['backtested', 'optimized'].includes(c.stage) && <>
        <button className="btn" disabled={busy} onClick={() => { setExpanded(true); setRecord('optimization'); }}>记录优化</button>
        <button className="btn btn-primary" disabled={busy} onClick={() => execute(() => recommend(c.id, mode))}>出建议</button>
      </>}
    </div>
    {rec && <div role="note" style={{ borderLeft: `3px solid var(--${rec.verdict === 'reject' ? 'red' : rec.verdict === 'adopt_candidate' ? 'green' : 'accent'})`, paddingLeft: 10, fontSize: 12 }}>
      <strong>{verdicts[rec.verdict]}</strong>
      <ul style={{ paddingLeft: 16, marginBottom: 0 }}>{rec.reasons.map((reason, i) => <li key={i}>{reason}</li>)}</ul>
    </div>}
    <button className="btn" aria-expanded={expanded} aria-controls={`hunter-detail-${c.id}`} onClick={() => setExpanded(v => !v)}>{expanded ? '收起详情' : '展开规格 / 指标'}</button>
    {expanded && <div id={`hunter-detail-${c.id}`} style={stack}>
      {c.spec ? <SpecView spec={c.spec} /> : <p className="muted">尚未提取规格。</p>}
      {c.backtest_metrics && <MetricsView title="自家回测指标" metrics={c.backtest_metrics} reference={c.backtest_ref} />}
      {c.optimization_metrics && <MetricsView title="优化指标（仅归档，建议仍以自家回测为准）" metrics={c.optimization_metrics} reference={c.optimization_ref} />}
      {c.raw_excerpt && <details><summary>原文摘录</summary><p style={{ whiteSpace: 'pre-wrap', fontSize: 12 }}>{c.raw_excerpt}</p></details>}
      {record && <RecordForm key={record} optimization={record === 'optimization'} busy={busy} onCancel={() => setRecord(null)} onSave={async (ref, metrics) => {
        const saved = await onAction(() => record === 'optimization' ? recordOptimization(c.id, ref, metrics, mode) : recordBacktest(c.id, ref, metrics, mode));
        if (saved) setRecord(null);
      }} />}
    </div>}
  </article>;
}

export default function StrategyHunterPanel() {
  const [result, setResult] = useState<CandidatesResult | null>(null);
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [note, setNote] = useState('');
  const [error, setError] = useState('');
  const [title, setTitle] = useState('');
  const [url, setUrl] = useState('');
  const [sourceType, setSourceType] = useState<SourceType>('pine');
  const [license, setLicense] = useState('');
  const [raw, setRaw] = useState('');
  const [fetchNote, setFetchNote] = useState('');
  async function reload() {
    setLoading(true); setError('');
    try { const next = await listCandidates(); setResult(next); setNote(next.message || ''); }
    catch (e) { setError(message(e)); }
    finally { setLoading(false); }
  }
  useEffect(() => { void reload(); }, []);
  const mode = result?.source ?? 'api';
  const disabled = busy || loading || !result;
  async function action(operation: () => Promise<CandidateResult>): Promise<boolean> {
    setBusy(true); setError(''); setNote('');
    try {
      const next = await operation();
      if (!next.ok || !next.candidate) throw new Error(next.reason || next.error || next.message || '未返回候选结果。');
      const candidate = { ...next.candidate, source: next.source };
      setResult(prev => prev && { ...prev, candidates: prev.candidates.some(c => c.id === candidate.id) ? prev.candidates.map(c => c.id === candidate.id ? candidate : c) : [...prev.candidates, candidate] });
      setNote(next.source === 'MOCK' ? next.message || 'MOCK：仅本地预览，未写入后端。' : next.message || '后端已保存。');
      return true;
    } catch (e) { setError(`${message(e)} 请刷新核对后端状态后再重试。`); return false; }
    finally { setBusy(false); }
  }
  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (await action(() => addCandidate({ title: title.trim(), source_url: url.trim(), source_type: sourceType, license_note: license.trim(), raw_text: raw.trim() }, mode))) {
      setTitle(''); setUrl(''); setLicense(''); setRaw(''); setFetchNote('');
    }
  }
  async function fetchSource() {
    setBusy(true); setError(''); setFetchNote('');
    try {
      const fetched = await fetchFromUrl(url.trim(), mode);
      if (fetched.ok && fetched.raw_text !== undefined) { setRaw(fetched.raw_text); setFetchNote('已取回公开原文；请核对内容与授权后再添加。'); }
      else setFetchNote(fetched.message || fetched.reason || '未取回原文。');
    } catch (e) { setError(message(e)); }
    finally { setBusy(false); }
  }
  return <section style={stack} aria-label="策略猎手">
    <div className="card" style={stack}>
      <div style={row}><h2 style={{ margin: 0, fontSize: 18 }}>策略猎手</h2><span className="badge">研究 → 验证 → 用户拍板</span>{mode === 'MOCK' && result && <span className="mock-badge">MOCK 演示</span>}
        <button className="btn" style={{ marginLeft: 'auto' }} disabled={busy || loading} onClick={() => void reload()}>刷新候选</button></div>
      <p className="muted" style={{ margin: 0, fontSize: 13 }}>{sourceRule}</p>
      {mode === 'MOCK' && result && <p style={{ color: 'var(--accent)', margin: 0, fontSize: 13 }}>MOCK：所有数据及操作仅为本地演示，刷新页面会重置；未写入后端，未执行编写、回测或优化。</p>}
    </div>
    {error && <div className="card" role="alert" style={{ color: 'var(--red)' }}>{error}</div>}
    {note && <p role="status" className="muted" style={{ margin: 0 }}>{note}</p>}
    <details className="card"><summary style={{ cursor: 'pointer', color: 'var(--accent)' }}>添加候选 · 链接或粘贴原文</summary>
      <form onSubmit={e => void submit(e)} style={{ ...stack, marginTop: 14 }}>
        <fieldset disabled={disabled} style={{ ...stack, border: 0, padding: 0, margin: 0, minWidth: 0 }}>
          <label style={field}>标题（必填）<input required value={title} onChange={e => setTitle(e.target.value)} /></label>
          <label style={field}>来源链接<input type="url" placeholder="https://…（仅粘贴时可留空）" value={url} onChange={e => setUrl(e.target.value)} /></label>
          <button type="button" className="btn" style={{ alignSelf: 'flex-start' }} disabled={!url.trim()} onClick={() => void fetchSource()}>获取公开原文</button>
          {fetchNote && <p role="status" className="muted" style={{ margin: 0 }}>{fetchNote}</p>}
          <label style={field}>类型<select value={sourceType} onChange={e => setSourceType(e.target.value as SourceType)}>{Object.entries(SOURCE_LABELS).map(([key, label]) => <option key={key} value={key}>{label}</option>)}</select></label>
          <label style={field}>授权说明（必填）<textarea required rows={3} value={license} onChange={e => setLicense(e.target.value)} placeholder={sourceType === 'paid_public' ? '公开介绍；仅提取思路、独立重新实现、不使用原始代码。请说明公开出处。' : '注明作者、许可证或允许使用的范围；公开可见不等于授权复用。'} /></label>
          <label style={field}>原文粘贴<textarea rows={6} value={raw} onChange={e => setRaw(e.target.value)} placeholder="链接或原文至少填写一项；请仅粘贴有权使用的公开内容。" /></label>
          <p className="muted" style={{ fontSize: 12, margin: 0 }}>{sourceRule}</p>
          <button className="btn btn-primary" disabled={!title.trim() || !license.trim() || (!url.trim() && !raw.trim())}>{busy ? '处理中…' : '添加候选'}</button>
        </fieldset>
      </form>
    </details>
    {loading && <p role="status" className="muted">正在加载候选…</p>}
    {!loading && result?.candidates.length === 0 && <div className="empty">暂无候选，请添加公开来源。</div>}
    <div tabIndex={0} role="region" aria-label="候选流水线，可横向滚动" style={{ overflowX: 'auto', paddingBottom: 8 }}>
      <div style={{ display: 'grid', gridTemplateColumns: `repeat(${STAGES.length}, minmax(260px, 1fr))`, gap: 12, alignItems: 'start' }}>
        {STAGES.map(stage => {
          const candidates = result?.candidates.filter(c => c.stage === stage) ?? [];
          return <section key={stage} aria-label={`${STAGE_LABELS[stage]}阶段`} style={{ ...stack, background: 'var(--surface-muted)', padding: 10, borderRadius: 10, minHeight: 160 }}>
            <div style={row}><h3 style={{ margin: 0, fontSize: 14 }}>{STAGE_LABELS[stage]}</h3><span className="badge">{candidates.length}</span></div>
            {candidates.map(c => <CandidateCard key={c.id} candidate={c} busy={disabled} onAction={action} />)}
            {!candidates.length && <p className="muted" style={{ fontSize: 12 }}>暂无候选</p>}
          </section>;
        })}
      </div>
    </div>
    <p className="muted" style={{ margin: 0, fontSize: 12, lineHeight: 1.7 }}>采用须走入库通道，并使用自家数据回测验证、计入点差与滑点；绝不信任来源宣称的收益。优化结果仅作参考，建议不等于采用，最终由用户拍板，不会自动注册策略或开启交易。</p>
  </section>;
}
export { StrategyHunterPanel };
