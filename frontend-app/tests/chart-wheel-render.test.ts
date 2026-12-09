import { expect, test } from 'bun:test';
import { createElement } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import ChartView from '../src/pages/ChartView';
test('owner chart keeps only timeframe and OHLC controls, with permanent signals and protection', () => {
 const html=renderToStaticMarkup(createElement(ChartView));
 for(const label of ['周期切换','OHLC 数据窗口','信号与决策','持仓保护'])expect(html).toContain(`aria-label="${label}"`);
 for(const tf of ['1m','5m','15m','1H','4H','1D'])expect(html).toContain(`>${tf}</button>`);
 for(const clutter of ['RSI','MACD','图层图例','人工买入','紧急全平','指标</button>'])expect(html).not.toContain(clutter);
 expect(html).toContain('data-agent-chart="true"');expect(html).toContain('EMA20');expect(html).toContain('最近信号');
});
