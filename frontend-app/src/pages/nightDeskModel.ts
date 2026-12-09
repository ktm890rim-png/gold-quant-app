import { MODULES } from '../Strategy/dispatch/accounts';
import type { CrewTaskState } from '../Strategy/workEngine';
import type { PaperState, AgentPaperPosition } from '../Strategy/paperTrader';
import type { BehaviourLogEntry } from '../Strategy/signalBus';

export interface TerminalRow {
  id: string; ts: number; tag: 'ENTER' | 'EXIT' | 'VETO' | 'FILTERED' | 'SCAN' | 'PASS' | 'WRITE';
  symbol: string; reason: string; lot?: number; sizePct?: number; pnl?: number;
}
export const notionalPct = (p: AgentPaperPosition) => p.entryEquity > 0 ? p.entry_price * p.lot * 100 / p.entryEquity * 100 : 0;
export function exposure(state: PaperState) {
  const equity = state.account.equity;
  return {
    notionalPct: equity > 0 ? state.positions.reduce((n, p) => n + (p.current_price ?? p.entry_price) * p.lot * 100, 0) / equity * 100 : null,
    stopRiskPct: equity > 0 && state.positions.every(p => p.sl !== null)
      ? state.positions.reduce((n, p) => n + Math.abs(p.entry_price - p.sl!) * p.lot * 100, 0) / equity * 100 : null,
  };
}
export function buildTerminalLog(tasks: readonly Readonly<CrewTaskState>[], entries: readonly BehaviourLogEntry[], state: PaperState): TerminalRow[] {
  const rows: TerminalRow[] = tasks.map(t => ({ id: `task:${t.id}`, ts: t.completedAt ?? t.queuedAt,
    tag: t.resultTag === 'VETO' || t.resultTag === 'KILL' ? 'VETO' : t.kind === 'log' ? 'WRITE' : t.resultTag === 'PASS' ? 'PASS' : 'SCAN',
    symbol: t.chainId ? 'XAUUSD' : '—', reason: `${t.title} · ${t.detail}` }));
  entries.forEach((e, i) => {
    if (!['risk-alert', 'conflict', 'dedupe', 'veto', 'emergency'].includes(e.kind)) return;
    rows.push({ id: `bus:${e.ts}:${i}`, ts: e.ts, tag: /risk-alert|veto/.test(e.kind) ? 'VETO' : 'FILTERED',
      symbol: e.kind === 'emergency' ? '—' : 'XAUUSD', reason: e.summary });
  });
  for (const p of [...state.closedTrades, ...state.positions]) {
    rows.push({ id: `enter:${p.ticket}`, ts: Date.parse(p.open_time), tag: 'ENTER', symbol: p.symbol,
      reason: `${p.magic ? p.magic + ' ' + (MODULES.find(m=>m.magic===p.magic)?.name??p.strategyKey) + ' · ' : ''}${p.entryReason}${p.magic ? ' · gold-api.com 实时现货 / SIM' : ''}`,  lot: p.lot, sizePct: notionalPct(p) });
  }
  for (const p of state.closedTrades) rows.push({ id: `exit:${p.ticket}`, ts: Date.parse(p.close_time), tag: 'EXIT',
    symbol: p.symbol, reason: `${p.magic ? p.magic + ' ' + (MODULES.find(m=>m.magic===p.magic)?.name??p.strategyKey) + ' · ' : ''}${p.exitReason}${p.magic ? ' · gold-api.com 实时现货 / SIM' : ''}`,  lot: p.lot, sizePct: notionalPct(p), pnl: p.profit });
  return rows.sort((a, b) => a.ts - b.ts).slice(-300);
}
