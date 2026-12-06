import { useEffect, useRef, useState, useSyncExternalStore, type CSSProperties } from 'react';
import bananaCat from '../../assets/agents/banana-cat.png';
import bababoyi from '../../assets/agents/bababoyi.png';
import baga from '../../assets/agents/baga.png';
import daodun from '../../assets/agents/daodun.png';
import nailong from '../../assets/agents/nailong.png';
import waibi from '../../assets/agents/waibi.png';
import { useAgent } from '../../context/AgentContext';
import { CREW_ROLES, workEngine, type AnchorKind, type CrewRole, type CrewTaskState } from '../../Strategy/workEngine';
import AgentStatus from './AgentStatus';
import { crewWithinViewport, groundRoute, pointOnRoute, routeLength, viewportToContent, type CrewViewport, type GroundPoint } from './crewPath';
import './crew.css';

export const CREW_LABELS: Record<CrewRole, string> = { risk_officer: '风控官', scout: '侦察兵', analyst: '分析师', executor: '执行员', manager: '管仓员', sentinel: '哨兵' };
const SOURCES = { daodun, 'banana-cat': bananaCat, waibi, nailong, bababoyi, baga };
const ROLES = Object.keys(CREW_ROLES) as CrewRole[];
const EXCLUDED = '[data-agent-exclude], .app-header, [role="marquee"], .tab-bar, nav';
type Station = GroundPoint & { element?: Element; visible: boolean; perch?: 'top' | 'bottom' };
type Trip = { route: GroundPoint[]; length: number; elapsed: number; duration: number; delay: number; run: boolean; packet?: GroundPoint[] };
type PanelRect = { left: number; top: number; right: number; bottom: number; width: number; height: number };
type Member = { position: GroundPoint; home: Station; trip?: Trip; task?: Readonly<CrewTaskState>; workElapsed: number; tag?: string; tagMs: number; history: GroundPoint[]; trailMs?: number; lastRun?: boolean; taskStation?: Station; taskRect?: PanelRect };

function kindOf(element: Element): AnchorKind | undefined {
  const explicit = element.getAttribute('data-agent-anchor');
  if (explicit) return explicit as AnchorKind;
  const heading = element.querySelector('h1,h2,h3,[role="heading"]');
  const text = `${heading?.textContent ?? ''} ${element.getAttribute('aria-label') ?? ''}`.toLowerCase();
  if (/风控|risk|拦截/.test(text)) return 'risk';
  if (/持仓|position|净值|equity|交易台/.test(text)) return 'positions';
  if (/信号|signal|队列/.test(text)) return 'signals';
  if (/图表|chart|k线|神经网/.test(text) || element.querySelector('[data-agent-chart]')) return 'chart';
  if (/日志|log|频道|活动/.test(text)) return 'log';
  if (/新闻|news/.test(text)) return 'news';
}

function contentRect(element: Element, main: HTMLElement): PanelRect {
  const rect = element.getBoundingClientRect();
  const container = main.getBoundingClientRect();
  const point = viewportToContent(
    { x: rect.left, y: rect.top },
    { x: container.left + main.clientLeft, y: container.top + main.clientTop },
    { x: main.scrollLeft, y: main.scrollTop },
  );
  return { left: point.x, top: point.y, right: point.x + rect.width, bottom: point.y + rect.height, width: rect.width, height: rect.height };
}

/** Feet are the coordinate origin. Stations stay in the app-main content plane. */
function stations(main: HTMLElement): { element: Element; kind?: AnchorKind; rect: PanelRect }[] {
  return Array.from(main.querySelectorAll('[data-agent-anchor], section, article, .panel, .card'))
    .filter(el => !el.closest(`${EXCLUDED}, [data-agent-overlay]`))
    .map(element => ({ element, kind: kindOf(element), rect: contentRect(element, main) }))
    .filter(({ rect }) => rect.width >= 90 && rect.height >= 80);
}

function stationFor(kind: AnchorKind, index: number, main: HTMLElement, occupied: GroundPoint[] = [], perched = false): Station {
  const panels = stations(main);
  const preferred = panels.filter(p => p.kind === kind);
  const explicit = preferred.filter(p => p.element.hasAttribute('data-agent-anchor'));
  const candidates = explicit.length ? explicit : preferred.length ? preferred : panels.length ? [panels[index % panels.length]] : [];
  const excludes = Array.from(document.querySelectorAll(EXCLUDED)).map(el => contentRect(el, main)).filter(r => r.width && r.height);
  const overhead = perched ? Array.from(document.querySelectorAll('.app-header, [role="marquee"], .nd-ticker')).map(el => contentRect(el, main)).filter(r => r.width && r.height) : [];
  const contentWidth = Math.max(main.clientWidth, main.scrollWidth);
  for (const { element, rect } of candidates) {
    if (perched) {
      // The sprite's feet/shadow origin sits on the border; nothing perches inside.
      for (let slot = 0; slot < 6; slot++) {
        const x = Math.min(contentWidth - 38, rect.right - 40) - slot * 68;
        if (x < Math.max(38, rect.left + 32)) continue;
        const below = rect.top <= 70 || overhead.some(r => x + 34 > r.left && x - 34 < r.right && rect.top - 74 < r.bottom && rect.top >= r.top);
        const y = below ? rect.bottom : rect.top;
        const top = below ? y - 5 : y - 74;
        const bottom = below ? y + 92 : y + 6;
        if (excludes.some(r => x + 34 > r.left && x - 34 < r.right && bottom > r.top && top < r.bottom)) continue;
        if (occupied.some(p => Math.abs(p.x - x) < 64 && Math.abs(p.y - y) < 86)) continue;
        return { x, y, element, visible: true, perch: below ? 'bottom' : 'top' };
      }
      continue;
    }
    // A second member on positions takes the other corner, with further slots on small pages.
    const slots = [[0, 5, 1, 4, 2, 3][index], 0, 5, 1, 4, 2, 3];
    for (const slot of slots) {
      const x = Math.max(38, Math.min(contentWidth - 38, rect.left + 40 + slot * Math.min(74, (rect.width - 80) / 5)));
      for (const y of [rect.bottom - 32, rect.top + 70]) {
        if (y - 60 < rect.top || y + 32 > rect.bottom) continue;
        if (excludes.some(r => x + 34 > r.left && x - 34 < r.right && y + 32 > r.top && y - 58 < r.bottom)) continue;
        if (occupied.some(p => Math.abs(p.x - x) < 64 && Math.abs(p.y - y) < 86)) continue;
        return { x, y, element, visible: true };
      }
    }
  }
  // When no panel fits (e.g. a tiny scrolled viewport), keep access through CREW.
  return { x: 38 + index * 68, y: 180, visible: false };
}

export default function CrewLayer() {
  const { state, dispatch } = useAgent();
  const snapshot = useSyncExternalStore(workEngine.subscribe, workEngine.getSnapshot, workEngine.getSnapshot);
  const [enabled, setEnabled] = useState(() => { try { return localStorage.getItem('gq-crew-enabled') !== 'false'; } catch { return true; } });
  const [selected, setSelected] = useState<CrewRole | null>(null);
  const [hidden, setHidden] = useState(document.hidden);
  const root = useRef<HTMLDivElement>(null);
  const reconcile = useRef<() => void>(() => {});
  const flags = useRef({ enabled, stopped: state.emergencyStopped });
  flags.current = { enabled, stopped: state.emergencyStopped };
  const members = useRef<Record<CrewRole, Member>>(Object.fromEntries(ROLES.map((role): [CrewRole, Member] => [role, { position: { x: 0, y: 0 }, home: { x: 0, y: 0, visible: false }, workElapsed: 0, tagMs: 0, history: [] }])) as Record<CrewRole, Member>);

  useEffect(() => { reconcile.current(); }, [enabled, state.emergencyStopped]);
  useEffect(() => { try { localStorage.setItem('gq-crew-enabled', String(enabled)); } catch { /* optional storage */ } }, [enabled]);
  useEffect(() => {
    if (state.gotoTarget) { dispatch({ type: 'SET_VIEW_MODE', viewMode: 'expanded' }); setSelected('scout'); }
  }, [state.gotoTarget, dispatch]);

  useEffect(() => {
    const main = root.current?.closest<HTMLElement>('.app-main');
    if (!main) return;
    const media = matchMedia('(prefers-reduced-motion: reduce)');
    const chains = new Map<string, GroundPoint>();
    const nodes = new Map(ROLES.map(role => [role, root.current!.querySelector<HTMLElement>(`[data-crew-role="${role}"]`)!]));
    let raf = 0, layoutFrame = 0, previous = 0, sampleMs = 0;
    let layoutWidth = innerWidth, layoutHeight = innerHeight;
    let viewport: CrewViewport;
    const glows = new Set<Element>();
    const isActive = () => flags.current.enabled && !flags.current.stopped;
    let wasActive = isActive();
    reconcile.current = () => {
      const active = isActive();
      if (active && !wasActive) for (const task of workEngine.getSnapshot().running) workEngine.restartTravel(task.id);
      wasActive = active;
    };
    const measure = () => {
      const reroute: string[] = [];
      const resized = layoutWidth !== innerWidth || layoutHeight !== innerHeight;
      layoutWidth = innerWidth; layoutHeight = innerHeight;
      viewport = { left: main.scrollLeft, top: main.scrollTop, right: main.scrollLeft + main.clientWidth, bottom: main.scrollTop + main.clientHeight };
      const occupied: GroundPoint[] = [];
      ROLES.forEach((role, index) => {
        const member = members.current[role];
        const oldHome = member.home;
        member.home = stationFor(CREW_ROLES[role].anchorKind, index, main, occupied, true);
        if (member.home.visible) occupied.push(member.home);
        if ((!member.trip && !member.task && member.tagMs === 0) || !isActive()) member.position = { x: member.home.x, y: member.home.y };
        else if (oldHome.element !== member.home.element || Math.abs(member.home.x - oldHome.x) > 1 || Math.abs(member.home.y - oldHome.y) > 1) {
          const dx = member.home.x - oldHome.x, dy = member.home.y - oldHome.y;
          if (!member.task) {
            member.position = { x: member.position.x + dx, y: member.position.y + dy };
            if (member.trip) member.trip.route = member.trip.route.map(p => ({ x: p.x + dx, y: p.y + dy }));
          }
        }
        if (member.task && isActive()) {
          const panel = member.taskStation?.element;
          if (resized || (panel && !panel.isConnected)) reroute.push(member.task.id);
          else if (panel && member.taskRect) {
            const rect = contentRect(panel, main);
            const dx = rect.left - member.taskRect.left, dy = rect.bottom - member.taskRect.bottom;
            member.position = { x: member.position.x + dx, y: member.position.y + dy };
            if (member.trip) member.trip.route = member.trip.route.map(p => ({ x: p.x + dx, y: p.y + dy }));
            member.taskRect = rect;
          }
        }
      });
      reroute.forEach(id => workEngine.restartTravel(id));
      paint(0);
    };
    const scheduleMeasure = () => { cancelAnimationFrame(layoutFrame); layoutFrame = requestAnimationFrame(measure); };
    const beginTrip = (member: Member, target: GroundPoint, relay = false, packetFrom?: GroundPoint) => {
      const route = groundRoute(member.position, target), length = routeLength(route);
      const run = relay || length > 170;
      const packet = packetFrom ? groundRoute(packetFrom, member.position) : undefined;
      const delay = media.matches || !packet ? 0 : Math.min(850, routeLength(packet) / 900 * 1000);
      const duration = media.matches ? 0 : length / (run ? 260 : 105) * 1000;
      member.history = []; member.trailMs = 0; member.lastRun = run;
      member.trip = { route, length, elapsed: 0, duration, delay, run, packet };
      return delay + duration;
    };
    const onTask = workEngine.subscribe(event => {
      if (!('task' in event)) return;
      const task = event.task, member = members.current[task.role];
      if (event.type === 'TASK_TRAVELLING') {
        member.task = task; member.workElapsed = 0; member.tag = undefined;
        if (isActive()) {
          const occupied = ROLES.filter(role => role !== task.role).map(role => members.current[role].position);
          const target = stationFor(task.anchorKind, (ROLES.indexOf(task.role) + 3) % 6, main, occupied);
          member.taskStation = target.visible ? target : member.home;
          member.taskRect = member.taskStation.element ? contentRect(member.taskStation.element, main) : undefined;
          const source = task.chainId ? chains.get(task.chainId) : undefined;
          const duration = beginTrip(member, target.visible ? target : member.home, !!task.chainId, source);
          // Keep the work clock aligned with a real walk, including the relay packet.
          workEngine.setTravelDuration(task.id, duration, true);
        }
      } else if (event.type === 'TASK_WORKING') {
        member.task = task; member.workElapsed = 0;
        if (member.trip && isActive()) member.position = pointOnRoute(member.trip.route, member.trip.length);
        member.trip = undefined;
      } else if (event.type === 'TASK_DONE') {
        member.task = undefined; member.taskStation = undefined; member.taskRect = undefined; member.trip = undefined; member.tag = task.resultTag ?? 'PASS'; member.tagMs = 2200;
        if (task.chainId) {
          chains.set(task.chainId, { ...member.position });
          if (chains.size > 200) chains.delete(chains.keys().next().value!);
        }
      }
    });
    const paint = (dt: number) => {
      sampleMs += dt;
      const nextGlows = new Set<Element>();
      for (const [index, role] of ROLES.entries()) {
        const member = members.current[role], node = nodes.get(role)!;
        const trip = member.trip;
        let moving = false, running = false;
        if (isActive() && trip) {
          if (media.matches) { trip.duration = 0; trip.delay = 0; }
          trip.elapsed += dt;
          const elapsed = Math.max(0, trip.elapsed - trip.delay);
          const next = pointOnRoute(trip.route, trip.duration ? Math.min(1, elapsed / trip.duration) * trip.length : trip.length);
          moving = trip.elapsed >= trip.delay && elapsed < trip.duration;
          running = trip.run;
          if (next.x !== member.position.x) node.style.setProperty('--facing', next.x < member.position.x ? '-1' : '1');
          member.position = trip.elapsed < trip.delay ? member.position : next;
          if (trip.elapsed >= trip.delay + trip.duration) {
            member.trip = undefined;
            if (member.task?.status === 'travelling') workEngine.arrive(member.task.id);
          }
          const packet = node.querySelector<HTMLElement>('.crew-packet')!;
          packet.style.opacity = trip.packet && trip.elapsed < trip.delay ? '1' : '0';
          if (trip.packet && trip.delay) {
            const p = pointOnRoute(trip.packet, routeLength(trip.packet) * Math.min(1, trip.elapsed / trip.delay));
            packet.style.transform = `translate3d(${p.x - member.position.x}px,${p.y - member.position.y}px,0)`;
          }
        } else node.querySelector<HTMLElement>('.crew-packet')!.style.opacity = '0';
        if (!isActive()) {
          if (member.task?.status === 'travelling') workEngine.arrive(member.task.id);
          member.trip = undefined; member.position = { x: member.home.x, y: member.home.y };
        }
        const working = isActive() && member.task?.status === 'working';
        if (working) {
          member.workElapsed += dt;
          const panel = stationForCached(role, member.task!.anchorKind);
          if (panel) nextGlows.add(panel);
        }
        if (member.tagMs > 0) member.tagMs = Math.max(0, member.tagMs - dt);
        if (isActive() && !member.task && !member.trip && member.tagMs === 0 && Math.abs(member.position.x - member.home.x) + Math.abs(member.position.y - member.home.y) > 2) beginTrip(member, member.home);
        node.dataset.mode = moving ? running ? 'run' : 'walk' : working ? 'work' : 'station';
        const atHome = !isActive() || (!member.task && !member.trip && member.tagMs === 0 && Math.abs(member.position.x - member.home.x) + Math.abs(member.position.y - member.home.y) <= 2);
        const perch = atHome ? member.home.perch : undefined;
        // Bottom fallback hangs the body below the border, keeping its shadow on it.
        node.querySelector<HTMLElement>('.crew-facing')!.style.translate = perch === 'bottom' ? '0 58px' : '';
        node.querySelector<HTMLElement>('.crew-role-chip')!.style.top = perch === 'top' ? '-14px' : perch === 'bottom' ? '121px' : '';
        node.style.transform = `translate3d(${member.position.x}px,${member.position.y}px,0)`;
        const visible = member.home.visible && crewWithinViewport(member.position, viewport);
        node.style.opacity = visible ? '1' : '0';
        node.style.pointerEvents = visible ? 'auto' : 'none';
        node.style.setProperty('--progress', String(Math.min(1, member.workElapsed / Math.max(1, member.task?.durationMs ?? 1))));
        const tag = node.querySelector<HTMLElement>('.crew-tag')!;
        const label = flags.current.stopped ? 'KILL' : member.tagMs > 0 && isActive() ? member.tag : undefined;
        if (tag.textContent !== (label ?? '')) tag.textContent = label ?? '';
        tag.dataset.tag = label ?? '';
        tag.style.opacity = label ? '1' : '0';
        member.trailMs = moving ? 500 : Math.max(0, (member.trailMs ?? 0) - dt);
        if (sampleMs >= 45 && moving && !media.matches) {
          member.history.unshift({ ...member.position }); member.history.length = Math.min(member.history.length, 12);
        }
        node.querySelectorAll<HTMLElement>('.crew-filament, .crew-ghost').forEach((trail, i) => {
          const old = member.history[trail.classList.contains('crew-ghost') ? (i % 2 + 1) * 3 : i];
          trail.style.opacity = isActive() && (member.trailMs ?? 0) > 0 && old && !media.matches && (!trail.classList.contains('crew-ghost') || member.lastRun) ? String((member.trailMs ?? 0) / 500 * (trail.classList.contains('crew-ghost') ? .16 / (i % 2 + 1) : .38 * (1 - i / 12))) : '0';
          if (old) trail.style.transform = `translate3d(${old.x - member.position.x}px,${old.y - member.position.y}px,0)`;
        });
        node.style.setProperty('--idle-delay', `${index * -.43}s`);
      }
      for (const el of glows) if (!nextGlows.has(el)) el.classList.remove('gq-crew-panel-working');
      for (const el of nextGlows) if (!glows.has(el)) el.classList.add('gq-crew-panel-working');
      glows.clear(); nextGlows.forEach(el => glows.add(el));
      if (sampleMs >= 45) sampleMs = 0;
    };
    // Panel lookup is refreshed with layout, never measured inside the animation loop.
    const taskPanels = new Map<string, Element | undefined>();
    const stationForCached = (role: CrewRole, kind: AnchorKind) => taskPanels.get(`${role}:${kind}`);
    const refreshPanels = () => {
      for (const role of ROLES) for (const kind of ['chart', 'signals', 'risk', 'positions', 'log', 'news'] as AnchorKind[]) taskPanels.set(`${role}:${kind}`, stationFor(kind, ROLES.indexOf(role), main).element);
    };
    const layout = () => { refreshPanels(); measure(); };
    const tick = (now: number) => {
      const dt = previous ? now - previous : 0; previous = now;
      paint(dt); raf = requestAnimationFrame(tick);
    };
    const visibility = () => {
      setHidden(document.hidden); cancelAnimationFrame(raf); previous = 0;
      if (!document.hidden) { layout(); raf = requestAnimationFrame(tick); }
    };
    layout();
    // Recover tasks already reserved before this overlay mounted.
    for (const task of workEngine.getSnapshot().running) {
      members.current[task.role].task = task;
      if (task.status === 'travelling' && isActive()) {
        const occupied = ROLES.filter(role => role !== task.role).map(role => members.current[role].position);
        const target = stationFor(task.anchorKind, (ROLES.indexOf(task.role) + 3) % 6, main, occupied);
        const member = members.current[task.role];
        member.taskStation = target.visible ? target : member.home;
        member.taskRect = member.taskStation.element ? contentRect(member.taskStation.element, main) : undefined;
        workEngine.setTravelDuration(task.id, beginTrip(members.current[task.role], target.visible ? target : members.current[task.role].home, !!task.chainId), true);
      }
    }
    if (!document.hidden) raf = requestAnimationFrame(tick);
    const observer = new ResizeObserver(() => { refreshPanels(); scheduleMeasure(); });
    if (main) observer.observe(main);
    const mutations = new MutationObserver(() => { refreshPanels(); scheduleMeasure(); });
    if (main) mutations.observe(main, { childList: true, subtree: true });
    const onLayout = () => { refreshPanels(); scheduleMeasure(); };
    window.addEventListener('resize', onLayout);
    window.addEventListener('scroll', onLayout, true);
    document.addEventListener('visibilitychange', visibility);
    return () => {
      onTask(); reconcile.current = () => {};
      for (const task of workEngine.getSnapshot().running) if (task.status === 'travelling') workEngine.arrive(task.id);
      cancelAnimationFrame(raf); cancelAnimationFrame(layoutFrame); observer.disconnect(); mutations.disconnect();
      window.removeEventListener('resize', onLayout); window.removeEventListener('scroll', onLayout, true); document.removeEventListener('visibilitychange', visibility);
      glows.forEach(el => el.classList.remove('gq-crew-panel-working'));
    };
  }, []);

  const active = enabled && !state.emergencyStopped;
  return <>
    <div ref={root} data-agent-overlay="true" className={`gq-crew-layer${hidden ? ' is-hidden' : ''}${!active ? ' is-off' : ''}`}>
      {ROLES.map(role => <button key={role} type="button" data-crew-role={role} data-mode="station" className={`crew-member crew-${role}`} aria-label={`${CREW_ROLES[role].name} ${CREW_LABELS[role]} 状态`} aria-haspopup="dialog" aria-expanded={selected === role} onClick={() => setSelected(role)} style={{ '--facing': 1 } as CSSProperties}>
        {Array.from({ length: 12 }, (_, i) => <i className="crew-filament" key={i} />)}
        <i className="crew-packet" /><i className="crew-station-ring" /><i className="crew-shadow" />
        {[0, 1].map(i => <span className="crew-ghost" key={i}><img src={SOURCES[CREW_ROLES[role].skin]} alt="" /></span>)}
        <span className="crew-facing"><span className="crew-lean"><span className="crew-gait"><img src={SOURCES[CREW_ROLES[role].skin]} alt="" draggable={false} /></span></span></span>
        <span className="crew-tool" aria-hidden="true">{role === 'risk_officer' ? '⬡' : role === 'scout' ? '⌕' : role === 'analyst' ? '∿' : role === 'executor' ? '⚒' : role === 'manager' ? '⚙' : '✎'}</span>
        <span className="crew-progress"><span /></span><i className="crew-scan" />
        <i className="crew-dust dust-a" /><i className="crew-dust dust-b" />
        <span className="crew-tag" /><span className="crew-role-chip">{CREW_LABELS[role]}<small>{CREW_ROLES[role].name}</small></span>
      </button>)}
    </div>
    {selected && <AgentStatus onClose={() => setSelected(null)} onViewMode={viewMode => dispatch({ type: 'SET_VIEW_MODE', viewMode })} skinSources={SOURCES} crew={{ members: CREW_ROLES, selected, onSelect: setSelected, enabled, setEnabled, snapshot, labels: CREW_LABELS }} />}
  </>;
}
