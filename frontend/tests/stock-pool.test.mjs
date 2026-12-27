import { after, test } from 'node:test';
import assert from 'node:assert/strict';
import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { createServer } from 'vite';

const server = await createServer({
  server: { middlewareMode: true, hmr: false, ws: false },
  optimizeDeps: { noDiscovery: true }, appType: 'custom',
});
after(() => server.close());
const { default: StockAnalysis, StockPoolTable, poolPagePath, addManualStock } = await server.ssrLoadModule('/src/pages/StockAnalysis.tsx');
const render = (component, props) => renderToStaticMarkup(React.createElement(component, props));

test('股票池首屏突出检索和添加自选，明确共享范围，不再提供旧观察清单', () => {
  const html = render(StockAnalysis);
  for (const text of ['全部市场', '全部股票', '搜索股票代码', '添加自选', '自选全平台共享', '收藏仅自己可见']) {
    assert.ok(html.includes(text), text);
  }
  assert.doesNotMatch(html, /择时观察清单|本页已缓存|历史缓存量|RSI12|正在计算指标|添加并拉取行情/);
});

test('股票池可组合市场、范围和关键词筛选，不请求列表 RSI', () => {
  const path = options => new URL(poolPagePath({ page: 2, pageSize: 25, query: 'A&B', market: '', scope: 'all', ...options }), 'http://localhost');
  const all = path({});
  assert.equal(all.pathname, '/api/instruments/page');
  assert.deepEqual(Object.fromEntries(all.searchParams), { page: '2', page_size: '25', q: 'A&B' });
  const manual = path({ market: 'CN', scope: 'manual' });
  assert.equal(manual.searchParams.get('market'), 'CN');
  assert.equal(manual.searchParams.get('manual_only'), 'true');
  assert.equal(manual.searchParams.has('favorites_only'), false);
  const favorites = path({ market: 'US', scope: 'favorites' });
  assert.equal(favorites.searchParams.get('market'), 'US');
  assert.equal(favorites.searchParams.get('favorites_only'), 'true');
  assert.equal(favorites.searchParams.has('manual_only'), false);
});

test('池内股票可直接加入自选，只有手动关注的股票可移出，自选和收藏彼此独立', () => {
  const rows = [
    { market: 'US', symbol: 'AAPL', name: 'Apple', name_zh: '苹果', bar_count:123, latest_session:'2026-12-23', index_membership: 'SP500', is_favorite: true, is_manual: false },
    { market: 'CN', symbol: '600519', bar_count:0, name: '贵州茅台', index_membership: 'CSI800', is_favorite: false, is_manual: true },
  ];
  const html = render(StockPoolTable, { rows });
  for (const text of ['苹果', '贵州茅台', '标普 500', '中证 800 · 自选', '加入自选 AAPL', '移出自选 600519', '取消收藏 AAPL', '收藏 600519',
    '日线条数', '123', '2026-12-23']) assert.ok(html.includes(text), text);
  assert.doesNotMatch(html, /移出自选 AAPL|加入自选 600519|历史缓存量|RSI12|指标|买卖点|模拟成交|每日信号/);
});

test('添加自选走共享关注接口，兼容重复添加并保留行情校验的错误信息', async t => {
  const storage = Object.getOwnPropertyDescriptor(globalThis, 'sessionStorage');
  Object.defineProperty(globalThis, 'sessionStorage', { configurable: true, value: { getItem: () => null } });
  t.after(() => {
    if (storage) Object.defineProperty(globalThis, 'sessionStorage', storage);
    else delete globalThis.sessionStorage;
  });
  const calls = [];
  t.mock.method(globalThis, 'fetch', async (url, init) => {
    calls.push([new URL(url, 'http://localhost').pathname, init.method, JSON.parse(init.body)]);
    if (calls.length === 3) return Response.json({ detail: '未获取到有效行情' }, { status: 400 });
    return Response.json({ symbol: 'AAPL', already_added: calls.length === 2 }, { status: 201 });
  });
  assert.equal(await addManualStock('US', ' AAPL ', ' 苹果 '), 'AAPL 已加入自选');
  assert.equal(await addManualStock('US', 'AAPL'), 'AAPL 已在自选中');
  await assert.rejects(addManualStock('CN', '000001'), /未获取到有效行情/);
  assert.deepEqual(calls, [
    ['/api/instruments/manual', 'POST', { market: 'US', symbol: 'AAPL', name: '苹果' }],
    ['/api/instruments/manual', 'POST', { market: 'US', symbol: 'AAPL', name: '' }],
    ['/api/instruments/manual', 'POST', { market: 'CN', symbol: '000001', name: '' }],
  ]);
});

test('动态池单独请求并展示待核原因，不套用同代码的收藏和自选', () => {
  for (const scope of ['members', 'pending', 'exits']) {
    const url = new URL(poolPagePath({ page: 1, pageSize: 50, query: 'B', market: 'CN', scope }), 'http://localhost');
    assert.equal(url.searchParams.get('dynamic'), scope);
    assert.equal(url.searchParams.has('market'), false);
    assert.equal(url.searchParams.has('manual_only'), false);
  }
  const rows = [{ market: 'US', symbol: 'B', name: '示例', bar_count: 0, reason: '证券身份变化', history_status: '待核' }];
  const html = render(StockPoolTable, { rows, pending: '', disabled: false });
  assert.match(html, /证券身份变化/);
  assert.doesNotMatch(html, /加入自选|收藏 B/);
});

test('十年历史与短期行情分栏，上市时间不足十年不能计入完整十年', async () => {
  const { HistoryProgress } = await server.ssrLoadModule('/src/pages/DataHealth.tsx');
  const archive = { enabled: true, total: 10, complete: 6, decade: 4, partial: 1, review: 1, retry: 1, pending: 1,
    session: '2026-01-06', bars: 11000 };
  const html = render(HistoryProgress, { archive });
  assert.match(html, /完整十年<\/span><strong>4 只/);
  assert.match(html, /较短区间已齐<\/span><strong>2 只/);
  assert.match(html, /7 \/ 10/);
  const table = render(StockPoolTable, { rows: [{ symbol: 'X', name: '股票', market: 'US', bar_count: 1000,
    history_status: '已到齐', archive_count: 2513, archive_first: '2016-12-27', archive_last: '2026-12-24' }] });
  assert.match(table, /Nasdaq 十年存档/);
  assert.match(table, /2016-12-27 至 2026-12-24/);
});
