import { expect, test } from 'bun:test';
import { createElement } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import NightDesk from '../src/pages/NightDesk';

// Static rendering validates the real component with its real empty stores;
// browser viewport tests are kept separately in nightdesk.spec.py.
test('terminal renders all eight zones and real roster identities without fake fills', () => {
  const old = Object.getOwnPropertyDescriptor(globalThis, 'document');
  Object.defineProperty(globalThis, 'document', { configurable: true, value: { hidden: false } });
  try {
    const html = renderToStaticMarkup(createElement(NightDesk));
    for (const role of ['SCANNER', 'VOLATILITY', 'PRICER', 'RANKER', 'SKEPTIC', 'RISK', 'EXECUTOR', 'LOGGER']) {
      expect(html).toContain(`<h3>${role}<small>`);
    }
    for (const name of ['望川', '量衡', '观澜', '弈辰', '守衡', '合璧', '行简', '拾忆']) expect(html).toContain(name);
    for (const zone of ['gt-ticker', 'gt-header', 'gt-agents', 'gt-funnel', 'gt-trade', 'gt-result', 'gt-chart', 'gt-network', 'gt-log']) {
      expect(html).toContain(zone);
    }
    expect(html).toContain('双源实时金价');
    expect(html).toContain('PAPER / SIM');
    expect(html).toContain('$2,000.00');
    expect(html).toContain('52001');
    expect(html).toContain('52002');
    expect(html).toContain('重置模拟盘');
    expect(html).toContain('WAITING FOR A FILL');
    expect(html).toContain('24H — 未提供');
    expect(html).toMatch(/8 PIPELINE VIEWS<\/span><span>CREW \d+\/6<\/span>/);
    expect(html).not.toContain('gt-log-enter');
  } finally {
    if (old) Object.defineProperty(globalThis, 'document', old);
    else Reflect.deleteProperty(globalThis, 'document');
  }
});
