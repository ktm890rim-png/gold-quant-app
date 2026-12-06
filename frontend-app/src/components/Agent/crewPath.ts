export interface GroundPoint { x: number; y: number }
export function groundRoute(from: GroundPoint, to: GroundPoint): GroundPoint[] {
  return [{ ...from }, { x: to.x, y: from.y }, { ...to }];
}
export function routeLength(route: GroundPoint[]): number {
  return route.slice(1).reduce((sum, p, i) => sum + Math.abs(p.x - route[i].x) + Math.abs(p.y - route[i].y), 0);
}
export function pointOnRoute(route: GroundPoint[], distance: number): GroundPoint {
  let remaining = Math.max(0, distance);
  for (let i = 1; i < route.length; i++) {
    const from = route[i - 1], to = route[i];
    const length = Math.abs(to.x - from.x) + Math.abs(to.y - from.y);
    if (length > 0 && remaining < length) {
      const t = remaining / length;
      return { x: from.x + (to.x - from.x) * t, y: from.y + (to.y - from.y) * t };
    }
    remaining -= length;
  }
  return { ...route[route.length - 1] };
}
