import { test } from 'node:test';
import { strict as assert } from 'node:assert';
import { positionLineSpecs, averagePositions, countdown, sessionBands } from './terminal';

test('each position has cost, directional PnL and monetary stop/target labels', () => {
  const lines = positionLineSpecs({ entry: 2600, side: 'sell', lot: 0.02, stopLoss: 2605, takeProfit: 2590, label: 'PAPER #1' }, 2598);
  assert.match(lines[0].title, /空.*0.02.*\+4.00/);
  assert.match(lines[1].title, /2605.00.*10.00/);
  assert.match(lines[2].title, /2590.00.*20.00/);
});
test('protected stops are violet breakeven lines; absent stops do not plot zero', () => {
  assert.match(positionLineSpecs({ entry: 2600, side: 'buy', lot: 0.01, stopLoss: 2601 }, 2603)[1].title, /保本/);
  assert.equal(positionLineSpecs({ entry: 2600, stopLoss: 0 }, 2600).length, 1);
});
test('averages are lot weighted and separate hedged directions', () => {
  const rows = [{ side: 'buy' as const, lot: 0.01, avgPrice: 2600 }, { side: 'buy' as const, lot: 0.03, avgPrice: 2610 }, { side: 'sell' as const, lot: 0.01, avgPrice: 2605 }];
  assert.equal(averagePositions(rows)[0].price, 2607.5);
  assert.equal(averagePositions(rows).length, 1);
});
test('countdown expires stale bars instead of inventing an active bar', () => {
  assert.equal(countdown(300, 300, 599), '00:01');
  assert.equal(countdown(300, 300, 601), '已收盘');
});
test('session windows use fixed UTC hours including overlapping sessions', () => {
  const day = Date.UTC(2026, 11, 6) / 1000;
  const bands = sessionBands(day, day + 86400);
  assert.equal(bands.find(b => b.label === 'London')!.from, day + 7 * 3600);
  assert.equal(bands.find(b => b.label === 'New York')!.to, day + 22 * 3600);
});

test('missing quotes do not invent zero floating PnL', () => {
  const line = positionLineSpecs({ entry: 2600, side: 'buy', lot: 0.01 })[0];
  assert.match(line.title, /待报价/);
});

test('broker pending orders are a single grey dashed line, never open exposure', () => {
  const lines = positionLineSpecs({ entry: 2600, side: 'buy', lot: 0.01, pending: true, stopLoss: 2590 }, 2605);
  assert.equal(lines.length, 1);
  assert.equal(lines[0].color, '#7b8599');
  assert.match(lines[0].title, /挂单/);
});

test('normalization retains all open paper/manual/auto positions and identifies MT5 pending sides', async () => {
  const { normalizePositions } = await import('./terminal');
  const positions = normalizePositions([
    { ticket: 1, symbol: 'XAUUSD', type: 0, volume: 0.01, price_open: 2600, sl: 0, magic: 0 },
    { ticket: 2, symbol: 'XAUUSD', action: 'sell', lot: 0.02, entry_price: 2610, source: 'MOCK', magic: 51001 },
    { ticket: 3, symbol: 'XAUUSD', type: 3, volume: 0.01, price_open: 2620 },
    { ticket: 4, symbol: 'XAUUSD', action: 'buy', lot: 0, entry_price: 2600 },
    { ticket: 5, symbol: 'XAUUSD', action: 'buy', lot: 0.01, entry_price: 2600, status: 'closed' },
  ], 'PAPER');
  assert.equal(positions.length, 3);
  assert.equal(positions[0].origin, 'PAPER');
  assert.equal(positions[0].sl, undefined);
  assert.equal(positions[1].origin, 'MOCK');
  assert.equal(positions[2].pending, true);
  assert.equal(positions[2].side, 'sell');
});
