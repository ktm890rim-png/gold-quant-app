import { describe, expect, test } from 'bun:test';
import { PaperTrader } from '../src/Strategy/paperTrader';
import { RiskEngine } from '../src/Risk/riskEngine';
import { SignalBus } from '../src/Strategy/signalBus';
import type { AgentEvent } from '../src/types/events';

function fixture() {
  const bus = new SignalBus();
  const risk = new RiskEngine({}, bus);
  let now = Date.parse('2026-12-06T12:00:00Z');
  const trader = new PaperTrader(risk, bus, 12345, () => now);
  trader.markToMarket(2600, 40);
  const event: AgentEvent = { type: 'SIGNAL_LONG', price: 2600, suggestedSize: .01,
    confidence: .8, stopLoss: 2590, takeProfit: 2620, strategyKey: 'test-trend', reason: 'confirmed breakout', ts: now };
  return { bus, risk, trader, event, advance: () => { now += 60_000; },
    dispose: () => { trader.dispose(); risk.dispose(); bus.dispose(); } };
}

describe('terminal paper trade provenance', () => {
  test('retains real entry/exit reasons, sizing basis and final P&L after close', () => {
    const f = fixture();
    try {
      f.trader.handleEvent(f.event);
      f.advance();
      f.trader.handleEvent({ ...f.event, type: 'CLOSE', price: 2605, reason: 'trend invalidated' });
      const state = f.trader.getState();
      expect(state.positions).toHaveLength(0);
      expect(state.closedTrades).toHaveLength(1);
      expect(state.closedTrades[0]).toMatchObject({ symbol: 'XAUUSD', entry_price: 2600,
        exit_price: 2605, profit: 5, entryReason: 'confirmed breakout', exitReason: 'trend invalidated', entryEquity: 12345 });
      expect(state.initialBalance).toBe(12345);
      expect(state.wins).toBe(1);
      expect(state.losses).toBe(0);
      state.closedTrades[0].exitReason = 'mutated';
      expect(f.trader.getState().closedTrades[0].exitReason).toBe('trend invalidated');
    } finally { f.dispose(); }
  });
  test('counts losing closes and keeps rejected signals out of history', () => {
    const f = fixture();
    try {
      f.trader.handleEvent({ ...f.event, stopLoss: undefined });
      expect(f.trader.getState().closedTrades).toHaveLength(0);
      f.trader.handleEvent(f.event);
      f.trader.handleEvent({ ...f.event, type: 'CLOSE', price: 2595 });
      expect(f.trader.getState().losses).toBe(1);
      expect(f.trader.getState().wins).toBe(0);
    } finally { f.dispose(); }
  });
});

test('daily risk counters survive log eviction, deduplicate vetoes and roll over at UTC midnight', () => {
  const bus = new SignalBus();
  let now = Date.parse('2026-12-06T12:00:00Z');
  const risk = new RiskEngine({}, bus, () => now);
  const trader = new PaperTrader(risk, bus);
  try {
    const event: AgentEvent = { type: 'SIGNAL_LONG', ts: now, strategyKey: 'missing-volatility',
      price: 2600, suggestedSize: .01, stopLoss: 2590, takeProfit: 2620, confidence: .8, reason: 'test' };
    risk.evaluate(event, trader.getState());
    risk.evaluate(event, trader.getState());
    for (let i = 0; i < 350; i++) bus.log('noise', 'retained window');
    expect(risk.getDailyStats()).toMatchObject({ day: '2026-12-06', checked: 2, killed: 1, passed: 0 });
    now += 86400000;
    expect(risk.getDailyStats()).toMatchObject({ day: '2026-12-07', checked: 0, killed: 0, passed: 0 });
  } finally { trader.dispose(); risk.dispose(); bus.dispose(); }
});
