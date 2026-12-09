import { expect, test } from 'bun:test';
import { SignalBus } from '../src/Strategy/signalBus';
import { RiskEngine } from '../src/Risk/riskEngine';
import { PaperTrader } from '../src/Strategy/paperTrader';
import { WorkEngine } from '../src/Strategy/workEngine';
import { WheelDeskObserver, paperPerformance, taskNode } from '../src/chart/wheelDeskModel';

// These fail if the desk re-evaluates risk, counts animated handoffs as signals,
// loses a nested veto, or mistakes a flat trade for an unrecorded trade.
test('desk observes real fills and nested risk vetoes without executing or rechecking risk', () => {
  const bus = new SignalBus(), risk = new RiskEngine({}, bus), trader = new PaperTrader(risk, bus);
  const engine = new WorkEngine(bus, risk, trader);
  const desk = new WheelDeskObserver(engine, bus, trader, risk);
  const entry = { type: 'SIGNAL_LONG' as const, ts: Date.now(), price: 2600, strategyKey: 'entry',
    suggestedSize: .01, stopLoss: 2590, takeProfit: 2620, confidence: .8, reason: 'observed signal' };
  try {
    expect(desk.getSnapshot().verdict).toBe('FLAT');
    expect(desk.getSnapshot().counters.signals).toBe(0);
    trader.markToMarket(2600, 40);
    bus.emit(entry); bus.flush();
    expect(desk.getSnapshot().verdict).toBe('BUY');
    expect(desk.getSnapshot().counters).toMatchObject({ signals: 1, passed: 1, considered: 1, blocked: 0 });
    expect(trader.getState().positions).toHaveLength(1);
    const checked = risk.getDailyStats().checked;
    desk.refresh(); desk.refresh();
    expect(risk.getDailyStats().checked).toBe(checked);
    bus.emit({ ...entry, ts: entry.ts + 1, strategyKey: 'invalid', suggestedSize: .04 }); bus.flush();
    expect(desk.getSnapshot().verdict).toBe('FLAT');
    expect(desk.getSnapshot().reason).toContain('hardMaxLot');
    expect(desk.getSnapshot().latestEvent?.type).toBe('RISK_ALERT');
    expect(desk.getSnapshot().counters).toMatchObject({ signals: 2, passed: 1, considered: 2, blocked: 1 });
    expect(trader.getState().positions).toHaveLength(1);
    bus.emit({ type: 'EMERGENCY_STOP', ts: Date.now() });
    expect(desk.getSnapshot().verdict).toBe('FLAT');
    expect(desk.getSnapshot().reason).toContain('Emergency');
  } finally { desk.dispose(); engine.dispose(); trader.dispose(); risk.dispose(); bus.dispose(); }
});

test('performance uses all closed trades as the win denominator and account equity for growth', () => {
  const bus = new SignalBus(), risk = new RiskEngine({}, bus), trader = new PaperTrader(risk, bus);
  try {
    const state = trader.getState();
    expect(paperPerformance(state)).toMatchObject({ winRate: null, bestTrade: null, growth: 0 });
    state.wins = 1; state.losses = 1; state.account.closed_trades = 3; state.account.equity = 10100;
    state.closedTrades = [{ profit: -10 }, { profit: 20 }] as typeof state.closedTrades;
    expect(paperPerformance(state)).toMatchObject({ bestTrade: 20, growth: 1 });
    expect(paperPerformance(state).winRate).toBeCloseTo(33.333333, 5);
  } finally { trader.dispose(); risk.dispose(); bus.dispose(); }
});

test('wheel maps real sentinel and volatility observations to their own nodes', () => {
  expect(taskNode({ role: 'sentinel', kind: 'news_check', detail: '' })).toBe('SENTINEL');
  expect(taskNode({ role: 'sentinel', kind: 'log', detail: '' })).toBe('LOGGER');
  expect(taskNode({ role: 'risk_officer', kind: 'risk_check', detail: 'ATR percentile unavailable' })).toBe('VOLATILITY');
  expect(taskNode({ role: 'risk_officer', kind: 'risk_check', detail: 'All paper risk checks passed' })).toBe('RISK');
});


test('emergency resume waits for fresh directional evidence instead of reviving the old call', () => {
  const bus = new SignalBus(), risk = new RiskEngine({}, bus), trader = new PaperTrader(risk, bus);
  const engine = new WorkEngine(bus, risk, trader), desk = new WheelDeskObserver(engine, bus, trader, risk);
  try {
    trader.markToMarket(2600, 40);
    bus.emit({ type: 'SIGNAL_SHORT', ts: Date.now(), price: 2600, strategyKey: 'short', suggestedSize: .01,
      stopLoss: 2610, takeProfit: 2580, confidence: .8, reason: 'sell observation' }); bus.flush();
    expect(desk.getSnapshot().verdict).toBe('SELL');
    bus.emit({ type: 'EMERGENCY_STOP', ts: Date.now() });
    bus.emit({ type: 'EMERGENCY_RESUME', ts: Date.now() });
    expect(desk.getSnapshot().verdict).toBe('FLAT');
  } finally { desk.dispose(); engine.dispose(); trader.dispose(); risk.dispose(); bus.dispose(); }
});

test('only completed scan observations count as scanned, with no manufactured signals', async () => {
  const bus = new SignalBus(), risk = new RiskEngine({}, bus), trader = new PaperTrader(risk, bus);
  const engine = new WorkEngine(bus, risk, trader), desk = new WheelDeskObserver(engine, bus, trader, risk);
  try {
    engine.dispatch({ id: 'real-scan', role: 'scout', kind: 'scan', anchorKind: 'chart', title: 'Scan cache', detail: 'No market signal', durationMs: 0 });
    expect(desk.getSnapshot().counters.scanned).toBe(0);
    engine.arrive('real-scan');
    await Bun.sleep(25);
    expect(desk.getSnapshot().counters).toEqual({ scanned: 1, signals: 0, passed: 0, blocked: 0, considered: 0 });
  } finally { desk.dispose(); engine.dispose(); trader.dispose(); risk.dispose(); bus.dispose(); }
});
