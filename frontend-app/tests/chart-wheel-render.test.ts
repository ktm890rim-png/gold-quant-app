import { expect, test } from 'bun:test';
import { createElement } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import ChartView from '../src/pages/ChartView';

// Exercise the real route and empty services without starting network effects.
test('chart route renders its light desk with the full original terminal controls and explicit provenance', () => {
  const html = renderToStaticMarkup(createElement(ChartView));
  for (const node of ['SCANNER', 'VOLATILITY', 'PRICER', 'RANKER', 'SKEPTIC', 'RISK', 'EXECUTOR', 'LOGGER', 'SENTINEL']) expect(html).toContain(`>${node}</text>`);
  for (const section of ['VERDICT', 'POSITION', 'TRANSACTION', 'SCANNED', 'SIGNALS', 'PASSED', 'BLOCKED', 'CONSIDERED', 'tail -f desk.log']) expect(html).toContain(section);
  for (const label of ['周期切换', '图层图例', 'OHLC 数据窗口', '双源实时金价', 'Streaming workEngine and paperTrader events']) expect(html).toContain(`aria-label="${label}"`);
  for (const control of ['Order blocks', 'FVG', 'BOS / CHoCH', '流动性', '信号标记', '持仓价格线', '主图', 'VOL', 'RSI', 'MACD', 'ATR', '回到实时', '人工买入', '人工卖出', '紧急全平']) expect(html).toContain(control);
  expect(html).toContain('class="chart-desk-light"');
  expect(html).toContain('data-agent-chart="true"');
  expect(html).toContain('min-height:520px');
  expect(html).toContain('Flat / waiting');
  expect(html).toContain('PAPER MOCK');
  expect(html).toContain('本轮');
  expect(html).toMatch(/9 PIPELINE VIEWS<\/span><span>CREW \d+\/6<\/span><\/h2>/);
  expect(html).not.toContain('dw-log-enter');
});
