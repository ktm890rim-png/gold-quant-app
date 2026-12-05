import { ColorType, CrosshairMode, LineStyle } from 'lightweight-charts';
import type {
  CandlestickStyleOptions,
  ChartOptions,
  DeepPartial,
} from 'lightweight-charts';

/** Apply chartOptions to the chart and candleOptions to its candle series. */
export interface ChartTheme {
  chartOptions: Required<Pick<
    DeepPartial<ChartOptions>,
    'layout' | 'grid' | 'crosshair' | 'timeScale' | 'rightPriceScale'
  >>;
  // Omit shared colors so directional border/wick colors remain authoritative.
  candleOptions: Omit<CandlestickStyleOptions, 'borderColor' | 'wickColor'>;
}

interface ThemePalette {
  background: string;
  text: string;
  grid: string;
  border: string;
  crosshair: string;
  labelBackground: string;
  up: string;
  down: string;
  highVisibility?: boolean;
}

function createTheme(palette: ThemePalette): ChartTheme {
  return {
    chartOptions: {
      layout: {
        background: { type: ColorType.Solid, color: palette.background },
        textColor: palette.text,
        fontFamily: 'ui-monospace, SFMono-Regular, monospace',
        fontSize: palette.highVisibility ? 14 : 12,
      },
      grid: {
        vertLines: { visible: true, color: palette.grid, style: LineStyle.Solid },
        horzLines: { visible: true, color: palette.grid, style: LineStyle.Solid },
      },
      crosshair: {
        mode: CrosshairMode.Magnet,
        vertLine: {
          visible: true,
          color: palette.crosshair,
          width: palette.highVisibility ? 2 : 1,
          style: LineStyle.Dashed,
          labelVisible: true,
          labelBackgroundColor: palette.labelBackground,
        },
        horzLine: {
          visible: true,
          color: palette.crosshair,
          width: palette.highVisibility ? 2 : 1,
          style: LineStyle.Dashed,
          labelVisible: true,
          labelBackgroundColor: palette.labelBackground,
        },
      },
      timeScale: {
        visible: true,
        borderVisible: true,
        borderColor: palette.border,
        timeVisible: true,
        secondsVisible: false,
        rightOffset: 5,
        barSpacing: 8,
      },
      rightPriceScale: {
        visible: true,
        borderVisible: true,
        borderColor: palette.border,
        textColor: palette.text,
        autoScale: true,
        scaleMargins: { top: 0.1, bottom: 0.1 },
      },
    },
    candleOptions: {
      upColor: palette.up,
      downColor: palette.down,
      borderVisible: true,
      borderUpColor: palette.up,
      borderDownColor: palette.down,
      wickVisible: true,
      wickUpColor: palette.up,
      wickDownColor: palette.down,
    },
  };
}

/** Default black-tech palette with cyan crosshair and green/red candles. */
export const GOLD_INK: ChartTheme = createTheme({
  background: '#05060a',
  text: '#8b93a7',
  grid: 'rgba(120,160,255,0.08)',
  border: '#20283a',
  crosshair: '#43d9ff',
  labelBackground: '#101c2b',
  up: '#2ee6a8',
  down: '#ff5e7a',
});

/** Preferred name for the default black-tech palette. */
export const TECH_BLACK = GOLD_INK;

/** Alternate blue-black palette with cyan crosshair. */
export const MIDNIGHT: ChartTheme = createTheme({
  background: '#0e1119',
  text: '#d1d4dc',
  grid: '#232a3d',
  border: '#363c4e',
  crosshair: '#43d9ff',
  labelBackground: '#363c4e',
  up: '#26a69a',
  down: '#ef5350',
});

/** Brighter green/red, white labels, larger text and a stronger cyan crosshair. */
export const CONTRAST: ChartTheme = createTheme({
  background: '#000000',
  text: '#ffffff',
  grid: '#3d3d3d',
  border: '#43d9ff',
  crosshair: '#43d9ff',
  labelBackground: '#101c2b',
  up: '#6ee7a0',
  down: '#ff7373',
  highVisibility: true,
});

const CHART_THEMES = { GOLD_INK, TECH_BLACK, MIDNIGHT, CONTRAST };

export type ChartThemeName = keyof typeof CHART_THEMES;

/** Returns the shared preset; use applyOptions on the chart and candle series. */
export function getChartTheme(name: ChartThemeName = 'TECH_BLACK'): ChartTheme {
  return CHART_THEMES[name];
}
