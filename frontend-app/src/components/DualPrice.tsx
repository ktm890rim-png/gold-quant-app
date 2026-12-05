import { useEffect, useRef, useState, useSyncExternalStore, type CSSProperties } from 'react';
import { formatPrice, getDualSnapshot, getPrimaryPrice, setPrimarySource, subscribeDual,
  type DualQuoteStatus, type PrimarySource } from '../services/quotes';

const CYAN = '#43d9ff';
const VIOLET = '#a06bff';
const panel: CSSProperties = { background: '#05060a', color: CYAN, border: '1px solid #43d9ff44', borderRadius: 8, padding: 12, minWidth: 0 };
const row: CSSProperties = { display: 'flex', alignItems: 'center', flexWrap: 'wrap', gap: 8 };
const badge: CSSProperties = { fontSize: 10, border: '1px solid currentColor', padding: '1px 5px', borderRadius: 4 };
const numeric: CSSProperties = { fontFamily: 'ui-monospace, monospace', fontVariantNumeric: 'tabular-nums' };
export const useDualQuotes = () => useSyncExternalStore(subscribeDual, getDualSnapshot, getDualSnapshot);
const stateLabel = (status: DualQuoteStatus) => status === 'demo' ? '演示' : status === 'disconnected' ? '未连接' : '已连接';
function SourceTime({ ts, stale }: { ts: number | null; stale: boolean }) {
  return <span style={{ ...row, color: VIOLET, fontSize: 10 }}>
    <span>源时间 {ts === null ? '未提供' : <time dateTime={new Date(ts).toISOString()} title={new Date(ts).toISOString()}>{new Date(ts).toLocaleString('zh-CN', { hour12: false })}</time>}</span>
    {stale && <span style={badge}>延迟</span>}
  </span>;
}
function TickPrice({ price, ts, compact }: { price: number | null; ts: number | null; compact: boolean }) {
  const previous = useRef<number | null>(null);
  const [flash, setFlash] = useState<'up' | 'down' | null>(null);
  useEffect(() => {
    const old = previous.current;
    previous.current = price;
    setFlash(price !== null && old !== null && price !== old ? price > old ? 'up' : 'down' : null);
    const timeout = window.setTimeout(() => setFlash(null), 650);
    return () => window.clearTimeout(timeout);
  }, [price, ts]);
  const color = flash === 'up' ? '#39e69b' : flash === 'down' ? '#ff5678' : CYAN;
  return <strong data-tick={flash ?? 'flat'} style={{ ...numeric, display: 'inline-block', fontSize: compact ? 18 : 28, color,
    background: flash === 'up' ? '#39e69b18' : flash === 'down' ? '#ff567818' : 'transparent', borderRadius: 4,
    textShadow: flash ? `0 0 16px ${color}` : undefined, transition: 'color 120ms, background 120ms' }}>{price === null ? '—' : formatPrice('XAUUSD', price)}</strong>;
}

/** Shared primary selection only affects quote readouts, never execution prices. */
export function PrimaryPrice() {
  const snapshot = useDualQuotes();
  const quote = snapshot[snapshot.primarySource];
  return <span data-agent-exclude="true" style={{ ...row, ...numeric }} aria-label="主价源最新价格">
    <span style={{ fontSize: 11, color: VIOLET }}>{snapshot.primarySource === 'spot' ? '现货参考' : '交易商'} · 最新</span>
    <strong>{formatPrice('XAUUSD', getPrimaryPrice(snapshot) ?? NaN)}</strong>
    {quote.status !== 'live' && <span style={badge}>{stateLabel(quote.status)}</span>}
    {quote.stale && <span style={{ ...badge, color: VIOLET }}>延迟</span>}
  </span>;
}

export default function DualPrice({ compact = false }: { compact?: boolean }) {
  const { spot, broker, primarySource } = useDualQuotes();
  return <section data-agent-exclude="true" aria-label="双源实时金价" style={{ width: '100%', margin: compact ? '4px 0' : '14px 0', color: CYAN, colorScheme: 'dark' }}>
    <div role="group" aria-label="主价源" style={{ ...row, marginBottom: 8, fontSize: 11 }}>
      <span style={{ color: VIOLET }}>主价源</span>
      {(['spot', 'broker'] as PrimarySource[]).map(source => <button key={source} type="button" aria-pressed={primarySource === source}
        onClick={() => setPrimarySource(source)} style={{ background: '#05060a', border: `1px solid ${primarySource === source ? CYAN : '#a06bff66'}`,
          color: primarySource === source ? CYAN : VIOLET, padding: '4px 10px', borderRadius: 5, cursor: 'pointer', fontSize: 11 }}>
        {source === 'spot' ? '现货参考' : '交易商'}
      </button>)}
      <span style={{ color: VIOLET, fontSize: 10 }}>1s 轮询 · 隐藏页暂停 · USD/盎司</span>
    </div>
    <div style={{ display: 'grid', gridTemplateColumns: `repeat(auto-fit, minmax(min(100%, ${compact ? 260 : 290}px), 1fr))`, gap: compact ? 6 : 10 }}>
      <article aria-label="国际现货金价 · 瑞士报价参考" style={{ ...panel, padding: compact ? 8 : 12 }}>
        <div style={{ ...row, justifyContent: 'space-between', marginBottom: 5 }}>
          <strong style={{ fontSize: compact ? 11 : 13 }}>国际现货金价 · 瑞士报价参考</strong>
          <span style={{ ...badge, color: VIOLET }}>{stateLabel(spot.status)} · {spot.transport === 'direct' ? 'direct 浏览器直连' : 'backend'}</span>
        </div>
        <TickPrice price={spot.price} ts={spot.ts} compact={compact} />
        <SourceTime ts={spot.ts} stale={spot.stale} />
        {!compact && <div style={{ fontSize: 10, color: VIOLET, marginTop: 5 }}>国际现货参考，非交易商可成交 Bid/Ask；直连数据来自 Gold API。</div>}
      </article>
      <article aria-label="交易商行情" style={{ ...panel, borderColor: '#a06bff66', padding: compact ? 8 : 12 }}>
        <div style={{ ...row, justifyContent: 'space-between', marginBottom: 6 }}>
          <strong style={{ fontSize: compact ? 11 : 13 }}>交易商行情</strong>
          <span style={{ ...badge, color: VIOLET }}>{stateLabel(broker.status)}</span>
        </div>
        <div style={{ fontSize: 11, color: VIOLET, marginBottom: 5 }}>{broker.label}</div>
        <div style={{ ...row, ...numeric, gap: compact ? 10 : 20, fontSize: compact ? 12 : 15 }}>
          <span>Bid <strong>{formatPrice('XAUUSD', broker.bid ?? NaN)}</strong></span>
          <span>Ask <strong>{formatPrice('XAUUSD', broker.ask ?? NaN)}</strong></span>
          <span>点差 <strong>{broker.spread === null ? '—' : `${broker.spread.toFixed(2)} USD`}</strong></span>
        </div>
        <SourceTime ts={broker.ts} stale={broker.stale} />
        {!compact && <div style={{ fontSize: 10, color: VIOLET, marginTop: 5 }}>{broker.status === 'demo' ? '演示行情，不代表真实可成交报价。' : broker.status === 'disconnected' ? '未连接交易商网关，暂无可成交报价。' : 'Bid/Ask 来自交易商网关。'}</div>}
      </article>
    </div>
  </section>;
}
