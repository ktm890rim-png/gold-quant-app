export interface SampleSeries<T> { source: string; points: T[] }
/** Retain only distinct, ordered source ticks and keep provenance boundaries. */
export function retainSample<T extends { ts: number }>(previous: SampleSeries<T>, source: string, point: T | null, limit: number): SampleSeries<T> {
  const series = previous.source === source ? previous : { source, points: [] };
  if (!point || !Number.isFinite(point.ts) || point.ts <= (series.points[series.points.length - 1]?.ts ?? -Infinity)) return series;
  const keep = Math.max(0, Math.floor(limit) - 1);
  return { source, points: [...(keep ? series.points.slice(-keep) : []), point] };
}
