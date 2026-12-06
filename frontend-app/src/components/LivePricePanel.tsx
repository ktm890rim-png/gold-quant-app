import { useEffect, useState } from 'react';
import { getPrimaryPrice } from '../services/quotes';
import { useDualQuotes } from './DualPrice';
import EquityCurve from './EquityCurve';
import { retainSample } from './livingSamples';

/** Retains actual source samples only. Never pads a sparse series with invented ticks. */
export default function LivePricePanel() {
  const snapshot = useDualQuotes();
  const quote = snapshot[snapshot.primarySource];
  const value = getPrimaryPrice(snapshot);
  const source = `${snapshot.primarySource}:${quote.status}`;
  const [series, setSeries] = useState<{ source: string; points: { ts: number; equity: number }[] }>({ source, points: [] });
  useEffect(() => {
    if (document.hidden) return;
    setSeries(previous => retainSample(previous, source,
      value !== null && quote.ts !== null && !quote.stale && quote.status !== 'disconnected'
        ? { ts: quote.ts, equity: value } : null, 120));
  }, [source, value, quote.ts, quote.stale, quote.status]);
  const live = quote.status !== 'disconnected' && !quote.stale;
  return <section className="ld-scan" data-feed-live={live} aria-label="实时金价采样曲线" style={{ border: '1px solid #43d9ff22', borderRadius: 9, padding: 10, background: '#080c14', margin: '10px 0' }}>
    <div style={{ display: 'flex', gap: 8, alignItems: 'center', font: '10px ui-monospace,monospace', color: '#8d9cb2' }}>
      <i className={live ? 'ld-live-dot' : ''} /> XAUUSD / {snapshot.primarySource.toUpperCase()} · {quote.status === 'demo' ? 'MOCK' : live ? 'LIVE' : 'STALE / 等待行情'} · {series.points.length} SOURCE TICKS
    </div>
    <EquityCurve points={series.source === source ? series.points : []} height={115} live={live} summary={false} />
  </section>;
}
