import { useEffect, useMemo, useState, type CSSProperties } from 'react';
import {
  getIntelSnapshot, startIntelCycle, stopIntelCycle, subscribeIntel,
  type IntelDigest, type IntelEvent, type IntelSnapshot, type IntelStage,
} from '../services/intelOffice';
import frogStand from '../assets/office/frog-stand.png';
import frogSuit from '../assets/office/frog-suit.png';
import cowFront from '../assets/office/cow-front.png';
import cowBow from '../assets/office/cow-bow.png';
import cowThink from '../assets/office/cow-think.png';
import cowTowel from '../assets/office/cow-towel.png';
import { OFFICE_WORKERS, officeDuration, officeFrame } from './intelOfficeMotion';
import './IntelOffice.css';

const portraits: Record<string, string> = {
  'frog-stand': frogStand, 'frog-suit': frogSuit, 'cow-front': cowFront,
  'cow-bow': cowBow, 'cow-think': cowThink, 'cow-towel': cowTowel,
};
const STAGES: { key: IntelStage; label: string; number: string }[] = [
  { key: 'COLLECTED', label: '已采集', number: '01' },
  { key: 'ORGANISING', label: '已整理', number: '02' },
  { key: 'SUMMARISED', label: '已汇总', number: '03' },
];
const statusLabels = { idle: '等待', running: '处理中', done: '完成', paused: '暂停' };
const time = (iso: string) => new Date(iso).toLocaleTimeString('zh-CN', { hour12: false });
const dateTime = (iso: string) => new Date(iso).toLocaleString('zh-CN', { hour12: false });
const clean = (text: string) => text.replace(/^\[DEMO\]\s*/i, '');
function DemoBadge() { return <span className="io-demo">DEMO</span>; }

/** Live data is updated immediately; service events are queued so fast responses cannot skip a move. */
function useIntelOffice() {
  const [snapshot, setSnapshot] = useState(getIntelSnapshot);
  const [view, setView] = useState<{ event: IntelEvent | null; elapsed: number }>({ event: null, elapsed: 0 });
  const [board, setBoard] = useState<IntelDigest | null>(() => getIntelSnapshot().digest);
  const [hidden, setHidden] = useState(() => document.hidden);
  const [reduced, setReduced] = useState(() => window.matchMedia('(prefers-reduced-motion: reduce)').matches);
  const [waiting, setWaiting] = useState(0);

  useEffect(() => {
    const media = window.matchMedia('(prefers-reduced-motion: reduce)');
    let queue: IntelEvent[] = [];
    let current: IntelEvent | null = null;
    let elapsed = 0;
    let last: number | null = null;
    let rendered = 0;
    let raf: number | null = null;
    let disposed = false;
    let reduce = media.matches;
    const updateSnapshot = () => { if (!disposed) setSnapshot(getIntelSnapshot()); };
    const requestFrame = () => {
      if (!disposed && !document.hidden && !reduce && raf === null && (current || queue.length)) raf = requestAnimationFrame(tick);
    };
    const tick = (now: number) => {
      raf = null;
      if (disposed || document.hidden || reduce) { last = null; return; }
      if (!current) {
        current = queue.shift() ?? null;
        elapsed = 0;
        last = now;
        rendered = 0;
        setWaiting(queue.length);
      }
      if (!current) return;
      elapsed += last === null ? 0 : Math.min(now - last, 100);
      last = now;
      if (elapsed >= officeDuration(current)) {
        if (current.type === 'SUMMARISED') setBoard(current.digest);
        current = null;
        elapsed = 0;
        last = null;
        setView({ event: null, elapsed: 0 });
      } else if (now - rendered >= 30) {
        rendered = now;
        setView({ event: current, elapsed });
      }
      requestFrame();
    };
    const unsubscribe = subscribeIntel(event => {
      if (disposed) return;
      setSnapshot(event.snapshot);
      if (reduce) {
        if (event.type === 'SUMMARISED') setBoard(event.digest);
        return;
      }
      queue.push(event);
      setWaiting(queue.length);
      requestFrame();
    });
    const visibilityChanged = () => {
      setHidden(document.hidden);
      last = null;
      if (document.hidden && raf !== null) { cancelAnimationFrame(raf); raf = null; }
      updateSnapshot();
      requestFrame();
    };
    const motionChanged = () => {
      reduce = media.matches;
      setReduced(reduce);
      if (reduce) {
        if (raf !== null) cancelAnimationFrame(raf);
        raf = null;
        queue = [];
        current = null;
        last = null;
        setView({ event: null, elapsed: 0 });
        setWaiting(0);
        setBoard(getIntelSnapshot().digest);
      }
      requestFrame();
    };
    // Register the service's visibility handler first, so snapshots reflect its pause/resume state.
    startIntelCycle();
    updateSnapshot();
    document.addEventListener('visibilitychange', visibilityChanged);
    media.addEventListener('change', motionChanged);
    // The service only emits completed stages; snapshots also expose in-flight source requests.
    const poll = window.setInterval(updateSnapshot, 500);
    return () => {
      disposed = true;
      unsubscribe();
      stopIntelCycle();
      if (raf !== null) cancelAnimationFrame(raf);
      window.clearInterval(poll);
      document.removeEventListener('visibilitychange', visibilityChanged);
      media.removeEventListener('change', motionChanged);
      queue = [];
    };
  }, []);

  const frame = useMemo(() => officeFrame(view.event, view.elapsed), [view]);
  const writing = view.event?.type === 'SUMMARISED' && view.elapsed >= 1600;
  const digest = writing && view.event?.type === 'SUMMARISED' ? view.event.digest : board;
  return { snapshot, frame, digest, progress: writing ? frame.boardProgress : 1, hidden, reduced, waiting, event: view.event };
}

function SummaryBoard({ digest, progress }: { digest: IntelDigest | null; progress: number }) {
  // Filter the board only; the incoming stream retains the service sample and DEMO label.
  const groups = digest?.groups.map(group => ({ ...group, items: group.items.filter(item => !/演示样本|并非真实新闻/.test(`${item.title} ${item.brief}`)) }));
  const total = groups?.reduce((sum, group) => sum + group.items.reduce((n, item) => n + clean(item.brief).length, 0), 0) ?? 0;
  let budget = Math.ceil(total * progress);
  return <section className="io-board" aria-label="今日信息汇总">
    <header className="io-board-heading">
      <div><span className="io-eyebrow">DAILY BRIEFING</span><h2>今日信息汇总</h2></div>
      {digest?.demo && <DemoBadge />}
      <span className="io-board-pin" aria-hidden="true" />
    </header>
    <div className="io-board-groups">
      {(['market', 'policy'] as const).map(category => {
        const group = groups?.find(value => value.category === category);
        return <div key={category} className={`io-board-group io-${category}`}>
          <h3><span aria-hidden="true">{category === 'market' ? '↗' : '§'}</span> {category === 'market' ? '市场' : '政策'}</h3>
          {!digest ? <p className="io-board-empty">等待同事送来情报<span className="io-cursor">_</span></p>
            : !group?.items.length ? <p className="io-board-empty">本轮暂无信息</p>
              : <ul>{group.items.map(item => {
                const brief = clean(item.brief);
                const visible = brief.slice(0, Math.max(0, budget));
                budget -= brief.length;
                return <li key={item.id} className={visible ? '' : 'io-unwritten'}>
                  <div className="io-digest-text">{item.demo && <DemoBadge />}{visible || '\u00a0'}{visible.length < brief.length && visible && <span className="io-cursor">▍</span>}</div>
                  <small title={`${item.source} · ${dateTime(item.publishedAt)}`}>{clean(item.source)} · {time(item.publishedAt)}</small>
                </li>;
              })}</ul>}
        </div>;
      })}
    </div>
    <footer><span>{digest ? `更新于 ${time(digest.generatedAt)}` : '收集 → 整理 → 汇总'}</span><span>{digest?.demo ? '含演示样本' : digest ? '来源可追溯' : '等待数据'}</span></footer>
  </section>;
}

function SourceWindow({ category, snapshot, active }: { category: 'market' | 'policy'; snapshot: IntelSnapshot; active: boolean }) {
  const sources = snapshot.sources.filter(source => source.category === category);
  const fetching = sources.some(source => source.transport === 'fetching');
  return <div className={`io-source-window io-${category}${fetching || active ? ' is-glowing' : ''}`}>
    <div className="io-window-header"><span className="io-signal" />{category === 'market' ? '股市窗' : '政策窗'}</div>
    <div className="io-window-glass" aria-hidden="true"><div className="io-window-bars">{[35, 57, 42, 78, 64, 92].map((height, i) => <i key={i} style={{ height: `${height}%` }} />)}</div><span className="io-window-grid" /></div>
    <small>{fetching ? '采集中' : sources.some(source => source.transport === 'DEMO') ? 'DEMO 样本' : sources.some(source => source.transport === 'api') ? 'API 已接收' : '等待连接'}</small>
  </div>;
}

export default function IntelOffice() {
  const { snapshot, frame, digest, progress, hidden, reduced, waiting, event } = useIntelOffice();
  const [category, setCategory] = useState<'all' | 'market' | 'policy'>('all');
  const items = snapshot.items.filter(item => category === 'all' || item.category === category);
  const demo = snapshot.sources.some(source => source.transport === 'DEMO');
  const collecting = event?.type === 'COLLECTED';
  return <div className="intel-office page" data-paused={hidden} data-reduced={reduced}>
    <header className="io-page-heading">
      <div><span className="io-eyebrow">GOLD QUANT / INTEL OFFICE</span><h1>情报办公室<span className="io-heading-mark">·</span></h1><p>六位同事，两扇信息窗，一块今日简报。</p></div>
      <span className="io-live"><span className="io-signal" />{hidden ? '已暂停' : snapshot.running ? '办公室在线' : '准备就绪'}</span>
    </header>

    <section className="io-scene" aria-label="六人情报办公室场景">
      <div className="io-scene-topline"><span><i className="io-signal" /> OFFICE CAM <b>01</b></span><span>6 AGENTS · READ ONLY</span></div>
      <div className="io-back-wall">
        <SourceWindow category="market" snapshot={snapshot} active={collecting && event.source !== 'gov' && event.source !== 'pboc'} />
        <SummaryBoard digest={digest} progress={progress} />
        <SourceWindow category="policy" snapshot={snapshot} active={collecting && (event.source === 'gov' || event.source === 'pboc')} />
      </div>
      <div className="io-floor">
        <div className="io-floor-aisle io-aisle-top" /><div className="io-floor-aisle io-aisle-middle" />
        <span className="io-floor-label" aria-hidden="true">INTELLIGENCE OPERATIONS</span>
        {OFFICE_WORKERS.map((worker, i) => <div key={`desk-${worker.id}`} className="io-desk" style={{ left: `${worker.home.x}%`, top: `calc(${worker.id === 'frog-suit' ? 12 : worker.home.y}% - 20px)`, zIndex: Math.round(worker.home.y) + 2, '--worker-color': worker.color } as CSSProperties} aria-hidden="true">
          <div className={`io-monitor${frame.workers[i].action === 'type' ? ' is-typing' : ''}`}><i /><i /><i /><span /></div>
          <div className="io-desk-top"><span className="io-keyboard" /><span className="io-mug" /></div>
          <div className="io-desk-leg io-leg-left" /><div className="io-desk-leg io-leg-right" />
          <span className="io-desk-number">{String(i + 1).padStart(2, '0')} / {worker.task}</span>
        </div>)}
        {OFFICE_WORKERS.map((worker, i) => {
          const pose = frame.workers[i];
          // Presentation coordinates keep the event routes and gait intact.
          const floorPosition = worker.id === 'frog-suit'
            ? { x: pose.position.x + 22, y: pose.position.y * 0.5 + 12 }
            : { x: Math.max(7, pose.position.x - 7), y: pose.position.y };
          const floorOffset = worker.id === 'frog-suit' ? 0 : 35;
          const shadowScale = 1 - pose.lift / 100;
          return <div key={worker.id} className="io-actor" data-action={pose.action} data-worker={worker.id}
            style={{ left: `${floorPosition.x}%`, top: `calc(${floorPosition.y}% + ${floorOffset}px)`, zIndex: Math.round(floorPosition.y) + 10, '--worker-color': worker.color, '--stagger': `${i * -0.37}s` } as CSSProperties}
            role="img" aria-label={`${worker.name} · ${worker.role} · ${pose.note || ({ idle: '在工位待命', walk: '步行', run: '跑步', hop: '跳跃', type: '整理打字', backflip: '后空翻' }[pose.action])}`}>
            <span className="io-ground-shadow" style={{ transform: `translateX(-50%) scale(${shadowScale})`, opacity: 0.6 - pose.lift / 180 }} />
            <div className="io-figure" style={{ transform: `translateY(${-pose.lift}px) rotate(${pose.rotation}deg)` }}>
              <div className="io-body"><img src={portraits[worker.id]} alt="" draggable={false} />{pose.stack && <span className="io-paper-stack" aria-hidden="true"><i /><i /><i /></span>}</div>
            </div>
            <span className="io-role-chip">{worker.role}</span>
            {pose.note && <span className="io-action-note">{pose.note}</span>}
          </div>;
        })}
        {frame.papers.map((paper, i) => <div key={i} className="io-flying-paper" style={{ left: `${paper.x}%`, top: `${paper.y}%` }} aria-hidden="true">▤<span>{i === 0 ? '市场' : '政策'}</span></div>)}
      </div>
      <div className="io-scene-caption" role="status"><span className="io-signal" /><span>{hidden ? '标签页已隐藏，工作与动画暂停' : reduced ? '减少动态已开启 · 情报按阶段直接更新' : frame.caption}</span>{waiting > 0 && !reduced && <small>{waiting} 项待交接</small>}</div>
    </section>

    <section className="io-counters" aria-label="情报处理计数">
      {STAGES.map(stage => <div key={stage.key} className={`io-counter${event?.type === stage.key ? ' is-active' : ''}`}>
        <div><span className="io-eyebrow">{stage.number} / {stage.label}</span><span className="io-stage-state">{statusLabels[snapshot.stages[stage.key].status]}</span></div>
        <strong>{snapshot.counts[stage.key].output.toLocaleString()}<small>条</small></strong>
        <span className="io-counter-detail">{stage.key === 'COLLECTED' ? `${snapshot.counts.COLLECTED.input} / ${snapshot.sources.length} 个来源已返回` : stage.key === 'ORGANISING' ? `去重 ${snapshot.counts.ORGANISING.dropped} 条` : '按市场 / 政策归档'}</span>
      </div>)}
    </section>

    <section className="io-stream" aria-labelledby="io-stream-title">
      <header className="io-stream-header"><div><span className="io-eyebrow">INCOMING INTELLIGENCE</span><h2 id="io-stream-title">实时信息流 <small>{snapshot.items.length}</small></h2></div>
        <div className="io-filters" role="group" aria-label="信息类别筛选">{(['all', 'market', 'policy'] as const).map(value => <button key={value} type="button" aria-pressed={category === value} onClick={() => setCategory(value)}>{value === 'all' ? '全部' : value === 'market' ? '市场' : '政策'}</button>)}</div>
      </header>
      {demo && <p className="io-demo-notice"><DemoBadge /> 标记内容为流程演示样本，并非真实新闻；来源参考不代表已直连该机构。</p>}
      <div className="io-stream-list">
        {!items.length ? <div className="io-empty"><span aria-hidden="true">▤</span><p>{snapshot.stages.COLLECTED.status === 'running' ? '同事们正在等待来源返回…' : '本轮暂无该类别的信息'}</p><small>仅展示情报服务返回的内容</small></div>
          : items.map(item => <article key={item.id} className="io-item">
            <div className="io-item-meta"><span className={`io-category io-${item.category}`}>{item.category === 'market' ? '市场' : '政策'}</span>{item.demo && <DemoBadge />}<span className="io-importance" aria-label={`重要性 ${item.importance} / 5`} title={`重要性 ${item.importance} / 5`}>{[1, 2, 3, 4, 5].map(level => <i key={level} className={level <= item.importance ? 'is-filled' : ''} />)}</span><time dateTime={item.publishedAt} title={dateTime(item.publishedAt)}>{dateTime(item.publishedAt)}</time></div>
            <h3>{item.url ? <a href={item.url} target="_blank" rel="noopener noreferrer">{clean(item.title)} ↗</a> : clean(item.title)}</h3>
            <p>{clean(item.brief)}</p>
            <footer><span>{clean(item.source)}</span><span>采集于 {time(item.fetchedAt)}</span></footer>
          </article>)}
      </div>
      <details className="io-sources"><summary>来源连接状态 · {snapshot.sources.length} 个信息源</summary><div>{snapshot.sources.map(source => <p key={source.source.id}><span>{source.source.name}</span><b>{source.transport === 'DEMO' ? 'DEMO' : source.transport === 'api' ? 'API' : source.transport === 'fetching' ? '采集中' : '待命'}</b><small>{source.reason || `${source.count} 条 · ${source.fetchedAt ? time(source.fetchedAt) : '等待本轮采集'}`}</small></p>)}</div></details>
    </section>
    <footer className="io-page-footer"><span>只读情报 · 不触发交易</span><span>每 45 秒更新一轮</span></footer>
  </div>;
}
