import { expect, test } from 'bun:test';
import { buildTerminalLog, exposure } from '../src/pages/nightDeskModel';
import { PaperTrader } from '../src/Strategy/paperTrader';
import { RiskEngine } from '../src/Risk/riskEngine';
import { SignalBus } from '../src/Strategy/signalBus';

test('terminal logs preserve chronological paper fills, reasons and exposure without manufacturing trades', () => {
  const bus = new SignalBus(), risk = new RiskEngine({}, bus);
  const trader = new PaperTrader(risk, bus, 10000, () => Date.parse('2026-12-06T12:00:00Z'));
  try {
    expect(buildTerminalLog([], [], trader.getState())).toEqual([]);
    trader.markToMarket(2600, 40);
    const e = { type: 'SIGNAL_LONG' as const, ts: Date.now(), strategyKey: 'test', price: 2600,
      suggestedSize: .01, stopLoss: 2590, takeProfit: 2620, confidence: .8, reason: 'entry evidence' };
    trader.handleEvent(e);
    expect(exposure(trader.getState())).toMatchObject({ stopRiskPct: .1, notionalPct: 26 });
    trader.handleEvent({ ...e, type: 'CLOSE', price: 2610, reason: 'exit evidence' });
    const rows = buildTerminalLog([], bus.getLog(), trader.getState());
    expect(rows.filter(r => r.tag === 'ENTER')).toHaveLength(1);
    expect(rows.filter(r => r.tag === 'EXIT')).toHaveLength(1);
    expect(rows.find(r => r.tag === 'EXIT')).toMatchObject({ reason: 'exit evidence', pnl: 10, symbol: 'XAUUSD' });
    expect(rows.find(r => r.tag === 'ENTER')?.reason).toBe('entry evidence');
  } finally { trader.dispose(); risk.dispose(); bus.dispose(); }
});
