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
  assert.equal(path({ filter: '退出' }).searchParams.get('signal'), '退出');
  assert.equal(path({ filter: 'history' }).searchParams.get('history_only'), 'true');
  assert.deepEqual(Object.fromEntries(all.searchParams), { page: '2', page_size: '25', q: 'A&B', include_signals: 'true' });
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
    { market: 'US', symbol: 'AAPL', name: 'Apple', name_zh: '苹果', has_history:true, index_membership: 'SP500', is_favorite: true, is_manual: false },
    { market: 'CN', symbol: '600519', name: '贵州茅台', index_membership: 'CSI800', is_favorite: false, is_manual: true },
  ];
  const html = render(StockPoolTable, { rows, timing: { publication_id:'abc', stale:true } });
  for (const text of ['苹果', '贵州茅台', '标普 500', '中证 800 · 自选', '加入自选 AAPL', '移出自选 600519', '取消收藏 AAPL', '收藏 600519',
    '查看 AAPL 买卖点']) assert.ok(html.includes(text), text);
  assert.doesNotMatch(html, /移出自选 AAPL|加入自选 600519|历史缓存量|RSI12|指标|查看 600519 买卖点/);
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

test('买卖点固定使用正式机器人，可指定快照，不再提供行情对照或来源切换', async () => {
  const { default: StockTimingHistory, historyPath } = await server.ssrLoadModule('/src/components/StockTimingHistory.tsx');
  for (const publicationId of [undefined, 'snapshot+123']) {
    const html = render(StockTimingHistory, { market: 'US', symbol: 'AAPL', publicationId, onClose() {} });
    assert.match(html, /模拟买卖点/);
    assert.doesNotMatch(html, /买卖点来源|对照规则|MA20|<select/);
  }
  assert.equal(historyPath('US', 'BRK-B'), '/api/timing/history/US/BRK-B');
  assert.equal(historyPath('US', 'AAPL', 'snapshot+123'), '/api/timing/history/US/AAPL?publication_id=snapshot%2B123');
});

test('正式快照标明日期和过期原因，保留历史 K 线与模拟成交', async () => {
  const { PublishedHistory } = await server.ssrLoadModule('/src/components/StockTimingHistory.tsx');
  const html = render(PublishedHistory, { symbol: 'AAPL', history: {
    publication_id: 'sample', strategy_name: 'States 87', as_of_date: '2026-12-18', rule_version: 'v5',
    latest: { state: 'data_blocked', expected_session: '2026-12-21', reason: '快照未覆盖最新交易日' },
    candles: [['2026-12-18', 180, 181, 179, 180]],
    points: [{ session: '2026-12-18', price: 180, side: 'buy', kind: 'fill', reason: '模拟建仓' }],
  } });
  for (const text of ['States 87', '截至 2026-12-18', 'sample', '2026-12-21', '快照未覆盖最新交易日',
    'AAPL 日 K 线与买卖点', '2026-12-18 买入模拟成交']) assert.ok(html.includes(text), text);
});

test('缺少正式快照标识时不绘制行情，也不建议切换其他来源', async () => {
  const { PublishedHistory } = await server.ssrLoadModule('/src/components/StockTimingHistory.tsx');
  const html = render(PublishedHistory, { symbol: 'AAPL', history: { candles: [], points: [] } });
  assert.match(html, /暂无正式机器人快照/);
  assert.doesNotMatch(html, /K 线与买卖点|切换|对照规则/);
});

test('股票池和信号同表，过期时仍能看历史，日期不符和无快照时不显示当前信号', async () => {
  const { SignalSummary } = await server.ssrLoadModule('/src/pages/StockAnalysis.tsx');
  const timing = { publication_id:'abc', name:'States 87', expected_date:'2026-12-18', as_of_date:'2026-12-18',
    total:3, covered:1, counts:{退出:1}, stale:false };
  const rows = [
    { market:'US',symbol:'AAPL',has_history:true,signal:'退出',last_fill:{side:'buy',session:'2026-10-01'} },
    { market:'US',symbol:'OTHER',has_history:false,signal:null },
    { market:'CN',symbol:'000001',has_history:false,signal:null },
  ];
  const show = patch => {
    const summary = {...timing,...patch};
    return render(SignalSummary,{ timing:summary, filter:'' }) + render(StockPoolTable,{ rows, timing:summary });
  };
  for (const label of ['States 87','每日信号','退出','买入','2026-10-01','查看 AAPL 买卖点','仅看有回放','未覆盖']) assert.ok(show({}).includes(label), label);
  for (const patch of [{ stale:true },{expected_date:'2026-12-24'}]) {
    const html = show(patch);
    assert.doesNotMatch(html,/退出|查看 OTHER 买卖点|查看 000001 买卖点/);
    assert.match(html,/查看 AAPL 买卖点/);
    assert.match(html,/历史买卖点/);
  }
  const cn = render(SignalSummary, {timing, market:'CN', filter:''});
  assert.match(cn, /A 股暂无买卖点/);
  assert.doesNotMatch(cn, /退出|截至|仅看有回放/);
  const empty = show({publication_id:null});
  assert.match(empty,/暂无已发布/);
  assert.doesNotMatch(empty,/退出|查看 AAPL 买卖点|2026-10-01/);
});

test('锁定模拟版同时展示训练截至日和当前收盘日，直达对应的课题版本', async () => {
  const { SignalSummary } = await server.ssrLoadModule('/src/pages/StockAnalysis.tsx');
  const timing = { publication_id:'pub', mode:'locked_simulation', study_id:'test-10', version:'v10',
    training_end:'2026-12-18', name:'趋势 · 第 10 轮', expected_date:'2026-12-24', as_of_date:'2026-12-24',
    total:1, covered:1, counts:{持有:1}, stale:false };
  const html = render(SignalSummary,{ timing, market:'US', filter:'' });
  for (const t of ['锁定版模拟','2026-12-18','2026-12-24','#/timing/test-10/v10']) assert.ok(html.includes(t), t);
  assert.doesNotMatch(html, /已批准|States 87/);
});
