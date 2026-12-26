import { after, test } from 'node:test';
import assert from 'node:assert/strict';
import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { createServer } from 'vite';

const server = await createServer({ optimizeDeps: { noDiscovery: true, include: [] }, server: { middlewareMode: true }, appType: 'custom' });
after(() => server.close());
const { default: Chart } = await server.ssrLoadModule('/src/components/TradeCandleChart.tsx');

test('蜡烛上渲染可键盘访问的真实日期、模拟买卖和触发标记', () => {
  const html = renderToStaticMarkup(React.createElement(Chart, {
    symbol: 'SOXX', candles: [['2025-04-01', 186, 188, 185, 187], ['2025-04-02', 183, 184, 178, 179]],
    points: [
      { session: '2025-04-01', price: 186, side: 'buy', kind: 'fill', reason: '次日开盘' },
      { session: '2025-04-02', price: 179, side: 'sell', kind: 'trigger', reason: '收盘破位' },
      { session: '2025-04-03', price: 1, side: 'sell', kind: 'fill', reason: '不可绘制日期' },
    ],
  }));
  assert.match(html, /SOXX 日 K 线与买卖点/);
  assert.match(html, /2025-04-01 买入模拟成交 186\.00/);
  assert.match(html, /2025-04-02 卖出信号 179\.00/);
  assert.doesNotMatch(html, /不可绘制日期/);
});

test('默认隐藏结算记录并用虚线显示未成交信号', () => {
  const html = renderToStaticMarkup(React.createElement(Chart, {
    symbol: 'SOXX', candles: [['2025-01-03', 10, 11, 9, 10]],
    points: [
      {session:'2025-01-03',price:10,side:'sell',kind:'fill',forced:true,reason:'期末结算'},
      {session:'2025-01-03',price:10,side:'buy',kind:'trigger',reason:'待成交'},
    ],
  }));
  assert.doesNotMatch(html, /卖出模拟成交/);
  assert.match(html, /显示结算/);
  assert.match(html, /stroke-dasharray="3 2"/);
});

test('最近一笔在默认窗口之前时提供定位入口，只有结算记录时说明没有买卖点', () => {
  const candles = Array.from({length:300}, (_,i)=>[new Date(Date.UTC(2023,0,i+1)).toISOString().slice(0,10),5,6,4,5]);
  const points = [
    {session:candles[8][0], side:'buy', kind:'fill', price:5, reason:'开仓'},
    {session:candles[299][0], side:'sell', kind:'fill', price:5, reason:'结算', forced:true},
  ];
  const show = rows => renderToStaticMarkup(React.createElement(Chart, {symbol:'TEST', candles, points:rows}));
  assert.match(show(points), /定位最近买卖点/);
  assert.match(show(points), /当前区间没有买卖点/);
  assert.match(show(points.slice(1)), /暂无买卖点/);
  assert.doesNotMatch(show(points.slice(1)), /定位最近买卖点/);
});
