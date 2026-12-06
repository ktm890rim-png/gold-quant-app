import { test, expect } from 'bun:test';
import { WorkEngine } from '../src/Strategy/workEngine';
import { SignalBus } from '../src/Strategy/signalBus';

test('work waits for the visual ground trip instead of starting at the default travel timeout', async () => {
  const engine = new WorkEngine(new SignalBus());
  try {
    engine.subscribe(event => {
      if (event.type === 'TASK_TRAVELLING') engine.setTravelDuration(event.task.id, 900);
    });
    engine.dispatch({ id: 'ground-trip', role: 'scout', kind: 'scan', anchorKind: 'chart', title: 'scan', detail: '', durationMs: 500 });
    await Bun.sleep(720);
    expect(engine.getSnapshot().running[0]?.status).toBe('travelling');
    await Bun.sleep(220);
    expect(engine.getSnapshot().running[0]?.status).toBe('working');
  } finally { engine.dispose(); }
});

test('travel timing rejects invalid values and does not alter working jobs', async () => {
  const engine = new WorkEngine(new SignalBus());
  try {
    engine.subscribe(event => {
      if (event.type === 'TASK_TRAVELLING') engine.setTravelDuration(event.task.id, 0);
      if (event.type === 'TASK_WORKING') engine.setTravelDuration(event.task.id, 10_000);
    });
    engine.dispatch({ id: 'instant', role: 'analyst', kind: 'analyse', anchorKind: 'signals', title: 'analysis', detail: '', durationMs: 20 });
    engine.setTravelDuration('instant', Number.NaN);
    await Bun.sleep(60);
    expect(engine.getSnapshot().running.length).toBe(0);
    expect(engine.getSnapshot().log[0]?.id).toBe('instant');
  } finally { engine.dispose(); }
});

test('arrival acknowledgement holds the work phase through slow rendering', async () => {
  const engine = new WorkEngine(new SignalBus());
  try {
    engine.subscribe(event => {
      if (event.type === 'TASK_TRAVELLING') engine.setTravelDuration(event.task.id, 0, true);
    });
    engine.dispatch({ id: 'arrival', role: 'manager', kind: 'manage', anchorKind: 'positions', title: 'manage', detail: '', durationMs: 100 });
    await Bun.sleep(30);
    expect(engine.getSnapshot().running[0]?.status).toBe('travelling');
    engine.arrive('arrival');
    await Bun.sleep(10);
    expect(engine.getSnapshot().running[0]?.status).toBe('working');
    engine.restartTravel('arrival');
    expect(engine.getSnapshot().running[0]?.status).toBe('travelling');
  } finally { engine.dispose(); }
});
