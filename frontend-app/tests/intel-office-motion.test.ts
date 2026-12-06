import { describe, expect, test } from 'bun:test';
import { officeFrame, officeDuration, pointAlong, OFFICE_WORKERS } from '../src/pages/intelOfficeMotion';
import type { IntelEvent, IntelSnapshot } from '../src/services/intelOffice';

const snapshot = {} as IntelSnapshot;
const collected = { type: 'COLLECTED', source: 'sse', count: 3, items: [], ts: 1, snapshot } as IntelEvent;
const organising = { type: 'ORGANISING', input: 5, count: 3, dropped: 2, ts: 2, snapshot } as IntelEvent;
const summarised = { type: 'SUMMARISED', count: 3, digest: { demo: true, generatedAt: '2026-12-06', groups: [] }, ts: 3, snapshot } as IntelEvent;

describe('event-driven office choreography', () => {
  test('workers remain planted at their desks without a service event', () => {
    const frame = officeFrame(null, 99_000);
    expect(frame.workers.map(w => w.action)).toEqual(Array(6).fill('idle'));
    expect(frame.workers.map(w => w.position)).toEqual(OFFICE_WORKERS.map(w => w.home));
  });
  test('routes walk on one axis at a time and clamp to the destination', () => {
    const route = [{ x: 21, y: 32 }, { x: 21, y: 14 }, { x: 7, y: 14 }, { x: 7, y: 0 }];
    let last = pointAlong(route, 0);
    for (let n = 1; n <= 100; n++) {
      const point = pointAlong(route, n / 100);
      // A sample may straddle a corner; every point must still lie on an aisle segment.
      expect(route.slice(1).some((end, i) => {
        const start = route[i];
        return start.x === end.x ? point.x === start.x && point.y >= Math.min(start.y, end.y) && point.y <= Math.max(start.y, end.y)
          : point.y === start.y && point.x >= Math.min(start.x, end.x) && point.x <= Math.max(start.x, end.x);
      })).toBe(true);
      expect(Math.abs(point.x - last.x) + Math.abs(point.y - last.y)).toBeLessThan(1);
      last = point;
    }
    expect(pointAlong(route, 2)).toEqual(route.at(-1)!);
  });
  test('collection walks out, hops with actual count, and runs home carrying papers', () => {
    expect(officeFrame(collected, 500).workers[0].action).toBe('walk');
    expect(officeFrame(collected, 2100).workers[0]).toMatchObject({ action: 'hop', note: '+3' });
    expect(officeFrame(collected, 3000).workers[0]).toMatchObject({ action: 'run', stack: true });
    expect(officeFrame(collected, officeDuration(collected)).workers[0].position).toEqual(OFFICE_WORKERS[0].home);
    const emptyPolicy = { ...collected, source: 'pboc', count: 0 } as IntelEvent;
    expect(officeFrame(emptyPolicy, 500).workers[1].action).toBe('walk');
    expect(officeFrame(emptyPolicy, 2100).workers[1].note).toBe('+0');
  });
  test('organising uses real deduplication counts and runner delivers before summary', () => {
    const working = officeFrame(organising, 1700);
    expect(working.workers[2]).toMatchObject({ action: 'type', note: '已整理 3' });
    expect(working.workers[3]).toMatchObject({ action: 'type', note: '已去重 2' });
    expect(officeFrame(organising, 3300).workers[4]).toMatchObject({ action: 'run', stack: true });
    expect(officeFrame(organising, 4500).workers[5].note).toBe('收到情报');
  });
  test('digest starts typing only at board arrival; backflip has a grounded arc and full backward turn', () => {
    expect(officeFrame(summarised, 800).boardProgress).toBe(0);
    expect(officeFrame(summarised, 2600).boardProgress).toBeGreaterThan(0);
    expect(officeFrame(summarised, 4500).workers[5]).toMatchObject({ action: 'backflip', rotation: -180 });
    expect(officeFrame(summarised, 4500).workers[5].lift).toBeGreaterThan(0);
    expect(officeFrame(summarised, 5000).workers[5]).toMatchObject({ rotation: -360, lift: 0 });
    expect(officeFrame(summarised, officeDuration(summarised)).workers[5].position).toEqual(OFFICE_WORKERS[5].home);
  });
});
