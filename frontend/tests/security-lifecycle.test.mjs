import { after, test } from 'node:test';
import assert from 'node:assert/strict';
import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { createServer } from 'vite';
const server = await createServer({ optimizeDeps:{noDiscovery:true,include:[]}, server:{middlewareMode:true}, appType:'custom' });
after(() => server.close());
test('公司行动分开标明接续代码、换股对价、停牌及待核实项', async () => {
  const { LifecycleSummary } = await server.ssrLoadModule('/src/components/SecurityLifecycle.tsx');
  const event = { effective_on:'2026-11-09', evidence:'https://www.sec.gov/', note:'原行情保留' };
  const html = renderToStaticMarkup(React.createElement(LifecycleSummary, { report:{
    session:'2026-12-24', counts:{rename:1,exchange:1}, halted:['DDD'], review:{EEE:'待核实'}, warnings:[],
    events:[{...event,symbol:'AAA',kind:'rename',related:['BBB'],activated:['BBB']},
      {...event,symbol:'CCC',kind:'exchange',related:['FFF'],activated:[]}]
  }}));
  for (const text of ['改码 1','换股收购 1','接续 BBB','对价股 FFF','DDD','EEE','原行情保留']) assert.ok(html.includes(text), text);
});
