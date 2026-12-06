import { useMotionAllowed } from './LivingMotion';
import { useEffect, useId, useMemo, useRef, useState } from 'react';

export interface NetworkAgent {
  key: string;
  name: string;
  color: string;
  status: string;
  hasTask?: boolean;
}

export type NetworkEventKind = '巡检' | '交接' | '警报' | '否决' | '提案' | '汇报';
export interface NetworkEvent {
  agentKey: string;
  /** Destination agent for handoff events. */
  toKey?: string;
  /** Chinese chip label, or inspect / handoff / alert / veto / proposal / report. */
  kind: string;
  /** Unix milliseconds or an ISO date string. */
  ts: number | string;
}

export interface AgentNetworkProps {
  agents: readonly NetworkAgent[];
  events: readonly NetworkEvent[];
  onSelect?: (agentKey: string) => void;
  motion?: boolean;
}

const RECENT_MS = 8000;
const CHIP_MS = 2500;
const CHIP_LABELS: Record<string, NetworkEventKind> = {
  inspect: '巡检', inspection: '巡检', handoff: '交接', alert: '警报',
  veto: '否决', proposal: '提案', report: '汇报',
  巡检: '巡检', 交接: '交接', 警报: '警报', 否决: '否决', 提案: '提案', 汇报: '汇报',
};
const MONO = '"SFMono-Regular", Consolas, "Liberation Mono", monospace';
const epoch = (ts: NetworkEvent['ts']) => typeof ts === 'number' ? ts : Date.parse(ts);

/** Explicit offline fixture only; never substituted for the caller's live data.
 * Usage: <AgentNetwork {...MOCK_NETWORK} onSelect={setSelectedKey} />
 * Event timestamps are fixed to avoid manufacturing fresh activity on import.
 */
export const MOCK_NETWORK: AgentNetworkProps = {
  agents: [
    { key: 'analyst', name: '分析师', color: '#a78bfa', status: 'working' },
    { key: 'strategist', name: '策略师', color: '#43d9ff', status: 'idle' },
    { key: 'news_officer', name: '新闻官', color: '#2ee6a8', status: 'working' },
    { key: 'macro_economist', name: '宏观经济', color: '#8b93a7', status: 'idle' },
    { key: 'structure_analyst', name: '技术结构', color: '#79a9ff', status: 'working' },
    { key: 'sentiment_analyst', name: '市场情绪', color: '#ff4fd8', status: 'idle' },
    { key: 'volatility_analyst', name: '波动率', color: '#b594ff', status: 'idle' },
    { key: 'liquidity_analyst', name: '时段流动性', color: '#43d9c5', status: 'working' },
    { key: 'risk_officer', name: '风控官', color: '#ff5e7a', status: 'working' },
    { key: 'executor', name: '执行官', color: '#43d9ff', status: 'idle' },
    { key: 'data_qa', name: '数据质检', color: '#2ee6a8', status: 'working' },
    { key: 'position_manager', name: '持仓管理', color: '#a78bfa', status: 'idle' },
    { key: 'correlation_analyst', name: '组合相关性', color: '#9cb8d9', status: 'abstain' },
    { key: 'review_learner', name: '复盘学习', color: '#d39bf5', status: 'idle' },
    { key: 'strategy_miner', name: '策略挖掘', color: '#b594ff', status: 'working' },
    { key: 'strategy_manager', name: '策略总管', color: '#43d9ff', status: 'idle' },
    { key: 'strategy_hunter', name: '策略猎手', color: '#ff79c6', status: 'working' },
    { key: 'execution_auditor', name: '执行审计', color: '#91d9c8', status: 'idle' },
  ],
  events: [
    { agentKey: 'data_qa', kind: '巡检', ts: '2026-12-05T00:00:00Z' },
    { agentKey: 'risk_officer', kind: '否决', ts: '2026-12-05T00:00:01Z' },
    { agentKey: 'strategy_hunter', kind: '提案', ts: '2026-12-05T00:00:02Z' },
  ],
};

/** Pure presentation: no services, polling, implicit fixture fallback, or trading actions. */
export function AgentNetwork({ agents, events, onSelect, motion = true }: AgentNetworkProps) {
  const allowed = useMotionAllowed() && motion;
  const instanceId = useId().replace(/:/g, '');
  const hostRef = useRef<HTMLDivElement>(null);
  const svgRef = useRef<SVGSVGElement>(null);
  const [width, setWidth] = useState(720);
  const [reducedMotion, setReducedMotion] = useState(true);
  const [now, setNow] = useState(() => Date.now());
  const height = width < 480 ? 580 : 520;
  const cx = width / 2;
  const cy = height / 2;
  const commander = agents.find(agent => agent.key === 'commander');
  const colleagues = useMemo(() => agents.filter(agent => agent.key !== 'commander'), [agents]);
  const latest = useMemo(() => {
    const result = new Map<string, NetworkEvent>();
    for (const event of events) {
      const ts = epoch(event.ts);
      const previous = result.get(event.agentKey);
      if (Number.isFinite(ts) && ts <= now && (!previous || ts > epoch(previous.ts))) {
        result.set(event.agentKey, event);
      }
    }
    return result;
  }, [events, now]);

  useEffect(() => {
    const host = hostRef.current;
    if (!host) return;
    // SVG is resolution independent. Snap CSS sizing to physical pixels rather
    // than allocating a canvas backing store, including on fractional-DPR screens.
    const measure = () => {
      const dpr = window.devicePixelRatio || 1;
      const measured = host.getBoundingClientRect().width;
      if (measured > 0) setWidth(Math.max(280, Math.round(measured * dpr) / dpr));
    };
    measure();
    const observer = typeof ResizeObserver !== 'undefined' ? new ResizeObserver(measure) : undefined;
    observer?.observe(host);
    window.addEventListener('resize', measure);
    return () => { observer?.disconnect(); window.removeEventListener('resize', measure); };
  }, []);

  useEffect(() => {
    const query = window.matchMedia('(prefers-reduced-motion: reduce)');
    const update = () => setReducedMotion(query.matches);
    update();
    query.addEventListener('change', update);
    return () => query.removeEventListener('change', update);
  }, []);

  useEffect(() => {
    // Expire event chips independently from the longer activity window.
    const current = Date.now();
    setNow(current);
    const boundaries = events.flatMap(event => [
      epoch(event.ts), epoch(event.ts) + CHIP_MS, epoch(event.ts) + RECENT_MS,
    ])
      .filter(time => Number.isFinite(time) && time > current).sort((a, b) => a - b);
    let timeout: number | undefined;
    const schedule = () => {
      const time = Date.now();
      const next = boundaries.find(boundary => boundary > time);
      if (next === undefined) return;
      timeout = window.setTimeout(() => {
        setNow(Date.now());
        schedule();
      }, Math.min(2147483647, Math.max(1, next - time + 1)));
    };
    if (!document.hidden) schedule();
    return () => window.clearTimeout(timeout);
  }, [events, allowed]);

  const nodes = colleagues.map((agent, index) => {
    // Equal vertical spacing on each half of an ellipse keeps Chinese microtype
    // legible on narrow desks instead of crowding labels at the poles.
    const rightCount = Math.ceil(colleagues.length / 2);
    const right = index < rightCount;
    const count = right ? rightCount : colleagues.length - rightCount;
    const slot = right ? index : colleagues.length - 1 - index;
    const yRatio = count <= 1 ? 0 : -0.87 + 1.74 * slot / (count - 1);
    const rx = Math.max(58, cx - 89);
    const x = cx + (right ? 1 : -1) * rx * Math.sqrt(1 - yRatio * yRatio);
    const y = cy + yRatio * (cy - 62);
    const dx = x - cx;
    const dy = y - cy;
    const length = Math.hypot(dx, dy);
    const sx = cx + dx / length * 39;
    const sy = cy + dy / length * 39;
    const bend = (index % 2 ? 1 : -1) * Math.min(30, length * 0.12);
    const controlX = (sx + x) / 2 - dy / length * bend;
    const controlY = (sy + y) / 2 + dx / length * bend;

    const event = latest.get(agent.key);
    const age = event ? now - epoch(event.ts) : Infinity;
    const recent = age >= 0 && age < CHIP_MS;
    const label = recent && event ? CHIP_LABELS[event.kind] || '汇报' : null;
    return {
      agent, index, right, x, y, sx, sy, controlX, controlY,
      event, recent, label, alert: label === '警报',
      active: agent.hasTask || agent.status === 'working' || (age >= 0 && age < RECENT_MS),
      phase: index * 2.399963229728653,
      path: `M ${sx} ${sy} Q ${controlX} ${controlY} ${x} ${y}`,
    };
  });
  const activeCount = nodes.filter(node => node.active).length;
  const nodeByKey = new Map(nodes.map(node => [node.agent.key, { x: node.x, y: node.y }]));
  if (commander) nodeByKey.set(commander.key, { x: cx, y: cy });
  const handoffs = reducedMotion ? [] : events.flatMap((event, index) => {
    const age = now - epoch(event.ts);
    const source = nodeByKey.get(event.agentKey);
    const target = event.toKey ? nodeByKey.get(event.toKey) : undefined;
    if ((event.kind !== 'handoff' && event.kind !== '交接') || age < 0 || age >= CHIP_MS || !source || !target) {
      return [];
    }
    return [{ event, index, source, target }];
  });
  const animationKey = [
    ...nodes.map(node => `${node.agent.key}:${node.active}:${node.label ?? ''}:${node.event?.ts ?? ''}:${node.phase}`),
    ...handoffs.map(({ event, index }) => `handoff:${index}:${event.ts}:${event.agentKey}:${event.toKey}`),
  ].join('|');

  useEffect(() => {
    const svg = svgRef.current;
    if (!svg || reducedMotion || !allowed || !activeCount) return;
    // Mutate SVG attributes in one frame loop; no animation state rerenders.
    const animated = Array.from(svg.querySelectorAll<SVGGElement>('[data-agent-motion]')).map(group => ({
      key: group.dataset.key ?? '',
      edges: Array.from(group.querySelectorAll<SVGPathElement>('[data-agent-edge]')),
      flow: group.querySelector<SVGPathElement>('[data-flow-line]'),
      pulse: group.querySelector<SVGCircleElement>('[data-pulse]'),
      content: group.querySelector<SVGGElement>('[data-agent-content]'),
      glow: group.querySelector<SVGCircleElement>('[data-task-glow]'),
      ring: group.querySelector<SVGCircleElement>('[data-working-ring]'),
      chip: group.querySelector<SVGGElement>('[data-event-chip]'),
      alert: group.querySelector<SVGCircleElement>('[data-alert-flash]'),
      alertStart: Number(group.dataset.alertStart),
      index: Number(group.dataset.index),
      phase: Number(group.dataset.phase),
      sx: Number(group.dataset.sx), sy: Number(group.dataset.sy),
      x: Number(group.dataset.x), y: Number(group.dataset.y),
      qx: Number(group.dataset.qx), qy: Number(group.dataset.qy),
    }));
    const transfers = Array.from(svg.querySelectorAll<SVGGElement>('[data-handoff]')).map(group => ({
      source: group.dataset.source ?? '',
      target: group.dataset.target ?? '',
      start: Number(group.dataset.start),
      bend: Number(group.dataset.bend),
      arc: group.querySelector<SVGPathElement>('[data-handoff-arc]'),
      packet: group.querySelector<SVGCircleElement>('[data-handoff-packet]'),
    }));
    const hubRing = svg.querySelector<SVGCircleElement>('[data-hub-ring]');
    const hubBreath = svg.querySelector<SVGCircleElement>('[data-hub-breathe]');
    const hubKey = svg.querySelector<SVGGElement>('[data-network-hub]')?.dataset.hubKey;
    let elapsed = 0;
    let previousDrawTime: number | undefined;
    let frame: number | undefined;
    const draw = () => {
      frame = undefined;
      if (document.hidden) return;
      const time = Date.now();
      if (previousDrawTime !== undefined) elapsed += (time - previousDrawTime) / 1000;
      previousDrawTime = time;
      const positions = new Map<string, { sx: number; sy: number; x: number; y: number; qx: number; qy: number }>();
      for (const item of animated) {
        const phase = elapsed + item.phase;
        const dx = item.flow ? Math.sin(phase * 0.42) * 2.4 : 0;
        const dy = item.flow ? Math.cos(phase * 0.42) * 1.8 : 0;
        const x = item.x + dx;
        const y = item.y + dy;
        const qx = item.qx + dx * 0.5;
        const qy = item.qy + dy * 0.5;
        const path = `M ${item.sx} ${item.sy} Q ${qx} ${qy} ${x} ${y}`;
        for (const edge of item.edges) edge.setAttribute('d', path);
        item.content?.setAttribute('transform', `translate(${dx} ${dy})`);
        item.glow?.setAttribute('transform', `translate(${item.x} ${item.y}) scale(${1 + 0.22 * Math.sin(phase * 2)}) translate(${-item.x} ${-item.y})`);
        item.ring?.setAttribute('transform', `rotate(${(phase * 42) % 360} ${item.x} ${item.y})`);
        item.flow?.setAttribute('stroke-dashoffset', String(-phase * 18));
        if (item.pulse) {
          const t = ((phase * 0.34) % 1 + 1) % 1;
          const u = 1 - t;
          item.pulse.setAttribute('cx', String(u * u * item.sx + 2 * u * t * qx + t * t * x));
          item.pulse.setAttribute('cy', String(u * u * item.sy + 2 * u * t * qy + t * t * y));
          item.pulse.setAttribute('opacity', String(Math.sin(t * Math.PI) * 0.95));
        }
        if (item.chip) {
          const age = time - Number(item.chip.dataset.start);
          const scale = Math.min(1, 0.82 + Math.max(0, age) / 1000);
          const chipX = Number(item.chip.dataset.x);
          const chipY = Number(item.chip.dataset.y);
          item.chip.setAttribute('transform', `translate(${chipX} ${chipY}) scale(${scale}) translate(${-chipX} ${-chipY})`);
          item.chip.setAttribute('opacity', String(Math.min(1, Math.max(0, age) / 120)));
        }
        if (item.alert) {
          const age = time - item.alertStart;
          const flash = age >= 0 && age < 550 ? Math.max(0, Math.sin((age / 550) * Math.PI * 4)) : 0;
          item.alert.setAttribute('opacity', String(flash * 0.95));
        }
        positions.set(item.key, { sx: item.sx, sy: item.sy, x, y, qx, qy });
      }
      if (hubKey) positions.set(hubKey, { sx: cx, sy: cy, x: cx, y: cy, qx: cx, qy: cy });
      for (const transfer of transfers) {
        const source = positions.get(transfer.source);
        const target = positions.get(transfer.target);
        if (!source || !target) continue;
        const dx = target.x - source.x;
        const dy = target.y - source.y;
        const distance = Math.hypot(dx, dy) || 1;
        const qx = (source.x + target.x) / 2 - dy / distance * transfer.bend;
        const qy = (source.y + target.y) / 2 + dx / distance * transfer.bend;
        transfer.arc?.setAttribute('d', `M ${source.x} ${source.y} Q ${qx} ${qy} ${target.x} ${target.y}`);
        const age = time - transfer.start;
        const t = Math.max(0, Math.min(1, age / 1500));
        const u = 1 - t;
        transfer.arc?.setAttribute('opacity', String(age < 2100 ? Math.min(0.9, age / 180) : Math.max(0, (CHIP_MS - age) / 400)));
        if (transfer.packet) {
          transfer.packet.setAttribute('cx', String(u * u * source.x + 2 * u * t * qx + t * t * target.x));
          transfer.packet.setAttribute('cy', String(u * u * source.y + 2 * u * t * qy + t * t * target.y));
          transfer.packet.setAttribute('opacity', String(age >= 0 && age < 1500 ? Math.min(1, age / 120) * (1 - age / 1500) : 0));
        }
      }
      hubRing?.setAttribute('transform', `rotate(${elapsed * 18} ${cx} ${cy})`);
      hubRing?.setAttribute('stroke-opacity', String(0.35 + 0.25 * (0.5 + 0.5 * Math.sin(elapsed * 1.1))));
      hubBreath?.setAttribute('transform', `translate(${cx} ${cy}) scale(${1 + .035 * Math.sin(elapsed * 1.1)}) translate(${-cx} ${-cy})`);
      hubBreath?.setAttribute('stroke-opacity', String(0.08 + 0.09 * (0.5 + 0.5 * Math.sin(elapsed * 1.1))));
      frame = window.requestAnimationFrame(draw);
    };
    const pause = () => {
      if (frame !== undefined) window.cancelAnimationFrame(frame);
      frame = undefined;
      previousDrawTime = undefined;
    };
    const resume = () => {
      pause();
      if (!document.hidden) frame = window.requestAnimationFrame(draw);
    };
    resume();
    document.addEventListener('visibilitychange', resume);
    return () => {
      pause();
      for (const item of animated) {
        const basePath = `M ${item.sx} ${item.sy} Q ${item.qx} ${item.qy} ${item.x} ${item.y}`;
        for (const edge of item.edges) edge.setAttribute('d', basePath);
        item.content?.removeAttribute('transform');
        item.ring?.removeAttribute('transform');
        item.glow?.removeAttribute('transform');
        item.pulse?.setAttribute('opacity', '0');
        item.chip?.setAttribute('opacity', '1');
        item.chip?.removeAttribute('transform');
        item.alert?.setAttribute('opacity', '0');
        item.flow?.setAttribute('stroke-dashoffset', '0');
      }
      for (const transfer of transfers) transfer.packet?.setAttribute('opacity', '0');
      hubRing?.removeAttribute('transform');
      hubRing?.setAttribute('stroke-opacity', '0.5');
      hubBreath?.removeAttribute('transform');
      hubBreath?.setAttribute('stroke-opacity', '0.1');
      document.removeEventListener('visibilitychange', resume);
    };
  }, [animationKey, cx, cy, width, height, reducedMotion, allowed, activeCount]);

  return (
    <div ref={hostRef} data-agent-network="" style={{ width: '100%', minWidth: 0,
      background: 'radial-gradient(ellipse at 50% 48%, #10182b 0%, #090c14 48%, #05060a 100%)',
      border: '1px solid rgba(67, 217, 255, 0.16)', borderRadius: 16, overflow: 'hidden' }}>
      <style>{`
        [data-agent-network] [data-network-node]:focus { outline: none; }
        [data-agent-network] [data-network-node]:focus-visible .network-hit,
        [data-agent-network] [data-network-node]:hover .network-hit {
          stroke: #43d9ff; stroke-opacity: .75; fill: #43d9ff12;
        }
      `}</style>
      <svg ref={svgRef} width="100%" height={height} viewBox={`0 0 ${width} ${height}`}
        role="group" aria-labelledby={`${instanceId}-title ${instanceId}-description`}
        style={{ display: 'block', fontFamily: MONO }}>
        <title id={`${instanceId}-title`}>总指挥 · 智能体网络</title>
        <desc id={`${instanceId}-description`}>
          {colleagues.length} 位同事，{activeCount} 位活跃。紫青连线表示协作，事件标签表示最近活动。
          {onSelect ? '可使用 Tab 和回车选择同事。' : ''}
        </desc>
        <defs>
          <radialGradient id={`${instanceId}-halo`}>
            <stop offset="0" stopColor="#9d7bff" stopOpacity=".2" />
            <stop offset="1" stopColor="#9d7bff" stopOpacity="0" />
          </radialGradient>
          <linearGradient id={`${instanceId}-hub`} x1="0" y1="0" x2="1" y2="1">
            <stop stopColor="#a78bfa" /><stop offset="1" stopColor="#43d9ff" />
          </linearGradient>
          <linearGradient id={`${instanceId}-handoff`} x1="0" y1="0" x2="1" y2="1">
            <stop stopColor="#a78bfa" /><stop offset="1" stopColor="#43d9ff" />
          </linearGradient>
          <filter id={`${instanceId}-glow`} x="-60%" y="-60%" width="220%" height="220%"
            colorInterpolationFilters="sRGB">
            <feGaussianBlur stdDeviation="2.5" />
          </filter>
          {nodes.map(node => (
            <linearGradient key={node.agent.key} id={`${instanceId}-line-${node.index}`}
              gradientUnits="userSpaceOnUse" x1={node.sx} y1={node.sy} x2={node.x} y2={node.y}>
              <stop stopColor="#a78bfa" /><stop offset="1" stopColor="#43d9ff" />
            </linearGradient>
          ))}
        </defs>
        <text x="22" y="29" fill="#aab5cc" fontSize="10" letterSpacing="2">协作神经网</text>
        <text x={width - 22} y="29" textAnchor="end" fill="#77839a" fontSize="9">
          {String(activeCount).padStart(2, '0')} / {String(colleagues.length).padStart(2, '0')} 活跃
        </text>
        <ellipse cx={cx} cy={cy} rx={Math.max(60, cx - 85)} ry={cy - 60}
          fill="none" stroke="#7d8fb8" strokeOpacity=".13" strokeDasharray="2 9" />
        <circle cx={cx} cy={cy} r="105" fill={`url(#${instanceId}-halo)`} />
        <circle cx={cx} cy={cy} r="61" fill="none" stroke="#70a4ff" strokeOpacity=".12" />
        {handoffs.map(({ event, index, source, target }) => {
          const dx = target.x - source.x;
          const dy = target.y - source.y;
          const distance = Math.hypot(dx, dy) || 1;
          const bend = (index % 2 ? 1 : -1) * Math.min(44, distance * 0.2);
          const qx = (source.x + target.x) / 2 - dy / distance * bend;
          const qy = (source.y + target.y) / 2 + dx / distance * bend;
          return <g key={`${event.agentKey}-${event.ts}-${index}`} data-handoff=""
            data-source={event.agentKey} data-target={event.toKey} data-start={epoch(event.ts)} data-bend={bend}>
            <path data-handoff-arc="" d={`M ${source.x} ${source.y} Q ${qx} ${qy} ${target.x} ${target.y}`}
              fill="none" stroke={`url(#${instanceId}-handoff)`} strokeWidth="1.8"
              strokeDasharray="5 7" opacity="0" />
            <circle data-handoff-packet="" r="3" fill="#43d9ff" opacity="0"
              style={{ filter: `url(#${instanceId}-glow)`, pointerEvents: 'none' }} />
          </g>;
        })}
        {nodes.map(node => {
          const label = node.label;
          const eventColor = label === '警报' || label === '否决' ? '#ff5e7a' : '#43d9ff';
          const anchorX = node.x + (node.right ? 12 : -12);
          const chipX = node.right ? anchorX : anchorX - 36;
          return <g key={node.agent.key} data-agent-motion="" data-key={node.agent.key}
              data-index={node.index} data-sx={node.sx} data-sy={node.sy}
              data-x={node.x} data-y={node.y} data-qx={node.controlX} data-qy={node.controlY}
              data-phase={node.phase} data-alert-start={node.alert && node.event ? epoch(node.event.ts) : undefined}>
              <path data-agent-edge="" d={node.path} fill="none" stroke={`url(#${instanceId}-line-${node.index})`}
                strokeWidth={node.active ? 4 : 1} opacity={node.active ? 0.32 : 0.12}
                filter={node.active ? `url(#${instanceId}-glow)` : undefined} />
              <path data-agent-edge="" d={node.path} fill="none" stroke={`url(#${instanceId}-line-${node.index})`}
                strokeWidth={node.active ? 1.3 : 0.7} opacity={node.active ? 0.76 : 0.24} />
              {node.active && <path data-flow-line="" d={node.path} fill="none"
                stroke={`url(#${instanceId}-line-${node.index})`} strokeWidth="1.6"
                strokeDasharray="3 19" opacity="0.8" />}
              {node.active && <circle data-pulse="" cx={node.sx} cy={node.sy} r="2.5"
                fill="#43d9ff" opacity="0" style={{ pointerEvents: 'none' }} />}
              <g data-agent-content="" data-network-node="" role={onSelect ? 'button' : 'group'}
                tabIndex={onSelect ? 0 : undefined}
                aria-label={`${node.agent.name}，${node.active ? '活跃' : node.agent.status === 'abstain' ? '弃权' : '待命'}${label ? `，${label}` : ''}`}
                onClick={() => onSelect?.(node.agent.key)}
                onKeyDown={event => {
                  if (onSelect && (event.key === 'Enter' || event.key === ' ')) {
                    event.preventDefault(); onSelect(node.agent.key);
                  }
                }} style={{ cursor: onSelect ? 'pointer' : 'default' }}>
                <title>{`${node.agent.name} · ${node.agent.status}${label ? ` · ${label}` : ''}`}</title>
                <rect className="network-hit" x={node.right ? node.x - 15 : node.x - 79}
                  y={node.y - 21} width="94" height="44" rx="9" fill="transparent" stroke="transparent" />
                {node.agent.status === 'working' && <circle data-working-ring="" cx={node.x} cy={node.y}
                  r="12" fill="none" stroke={node.agent.color} strokeWidth="1"
                  strokeDasharray="2 5" opacity=".85" />}
                <circle data-task-glow={node.active ? '' : undefined} cx={node.x} cy={node.y} r={node.active ? 9 : 6}
                  fill={node.agent.color} opacity={node.active ? 0.12 : 0.05} />
                {!reducedMotion && node.alert && <circle data-alert-flash="" cx={node.x} cy={node.y}
                  r="15" fill="none" stroke="#ff5e7a" strokeWidth="2" opacity="0" />}
                <circle cx={node.x} cy={node.y} r="3.5" fill={node.agent.color}
                  opacity={node.active ? 1 : 0.5} />
                <text x={anchorX} y={node.y + (label ? -3 : 3.5)}
                  textAnchor={node.right ? 'start' : 'end'} fontSize="10"
                  fill={node.active ? '#d3def2' : '#8b93a7'}>{node.agent.name}</text>
                {label && <g data-event-chip="" data-start={node.event ? epoch(node.event.ts) : undefined}
                  data-x={chipX + 18} data-y={node.y + 12} pointerEvents="none">
                  <rect x={chipX} y={node.y + 4} width="36" height="16" rx="4"
                    fill="#0c1421" stroke={eventColor} strokeOpacity=".55" />
                  <text x={chipX + 18} y={node.y + 15} textAnchor="middle" fontSize="9"
                    fill={eventColor}>{label}</text>
                </g>}
              </g>
          </g>;
        })}
        <g data-network-node="" data-network-hub="" data-hub-key={commander?.key}
          role={onSelect && commander ? 'button' : 'group'}
          tabIndex={onSelect && commander ? 0 : undefined} aria-label="总指挥"
          onClick={() => { if (commander) onSelect?.(commander.key); }}
          onKeyDown={event => {
            if (commander && onSelect && (event.key === 'Enter' || event.key === ' ')) {
              event.preventDefault(); onSelect(commander.key);
            }
          }} style={{ cursor: onSelect && commander ? 'pointer' : 'default' }}>
          <circle className="network-hit" cx={cx} cy={cy} r="45" fill="transparent" stroke="transparent" />
          <circle data-hub-breathe="" cx={cx} cy={cy} r="45" fill="none" stroke="#43d9ff" strokeOpacity=".1" />
          <circle data-hub-ring="" cx={cx} cy={cy} r="41" fill="none" stroke="#43d9ff"
            strokeOpacity=".5" strokeWidth="1" strokeDasharray="1 7" />
          <circle cx={cx} cy={cy} r="38" fill="#0a1220" stroke={`url(#${instanceId}-hub)`} strokeWidth="1.3" />
          <circle cx={cx} cy={cy} r="32" fill="none" stroke="#43d9ff" strokeOpacity=".12" />
          <ellipse cx={cx - 9} cy={cy - 4} rx="2.5" ry="3.8" fill="#43d9ff" />
          <ellipse cx={cx + 9} cy={cy - 4} rx="2.5" ry="3.8" fill="#43d9ff" />
          <text x={cx} y={cy + 20} textAnchor="middle" fill="#9eeaff" fontSize="10" letterSpacing="2">总指挥</text>
        </g>
        {!colleagues.length && <text x={cx} y={cy + 90} textAnchor="middle" fill="#8b93a7" fontSize="11">等待同事接入</text>}
        <text x="22" y={height - 22} fill="#6f7d96" fontSize="9" letterSpacing="1">NIGHT DESK / AGENT MESH</text>
        <circle cx={width - 68} cy={height - 25} r="2" fill="#43d9ff" />
        <text x={width - 22} y={height - 22} textAnchor="end" fill="#8b93a7" fontSize="9">协作中</text>
      </svg>
    </div>
  );
}

export default AgentNetwork;
