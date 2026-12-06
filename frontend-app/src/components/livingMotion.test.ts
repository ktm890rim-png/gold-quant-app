import { test } from 'node:test';
import { strict as assert } from 'node:assert';
import { retainSample } from './livingSamples';
import { getMotionAllowed, subscribeMotion } from './livingMotionStore';

test('price tapes keep the last six source ticks, including flat prices', () => {
  let series = { source: 'spot:live', points: [] as { ts: number; price: number }[] };
  for (let ts = 1; ts <= 10; ts++) series = retainSample(series, 'spot:live', { ts, price: 2650 }, 6);
  assert.deepEqual(series.points.map(p => p.ts), [5, 6, 7, 8, 9, 10]);
  assert.equal(retainSample(series, series.source, { ts: 10, price: 9999 }, 6), series);
  assert.equal(retainSample(series, series.source, { ts: 9, price: 9999 }, 6), series);
  assert.equal(retainSample(series, series.source, null, 6), series);
});
test('source changes clear the trace, never splice demo ticks into live data', () => {
  const previous = { source: 'spot:demo', points: [{ ts: 20, price: 2650 }] };
  assert.deepEqual(retainSample(previous, 'broker:live', { ts: 10, price: 2660 }, 6), {
    source: 'broker:live', points: [{ ts: 10, price: 2660 }],
  });
  assert.deepEqual(retainSample(previous, 'spot:disconnected', null, 6).points, []);
  assert.equal(retainSample(previous, previous.source, {ts: NaN, price: 2}, 6), previous);
});
test('motion stops on tab hide and reduced-motion changes, then unsubscribes cleanly', () => {
  const previousDocument = Object.getOwnPropertyDescriptor(globalThis, 'document');
  const previousWindow = Object.getOwnPropertyDescriptor(globalThis, 'window');
  const documentEvents = new EventTarget();
  const mediaEvents = new EventTarget();
  const documentMock = Object.assign(documentEvents, { hidden: false, documentElement: { dataset: {} as Record<string, string> } });
  const media = Object.assign(mediaEvents, { matches: false });
  Object.defineProperty(globalThis, 'document', { configurable: true, value: documentMock });
  Object.defineProperty(globalThis, 'window', { configurable: true, value: { matchMedia: () => media } });
  let changes = 0;
  const stop = subscribeMotion(() => changes++);
  try {
    assert.equal(getMotionAllowed(), true);
    documentMock.hidden = true;
    documentEvents.dispatchEvent(new Event('visibilitychange'));
    assert.equal(getMotionAllowed(), false);
    assert.equal(documentMock.documentElement.dataset.deskMotion, 'false');
    documentMock.hidden = false;
    documentEvents.dispatchEvent(new Event('visibilitychange'));
    assert.equal(getMotionAllowed(), true);
    media.matches = true;
    mediaEvents.dispatchEvent(new Event('change'));
    assert.equal(getMotionAllowed(), false);
    assert.equal(changes, 3);
    stop();
    mediaEvents.dispatchEvent(new Event('change'));
    documentEvents.dispatchEvent(new Event('visibilitychange'));
    assert.equal(changes, 3);
  } finally {
    stop();
    if (previousDocument) Object.defineProperty(globalThis, 'document', previousDocument);
    else Reflect.deleteProperty(globalThis, 'document');
    if (previousWindow) Object.defineProperty(globalThis, 'window', previousWindow);
    else Reflect.deleteProperty(globalThis, 'window');
  }
});
