import { LineStyle } from 'lightweight-charts';
import type { CreatePriceLineOptions } from 'lightweight-charts';

export interface TerminalPosition {
  entry?: number;
  side?: 'buy' | 'sell';
  lot?: number;
  stopLoss?: number;
  takeProfit?: number;
  label?: string;
  pending?: boolean;
  floatingPnl?: number;
  breakeven?: boolean;
  /** Broker-provided contract size; XAUUSD standard lot fallback is 100 oz. */
  contractSize?: number;
}

export function positionLineSpecs(pos: TerminalPosition, mark?: number): (CreatePriceLineOptions & { title: string })[] {
  const { entry, stopLoss, takeProfit, side = 'buy', lot = 0.01, contractSize = 100 } = pos;
  if (!entry || !Number.isFinite(entry)) return [];
  const direction = side === 'buy' ? 1 : -1;
  const money = (price: number) => (price - entry) * direction * lot * contractSize;
  const signed = (value: number) => `${value >= 0 ? '+' : ''}${value.toFixed(2)}`;
  const prefix = `${pos.label ?? '持仓'} ${side === 'buy' ? '多' : '空'} ${lot.toFixed(2)}手`;
  const line = (price: number, title: string, color: string, lineStyle: LineStyle): CreatePriceLineOptions & { title: string } => ({ price, title, color, lineStyle, lineWidth: 1, axisLabelVisible: true });
  if (pos.pending) return [line(entry, `${prefix} 挂单 ${entry.toFixed(2)}`, '#7b8599', LineStyle.Dashed)];
  const pnl = mark !== undefined && Number.isFinite(mark) ? `浮盈≈${signed(money(mark))} USD` : pos.floatingPnl !== undefined && Number.isFinite(pos.floatingPnl) ? `浮盈(快照) ${signed(pos.floatingPnl)} USD` : '浮盈待报价';
  const out = [line(entry, `${prefix} 成本线 ${entry.toFixed(2)} ${pnl}`, '#43d9ff', LineStyle.Solid)];
  if (stopLoss && Number.isFinite(stopLoss)) {
    const protectedStop = money(stopLoss) >= -0.005;
    out.push(line(stopLoss, `${pos.label ?? ''} ${protectedStop ? '保本线' : '止损线'} ${stopLoss.toFixed(2)} ${protectedStop ? '锁盈' : '风险'}≈${Math.abs(money(stopLoss)).toFixed(2)} USD`, protectedStop ? '#a06bff' : '#ff5e7a', protectedStop ? LineStyle.Dotted : LineStyle.Dashed));
  }
  if (takeProfit && Number.isFinite(takeProfit)) out.push(line(takeProfit, `${pos.label ?? ''} 止盈线 ${takeProfit.toFixed(2)} 潜在≈${signed(money(takeProfit))} USD`, '#2ee6a8', LineStyle.Dashed));
  if (pos.breakeven) out.push(line(entry, `${pos.label ?? ''} 保本线 ${entry.toFixed(2)} · SIM 零额外费用`, '#a06bff', LineStyle.Dotted));
  return out;
}

export function averagePositions(rows: { side: 'buy' | 'sell'; lot: number; avgPrice: number }[]) {
  return (['buy', 'sell'] as const).flatMap(side => {
    const group = rows.filter(p => p.side === side);
    const lot = group.reduce((sum, p) => sum + p.lot, 0);
    return group.length > 1 && lot > 0 ? [{ side, lot, price: group.reduce((sum, p) => sum + p.avgPrice * p.lot, 0) / lot }] : [];
  });
}

export function countdown(time: number, seconds: number, now: number): string {
  const left = Math.max(0, Math.ceil(time + seconds - now));
  if (!left) return '已收盘';
  const hours = Math.floor(left / 3600);
  return `${hours ? `${hours.toString().padStart(2, '0')}:` : ''}${Math.floor(left % 3600 / 60).toString().padStart(2, '0')}:${(left % 60).toString().padStart(2, '0')}`;
}

export function sessionBands(from: number, to: number) {
  const out: { from: number; to: number; label: string; color: string; row: number }[] = [];
  for (let day = Math.floor(from / 86400) * 86400; day <= to; day += 86400) {
    [{ label: 'Asia', start: 0, end: 9, color: 'rgba(67,217,255,0.045)' },
      { label: 'London', start: 7, end: 16, color: 'rgba(160,107,255,0.045)' },
      { label: 'New York', start: 13, end: 22, color: 'rgba(46,230,168,0.045)' }].forEach((s, row) => {
      const start = day + s.start * 3600, end = day + s.end * 3600;
      if (end >= from && start <= to) out.push({ from: start, to: end, label: s.label, color: s.color, row });
    });
  }
  return out;
}

export interface ChartPosition {
  ticket?: number | string;
  symbol: string;
  side: 'buy' | 'sell';
  lot: number;
  avgPrice: number;
  sl?: number;
  tp?: number;
  magic?: number;
  profit?: number;
  origin: 'PAPER' | 'MT5' | 'MOCK';
  contractSize: number;
  pending: boolean;
}


/** 把 fetchPositions 的任意后端/MOCK 结构归一化成本页 Position[] */
export function normalizePositions(raw: unknown, origin: ChartPosition['origin'] = 'MT5'): ChartPosition[] {
  const list: unknown[] = Array.isArray(raw)
    ? raw
    : Array.isArray((raw as { positions?: unknown[] })?.positions)
      ? ((raw as { positions: unknown[] }).positions)
      : [];
  const out: ChartPosition[] = [];
  for (const item of list) {
    if (!item || typeof item !== 'object') continue;
    const r = item as Record<string, unknown>;
    const num = (...keys: string[]): number | undefined => {
      for (const k of keys) {
        const v = r[k];
        if (typeof v === 'number' && Number.isFinite(v)) return v;
        if (typeof v === 'string' && v !== '' && Number.isFinite(Number(v))) return Number(v);
      }
      return undefined;
    };
    const avgPrice = num('avgPrice', 'avg_price', 'entry_price', 'price_open', 'open_price', 'price');
    if (avgPrice === undefined || avgPrice <= 0 || ['closed', 'cancelled', 'canceled', 'filled'].includes(String(r.status).toLowerCase())) continue;
    const rawSide = String(r.side ?? r.type ?? r.action ?? 'buy').toLowerCase();
    const lot = num('lot', 'volume', 'lots') ?? 0.01;
    if (lot <= 0) continue;
    const numericType = Number(rawSide);
    const slRaw = num('sl', 'sl_price', 'stop_loss');
    const tpRaw = num('tp', 'tp_price', 'take_profit');
    out.push({
      ticket: (r.ticket ?? r.id) as number | string | undefined,
      symbol: String(r.symbol ?? 'XAUUSD'),
      side: rawSide.includes('sell') || (Number.isInteger(numericType) && numericType >= 1 && numericType <= 7 && numericType % 2 === 1) || rawSide === '-1' || rawSide === 'short' ? 'sell' : 'buy',
      lot,
      avgPrice,
      // MT5 用 0 表示未设置 SL/TP，归一化为 undefined，避免在 0 价位画线
      sl: slRaw !== undefined && slRaw > 0 ? slRaw : undefined,
      tp: tpRaw !== undefined && tpRaw > 0 ? tpRaw : undefined,
      magic: num('magic', 'magic_number'),
      profit: num('profit', 'pnl', 'floating_pnl'),
      origin: r.mock === true || r.source === 'MOCK' ? 'MOCK' : r.executor === 'paper' || r.source === 'paper' ? 'PAPER' : origin,
      contractSize: Math.max(0, num('contract_size', 'trade_contract_size') ?? 100) || 100,
      pending: (Number.isInteger(numericType) && numericType >= 2 && numericType <= 7) || /pending|limit|stop/.test(String(r.status ?? r.order_type ?? r.type ?? '').toLowerCase()),
    });
  }
  return out;
}

