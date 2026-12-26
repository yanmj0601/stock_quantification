import { after, test } from 'node:test';
import assert from 'node:assert/strict';
import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { createServer } from 'vite';
const server = await createServer({ optimizeDeps: { noDiscovery: true, include: [] }, server: { middlewareMode: true }, appType: 'custom' });
after(() => server.close());
const { default: Summary } = await server.ssrLoadModule('/src/components/DataQualitySummary.tsx');
const render = props => renderToStaticMarkup(React.createElement(Summary, props));
const empty = {version:1,start_date:null,end_date:null,bar_count:0,input_symbols:0,actual_input_symbols:0,observed_symbols:0,missing_symbols:0,excluded_symbols:null,source_adjustment_distribution:[],warnings:[]};
test('旧记录明确未记录，不伪造零异常', () => {
  const html = render({});
  assert.match(html, /未记录输入质量快照/);
  assert.doesNotMatch(html, /明确排除/);
});
test('零值保留并区分原始范围与策略输入', () => {
  const html = render({quality:empty,coverage:{US:0}});
  assert.match(html, /US 0.0%/);
  assert.match(html, /原始范围 0 只/);
  assert.match(html, /实际策略输入 0 只/);
  assert.match(html, /不代表策略合格率/);
  assert.doesNotMatch(html, /明确排除/);
});
test('多来源复权与警告可见，明确排除零值也保留', () => {
  const html = render({quality:{...empty,excluded_symbols:0,source_adjustment_distribution:[{source:'yahoo',adjusted:true,bars:10},{source:'backup',adjusted:false,bars:2}],warnings:['来源混用。']}});
  for(const value of ['yahoo','backup','已复权','未复权','来源混用','明确排除 0 只']) assert.ok(html.includes(value));
});

test('新的扫描快照展示目标交易日、实际覆盖与基准缺口', () => {
  const html = renderToStaticMarkup(React.createElement(Summary, {
    quality: {
      version: 1, start_date: null, end_date: null, bar_count: 0,
      input_symbols: 4, observed_symbols: 0, missing_symbols: 4, excluded_symbols: null,
      source_adjustment_distribution: [], warnings: [],
      latest_sessions: { US: { expected_session: '2026-11-27', target_symbols: 4,
        fresh_symbols: 3, missing_symbols: 1, benchmark: 'SPY', benchmark_fresh: false } },
    },
    coverage: { US: .75 },
  }));
  assert.match(html, /目标交易日 2026-11-27/);
  assert.match(html, /75\.0%/);
  assert.match(html, /SPY 缺当日日线/);
  assert.doesNotMatch(html, /历史口径/);
});
