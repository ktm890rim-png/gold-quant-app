import type { IChartApi, ISeriesApi, IPanePrimitive, IPrimitivePaneRenderer, UTCTimestamp } from 'lightweight-charts';
import type { Bar } from './indicators';
import { sessionBands } from './terminal';
import { lightChartColor } from './deskTheme';

export type LayerId = 'sessions' | 'orderBlocks' | 'fvg' | 'structure' | 'liquidity' | 'markers' | 'positions';
export const LAYER_LABELS: Record<LayerId, string> = { sessions: '交易时段 UTC', orderBlocks: 'Order blocks', fvg: 'FVG', structure: 'BOS / CHoCH', liquidity: '流动性', markers: '信号标记', positions: '持仓价格线' };
export const DEFAULT_LAYERS: Record<LayerId, boolean> = { sessions: true, orderBlocks: false, fvg: false, structure: false, liquidity: false, markers: true, positions: true };
interface Zone { from: number; to: number; high: number; low: number; label: string; layer: LayerId; color: string }

/** Transparent, deterministic price-action annotations, never fabricated engine signals.
 * Swings require two closed confirmation bars. Breaks consume the level once.
 */
export function structureZones(bars: Bar[]): Zone[] {
  const zones: Zone[] = [];
  let high: { price: number; index: number } | undefined;
  let low: { price: number; index: number } | undefined;
  let trend = 0;
  const end = Number(bars[bars.length - 1]?.time ?? 0);
  for (let i = 4; i < bars.length - 1; i++) {
    const b = bars[i], pivot = bars[i - 2];
    if ([i - 4, i - 3, i - 1, i].every(j => pivot.high > bars[j].high)) high = { price: pivot.high, index: i - 2 };
    if ([i - 4, i - 3, i - 1, i].every(j => pivot.low < bars[j].low)) low = { price: pivot.low, index: i - 2 };
    for (const direction of [1, -1]) {
      const swing = direction === 1 ? high : low;
      if (!swing || !(direction === 1 ? b.close > swing.price : b.close < swing.price)) continue;
      const color = direction === 1 ? '#2ee6a8' : '#ff5e7a';
      zones.push({ from: Number(bars[swing.index].time), to: Number(b.time), high: swing.price, low: swing.price, label: trend && trend !== direction ? 'CHoCH' : 'BOS', layer: 'structure', color });
      trend = direction;
      for (let j = i - 1; j >= Math.max(swing.index, i - 12); j--) {
        const origin = bars[j];
        if (direction === 1 ? origin.close < origin.open : origin.close > origin.open) {
          // Stop the block at its first invalidation rather than extending forever.
          const invalid = bars.findIndex((v, k) => k > i && (direction === 1 ? v.close < origin.low : v.close > origin.high));
          zones.push({ from: Number(origin.time), to: invalid < 0 ? end : Number(bars[invalid].time), high: origin.high, low: origin.low, label: 'OB', layer: 'orderBlocks', color });
          break;
        }
      }
      if (direction === 1) high = undefined; else low = undefined;
    }
    const before = bars[i - 2];
    if (b.low > before.high || b.high < before.low) {
      const up = b.low > before.high;
      const hi = up ? b.low : before.low, lo = up ? before.high : b.high;
      const filled = bars.findIndex((v, k) => k > i && (up ? v.low <= lo : v.high >= hi));
      zones.push({ from: Number(before.time), to: filled < 0 ? end : Number(bars[filled].time), high: hi, low: lo, label: 'FVG', layer: 'fvg', color: up ? '#43d9ff' : '#a06bff' });
    }
  }
  [high, low].forEach(s => { if (s) zones.push({ from: Number(bars[s.index].time), to: end, high: s.price, low: s.price, label: s === high ? '买方流动性' : '卖方流动性', layer: 'liquidity', color: '#94a3b8' }); });
  return zones.slice(-100);
}

/** Native pane primitive: redraws on zoom, scroll, scale and resize. */
export class TerminalLayers implements IPanePrimitive {
  private redraw = () => {};
  private zones: Zone[] = [];
  private bars: Bar[] = [];
  private layers = DEFAULT_LAYERS;
  constructor(private chart: IChartApi, private series: ISeriesApi<'Candlestick'>, private light = false) {}
  attached({ requestUpdate }: Parameters<NonNullable<IPanePrimitive['attached']>>[0]) { this.redraw = requestUpdate; }
  setData(bars: Bar[], layers: Record<LayerId, boolean>) {
    this.bars = bars;
    this.layers = layers;
    this.zones = structureZones(bars);
    this.redraw();
  }
  paneViews() { return [{ zOrder: () => 'bottom' as const, renderer: () => this.renderer }]; }
  private renderer: IPrimitivePaneRenderer = {
    draw: target => target.useMediaCoordinateSpace(({ context: c, mediaSize: size }) => {
      const bars = this.bars;
      if (bars.length < 2) return;
      const scale = this.chart.timeScale();
      // Interpolate timestamps to logical coordinates, including session boundaries between bars.
      const x = (time: number) => {
        const exact = scale.timeToCoordinate(time as UTCTimestamp);
        if (exact !== null) return exact;
        let i = bars.findIndex(b => Number(b.time) >= time);
        if (i === -1) i = bars.length - 1;
        if (i === 0) i = 1;
        const a = Number(bars[i - 1].time), b = Number(bars[i].time);
        return scale.logicalToCoordinate((i - 1 + (time - a) / Math.max(1, b - a)) as Parameters<typeof scale.logicalToCoordinate>[0]);
      };
      c.save(); c.font = '10px ui-monospace, monospace';
      if (this.layers.sessions) {
        sessionBands(Number(bars[0].time), Number(bars[bars.length - 1].time)).forEach(b => {
          const left = x(b.from), right = x(b.to);
          if (left === null || right === null || right < 0 || left > size.width) return;
          c.fillStyle = this.light ? ({ Asia: 'rgba(8,153,201,0.045)', London: 'rgba(124,79,208,0.045)', 'New York': 'rgba(12,156,108,0.045)' }[b.label] ?? b.color) : b.color; c.fillRect(left, 0, right - left, size.height);
          c.fillStyle = '#63718b';
          c.fillText(b.label, Math.max(4, left + 4), 14 + b.row * 12, Math.max(1, Math.min(right, size.width) - Math.max(0, left) - 8));
        });
      }
      for (const z of this.zones) {
        if (!this.layers[z.layer]) continue;
        const left = x(z.from), right = x(z.to), top = this.series.priceToCoordinate(z.high), bottom = this.series.priceToCoordinate(z.low);
        if (left === null || right === null || top === null || bottom === null || right < 0 || left > size.width) continue;
        c.strokeStyle = this.light ? lightChartColor(z.color) : z.color; c.fillStyle = c.strokeStyle; c.globalAlpha = 0.1;
        if (top !== bottom) c.fillRect(left, top, right - left, Math.max(1, bottom - top));
        c.globalAlpha = 0.55; c.setLineDash([3, 4]);
        c.strokeRect(left, top, right - left, Math.max(0.5, bottom - top));
        c.fillText(z.label, Math.max(3, left + 3), top - 3);
      }
      c.restore();
    }),
  };
}
