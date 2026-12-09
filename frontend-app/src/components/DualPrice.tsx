import { useEffect, useState, useSyncExternalStore, type CSSProperties } from 'react';
import { formatPrice, getDualSnapshot, getPrimaryPrice, setPrimarySource, subscribeDual,
  type DualQuoteStatus, type PrimarySource } from '../services/quotes';

import { retainSample } from './livingSamples';
import { RollingPrice, useMotionAllowed } from './LivingMotion';

const CYAN = '#43d9ff';
const VIOLET = '#a06bff';
const panel: CSSProperties = { background: '#05060a', color: CYAN, border: '1px solid #43d9ff44', borderRadius: 8, padding: 12, minWidth: 0 };
const row: CSSProperties = { display: 'flex', alignItems: 'center', flexWrap: 'wrap', gap: 8 };
const badge: CSSProperties = { fontSize: 10, border: '1px solid currentColor', padding: '1px 5px', borderRadius: 4 };
const numeric: CSSProperties = { fontFamily: 'ui-monospace, monospace', fontVariantNumeric: 'tabular-nums' };
export const useDualQuotes = () => useSyncExternalStore(subscribeDual, getDualSnapshot, getDualSnapshot);
const stateLabel = (status: DualQuoteStatus) => status === 'disconnected' ? '无行情' : status === 'closed' ? '休市' : status === 'delayed' ? '延迟' : status === 'stale' ? 'stale' : '已连接';
function SourceTime({ ts, stale }: { ts: number | null; stale: boolean }) {
  return <span style={{ ...row, color: VIOLET, fontSize: 10 }}>
    <span>源时间 {ts === null ? '未提供' : <time dateTime={new Date(ts).toISOString()} title={new Date(ts).toISOString()}>{new Date(ts).toLocaleString('zh-CN', { hour12: false })}</time>}</span>
    {stale && <span style={badge}>延迟</span>}
  </span>;
}
function TickPrice({ price, ts, compact }: { price: number | null; ts: number | null; compact: boolean }) {
  return <strong data-agent-exclude="true" style={{ ...numeric, display: 'inline-block', fontSize: compact ? 18 : 28 }}>
    <RollingPrice value={price} tick={ts} />
  </strong>;
}
function PriceTape({ price, ts, source, live }: { price: number | null; ts: number | null; source: string; live: boolean }) {
  const motion = useMotionAllowed();
  const [history, setHistory] = useState<{ source: string; points: { price: number; ts: number }[] }>({ source, points: [] });
  useEffect(() => {
    if (document.hidden) return;
    setHistory(previous => retainSample(previous, source,
      price !== null && ts !== null && live ? { price, ts } : null, 6));
  }, [price, ts, source, live]);
  return <div className="ld-tape" aria-label="最近六次源报价">
    <div className="ld-tape-track" key={history.points.map(p => p.ts).join(':')} data-moving={motion && live}>
      {history.source === source && history.points.map((p, i) => <span key={`${p.ts}:${i}`}>{formatPrice('XAUUSD', p.price)}</span>)}
    </div>
  </div>;
}

/** Shared primary selection only affects quote readouts, never execution prices. */
export function PrimaryPrice() {
  const snapshot = useDualQuotes();
  const quote = snapshot[snapshot.primarySource];
  return <span data-agent-exclude="true" style={{ ...row, ...numeric }} aria-label="主价源最新价格">
    <span style={{ fontSize: 11, color: VIOLET }}>{snapshot.primarySource === 'spot' ? '现货参考' : '交易商'} · 最新</span>
    <strong><RollingPrice key={snapshot.primarySource} value={getPrimaryPrice(snapshot)} tick={quote.ts} active={!quote.stale} /></strong>
    {quote.status !== 'live' && <span style={badge}>{stateLabel(quote.status)}</span>}
    {quote.stale && <span style={{ ...badge, color: VIOLET }}>延迟</span>}
  </span>;
}

export default function DualPrice({ compact = false, spotAnchor }: { compact?: boolean; spotAnchor?: 'chart' }) {
  const { spot, broker, primarySource } = useDualQuotes();
  const motion = useMotionAllowed();
  return <section data-motion={motion} data-agent-exclude={spotAnchor ? undefined : "true"} aria-label="双源实时金价" style={{ width: '100%', margin: compact ? '4px 0' : '14px 0', color: CYAN, colorScheme: 'dark' }}>
    <div data-agent-exclude="true" role="group" aria-label="主价源" style={{ ...row, marginBottom: 8, fontSize: 11 }}>
      <span style={{ color: VIOLET }}>主价源</span>
      {(['spot', 'broker'] as PrimarySource[]).map(source => <button key={source} type="button" aria-pressed={primarySource === source}
        onClick={() => setPrimarySource(source)} style={{ background: '#05060a', border: `1px solid ${primarySource === source ? CYAN : '#a06bff66'}`,
          color: primarySource === source ? CYAN : VIOLET, padding: '4px 10px', borderRadius: 5, cursor: 'pointer', fontSize: 11 }}>
        {source === 'spot' ? '现货参考' : '交易商'}
      </button>)}
      <span style={{ color: VIOLET, fontSize: 10 }}>Bitget CFD 为主价源 · 1s 轮询 · USD/盎司</span>
    </div>
    <div style={{ display: 'grid', gridTemplateColumns: `repeat(auto-fit, minmax(min(100%, ${compact ? 260 : 290}px), 1fr))`, gap: compact ? 6 : 10 }}>
      <article data-agent-anchor={spotAnchor} aria-label="国际现货金价 · 瑞士报价参考" style={{ ...panel, padding: compact ? 8 : 12 }}>
        <div style={{ ...row, justifyContent: 'space-between', marginBottom: 5 }}>
          <strong style={{ fontSize: compact ? 11 : 13 }}>行情：国际现货金价 · 对照参考</strong>
          <span style={{ ...badge, color: VIOLET }}>gold-api.com · {spot.status === 'live' && !spot.stale ? '实时' : 'STALE / 未连接'} · {spot.transport === 'direct' ? 'direct 浏览器直连' : 'backend'}</span>
        </div>
        <TickPrice price={spot.price} ts={spot.ts} compact={compact} />
        <PriceTape price={spot.price} ts={spot.ts} source={`spot:${spot.status}`} live={!spot.stale && spot.status !== 'disconnected'} />
        <SourceTime ts={spot.ts} stale={spot.stale} />
        {!compact && <div style={{ fontSize: 10, color: VIOLET, marginTop: 5 }}>国际现货参考，非交易商可成交 Bid/Ask；直连数据来自 Gold API。</div>}
      </article>
      <article data-agent-exclude="true" aria-label="交易商行情" style={{ ...panel, borderColor: '#a06bff66', padding: compact ? 8 : 12 }}>
        <div style={{ ...row, justifyContent: 'space-between', marginBottom: 6 }}>
          <strong style={{ fontSize: compact ? 11 : 13 }}>Bitget CFD XAUUSD.s · 与 MT5/策略研究 App 同源</strong>
          <span style={{ ...badge, color: VIOLET }}>{stateLabel(broker.status)}</span>
        </div>
        <div style={{ fontSize: 11, color: VIOLET, marginBottom: 5 }}>{broker.label}</div>
        <div style={{ ...row, ...numeric, gap: compact ? 10 : 20, fontSize: compact ? 12 : 15 }}>
          <span>Bid <strong><RollingPrice value={broker.bid} tick={broker.ts} /></strong></span>
          <span>Ask <strong><RollingPrice value={broker.ask} tick={broker.ts} /></strong></span>
          <span>点差 <strong className="ld-spread" data-feed-live={!broker.stale && broker.status !== 'disconnected'}>{broker.spread === null ? '—' : `${broker.spread.toFixed(2)} USD`}</strong></span>
        </div>
        <PriceTape price={broker.bid === null || broker.ask === null ? null : (broker.bid + broker.ask) / 2} ts={broker.ts} source={`broker:${broker.status}`} live={!broker.stale && broker.status !== 'disconnected'} />
        <SourceTime ts={broker.ts} stale={broker.stale} />
        {!compact && <div style={{ fontSize: 10, color: VIOLET, marginTop: 5 }}>{broker.status === 'disconnected' ? 'Bitget 暂无可用报价，保留最后源时间，不重定日期。' : 'Bid/Ask/Spread 来自公开 Bitget CFD 行情。'}</div>}
      </article>
    </div>
  </section>;
}
