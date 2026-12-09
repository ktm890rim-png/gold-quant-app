import { test } from 'node:test';
import { strict as assert } from 'node:assert';
import { declutterTradeSignals, buildSignalMarkers, type TradeSignal } from './overlays';

test('same candle and side aggregate while opposing sides remain readable', () => {
  const result = declutterTradeSignals([
    { time: 600, side: 'buy', price: 3771 },
    { time: 600, side: 'buy', price: 3772 },
    { time: 600, side: 'sell', price: 3773 },
  ], [600, 900, 1200]);
  assert.equal(result.length, 2);
  assert.equal(result.find(s => s.side === 'buy')?.label, 'BUY ×2');
  assert.equal(result.find(s => s.side === 'sell')?.label, 'SELL');
});

test('dense signals keep bounded recent arrows and space same-side text by candle index', () => {
  const bars = Array.from({ length: 100 }, (_, i) => 600 + i * 300);
  const signals: TradeSignal[] = bars.map(time => ({ time, side: 'buy', price: 3771 }));
  const result = declutterTradeSignals(signals, bars, 24, 8);
  assert.equal(result.length, 24);
  assert.equal(result[result.length - 1]?.time, bars[bars.length - 1]);
  const labels = result.filter(s => s.label !== '').map(s => bars.indexOf(Number(s.time)));
  assert.ok(labels.length > 1 && labels.length <= 3);
  for (let i = 1; i < labels.length; i++) assert.ok(labels[i] - labels[i - 1] >= 8);
  assert.equal(buildSignalMarkers(result).filter(m => m.text === '').length, 21);
});

test('signals outside loaded real candles and invalid prices never become markers', () => {
  assert.deepEqual(declutterTradeSignals([
    { time: 300, side: 'buy', price: 3771 },
    { time: 600, side: 'sell', price: NaN },
  ], [600]), []);
});
