import { test, expect } from 'bun:test';
import { groundRoute, pointOnRoute } from '../src/components/Agent/crewPath';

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
