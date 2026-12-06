// Run: node tests/agent-tap.test.cjs
// Exercise Agent's real pointer handlers without a browser or new dependencies.
const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const ts = require('typescript');
const React = require('react');

function harness() {
  let cursor = 0;
  const slots = [];
  const state = { skin: 'daodun', status: 'Idle', viewMode: 'expanded', gotoTarget: null, lastEvent: null, roamEnabled: true, emergencyStopped: false };
  const body = {};
  let portalTarget;
  const dragHandlers = Object.fromEntries(['onPointerDown', 'onPointerMove', 'onPointerUp', 'onPointerCancel'].map(key => [key, () => {}]));
  const hooks = {
    ...React,
    useEffect() {},
    useLayoutEffect() {},
    useMemo(factory) { return factory(); },
    useRef(initial) {
      const index = cursor++;
      if (!(index in slots)) slots[index] = { current: initial };
      return slots[index];
    },
    useState(initial) {
      const index = cursor++;
      if (!(index in slots)) slots[index] = typeof initial === 'function' ? initial() : initial;
      return [slots[index], value => { slots[index] = typeof value === 'function' ? value(slots[index]) : value; }];
    },
  };
  const cache = new Map();
  function load(file) {
    if (cache.has(file)) return cache.get(file).exports;
    const source = ts.transpileModule(fs.readFileSync(file, 'utf8'), {
      compilerOptions: { jsx: ts.JsxEmit.ReactJSX, module: ts.ModuleKind.CommonJS, esModuleInterop: true },
    }).outputText;
    const result = { exports: {} };
    cache.set(file, result);
    new Function('require', 'module', 'exports', 'document', source)(id => {
      if (id === 'react') return hooks;
      if (id === 'react-dom') return { createPortal: (tree, target) => { portalTarget = target; return tree; } };
      if (id.endsWith('.png')) return id;
      if (id.endsWith('/AgentContext')) return {
        AGENT_SKINS: ['daodun', 'banana-cat', 'nailong', 'waibi', 'bababoyi', 'baga'],
        useAgent: () => ({ state, dispatch() {}, paperState: load(path.resolve(__dirname, '../src/Strategy/paperTrader.ts')).paperTrader.getState() }),
      };
      if (id === './useAgentMovement') return { useAgentMovement: () => ({ position: { x: 10, y: 150 }, direction: 'right', opacity: 1, dragHandlers }) };
      if (id.startsWith('.')) {
        const base = path.resolve(path.dirname(file), id);
        return load(['.ts', '.tsx'].map(ext => base + ext).find(candidate => fs.existsSync(candidate)));
      }
      return require(id);
    }, result, result.exports, { body });
    return result.exports;
  }
  const Agent = load(path.resolve(__dirname, '../src/components/Agent/Agent.tsx')).default;
  const AgentStatus = load(path.resolve(__dirname, '../src/components/Agent/AgentStatus.tsx')).default;
  const render = () => { cursor = 0; return Agent(); };
  function find(element, predicate) {
    if (!element || typeof element !== 'object') return null;
    if (predicate(element)) return element;
    for (const child of React.Children.toArray(element.props?.children)) {
      const found = find(child, predicate);
      if (found) return found;
    }
    return null;
  }
  const overlay = () => find(render(), node => node.props.className?.startsWith('gq-agent-overlay'));
  const sprite = () => find(render(), node => node.props.className?.startsWith('gq-agent-sprite'));
  const panel = () => find(render(), node => node.type === AgentStatus);
  const event = (x = 100, y = 200, extra = {}) => ({ clientX: x, clientY: y, pointerId: 1, button: 0, currentTarget: {}, ...extra });
  const renderPanel = (extra = {}) => { const node = panel(); assert.ok(node); return node.type({ ...node.props, ...extra }); };
  const bus = load(path.resolve(__dirname, '../src/Strategy/signalBus.ts')).signalBus;
  return { overlay, sprite, panel, event, renderPanel, bus, find, body, get portalTarget() { return portalTarget; } };
}

test('clean pointerup opens the panel even when capture redirects click away from button', () => {
  const h = harness();
  h.overlay().props.onPointerDown(h.event());
  h.overlay().props.onPointerUp(h.event());
  assert.ok(h.panel(), 'clean tap must render AgentStatus');
  h.sprite().props.onClick?.({ detail: 1 });
  assert.ok(h.panel(), 'compatibility click must not close the opened panel');
});

test('movement below 6px is a tap', () => {
  const h = harness();
  h.overlay().props.onPointerDown(h.event());
  h.overlay().props.onPointerMove(h.event(103, 203));
  h.overlay().props.onPointerUp(h.event(103, 203));
  assert.ok(h.panel());
});

for (const [name, points] of [
  ['6px boundary', [[106, 200]]],
  ['drag', [[130, 230]]],
  ['drag returning to origin', [[130, 230], [100, 200]]],
]) test(`${name} must not open the panel`, () => {
  const h = harness();
  h.overlay().props.onPointerDown(h.event());
  for (const [x, y] of points) h.overlay().props.onPointerMove(h.event(x, y));
  h.overlay().props.onPointerUp(h.event(...points.at(-1)));
  h.sprite().props.onClick?.({ detail: 1 });
  assert.equal(h.panel(), null);
});

test('movement measured on pointerup also rejects a drag', () => {
  const h = harness();
  h.overlay().props.onPointerDown(h.event());
  h.overlay().props.onPointerUp(h.event(140, 200));
  assert.equal(h.panel(), null);
});

test('350ms boundary and long presses do not open the panel', t => {
  let time = 100;
  t.mock.method(performance, 'now', () => time);
  for (const duration of [350, 500]) {
    const h = harness();
    h.overlay().props.onPointerDown(h.event());
    time += duration;
    h.overlay().props.onPointerUp(h.event());
    assert.equal(h.panel(), null);
  }
});

test('cancelled pointers and unrelated pointerup do not open the panel', () => {
  const h = harness();
  h.overlay().props.onPointerDown(h.event());
  h.overlay().props.onPointerUp(h.event(100, 200, { pointerId: 2 }));
  assert.equal(h.panel(), null);
  h.overlay().props.onPointerCancel(h.event());
  h.overlay().props.onPointerUp(h.event());
  assert.equal(h.panel(), null);
});

test('keyboard activation opens and close callback closes', () => {
  const h = harness();
  h.sprite().props.onClick({ detail: 0 });
  assert.ok(h.panel());
  h.panel().props.onClose();
  assert.equal(h.panel(), null);
});


test('tap renders required panel content through a portal outside the sprite', () => {
  const h = harness();
  h.overlay().props.onPointerDown(h.event());
  h.overlay().props.onPointerUp(h.event());
  const tree = h.renderPanel();
  const html = require('react-dom/server').renderToStaticMarkup(tree);
  for (const text of ['紧急停止', '皮肤', '行为日志', '模拟信号', '自由活动', '最新信号', '纸面风险分', '仅纸面',
    '刀盾狗', '香蕉猫', '奶龙', '歪比巴卜', '巴巴博一', '八嘎狗', '导出']) {
    assert.ok(html.includes(text), `missing rendered content: ${text}`);
  }
  assert.equal((html.match(/type="checkbox"/g) || []).length, 5);
  assert.equal(h.portalTarget, h.body);
  const backdrop = h.find(tree, node => node.props['aria-hidden'] === 'true');
  backdrop.props.onClick();
  assert.equal(h.panel(), null);
});

test('panel displays only the latest 50 behavior entries', () => {
  const h = harness();
  for (let i = 0; i < 60; i++) h.bus.log('test', `log-entry-${i}`);
  h.sprite().props.onClick({ detail: 0 });
  const html = require('react-dom/server').renderToStaticMarkup(h.renderPanel());
  const entries = html.match(/log-entry-\d+/g);
  assert.equal(entries.length, 50);
  assert.equal(entries[0], 'log-entry-59');
  assert.equal(entries.at(-1), 'log-entry-10');
});


test('crew sheet selects members and filters task history to the chosen role', () => {
  const h = harness();
  h.sprite().props.onClick({ detail: 0 });
  const members = {
    risk_officer: { name: '刀盾狗', skin: 'daodun' }, scout: { name: '香蕉猫', skin: 'banana-cat' },
    analyst: { name: '歪比巴卜', skin: 'waibi' }, executor: { name: '奶龙', skin: 'nailong' },
    manager: { name: '巴巴博一', skin: 'bababoyi' }, sentinel: { name: '八嘎狗', skin: 'baga' },
  };
  let selected, enabled;
  const tree = h.renderPanel({ crew: {
    members, selected: 'analyst', onSelect: role => { selected = role; }, enabled: true,
    setEnabled: value => { enabled = value; },
    labels: { analyst: '分析师' },
    snapshot: { queued: [], running: [{ role: 'analyst', title: '正在核验信号', detail: '本地行情', durationMs: 2000 }],
      log: [{ id: 'a', role: 'analyst', title: '分析完成', detail: '有效突破', resultTag: 'PING' },
        { id: 's', role: 'scout', title: '其他成员独有记录', detail: '不应显示' }] },
  } });
  const html = require('react-dom/server').renderToStaticMarkup(tree);
  assert.ok(html.includes('正在核验信号'));
  assert.ok(html.includes('有效突破'));
  assert.ok(!html.includes('其他成员独有记录'));
  const overview = h.find(tree, node => node.props.className === 'crew-overview');
  assert.equal(React.Children.toArray(overview.props.children).length, 6);
  h.find(overview, node => node.type === 'button').props.onClick();
  assert.equal(selected, 'risk_officer');
  const control = h.find(tree, node => node.type === 'label' && React.Children.toArray(node.props.children).some(child => child.props?.children === '协作开关'));
  h.find(control, node => node.type === 'input').props.onChange({ target: { checked: false } });
  assert.equal(enabled, false);
});
