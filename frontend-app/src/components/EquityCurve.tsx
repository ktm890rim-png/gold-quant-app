import { useEffect, useMemo, useRef } from 'react';
import { TweenNumber, useMotionAllowed } from './LivingMotion';

export interface EquityCurveProps {
  /** Numeric timestamps must all use the same unit (seconds or milliseconds). */
  points: { ts: number | string; equity: number }[];
  height?: number;
  showDrawdown?: boolean;
  live?: boolean;
  summary?: boolean;
}

const CYAN = '#43d9ff';
const MONO = 'ui-monospace, SFMono-Regular, Menlo, Consolas, monospace';
const formatEquity = (value: number) =>
  value.toLocaleString('zh-CN', { minimumFractionDigits: 2, maximumFractionDigits: 2 });

export default function EquityCurve({
  points,
  height = 240,
  showDrawdown = false,
  live = false,
  summary: showSummary = true,
}: EquityCurveProps) {
  const motion = useMotionAllowed();
  const containerRef = useRef<HTMLDivElement>(null);
  const canvasRef = useRef<HTMLCanvasElement>(null);
  const chartHeight = Number.isFinite(height) ? Math.max(80, height) : 240;
  const data = useMemo(() => {
    const sorted = points
      .map(({ ts, equity }) => ({
        time: typeof ts === 'number' ? ts : ts.trim() === '' ? NaN :
          Number.isFinite(Number(ts)) ? Number(ts) : Date.parse(ts),
        equity,
      }))
      .filter(({ time, equity }) => Number.isFinite(time) && Number.isFinite(equity))
      .sort((a, b) => a.time - b.time);
    let peak = -Infinity;
    let min = Infinity;
    let max = -Infinity;
    const samples = sorted.map((point) => {
      peak = Math.max(peak, point.equity);
      min = Math.min(min, point.equity);
      max = Math.max(max, point.equity);
      return { ...point, peak };
    });
    return { samples, min, max, last: samples[samples.length - 1]?.equity };
  }, [points]);

  useEffect(() => {
    const container = containerRef.current;
    const canvas = canvasRef.current;
    if (!container || !canvas) return;
    const ctx = canvas.getContext('2d');
    if (!ctx) return;
    let frame: number | undefined;
    let disposed = false;

    const started = performance.now();
    const draw = (now: number) => {
      frame = undefined;
      if (disposed || document.hidden) return;
      const width = container.getBoundingClientRect().width;
      if (width <= 0) return;
      const dpr = Math.min(2, Math.max(1, window.devicePixelRatio || 1));
      if (canvas.width !== Math.round(width * dpr)) canvas.width = Math.round(width * dpr);
      if (canvas.height !== Math.round(chartHeight * dpr)) canvas.height = Math.round(chartHeight * dpr);
      ctx.setTransform(canvas.width / width, 0, 0, canvas.height / chartHeight, 0, 0);
      ctx.clearRect(0, 0, width, chartHeight);
      const { samples, min, max } = data;
      if (!samples.length) return;

      const left = 12;
      const right = Math.max(left + 1, width - 12);
      const top = 14;
      const bottom = chartHeight - 14;
      const range = max - min;
      const padding = range > 0 ? range * 0.1 : Math.max(Math.abs(max) * 0.01, 1);
      const low = min - padding;
      const high = max + padding;
      const firstTime = samples[0].time;
      const duration = samples[samples.length - 1].time - firstTime;
      const x = (index: number) => duration > 0
        ? left + ((samples[index].time - firstTime) / duration) * (right - left)
        : samples.length > 1
          ? left + (index / (samples.length - 1)) * (right - left)
          : (left + right) / 2;
      const y = (value: number) => bottom - ((value - low) / (high - low)) * (bottom - top);

      ctx.strokeStyle = 'rgba(140, 180, 255, 0.12)';
      ctx.lineWidth = 1;
      for (let row = 0; row < 3; row++) {
        const gridY = top + ((bottom - top) * row) / 2;
        ctx.beginPath();
        ctx.moveTo(left, gridY);
        ctx.lineTo(right, gridY);
        ctx.stroke();
      }

      const progress = motion ? Math.min(1, (now - started) / 850) : 1;
      const index = progress * (samples.length - 1);
      const lo = Math.floor(index), hi = Math.min(samples.length - 1, lo + 1);
      const headX = x(lo) + (x(hi) - x(lo)) * (index - lo);
      const headY = y(samples[lo].equity) + (y(samples[hi].equity) - y(samples[lo].equity)) * (index - lo);
      ctx.save();
      ctx.beginPath(); ctx.rect(0, 0, headX + 1, chartHeight); ctx.clip();
      const traceEquity = () => {
        ctx.moveTo(x(0), y(samples[0].equity));
        for (let i = 1; i < samples.length; i++) ctx.lineTo(x(i), y(samples[i].equity));
      };
      const fill = ctx.createLinearGradient(0, top, 0, bottom);
      fill.addColorStop(0, 'rgba(160, 107, 255, 0.30)');
      fill.addColorStop(1, 'rgba(160, 107, 255, 0.015)');
      ctx.beginPath();
      traceEquity();
      ctx.lineTo(x(samples.length - 1), bottom);
      ctx.lineTo(x(0), bottom);
      ctx.closePath();
      ctx.fillStyle = fill;
      ctx.fill();

      if (showDrawdown && samples.length > 1) {
        // Shade the actual gap from the running high-water mark to equity.
        ctx.beginPath();
        ctx.moveTo(x(0), y(samples[0].peak));
        for (let i = 1; i < samples.length; i++) ctx.lineTo(x(i), y(samples[i].peak));
        for (let i = samples.length - 1; i >= 0; i--) ctx.lineTo(x(i), y(samples[i].equity));
        ctx.closePath();
        ctx.fillStyle = 'rgba(255, 94, 122, 0.23)';
        ctx.fill();
      }

      ctx.beginPath();
      traceEquity();
      ctx.strokeStyle = CYAN;
      ctx.lineWidth = 2;
      ctx.lineJoin = 'round';
      ctx.lineCap = 'round';
      ctx.stroke();
      ctx.restore();
      const pulse = motion && live ? (Math.sin((now - started) / 360) + 1) / 2 : 0;
      ctx.beginPath();
      ctx.arc(headX, headY, 5 + pulse * 3, 0, Math.PI * 2);
      ctx.fillStyle = `rgba(67,217,255,${0.08 + pulse * 0.12})`; ctx.fill();
      ctx.beginPath();
      ctx.arc(headX, headY, 3, 0, Math.PI * 2);
      ctx.fillStyle = CYAN;
      ctx.fill();
      if (motion && (progress < 1 || live)) frame = window.requestAnimationFrame(draw);
    };

    const scheduleDraw = () => {
      if (!disposed && !document.hidden && frame === undefined) frame = window.requestAnimationFrame(draw);
    };
    const observer = typeof ResizeObserver === 'undefined' ? undefined : new ResizeObserver(scheduleDraw);
    observer?.observe(container);
    window.addEventListener('resize', scheduleDraw);

    let resolution: MediaQueryList | undefined;
    const watchDpr = () => {
      resolution?.removeEventListener('change', watchDpr);
      if (disposed) return;
      if (typeof window.matchMedia === 'function') {
        resolution = window.matchMedia(`(resolution: ${window.devicePixelRatio || 1}dppx)`);
        resolution.addEventListener('change', watchDpr);
      }
      scheduleDraw();
    };
    watchDpr();
    return () => {
      disposed = true;
      observer?.disconnect();
      window.removeEventListener('resize', scheduleDraw);
      resolution?.removeEventListener('change', watchDpr);
      if (frame !== undefined) window.cancelAnimationFrame(frame);
    };
  }, [data, chartHeight, showDrawdown, motion, live]);

  const summary = data.last === undefined ? '暂无净值数据' :
    `净值曲线，最低 ${formatEquity(data.min)}，最高 ${formatEquity(data.max)}，最新 ${formatEquity(data.last)}`;

  return (
    <div style={{ width: '100%', minWidth: 0, background: 'var(--gq-surface, #0b0e17)', borderRadius: 10 }}>
      {showSummary && data.last !== undefined && (
        <div style={{ display: 'flex', flexWrap: 'wrap', gap: '6px 20px', padding: '12px 12px 0', fontFamily: MONO, fontSize: 12, fontVariantNumeric: 'tabular-nums', color: 'var(--gq-muted, #8b93a7)' }}>
          <span>最低 MIN {formatEquity(data.min)}</span>
          <span>最高 MAX {formatEquity(data.max)}</span>
          <span style={{ color: CYAN }}>最新 LAST <TweenNumber value={data.last} digits={2} /></span>
        </div>
      )}
      <div ref={containerRef} role="img" aria-label={summary} style={{ position: 'relative', width: '100%', height: chartHeight, overflow: 'hidden' }}>
        <canvas ref={canvasRef} aria-hidden="true" style={{ display: 'block', width: '100%', height: chartHeight }} />
        {data.last === undefined && (
          <div aria-hidden="true" style={{ position: 'absolute', inset: 0, display: 'grid', placeItems: 'center', color: 'var(--gq-muted, #8b93a7)', fontSize: 14 }}>
            暂无净值数据
          </div>
        )}
      </div>
    </div>
  );
}
