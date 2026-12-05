export interface AgentChartTarget {
  /** Unix timestamp in seconds, matching lightweight-charts intraday time values. */
  time: number;
  price: number;
}

export interface AgentChartPoint {
  /** Coordinates relative to the element registered by the chart. */
  x: number;
  y: number;
}

export type AgentChartResolver = (time: number, price: number) => AgentChartPoint | null;
export type AgentChartGotoListener = (point: AgentChartPoint, target: AgentChartTarget) => void;

interface GotoRequest {
  id: number;
  target: AgentChartTarget;
  onResolved?: AgentChartGotoListener;
}

interface ChartRegistration {
  resolver: AgentChartResolver;
}

let chart: ChartRegistration | null = null;
let latestGoto: GotoRequest | null = null;
let nextGotoId = 0;

function validPoint(point: AgentChartPoint | null): point is AgentChartPoint {
  return point !== null && Number.isFinite(point.x) && Number.isFinite(point.y);
}

function resolve(target: AgentChartTarget): AgentChartPoint | null {
  if (!chart || !Number.isFinite(target.time) || !Number.isFinite(target.price)) return null;
  try {
    const point = chart.resolver(target.time, target.price);
    return validPoint(point) ? point : null;
  } catch {
    // A chart can become unavailable between a request and chart teardown.
    return null;
  }
}

function resolveLatestGoto(): AgentChartPoint | null {
  if (!latestGoto) return null;
  const point = resolve(latestGoto.target);
  if (!point) return null;
  try {
    latestGoto.onResolved?.(point, { ...latestGoto.target });
  } catch {
    // A consumer failure must not interfere with chart lifecycle or other callers.
  }
  return point;
}

/** Register a chart resolver. Any unresolved latest goto is retried immediately. */
export function registerAgentChartResolver(resolver: AgentChartResolver): () => void {
  const registration = { resolver };
  chart = registration;
  resolveLatestGoto();
  return () => {
    if (chart === registration) chart = null;
  };
}

/** Resolve a one-off target against the currently mounted chart. */
export function resolveAgentChartTarget(target: AgentChartTarget): AgentChartPoint | null {
  return resolve(target);
}

/**
 * Keep only the newest requested destination. It stays queued when the chart is
 * absent or its scale cannot yet resolve the target, and is delivered at mount.
 */
export function requestAgentChartGoto(
  target: AgentChartTarget,
  onResolved?: AgentChartGotoListener,
): boolean {
  latestGoto = {
    id: ++nextGotoId,
    target: { ...target },
    onResolved,
  };
  return resolveLatestGoto() !== null;
}

/** Re-resolve the newest destination after chart data or its time scale changes. */
export function refreshAgentChartGoto(): AgentChartPoint | null {
  return resolveLatestGoto();
}
