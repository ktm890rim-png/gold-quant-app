import { useEffect, useState } from 'react';
import { fetchFeedStatus } from '../services/feedStatus';
import type { FeedQuality, FeedStatusSnapshot } from '../services/feedStatus';

const CYAN = '#43d9ff';
const VIOLET = '#a06bff';
const BLACK = '#05060a';

function formatAge(ageMs: number | null): string {
  if (ageMs === null) return '未上报';
  if (ageMs < 1000) return `${Math.round(ageMs)} ms`;
  if (ageMs < 60_000) return `${(ageMs / 1000).toFixed(1)} 秒`;
  return `${(ageMs / 60_000).toFixed(1)} 分钟`;
}

function formatWarning(value: boolean | null): string {
  if (value === null) return '未上报';
  return value ? '有警告' : '无';
}

function qualityColor(quality: FeedQuality): string {
  return quality === '正常' ? CYAN : VIOLET;
}

function QualityBadge({ quality }: { quality: FeedQuality }) {
  return (
    <span
      style={{
        border: `1px solid ${qualityColor(quality)}`,
        borderRadius: 999,
        color: qualityColor(quality),
        padding: '2px 8px',
        fontSize: 11,
        fontWeight: 700,
        whiteSpace: 'nowrap',
      }}
    >
      {quality}
    </span>
  );
}

export interface FeedStatusPanelProps {
  compact?: boolean;
  pollMs?: number;
}

export default function FeedStatusPanel({ compact = false, pollMs = 15_000 }: FeedStatusPanelProps) {
  const [status, setStatus] = useState<FeedStatusSnapshot | null>(null);

  useEffect(() => {
    let mounted = true;
    const refresh = async () => {
      if (document.hidden) return;
      const next = await fetchFeedStatus();
      if (mounted && !document.hidden) setStatus(next);
    };
    const resume = () => { if (!document.hidden) void refresh(); };
    document.addEventListener('visibilitychange', resume);
    void refresh();
    const timer = window.setInterval(() => void refresh(), pollMs);
    return () => {
      mounted = false;
      document.removeEventListener('visibilitychange', resume);
      window.clearInterval(timer);
    };
  }, [pollMs]);

  const quality = status?.quality ?? '延迟';
  const badge = <QualityBadge quality={quality} />;
  const mockBadge = status?.isMock ? (
    <span style={{ color: VIOLET, fontSize: 10, fontWeight: 800, letterSpacing: 0.6 }}>MOCK</span>
  ) : null;

  if (compact) {
    return (
      <span
        title={status ? `行情源：${quality} · ${status.backendHealth}` : '行情源状态加载中'}
        aria-label={status ? `行情源质量：${quality}${status.isMock ? '，MOCK' : ''}` : '行情源状态加载中'}
        style={{
          display: 'inline-flex',
          alignItems: 'center',
          gap: 6,
          border: `1px solid ${qualityColor(quality)}`,
          borderRadius: 999,
          padding: '3px 8px',
          background: BLACK,
          color: CYAN,
          fontSize: 11,
          whiteSpace: 'nowrap',
        }}
      >
        Feed {status ? badge : <span style={{ color: VIOLET }}>加载中</span>} {mockBadge}
      </span>
    );
  }

  return (
    <section
      aria-label="行情数据源状态"
      style={{
        marginTop: 16,
        padding: 14,
        borderRadius: 12,
        border: `1px solid ${qualityColor(quality)}`,
        background: BLACK,
        color: CYAN,
        boxShadow: `0 0 18px ${qualityColor(quality)}22`,
      }}
    >
      <div style={{ display: 'flex', alignItems: 'center', gap: 10, flexWrap: 'wrap', marginBottom: 10 }}>
        <strong style={{ color: CYAN, fontSize: 14 }}>行情数据源健康</strong>
        {badge}
        {mockBadge}
        <span style={{ color: VIOLET, fontSize: 11, marginLeft: 'auto' }}>
          后端健康：{status?.backendHealth ?? '加载中'}
        </span>
      </div>
      {!status ? (
        <div style={{ color: VIOLET, fontSize: 12 }}>正在读取 /feed/status 与 /health…</div>
      ) : (
        <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(250px, 1fr))', gap: 10 }}>
          {status.sources.map((source, index) => (
            <article
              key={`${source.name}-${index}`}
              style={{ border: `1px solid ${VIOLET}66`, borderRadius: 8, padding: 10, background: BLACK }}
            >
              <div style={{ display: 'flex', justifyContent: 'space-between', gap: 8, alignItems: 'center', marginBottom: 8 }}>
                <strong style={{ color: CYAN, fontSize: 12, overflowWrap: 'anywhere' }}>{source.name}</strong>
                <QualityBadge quality={source.quality} />
              </div>
              <div style={{ display: 'grid', gridTemplateColumns: '1fr auto', gap: '5px 12px', fontSize: 11 }}>
                <span style={{ color: VIOLET }}>延迟</span>
                <span>{source.latencyMs === null ? '未上报' : `${source.latencyMs.toFixed(0)} ms`}</span>
                <span style={{ color: VIOLET }}>最近 K 线年龄</span>
                <span>{formatAge(source.lastBarAgeMs)}</span>
                <span style={{ color: VIOLET }}>缺口警告</span>
                <span>{formatWarning(source.gapWarning)}</span>
                <span style={{ color: VIOLET }}>平线警告</span>
                <span>{formatWarning(source.flatBarWarning)}</span>
              </div>
              {source.detail && <div style={{ marginTop: 7, color: VIOLET, fontSize: 11 }}>{source.detail}</div>}
            </article>
          ))}
        </div>
      )}
      {status?.isMock && (
        <div style={{ color: VIOLET, fontSize: 11, marginTop: 9 }}>
          后端不可达，以上为本地 MOCK 演示状态，不代表实际行情源。
        </div>
      )}
    </section>
  );
}
