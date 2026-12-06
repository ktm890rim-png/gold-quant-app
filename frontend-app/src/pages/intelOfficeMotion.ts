import type { IntelEvent } from '../services/intelOffice';

export interface OfficePoint { x: number; y: number }
export const OFFICE_WORKERS = [
  { id: 'frog-stand', name: '站立奶蛙', role: '采集员', task: '市场采集', home: { x: 21, y: 32 }, color: '#43d9ff' },
  { id: 'cow-front', name: '正脸牛', role: '采集员', task: '政策采集', home: { x: 79, y: 32 }, color: '#a995ff' },
  { id: 'cow-bow', name: '蝴蝶结牛', role: '整理员', task: '分类整理', home: { x: 21, y: 78 }, color: '#ff9cce' },
  { id: 'cow-think', name: '思考牛', role: '整理员', task: '核对去重', home: { x: 50, y: 78 }, color: '#7ce9c1' },
  { id: 'cow-towel', name: '浴巾牛', role: '传递员', task: '情报交接', home: { x: 79, y: 78 }, color: '#f5cb86' },
  { id: 'frog-suit', name: '西装奶蛙', role: '汇总员', task: '简报上墙', home: { x: 50, y: 32 }, color: '#43d9ff' },
] as const;
export type OfficeAction = 'idle' | 'walk' | 'run' | 'hop' | 'type' | 'backflip';
export interface WorkerPose {
  position: OfficePoint;
  action: OfficeAction;
  stack: boolean;
  note: string;
  lift: number;
  rotation: number;
}
export interface OfficeFrame {
  workers: WorkerPose[];
  papers: OfficePoint[];
  boardProgress: number;
  caption: string;
}
const clamp = (n: number) => Math.max(0, Math.min(1, n));
/** Distance-based interpolation keeps a constant ground speed through Manhattan corners. */
export function pointAlong(route: readonly OfficePoint[], progress: number): OfficePoint {
  const lengths = route.slice(1).map((p, i) => Math.abs(p.x - route[i].x) + Math.abs(p.y - route[i].y));
  let distance = lengths.reduce((sum, length) => sum + length, 0) * clamp(progress);
  for (let i = 0; i < lengths.length; i++) {
    if (distance <= lengths[i] && lengths[i] > 0) {
      const p = distance / lengths[i];
      return { x: route[i].x + (route[i + 1].x - route[i].x) * p, y: route[i].y + (route[i + 1].y - route[i].y) * p };
    }
    distance -= lengths[i];
  }
  return { ...route[route.length - 1] };
}
export function officeDuration(event: IntelEvent): number {
  return event.type === 'COLLECTED' ? 4800 : event.type === 'ORGANISING' ? 6200 : 6800;
}
function leap(worker: WorkerPose, progress: number, flip = false): void {
  const p = clamp(progress);
  worker.action = flip ? 'backflip' : 'hop';
  worker.lift = p === 0 || p === 1 ? 0 : Math.sin(p * Math.PI) * (flip ? 65 : 24);
  worker.rotation = flip ? -360 * p : 0;
}
function move(worker: WorkerPose, route: readonly OfficePoint[], p: number, action: 'walk' | 'run'): void {
  worker.position = pointAlong(route, p);
  worker.action = action;
}

/** Each timeline is created by a real pipeline event. No event means no staged work. */
export function officeFrame(event: IntelEvent | null, elapsed: number): OfficeFrame {
  const workers: WorkerPose[] = OFFICE_WORKERS.map(worker => ({
    position: { ...worker.home }, action: 'idle', stack: false, note: '', lift: 0, rotation: 0,
  }));
  const frame: OfficeFrame = { workers, papers: [], boardProgress: 0, caption: '六位同事就位，等待下一批情报' };
  if (!event) return frame;
  const t = Math.max(0, elapsed);
  if (event.type === 'COLLECTED') {
    // Source descriptor also handles valid empty feeds and reclassified policy headlines.
    const policy = event.source === 'gov' || event.source === 'pboc';
    const index = policy ? 1 : 0;
    const worker = workers[index];
    const home = OFFICE_WORKERS[index].home;
    const side = policy ? 93 : 7;
    const route = [home, { x: home.x, y: 14 }, { x: side, y: 14 }, { x: side, y: 0 }];
    frame.caption = `${policy ? '政策' : '市场'}窗口收到 ${event.count} 条 · ${t < 2450 ? '采集员前往接收' : '带着原始资料跑回工位'}`;
    if (t < 1800) move(worker, route, t / 1800, 'walk');
    else if (t < 2450) {
      worker.position = { x: side, y: 0 };
      leap(worker, (t - 1800) / 650);
      worker.note = `+${event.count}`;
    } else if (t < 4350) {
      move(worker, [...route].reverse(), (t - 2450) / 1900, 'run');
      worker.stack = event.count > 0;
    } else {
      worker.stack = event.count > 0;
      worker.note = `+${event.count} 已送达`;
    }
    if (t >= 4350 && t < 4800) workers.forEach((other, i) => { if (i !== index) leap(other, (t - 4350) / 450); });
  } else if (event.type === 'ORGANISING') {
    frame.caption = t < 2600 ? '原始信息交给整理员 · 分类、核对、去重' : t < 4300 ? '传递员正在跑腿 · 整理好的情报送往汇总工位' : '交接完成 · 准备生成今日简报';
    if (t < 1100) {
      const p = t / 1100;
      if (event.input > 0) frame.papers = [
        pointAlong([{ x: 21, y: 32 }, { x: 21, y: 78 }], p),
        pointAlong([{ x: 79, y: 32 }, { x: 50, y: 32 }, { x: 50, y: 78 }], p),
      ];
    }
    if (t >= 1100 && t < 4300) {
      workers[2].action = workers[3].action = 'type';
      workers[2].note = `已整理 ${event.count}`;
      workers[3].note = `已去重 ${event.dropped}`;
    }
    const pickup = [{ x: 79, y: 78 }, { x: 64, y: 78 }, { x: 64, y: 56 }, { x: 36, y: 56 }, { x: 36, y: 78 }];
    const delivery = [{ x: 36, y: 78 }, { x: 36, y: 56 }, { x: 64, y: 56 }, { x: 64, y: 32 }, { x: 50, y: 32 }];
    const returning = [{ x: 50, y: 32 }, { x: 64, y: 32 }, { x: 64, y: 56 }, { x: 93, y: 56 }, { x: 93, y: 78 }, { x: 79, y: 78 }];
    if (t >= 1100 && t < 2600) move(workers[4], pickup, (t - 1100) / 1500, 'run');
    else if (t >= 2600 && t < 4300) {
      move(workers[4], delivery, (t - 2600) / 1700, 'run');
      workers[4].stack = event.count > 0;
      workers[4].note = '送情报！';
    } else if (t >= 4300 && t < 5750) {
      move(workers[4], returning, (t - 4300) / 1450, 'run');
      workers[5].note = '收到情报';
      workers[5].stack = event.count > 0;
    }
    if (t >= 4300 && t < 4900) leap(workers[5], (t - 4300) / 600);
    if (t >= 5750 && t < 6200) workers.forEach(worker => leap(worker, (t - 5750) / 450));
  } else {
    const summariser = workers[5];
    const route = [OFFICE_WORKERS[5].home, { x: 50, y: 0 }];
    frame.caption = t < 1600 ? '汇总员带着简报走向大板' : t < 4000 ? '今日信息正在上墙 · 保留每条信息的来源' : '今日简报已更新 · 后空翻庆祝，收工！';
    frame.boardProgress = clamp((t - 1600) / 2300);
    if (t < 1600) {
      move(summariser, route, t / 1600, 'walk');
      summariser.stack = event.count > 0;
    } else if (t < 5200) {
      summariser.position = { x: 50, y: 0 };
      summariser.note = t < 4000 ? '简报上墙中' : '汇总完成！';
      if (t >= 4000 && t <= 5000) leap(summariser, (t - 4000) / 1000, true);
    } else if (t < 6800) move(summariser, [...route].reverse(), (t - 5200) / 1600, 'walk');
    if (t >= 4000 && t < 4600) workers.forEach((worker, i) => { if (i !== 5) leap(worker, (t - 4000) / 600); });
  }
  return frame;
}
