import { after, test } from 'node:test';
import assert from 'node:assert/strict';
import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { createServer } from 'vite';

const server = await createServer({ server: { middlewareMode: true }, appType: 'custom', optimizeDeps: { noDiscovery: true, include: [] } });
after(() => server.close());

test('登录页展示单股择时和组合持仓两个方向', async () => {
  const { default: Login } = await server.ssrLoadModule('/src/pages/Login.tsx');
  const html = renderToStaticMarkup(React.createElement(Login, { onLogin() {} }));
  assert.match(html, /单股择时与组合持仓/);
  assert.doesNotMatch(html, /模拟交易平台|强势股/);
});
