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
const render = (component, props) => renderToStaticMarkup(React.createElement(component, props));

test('主导航只显示研究中心、股票池与系统，旧回放地址安全返回研究中心', async () => {
  const { readPage, visibleRoute } = await server.ssrLoadModule('/src/navigation.ts');
  const { WorkspaceNav, SectionNav } = await server.ssrLoadModule('/src/App.tsx');
  const html = render(WorkspaceNav, {active:'research'});
  for (const text of ['研究中心', '股票池', '系统管理']) assert.ok(html.includes(text));
  assert.doesNotMatch(html, /单股择时|组合持仓|回放/);
  assert.equal(readPage('#/stockPool').page, 'stockPool');
  assert.equal(readPage('#/research/topic_abcdef012345').topicId, 'topic_abcdef012345');
  for (const hash of ['', '#/signals', '#/timing/x/y', '#/portfolio/x', '#/research/%', '#/research/a%2Fb']) {
    assert.deepEqual(readPage(hash), { page: 'research' });
  }
  assert.deepEqual(visibleRoute(readPage('#/system/users'),false), {page:'system'});
  assert.doesNotMatch(render(SectionNav,{page:'system',admin:false}),/用户管理/);
  assert.match(render(SectionNav,{page:'system',admin:true}),/用户管理/);
});

test('讨论页展示研究方案、进展和回复，按文本处理外部内容，仅管理员可留言', async () => {
  const { Conversation } = await server.ssrLoadModule('/src/pages/Research.tsx');
  const topic = {id:'topic_abcdef012345',title:'示例课题',count:3,notes:[
    {seq:1,kind:'goal',content:'了解成交差异'},
    {seq:2,kind:'plan',author:'Codex',content:'<b>检查成本</b>',created_at:'2026-01-02T00:00:00Z'},
    {seq:3,kind:'comment',reply_to:2,author:'admin',content:'按月分组',created_at:'2026-01-02T00:00:30Z'},
  ]};
  const html = render(Conversation,{topic,admin:false});
  for (const text of ['研究目标','研究方案','了解成交差异','复制给 Codex','按月分组','↳ #2','&lt;b&gt;']) assert.ok(html.includes(text),text);
  assert.doesNotMatch(html, /<b>|发送留言|参与讨论/);
  assert.match(render(Conversation,{topic,admin:true}), /发送留言/);
});

test('长程课题轮询时只取新增记录并保留引用序号', async t => {
  const { readDiscussion } = await server.ssrLoadModule('/src/pages/Research.tsx');
  const original = Object.getOwnPropertyDescriptor(globalThis, 'sessionStorage');
  Object.defineProperty(globalThis, 'sessionStorage', { configurable: true, value: { getItem: () => null } });
  t.after(() => {
    if (original) Object.defineProperty(globalThis, 'sessionStorage', original);
    else delete globalThis.sessionStorage;
  });
  const requests = [];
  const rows = [{ seq: 1 }, { seq: 2, reply_to: 1 }];
  t.mock.method(globalThis, 'fetch', async url => {
    const after = new URL(url, 'http://localhost').searchParams.get('after');
    requests.push(after);
    return Response.json({ count: 2, notes: rows.slice(Number(after)) });
  });
  const signal = new AbortController().signal;
  const path = '/api/research-topics/topic_abcdef012345';
  const changed = await readDiscussion(path, signal, { count: 1, notes: [rows[0]] });
  assert.deepEqual(changed.notes, rows);
  assert.equal(await readDiscussion(path, signal, changed), changed);
  assert.deepEqual((await readDiscussion(path, signal)).notes, rows);
  assert.deepEqual(requests, ['1', '2', null]);
});
