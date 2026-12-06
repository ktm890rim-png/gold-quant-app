import { test, expect } from 'bun:test';
import { crewWithinViewport, groundRoute, pointOnRoute, viewportToContent } from '../src/components/Agent/crewPath';

test('ground route stays on horizontal then vertical shelves, including leftward trips', () => {
  const route = groundRoute({ x: 300, y: 180 }, { x: 100, y: 280 });
  expect(route).toEqual([{ x: 300, y: 180 }, { x: 100, y: 180 }, { x: 100, y: 280 }]);
  expect(pointOnRoute(route, 150)).toEqual({ x: 150, y: 180 });
  expect(pointOnRoute(route, 250)).toEqual({ x: 100, y: 230 });
  expect(pointOnRoute(route, 900)).toEqual({ x: 100, y: 280 });
});

test('zero-length trips remain planted without invalid coordinates', () => {
  expect(pointOnRoute(groundRoute({ x: 10, y: 20 }, { x: 10, y: 20 }), 0)).toEqual({ x: 10, y: 20 });
});

test('viewport anchors convert to stable scroll content coordinates', () => {
  expect(viewportToContent(
    { x: 310, y: 760 },
    { x: 100, y: 200 },
    { x: 12, y: 540 },
  )).toEqual({ x: 222, y: 1100 });
});

test('crew culling keeps sprites near the expanded scroll viewport only', () => {
  const viewport = { left: 0, top: 0, right: 800, bottom: 600 };
  expect(crewWithinViewport({ x: 400, y: 798 }, viewport, 120)).toBe(true);
  expect(crewWithinViewport({ x: 400, y: 800 }, viewport, 120)).toBe(false);
  expect(crewWithinViewport({ x: 970, y: 300 }, viewport, 120)).toBe(false);
});
