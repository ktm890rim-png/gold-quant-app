import { useEffect, useRef, useSyncExternalStore } from 'react';
import './living-motion.css';

import { getMotionAllowed, subscribeMotion } from './livingMotionStore';

export const useMotionAllowed = () => useSyncExternalStore(subscribeMotion, getMotionAllowed, () => false);

export function TweenNumber({ value, digits = 0, signed = false, active = true }: {
  value: number; digits?: number; signed?: boolean; active?: boolean;
}) {
  const ref = useRef<HTMLSpanElement>(null);
  const current = useRef(value);
  const allowed = useMotionAllowed() && active;
  const format = (n: number) => `${signed && n >= 0 ? '+' : ''}${n.toLocaleString('en-US', {
    minimumFractionDigits: digits, maximumFractionDigits: digits,
  })}`;
  useEffect(() => {
    let frame = 0;
    const from = current.current;
    const start = performance.now();
    const draw = (now: number) => {
      const t = allowed ? Math.min(1, (now - start) / 250) : 1;
      current.current = from + (value - from) * (1 - (1 - t) ** 3);
      if (ref.current) ref.current.textContent = format(current.current);
      if (t < 1) frame = requestAnimationFrame(draw);
    };
    if (allowed && value !== from) frame = requestAnimationFrame(draw);
    else draw(start + 250);
    return () => cancelAnimationFrame(frame);
  }, [value, digits, signed, allowed]);
  return <span ref={ref}>{format(value)}</span>;
}

/** Each changed digit swaps vertically; unchanged digits stay still. */
export function RollingPrice({ value, digits = 2, tick, active = true }: {
  value: number | null; digits?: number; tick?: string | number | null; active?: boolean;
}) {
  const allowed = useMotionAllowed() && active;
  const previous = useRef(value);
  const old = previous.current;
  const text = value === null ? '—' : value.toLocaleString('en-US', { minimumFractionDigits: digits, maximumFractionDigits: digits });
  const direction = old !== null && value !== null && old !== value ? value > old ? 'up' : 'down' : 'flat';
  useEffect(() => { previous.current = value; }, [value]);
  return <span className="ld-price" aria-label={text} data-tick={allowed ? direction : 'flat'}>
    <span key={`${value}:${tick}`} className={allowed && direction !== 'flat' ? `ld-price-flash ld-${direction}` : ''} aria-hidden="true">
      {text}
    </span>
  </span>;
}
