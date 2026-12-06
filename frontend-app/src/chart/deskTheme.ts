import { ColorType, CrosshairMode, LineStyle } from 'lightweight-charts';
import type { ChartTheme } from './themes';

/** Opt-in chart-page palette. Shared presets and other pages stay unchanged. */
export const DESK_LIGHT: ChartTheme = {
  chartOptions: {
    layout: { background: { type: ColorType.Solid, color: '#ffffff' }, textColor: '#68718c', fontFamily: 'ui-monospace, SFMono-Regular, monospace', fontSize: 11 },
    grid: { vertLines: { color: '#edf0f6' }, horzLines: { color: '#edf0f6' } },
    crosshair: { mode: CrosshairMode.Magnet,
      vertLine: { color: '#68718c', style: LineStyle.Dashed, labelBackgroundColor: '#e2e7f2', labelVisible: true },
      horzLine: { color: '#68718c', style: LineStyle.Dashed, labelBackgroundColor: '#e2e7f2', labelVisible: true } },
    timeScale: { visible: true, borderVisible: true, borderColor: '#e2e7f2', timeVisible: true, secondsVisible: false, rightOffset: 5, barSpacing: 8 },
    rightPriceScale: { visible: true, borderVisible: true, borderColor: '#e2e7f2', textColor: '#68718c', autoScale: true, scaleMargins: { top: .1, bottom: .1 } },
  },
  candleOptions: { upColor: '#12b981', downColor: '#e34c70', borderVisible: true, borderUpColor: '#0c9c6c', borderDownColor: '#d43e61', wickVisible: true, wickUpColor: '#0c9c6c', wickDownColor: '#d43e61' },
};
const readable: Record<string, string> = {
  '#43d9ff': '#0899c9', '#2ee6a8': '#0c9c6c', '#ff5e7a': '#d43e61', '#a06bff': '#7c4fd0',
  '#b4bece': '#68718c', '#94a3b8': '#68718c', '#f4bd62': '#b47b13',
};
export const lightChartColor = (color: string) => readable[color.toLowerCase()] ?? color;
