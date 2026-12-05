import { useCallback, useEffect, useRef, useState, type PointerEvent as ReactPointerEvent } from 'react';
import { clampPosition, useAgent, type AgentPosition } from '../../context/AgentContext';
import { requestAgentChartGoto } from '../../chart/agentBridge';

export type AgentAnchorKind = 'chart' | 'positions' | 'signals' | 'risk' | 'panel';

interface AgentAnchor {
  element: Element;
  kind: AgentAnchorKind;
  x: number;
  y: number;
  distance: number;
}

interface MovementResult {
  position: AgentPosition;
  moving: boolean;
  direction: 'left' | 'right';
  opacity: number;
  anchorKind: AgentAnchorKind;
  flightKind: 'signal' | 'risk' | null;
  dragHandlers: {
    onPointerDown: (event: ReactPointerEvent<HTMLDivElement>) => void;
    onPointerMove: (event: ReactPointerEvent<HTMLDivElement>) => void;
    onPointerUp: (event: ReactPointerEvent<HTMLDivElement>) => void;
    onPointerCancel: (event: ReactPointerEvent<HTMLDivElement>) => void;
  };
}

const SPRITE_SIZE = 128;
const TOP_SAFE = 112;
const BOTTOM_SAFE = 104;
const EXCLUDED = '[data-agent-exclude], .app-header, [role="marquee"], .nd-ticker';

function overlapsExclusion(position: AgentPosition): boolean {
  return Array.from(document.querySelectorAll(EXCLUDED)).some(element => {
    const rect = element.getBoundingClientRect();
    return rect.width > 0 && rect.height > 0 && position.x < rect.right
      && position.x + SPRITE_SIZE > rect.left && position.y < rect.bottom
      && position.y + SPRITE_SIZE > rect.top;
  });
}

function anchorKind(element: Element): AgentAnchorKind {
  const explicit = element.getAttribute('data-agent-anchor')?.toLowerCase() ?? '';
  const text = `${explicit} ${element.textContent ?? ''}`.toLowerCase();
  if (text.includes('风控') || text.includes('risk')) return 'risk';
  if (text.includes('持仓') || text.includes('position')) return 'positions';
  if (text.includes('信号') || text.includes('signal')) return 'signals';
  if (text.includes('图表') || text.includes('chart') || text.includes('k线')) return 'chart';
  return 'panel';
}

function visibleAnchors(): AgentAnchor[] {
  if (typeof document === 'undefined') return [];
  const explicit = Array.from(document.querySelectorAll('[data-agent-anchor]'))
    .filter(element => !element.closest(`[data-agent-overlay="true"], ${EXCLUDED}`));
  const fallback = Array.from(document.querySelectorAll('main section, main article, main .panel, main .card, main [class*="panel"], main [class*="card"]'));
  const elements = explicit.length > 0 ? explicit : fallback;
  const width = window.innerWidth;
  const height = window.innerHeight;
  return elements.map((element) => {
    const rect = element.getBoundingClientRect();
    return { element, rect };
  }).filter(({ element, rect }) => {
    if (element.closest(`[data-agent-overlay="true"], ${EXCLUDED}`)) return false;
    return rect.width > 32 && rect.height > 32 && rect.bottom > TOP_SAFE && rect.top < height - BOTTOM_SAFE
      && rect.right > 0 && rect.left < width;
  }).map(({ element, rect }) => ({
    element,
    kind: anchorKind(element),
    // Keep the center on the corner, even at the viewport's right edge.
    x: rect.right - SPRITE_SIZE / 2,
    y: rect.top - SPRITE_SIZE / 2,
    distance: 0,
  })).filter(anchor => anchor.x >= 0 && anchor.x <= width - SPRITE_SIZE / 2
    && anchor.y >= TOP_SAFE && anchor.y + SPRITE_SIZE <= height - BOTTOM_SAFE
    && !overlapsExclusion(anchor));
}

function nearestAnchor(kind: AgentAnchorKind | undefined, from: AgentPosition): AgentAnchor | undefined {
  const anchors = visibleAnchors();
  const preferred = kind ? anchors.filter((anchor) => anchor.kind === kind) : anchors;
  const candidates = preferred.length > 0 ? preferred : anchors;
  return candidates.map((anchor) => ({ ...anchor, distance: Math.hypot(anchor.x - from.x, anchor.y - from.y) }))
    .sort((a, b) => a.distance - b.distance)[0];
}

function edgePosition(position: AgentPosition): AgentPosition {
  const width = typeof window === 'undefined' ? 1024 : window.innerWidth;
  const height = typeof window === 'undefined' ? 768 : window.innerHeight;
  const distances = [
    { x: 10, y: position.y, distance: position.x },
    { x: Math.max(10, width - SPRITE_SIZE - 10), y: position.y, distance: width - SPRITE_SIZE - position.x },
    { x: position.x, y: TOP_SAFE, distance: position.y - TOP_SAFE },
    { x: position.x, y: Math.max(TOP_SAFE, height - BOTTOM_SAFE - SPRITE_SIZE), distance: height - BOTTOM_SAFE - position.y },
  ];
  return clampPosition(distances.sort((a, b) => a.distance - b.distance)[0]);
}

function safePosition(position: AgentPosition): AgentPosition {
  const width = typeof window === 'undefined' ? 1024 : window.innerWidth;
  const height = typeof window === 'undefined' ? 768 : window.innerHeight;
  const clamped = clampPosition(position, { width, height });
  return { x: clamped.x, y: Math.min(Math.max(TOP_SAFE, clamped.y), Math.max(TOP_SAFE, height - BOTTOM_SAFE - SPRITE_SIZE)) };
}

export function useAgentMovement(): MovementResult {
  const { state, dispatch } = useAgent();
  const [position, setPosition] = useState<AgentPosition>(() => safePosition(state.position));
  const [moving, setMoving] = useState(false);
  const [direction, setDirection] = useState<'left' | 'right'>('right');
  const [anchorKind, setAnchorKind] = useState<AgentAnchorKind>('panel');
  const [flightKind, setFlightKind] = useState<'signal' | 'risk' | null>(null);
  const [pageHidden, setPageHidden] = useState(false);
  const positionRef = useRef(position);
  const timeoutRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const animationRef = useRef<number | null>(null);
  const roamIndex = useRef(0);
  const lastEventTs = useRef<number | null>(null);
  const dragging = useRef(false);
  const dragOffset = useRef({ x: 0, y: 0 });
  const reducedMotion = useRef(false);
  const currentAnchor = useRef<AgentAnchor | null>(null);
  const statusRef = useRef(state.status);
  statusRef.current = state.status;

  const clearSchedule = useCallback(() => {
    if (timeoutRef.current !== null) clearTimeout(timeoutRef.current);
    timeoutRef.current = null;
  }, []);

  const animateTo = useCallback((target: AgentPosition, duration: number, arrived?: () => void) => {
    if (animationRef.current !== null) cancelAnimationFrame(animationRef.current);
    const start = { ...positionRef.current };
    const anchor = 'element' in target ? target as AgentAnchor : null;
    currentAnchor.current = anchor;
    const destination = anchor ? { x: anchor.x, y: anchor.y } : safePosition(target);
    if (statusRef.current === 'Scanning') dispatch({ type: 'SET_STATUS', status: 'Idle' });
    const left = destination.x < start.x - 1;
    setDirection(left ? 'left' : 'right');
    if (reducedMotion.current || duration <= 0) {
      animationRef.current = null;
      setMoving(false);
      positionRef.current = destination;
      setPosition(destination);
      dispatch({ type: 'SET_POSITION', position: destination });
      arrived?.();
      return;
    }
    setMoving(true);
    let previousTime = performance.now();
    let velocity = { x: 0, y: 0 };
    const stiffness = Math.max(45, Math.min(115, 90 * (1600 / Math.max(900, duration))));
    const damping = 18;
    const tick = (now: number) => {
      const step = Math.min(0.032, Math.max(0.001, (now - previousTime) / 1000));
      previousTime = now;
      const displacement = { x: destination.x - positionRef.current.x, y: destination.y - positionRef.current.y };
      velocity = {
        x: velocity.x + (displacement.x * stiffness - velocity.x * damping) * step,
        y: velocity.y + (displacement.y * stiffness - velocity.y * damping) * step,
      };
      const next = { x: positionRef.current.x + velocity.x * step, y: positionRef.current.y + velocity.y * step };
      positionRef.current = next;
      setPosition(next);
      const settled = Math.hypot(destination.x - next.x, destination.y - next.y) < 0.45
        && Math.hypot(velocity.x, velocity.y) < 1.2;
      if (!settled) animationRef.current = requestAnimationFrame(tick);
      else {
        animationRef.current = null;
        setMoving(false);
        positionRef.current = destination;
        setPosition(destination);
        dispatch({ type: 'SET_POSITION', position: destination });
        arrived?.();
      }
    };
    animationRef.current = requestAnimationFrame(tick);
  }, [dispatch]);

  const scheduleRoam = useCallback((delay = 500) => {
    clearSchedule();
    timeoutRef.current = setTimeout(() => {
      if (pageHidden || state.chartInteracting || !state.roamEnabled || state.emergencyStopped || dragging.current) {
        scheduleRoam(1000);
        return;
      }
      const anchors = visibleAnchors();
      if (anchors.length === 0) {
        scheduleRoam(1800);
        return;
      }
      const target = anchors[roamIndex.current % anchors.length];
      roamIndex.current += 1;
      setAnchorKind(target.kind);
      dispatch({ type: 'SET_MOVEMENT_MODE', movementMode: 'roaming' });
      animateTo(target, 1200 + Math.random() * 1200, () => {
        const valid = visibleAnchors().some(anchor => anchor.element === target.element
          && Math.hypot(anchor.x - target.x, anchor.y - target.y) < 1);
        if (!valid) { scheduleRoam(0); return; }
        if (statusRef.current !== 'Signal' && statusRef.current !== 'Alert') dispatch({ type: 'SET_STATUS', status: 'Scanning' });
        timeoutRef.current = setTimeout(() => {
          if (statusRef.current !== 'Signal' && statusRef.current !== 'Alert') dispatch({ type: 'SET_STATUS', status: 'Idle' });
          scheduleRoam(0);
        }, 2000 + Math.random() * 3000);
      });
    }, delay);
  }, [animateTo, clearSchedule, dispatch, pageHidden, state.chartInteracting, state.emergencyStopped, state.roamEnabled]);

  useEffect(() => {
    const media = window.matchMedia?.('(prefers-reduced-motion: reduce)');
    reducedMotion.current = Boolean(media?.matches);
    const onChange = () => { reducedMotion.current = Boolean(media?.matches); };
    media?.addEventListener?.('change', onChange);
    return () => media?.removeEventListener?.('change', onChange);
  }, []);

  useEffect(() => {
    if (currentAnchor.current) return;
    const safe = safePosition(state.position);
    if (safe.x !== state.position.x || safe.y !== state.position.y) {
      positionRef.current = safe;
      setPosition(safe);
      dispatch({ type: 'SET_POSITION', position: safe });
    }
  }, [dispatch, state.position]);

  useEffect(() => {
    const checkPerch = () => {
      if (dragging.current || pageHidden || state.chartInteracting || state.emergencyStopped) return;
      const current = currentAnchor.current;
      if (current) {
        const valid = visibleAnchors().some(anchor => anchor.element === current.element
          && Math.hypot(anchor.x - current.x, anchor.y - current.y) < 1);
        if (valid) return;
      } else if (animationRef.current !== null || !overlapsExclusion(positionRef.current)) return;
      clearSchedule();
      if (animationRef.current !== null) cancelAnimationFrame(animationRef.current);
      animationRef.current = null;
      currentAnchor.current = null;
      setMoving(false);
      if (statusRef.current === 'Scanning') dispatch({ type: 'SET_STATUS', status: 'Idle' });
      const next = nearestAnchor(undefined, positionRef.current);
      if (next) {
        setAnchorKind(next.kind);
        animateTo(next, 1000, () => {
          if (state.roamEnabled) scheduleRoam(0);
        });
      } else {
        // With no panels available, wait away from quote readouts without working.
        const candidates: AgentPosition[] = [];
        for (let y = TOP_SAFE; y <= window.innerHeight - BOTTOM_SAFE - SPRITE_SIZE; y += 32) {
          candidates.push({ x: 0, y }, { x: Math.max(0, window.innerWidth - SPRITE_SIZE), y });
        }
        const safe = candidates.find(position => !overlapsExclusion(position));
        if (safe) animateTo(safe, 1000);
        if (state.roamEnabled) scheduleRoam(1800);
      }
    };
    const interval = setInterval(checkPerch, 250);
    return () => clearInterval(interval);
  }, [animateTo, clearSchedule, dispatch, pageHidden, scheduleRoam, state.chartInteracting, state.emergencyStopped, state.roamEnabled]);

  useEffect(() => {
    const onVisibility = () => setPageHidden(document.visibilityState === 'hidden');
    document.addEventListener('visibilitychange', onVisibility);
    return () => document.removeEventListener('visibilitychange', onVisibility);
  }, []);

  useEffect(() => {
    if (pageHidden) {
      clearSchedule();
      if (animationRef.current !== null) cancelAnimationFrame(animationRef.current);
      setMoving(false);
    } else if (state.chartInteracting) {
      clearSchedule();
      setMoving(false);
      animateTo(edgePosition(positionRef.current), 420);
    } else if (state.roamEnabled && !state.emergencyStopped && !pageHidden) {
      scheduleRoam(4000);
    }
    return clearSchedule;
  }, [animateTo, clearSchedule, pageHidden, scheduleRoam, state.chartInteracting, state.emergencyStopped, state.roamEnabled]);

  useEffect(() => {
    const event = state.lastEvent;
    if (!event || event.ts === lastEventTs.current || (event.type !== 'RISK_ALERT' && event.type !== 'SIGNAL_LONG' && event.type !== 'SIGNAL_SHORT')) return;
    lastEventTs.current = event.ts;
    clearSchedule();
    const kind: AgentAnchorKind = event.type === 'RISK_ALERT' ? 'risk' : 'chart';
    const target = nearestAnchor(kind, positionRef.current);
    if (!target || pageHidden) return;
    setAnchorKind(target.kind);
    setFlightKind(event.type === 'RISK_ALERT' ? 'risk' : 'signal');
    dispatch({ type: 'SET_MOVEMENT_MODE', movementMode: 'goto' });
    animateTo(target, 1400, () => {
      setTimeout(() => setFlightKind(null), 1800);
      if (state.roamEnabled && !state.chartInteracting && !state.emergencyStopped) scheduleRoam(4000);
    });
  }, [animateTo, clearSchedule, dispatch, pageHidden, scheduleRoam, state.chartInteracting, state.emergencyStopped, state.lastEvent, state.roamEnabled]);

  useEffect(() => {
    const target = state.gotoTarget;
    if (!target || target.time === undefined || target.price === undefined || pageHidden || state.chartInteracting || state.emergencyStopped) return;
    let active = true;
    let previous: AgentPosition | null = null;
    requestAgentChartGoto({ time: target.time, price: target.price }, point => {
      if (!active) return;
      const element = document.querySelector('[data-agent-chart="true"]');
      if (!element) return;
      const rect = element.getBoundingClientRect();
      const destination = safePosition({ x: rect.left + point.x - SPRITE_SIZE / 2, y: rect.top + point.y - SPRITE_SIZE / 2 });
      if (previous && Math.hypot(previous.x - destination.x, previous.y - destination.y) < 1) return;
      previous = destination;
      clearSchedule();
      setAnchorKind('chart');
      dispatch({ type: 'SET_MOVEMENT_MODE', movementMode: 'goto' });
      animateTo(destination, 1000);
    });
    return () => { active = false; };
  }, [animateTo, clearSchedule, dispatch, pageHidden, state.chartInteracting, state.emergencyStopped, state.gotoTarget]);

  useEffect(() => () => {
    clearSchedule();
    if (animationRef.current !== null) cancelAnimationFrame(animationRef.current);
  }, [clearSchedule]);

  const pointerDown = useCallback((event: ReactPointerEvent<HTMLDivElement>) => {
    currentAnchor.current = null;
    dragging.current = true;
    clearSchedule();
    if (animationRef.current !== null) cancelAnimationFrame(animationRef.current);
    animationRef.current = null;
    setMoving(false);
    if (statusRef.current === 'Scanning') dispatch({ type: 'SET_STATUS', status: 'Idle' });
    const rect = event.currentTarget.getBoundingClientRect();
    dragOffset.current = {
      x: event.clientX - rect.left + (SPRITE_SIZE - rect.width) / 2,
      y: event.clientY - rect.top + (SPRITE_SIZE - rect.height) / 2,
    };
    event.currentTarget.setPointerCapture?.(event.pointerId);
  }, [clearSchedule, dispatch]);

  const pointerMove = useCallback((event: ReactPointerEvent<HTMLDivElement>) => {
    if (!dragging.current) return;
    const next = safePosition({ x: event.clientX - dragOffset.current.x, y: event.clientY - dragOffset.current.y });
    const previous = positionRef.current;
    positionRef.current = next;
    setPosition(next);
    setDirection(next.x < previous.x ? 'left' : 'right');
    dispatch({ type: 'SET_POSITION', position: next });
  }, [dispatch]);

  const pointerUp = useCallback((event: ReactPointerEvent<HTMLDivElement>) => {
    if (!dragging.current) return;
    dragging.current = false;
    event.currentTarget.releasePointerCapture?.(event.pointerId);
    dispatch({ type: 'SET_MOVEMENT_MODE', movementMode: 'idle' });
    if (state.roamEnabled && !state.chartInteracting && !state.emergencyStopped) scheduleRoam(4000);
  }, [dispatch, scheduleRoam, state.chartInteracting, state.emergencyStopped, state.roamEnabled]);

  const opacity = state.chartInteracting ? 0.4 : pageHidden ? 0 : 1;
  return {
    position,
    moving,
    direction,
    opacity,
    anchorKind,
    flightKind,
    dragHandlers: { onPointerDown: pointerDown, onPointerMove: pointerMove, onPointerUp: pointerUp, onPointerCancel: pointerUp },
  };
}
