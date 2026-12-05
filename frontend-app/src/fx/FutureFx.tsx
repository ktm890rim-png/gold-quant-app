/**
 * FutureFx.tsx — 前沿视觉组件（追加包 #59）
 *
 * 三个自带样式的 React 组件，配合 theme-future.css 使用
 * （theme-future.css 必须在 styles.css / theme-gold.css 之后 import）：
 *
 *   <AuroraBackground/>  canvas 极光背景：金色粒子网格 + 缓慢漂移的流光线，
 *                        颜色全部取自金哨色板（古董金 / 暖绿点缀 / 暖墨底），
 *                        标签页隐藏时自动暂停、prefers-reduced-motion 时
 *                        只画一帧静态图、卸载时彻底清理。
 *   <TickerTape/>        行情跑马灯：横向无缝滚动的品种价格条，
 *                        悬停 / 触摸按住暂停，涨绿跌红沿用主题变量。
 *   <GlowStat/>          发光统计卡：数字滚动计数动画 + 金色光晕描边，
 *                        可选 sparkline 迷你走势（canvas 绘制）。
 *
 * 三个组件都只依赖 React 与 CSS 变量（--gq-* / --fx-*，带 fallback 值），
 * 不 import 任何业务 service，数据全部由 props 传入；
 * theme-future.css 缺失时组件以内联样式兜底，仍可正常显示。
 */

import {
  useEffect,
  useMemo,
  useRef,
  useState,
  type CSSProperties,
  type ReactNode,
} from 'react';

/* ================================================================== */
/* 共享类型与小工具                                                    */
/* ================================================================== */

export interface TickerItem {
  symbol: string;
  price: number;
  /** 涨跌幅，单位 %（如 0.35 表示 +0.35%） */
  change_pct: number;
  /** 价格小数位，缺省按品种猜：JPY 3 位 / 汇率 5 位 / 其余 2 位 */
  digits?: number;
  source?: 'api' | 'MOCK';
}

export interface AuroraBackgroundProps {
  /** 粒子密度系数 0.4–1.6，缺省 1（内部会再按面积与设备性能钳制） */
  density?: number;
  /** 动画速度系数，缺省 1 */
  speed?: number;
  className?: string;
  style?: CSSProperties;
}

export interface TickerTapeProps {
  items: TickerItem[];
  /** 滚完一圈的秒数，缺省 36（越小越快） */
  durationSec?: number;
  className?: string;
  style?: CSSProperties;
}

export interface GlowStatProps {
  label: string;
  value: number;
  /** 小数位，缺省 2 */
  digits?: number;
  source?: 'api' | 'MOCK';
  prefix?: string;
  suffix?: string;
  /** 副文本（如「今日 +1.24%」），也可传 ReactNode 自定义 */
  sub?: ReactNode;
  /** 涨跌语义着色：正绿 / 负红 / 不传不着色 */
  tone?: 'up' | 'down' | 'flat';
  /** 迷你走势数据（最近 N 个点），传了才画 sparkline */
  spark?: number[];
  /** 计数动画时长 ms，缺省 900 */
  durationMs?: number;
  className?: string;
  style?: CSSProperties;
}

function prefersReducedMotion(): boolean {
  return (
    typeof window !== 'undefined' &&
    typeof window.matchMedia === 'function' &&
    window.matchMedia('(prefers-reduced-motion: reduce)').matches
  );
}

function guessDigits(symbol: string, explicit?: number): number {
  if (typeof explicit === 'number') return explicit;
  const s = symbol.toUpperCase();
  if (s.includes('JPY')) return 3;
  if (/^[A-Z]{6}$/.test(s)) return 5; // EURUSD 等六字汇率对
  return 2; // XAUUSD / XAGUSD / 指数
}

function formatPrice(value: number, digits: number): string {
  return value.toLocaleString('en-US', {
    minimumFractionDigits: digits,
    maximumFractionDigits: digits,
  });
}

/* ================================================================== */
/* <AuroraBackground/> — canvas 极光 / 粒子网格背景                     */
/* ================================================================== */

interface Particle {
  x: number;
  y: number;
  vx: number;
  vy: number;
  r: number;
  /** 0 = 古董金，1 = 亮金，2 = 暖绿（少量点缀） */
  hue: number;
  tw: number; // 闪烁相位
}

const PARTICLE_COLORS = ['201, 162, 39', '227, 197, 101', '67, 166, 115'];

export function AuroraBackground(props: AuroraBackgroundProps) {
  const { density = 1, speed = 1, className, style } = props;
  const canvasRef = useRef<HTMLCanvasElement | null>(null);

  useEffect(() => {
    const canvas = canvasRef.current;
    if (!canvas) return;
    const ctx = canvas.getContext('2d');
    if (!ctx) return;

    const reduced = prefersReducedMotion();
    let raf = 0;
    let running = true;
    let width = 0;
    let height = 0;
    let particles: Particle[] = [];
    let t = 0;

    const resize = () => {
      const parent = canvas.parentElement;
      const rect = parent
        ? parent.getBoundingClientRect()
        : { width: window.innerWidth, height: window.innerHeight };
      const dpr = Math.min(window.devicePixelRatio || 1, 2);
      width = Math.max(1, Math.floor(rect.width));
      height = Math.max(1, Math.floor(rect.height));
      canvas.width = Math.floor(width * dpr);
      canvas.height = Math.floor(height * dpr);
      canvas.style.width = `${width}px`;
      canvas.style.height = `${height}px`;
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
      seed();
    };

    const seed = () => {
      // 面积定数量：约每 26000 px² 一个粒子，钳制 36–110 个
      const base = Math.round((width * height) / 26000);
      const count = Math.max(
        24,
        Math.min(110, Math.round(base * Math.max(0.4, Math.min(1.6, density)))),
      );
      particles = Array.from({ length: count }, (_, i) => ({
        x: Math.random() * width,
        y: Math.random() * height,
        vx: (Math.random() - 0.5) * 0.14,
        vy: (Math.random() - 0.5) * 0.1,
        r: 0.7 + Math.random() * 1.5,
        hue: i % 11 === 10 ? 2 : i % 3,
        tw: Math.random() * Math.PI * 2,
      }));
    };

    const drawGrid = () => {
      // 细网格点阵（与 theme-future.css 的 .fx-aurora-shell 网格呼应）
      const gap = 56;
      ctx.fillStyle = 'rgba(227, 197, 101, 0.05)';
      for (let x = gap / 2; x < width; x += gap) {
        for (let y = gap / 2; y < height; y += gap) {
          ctx.fillRect(x, y, 1, 1);
        }
      }
    };

    const drawFlow = () => {
      // 三条缓慢漂移的流光曲线（正弦叠加），极光的「光带」
      for (let band = 0; band < 3; band += 1) {
        const baseY = height * (0.22 + band * 0.26);
        const amp = 26 + band * 14;
        const phase = t * (0.11 + band * 0.045) + band * 2.1;
        const grad = ctx.createLinearGradient(0, 0, width, 0);
        grad.addColorStop(0, 'rgba(201, 162, 39, 0)');
        grad.addColorStop(0.5, `rgba(201, 162, 39, ${0.1 - band * 0.024})`);
        grad.addColorStop(1, 'rgba(201, 162, 39, 0)');
        ctx.strokeStyle = grad;
        ctx.lineWidth = 34 - band * 8;
        ctx.beginPath();
        for (let x = 0; x <= width; x += 14) {
          const y =
            baseY +
            Math.sin(x / 300 + phase) * amp +
            Math.sin(x / 130 - phase * 1.4) * amp * 0.35;
          if (x === 0) ctx.moveTo(x, y);
          else ctx.lineTo(x, y);
        }
        ctx.stroke();
      }
    };

    const drawParticles = () => {
      // 近距离粒子连线（网格感）
      const linkDist = 110;
      ctx.lineWidth = 1;
      for (let i = 0; i < particles.length; i += 1) {
        const a = particles[i];
        for (let j = i + 1; j < particles.length; j += 1) {
          const b = particles[j];
          const dx = a.x - b.x;
          const dy = a.y - b.y;
          const d2 = dx * dx + dy * dy;
          if (d2 < linkDist * linkDist) {
            const alpha = 0.09 * (1 - Math.sqrt(d2) / linkDist);
            ctx.strokeStyle = `rgba(201, 162, 39, ${alpha.toFixed(3)})`;
            ctx.beginPath();
            ctx.moveTo(a.x, a.y);
            ctx.lineTo(b.x, b.y);
            ctx.stroke();
          }
        }
      }
      for (const p of particles) {
        const twinkle = 0.55 + 0.45 * Math.sin(t * 1.6 + p.tw);
        ctx.fillStyle = `rgba(${PARTICLE_COLORS[p.hue]}, ${(
          0.5 * twinkle
        ).toFixed(3)})`;
        ctx.beginPath();
        ctx.arc(p.x, p.y, p.r, 0, Math.PI * 2);
        ctx.fill();
      }
    };

    const step = () => {
      t += 0.016 * speed;
      ctx.clearRect(0, 0, width, height);
      drawFlow();
      drawGrid();
      for (const p of particles) {
        p.x += p.vx * speed;
        p.y += p.vy * speed;
        if (p.x < -4) p.x = width + 4;
        if (p.x > width + 4) p.x = -4;
        if (p.y < -4) p.y = height + 4;
        if (p.y > height + 4) p.y = -4;
      }
      drawParticles();
    };

    const loop = () => {
      if (!running) return;
      step();
      raf = requestAnimationFrame(loop);
    };

    const onVisibility = () => {
      if (document.hidden) {
        running = false;
        cancelAnimationFrame(raf);
      } else if (!reduced) {
        running = true;
        raf = requestAnimationFrame(loop);
      }
    };

    resize();
    if (reduced) {
      // 减少动态：只画一帧静态画面，不启动循环
      step();
    } else {
      raf = requestAnimationFrame(loop);
    }

    const ro =
      typeof ResizeObserver !== 'undefined'
        ? new ResizeObserver(() => resize())
        : null;
    if (ro && canvas.parentElement) ro.observe(canvas.parentElement);
    else window.addEventListener('resize', resize);
    document.addEventListener('visibilitychange', onVisibility);

    return () => {
      running = false;
      cancelAnimationFrame(raf);
      if (ro) ro.disconnect();
      else window.removeEventListener('resize', resize);
      document.removeEventListener('visibilitychange', onVisibility);
    };
  }, [density, speed]);

  return (
    <canvas
      ref={canvasRef}
      aria-hidden="true"
      className={className ? `fx-aurora-canvas ${className}` : 'fx-aurora-canvas'}
      style={{
        position: 'absolute',
        inset: 0,
        zIndex: 0,
        pointerEvents: 'none',
        ...style,
      }}
    />
  );
}

/* ================================================================== */
/* <TickerTape/> — 行情跑马灯                                          */
/* ================================================================== */

/*
 * 跑马灯 keyframes 注入：组件自带 <style>，保证不依赖 theme-future.css
 * 也能滚动；动画名带 gqfx 前缀避免与全局冲突。同名 keyframes 多个实例
 * 重复注入是无害的（后者覆盖同名定义，内容一致）。
 */
const TAPE_STYLE = `
@keyframes gqfx-tape-scroll {
  from { transform: translateX(0); }
  to { transform: translateX(-50%); }
}
@media (prefers-reduced-motion: reduce) {
  .gqfx-tape-track { animation: none !important; }
}
`;

export function TickerTape(props: TickerTapeProps) {
  const { items, durationSec = 36, className, style } = props;
  const [paused, setPaused] = useState(false);

  // 内容复制一份首尾相接，translateX(-50%) 即无缝一圈
  const doubled = useMemo(() => [...items, ...items], [items]);

  if (items.length === 0) return null;

  return (
    <div
      className={className}
      role="marquee"
      aria-label="行情，MOCK 表示演示或未确认报价"
      onMouseEnter={() => setPaused(true)}
      onMouseLeave={() => setPaused(false)}
      onFocus={() => setPaused(true)}
      onBlur={() => setPaused(false)}
      tabIndex={0}
      onTouchStart={() => setPaused(true)}
      onTouchEnd={() => setPaused(false)}
      style={{
        overflow: 'hidden',
        whiteSpace: 'nowrap',
        borderTop: '1px solid var(--fx-glass-border, rgba(227,197,101,0.16))',
        borderBottom:
          '1px solid var(--fx-glass-border, rgba(227,197,101,0.16))',
        background: 'rgba(23, 19, 16, 0.6)',
        padding: '6px 0',
        WebkitMaskImage:
          'linear-gradient(90deg, transparent, #000 4%, #000 96%, transparent)',
        maskImage:
          'linear-gradient(90deg, transparent, #000 4%, #000 96%, transparent)',
        ...style,
      }}
    >
      <style>{TAPE_STYLE}</style>
      <div
        className="gqfx-tape-track"
        style={{
          display: 'inline-flex',
          gap: 34,
          paddingRight: 34,
          willChange: 'transform',
          animation: `gqfx-tape-scroll ${durationSec}s linear infinite`,
          animationPlayState: paused ? 'paused' : 'running',
        }}
      >
        {doubled.map((it, idx) => {
          const up = it.change_pct >= 0;
          const color = up
            ? 'var(--gq-up, #43a673)'
            : 'var(--gq-down, #d9534f)';
          return (
            <span
              key={`${it.symbol}-${idx}`}
              style={{
                display: 'inline-flex',
                alignItems: 'baseline',
                gap: 7,
                fontSize: 12,
              }}
            >
              <span
                style={{
                  color: 'var(--gq-gold-bright, #e3c565)',
                  fontWeight: 700,
                  letterSpacing: '0.06em',
                }}
              >
                {it.symbol}{it.source === 'MOCK' ? ' · MOCK' : ''}
              </span>
              <span
                className="fx-mono"
                style={{ color: 'var(--gq-text, #ece5d8)', fontWeight: 600 }}
              >
                {formatPrice(it.price, guessDigits(it.symbol, it.digits))}
              </span>
              <span
                className="fx-mono"
                style={{ color, fontSize: 11, fontWeight: 600 }}
              >
                {up ? '▲' : '▼'} {up ? '+' : ''}
                {it.change_pct.toFixed(2)}%
              </span>
            </span>
          );
        })}
      </div>
    </div>
  );
}

/* ================================================================== */
/* <GlowStat/> — 发光统计卡（计数动画 + 可选 sparkline）                 */
/* ================================================================== */

function useCountUp(target: number, durationMs: number): number {
  const [display, setDisplay] = useState(0);
  const prevRef = useRef(0);

  useEffect(() => {
    const from = prevRef.current;
    const to = target;
    if (from === to) {
      setDisplay(to);
      return;
    }
    if (prefersReducedMotion() || durationMs <= 0) {
      prevRef.current = to;
      setDisplay(to);
      return;
    }
    let raf = 0;
    const started = performance.now();
    const tick = (now: number) => {
      const p = Math.min(1, (now - started) / durationMs);
      const eased = 1 - Math.pow(1 - p, 3); // easeOutCubic
      const value = from + (to - from) * eased;
      setDisplay(value);
      if (p < 1) {
        raf = requestAnimationFrame(tick);
      } else {
        prevRef.current = to;
      }
    };
    raf = requestAnimationFrame(tick);
    return () => {
      prevRef.current = to;
      cancelAnimationFrame(raf);
    };
  }, [target, durationMs]);

  return display;
}

function Sparkline({ data, tone }: { data: number[]; tone?: string }) {
  const ref = useRef<HTMLCanvasElement | null>(null);

  useEffect(() => {
    const canvas = ref.current;
    if (!canvas || data.length < 2) return;
    const ctx = canvas.getContext('2d');
    if (!ctx) return;
    const dpr = Math.min(window.devicePixelRatio || 1, 2);
    const w = canvas.clientWidth || 96;
    const h = canvas.clientHeight || 28;
    canvas.width = w * dpr;
    canvas.height = h * dpr;
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.clearRect(0, 0, w, h);

    const min = Math.min(...data);
    const max = Math.max(...data);
    const span = max - min || 1;
    const pad = 2;
    const x = (i: number) => pad + (i / (data.length - 1)) * (w - pad * 2);
    const y = (v: number) => pad + (1 - (v - min) / span) * (h - pad * 2);
    const stroke =
      tone === 'down' ? '#d9534f' : tone === 'up' ? '#43a673' : '#e3c565';

    // 面积填充
    ctx.beginPath();
    data.forEach((v, i) => {
      if (i === 0) ctx.moveTo(x(i), y(v));
      else ctx.lineTo(x(i), y(v));
    });
    ctx.strokeStyle = stroke;
    ctx.lineWidth = 1.6;
    ctx.stroke();
    ctx.lineTo(x(data.length - 1), h);
    ctx.lineTo(x(0), h);
    ctx.closePath();
    ctx.fillStyle =
      tone === 'down'
        ? 'rgba(217, 83, 79, 0.14)'
        : tone === 'up'
          ? 'rgba(67, 166, 115, 0.14)'
          : 'rgba(201, 162, 39, 0.14)';
    ctx.fill();

    // 末点光点
    ctx.beginPath();
    ctx.arc(x(data.length - 1), y(data[data.length - 1]), 2.2, 0, Math.PI * 2);
    ctx.fillStyle = stroke;
    ctx.fill();
  }, [data, tone]);

  return (
    <canvas
      ref={ref}
      aria-hidden="true"
      style={{ width: '100%', height: 28, display: 'block', marginTop: 6 }}
    />
  );
}

export function GlowStat(props: GlowStatProps) {
  const {
    label,
    value,
    digits = 2,
    prefix = '',
    suffix = '',
    sub,
    tone,
    spark,
    durationMs = 900,
    className,
    style,
  } = props;
  const animated = useCountUp(value, durationMs);
  const valueColor =
    tone === 'up'
      ? 'var(--gq-up, #43a673)'
      : tone === 'down'
        ? 'var(--gq-down, #d9534f)'
        : 'var(--text-strong, #f7f1e3)';

  return (
    <div
      className={className ? `card fx-glass fx-enter ${className}` : 'card fx-glass fx-enter'}
      style={{
        position: 'relative',
        overflow: 'hidden',
        ...style,
      }}
    >
      {/* 顶部金色光线 */}
      <div
        aria-hidden="true"
        style={{
          position: 'absolute',
          top: 0,
          left: '12%',
          right: '12%',
          height: 1,
          background:
            'linear-gradient(90deg, transparent, rgba(227,197,101,0.75), transparent)',
          pointerEvents: 'none',
        }}
      />
      <div className="card-title fx-display" style={{ marginBottom: 4 }}>
        {label}
      </div>
      <div
        className="fx-mono"
        style={{
          fontSize: 22,
          fontWeight: 700,
          lineHeight: 1.15,
          color: valueColor,
          textShadow: '0 0 18px var(--fx-glow-gold-soft, rgba(201,162,39,0.18))',
        }}
      >
        {prefix}
        {formatPrice(animated, digits)}
        {suffix}
      </div>
      {sub ? (
        <div
          className="stat-label"
          style={{ marginTop: 3, fontSize: 11 }}
        >
          {sub}
        </div>
      ) : null}
      {spark && spark.length > 1 ? <Sparkline data={spark} tone={tone} /> : null}
    </div>
  );
}

export default GlowStat;
