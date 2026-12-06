import { TweenNumber, useMotionAllowed } from './LivingMotion';
import { useEffect, useState } from 'react';

export const FUNNEL_STAGES = ['扫描', '信号', 'AI研判', '议会', '风控', '执行', '管仓'] as const;
export interface PipelineFunnelProps {
  /** 按七阶段顺序传入计数。null 表示未知，0 表示确定为零。 */
  counts?: readonly (number | null)[] | null;
}
const COLORS = ['#43d9ff', '#59c2ff', '#7aa0ff', '#a06bff', '#bd68ec', '#df61ca', '#ff5ea8'];
const MONO = 'ui-monospace, SFMono-Regular, Menlo, Consolas, monospace';

export default function PipelineFunnel({ counts }: PipelineFunnelProps) {
  const motion = useMotionAllowed();
  const [ready, setReady] = useState(false);
  useEffect(() => {
    const frame = requestAnimationFrame(() => setReady(true));
    return () => cancelAnimationFrame(frame);
  }, []);
  const values = FUNNEL_STAGES.map((_, i) => {
    const n = counts?.[i];
    return typeof n === 'number' && Number.isFinite(n) && n >= 0 ? Math.floor(n) : null;
  });
  const maximum = Math.max(1, ...values.map(n => n ?? 0));
  return (
    <div className="gq-analytics-funnel">
      <style>{`
        .gq-analytics-funnel .gq-funnel-fill { transform-origin:left; transition: transform 700ms cubic-bezier(.2,.8,.2,1); }
        @media (prefers-reduced-motion: reduce) {
          .gq-analytics-funnel .gq-funnel-fill { transition: none; }
        }
      `}</style>
      <ol aria-label="信号七阶段转化漏斗" style={{ listStyle: 'none', margin: 0, padding: 0, display: 'grid', gap: 14 }}>
        {FUNNEL_STAGES.map((stage, i) => {
          const n = values[i];
          const previous = i > 0 ? values[i - 1] : null;
          const conversion = n !== null && previous !== null && previous > 0 ? n / previous * 100 : null;
          const width = n === null ? 0 : n / maximum * 100;
          return (
            <li key={stage}>
              <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'baseline', gap: 8, fontSize: 12, marginBottom: 6 }}>
                <span style={{ color: '#d9e4f4' }}><span style={{ color: COLORS[i], fontFamily: MONO, marginRight: 8 }}>{String(i + 1).padStart(2, '0')}</span>{stage}</span>
                <span style={{ display: 'flex', gap: 12, alignItems: 'baseline', fontFamily: MONO, fontVariantNumeric: 'tabular-nums' }}>
                  <strong style={{ color: '#edf6ff', fontSize: 16 }}>{n === null ? '—' : <TweenNumber value={n} />}</strong>
                  <span style={{ width: 66, textAlign: 'right', color: '#8d9cb2', fontSize: 11 }} title={i === 0 ? '漏斗入口' : '本阶段次数 / 上一阶段次数'}>
                    {i === 0 ? '入口' : conversion === null ? '—' : `${conversion.toFixed(1)}%`}
                  </span>
                </span>
              </div>
              <div role="meter" aria-label={`${stage}计数`} aria-valuemin={0} aria-valuemax={maximum}
                aria-valuenow={n ?? undefined} aria-valuetext={n === null ? '暂无数据' : `${n} 次`}
                style={{ height: 11, background: '#121b2a', borderRadius: 3, overflow: 'hidden' }}>
                <div className="gq-funnel-fill" style={{ height: '100%', width: '100%', transform: `scaleX(${ready || !motion ? width / 100 : 0})`,
                  background: `linear-gradient(90deg, ${COLORS[i]}66, ${COLORS[i]})`, boxShadow: `0 0 12px ${COLORS[i]}33` }} />
              </div>
            </li>
          );
        })}
      </ol>
      <p style={{ color: '#8d9cb2', fontSize: 11, lineHeight: 1.7, margin: '16px 0 0' }}>
        转化率 = 本阶段 / 上阶段；次数口径，非去重信号。管仓可重复计次，比例可能超过 100%。
      </p>
    </div>
  );
}
