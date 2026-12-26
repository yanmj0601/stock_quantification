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
const { StudyDetail } = await server.ssrLoadModule('/src/pages/Research.tsx');
const roles = [
  { id: 'timing', name: '单股择时研究员', duty: '择时' },
  { id: 'portfolio', name: '组合管理研究员', duty: '组合管理' },
];
const info = {
  group: 'C', seed: { n: 0 }, calls: [], champions: { growth: 1, balanced: 2, defensive: 1 },
};
function round(n, passed = true) {
  const metrics = { annual: .11 + n / 100, max_drawdown: .213 };
  const evaluation = {
    scores: { growth: 70 - n, balanced: 50 + n, defensive: 62 - n },
    annual_double: .081, selection_edge: n === 1 ? .017 : -.004,
    passed, reasons: passed ? [] : ['双倍成本未超基准'],
  };
  return {
    version: 'v' + n, hypothesis: '假设' + n + ' <收益>', qualified: false,
    metrics, baseline: {}, reasons: ['仅固定池诊断'], changes: '改变持仓数量',
    node: { n, parents: [n - 1], style: 'growth', mode: '创新', unique: true, evaluation, metrics },
  };
}
function render(overrides) {
  const study = {
    id: 'pool', track: 'portfolio', title: '组合探索', objective: '比较调仓规则',
    status: 'no_candidate', used: 3, budget: 3, selected: null, snapshot: 's',
    context: '', events: [], memory: [], portfolio_study: info,
    rounds: [round(1), round(2), round(3, false)], ...overrides,
  };
  return renderToStaticMarkup(React.createElement(StudyDetail, { study, roles, admin: false }));
}

test('组合多目标详情按节点编号展示三风格代表和每轮训练回放，区分数值诊断与正式准入', () => {
  const html = render({});
  for (const value of ['固定池', '不可晋级', '自适应多分支', '进攻', '均衡', '稳健',
    '69.00', '52.00', '61.00', '数值通过', '数值未通过', '双倍成本未超基准',
    '净年化', '12.00%', '最大回撤', '21.30%', '双倍成本年化', '8.10%',
    '同条件选股增量', '+1.70', '-0.40', '组合管理研究员']) {
    assert.ok(html.includes(value), value);
  }
  for (const n of [1, 2, 3]) {
    assert.ok(html.includes('假设' + n + ' &lt;收益&gt;'));
    assert.ok(html.includes('#/portfolio/pool/v' + n));
  }
  assert.doesNotMatch(html, /未达标|已锁定|批准发布|单股择时研究员|NaN|undefined/);
});

test('代表空缺和旧组合课题均可正常查看，不将起点补为代表', () => {
  const empty = render({ rounds: [], portfolio_study: {
    ...info, champions: { growth: null, balanced: null, defensive: null },
  } });
  assert.match(empty, /暂无代表/);
  assert.doesNotMatch(empty, /#\/portfolio\/pool\/|NaN|undefined/);
  const legacy = render({ portfolio_study: undefined, rounds: [{ ...round(1), node: undefined }] });
  assert.match(legacy, /未达标/);
  assert.match(legacy, /#\/portfolio\/pool\/v1/);
  assert.doesNotMatch(legacy, /风格代表|同条件选股增量|数值通过|NaN|undefined/);
});

test('实验版本展示当前组合的六维诊断与仓位规则，额外退出公式保持文本转义', () => {
  const current = round(2);
  current.strategy = {
    formula: 'close', rebalance: 10, max_positions: 12, overlay: false,
    allocation: 'inverse_vol', retain: 3, market: 'gradual', defense: 'staged',
    exit_formula: 'close < mean(close,20)',
  };
  const dimensions = {
    收益能力: 68.21, 风险控制能力: 61.07, 选股能力: 52.36,
    市场仓位管理: 56.37, 跨周期稳定性: 54.03, 交易效率: 49.23,
  };
  current.node.evaluation.dimensions = dimensions;
  const previous = round(1);
  previous.node.evaluation.dimensions = { 收益能力: 12.34 };
  const html = render({ rounds: [previous, current] });
  for (const [name, score] of Object.entries(dimensions)) {
    assert.ok(html.includes(name) && html.includes(score.toFixed(2)), name);
  }
  for (const value of ['六维诊断', '资金分配', '波动率倒数加权', '名次缓冲', '3 名', '渐进调仓',
    '分阶段减仓', '额外退出条件', 'close &lt; mean(close,20)']) assert.ok(html.includes(value), value);
  assert.doesNotMatch(html, /12\.34|inverse_vol|NaN|undefined/);
});

test('组合新参数能区分标准、关闭和未记录，旧版没有六维诊断', () => {
  const strategy = {
    formula: 'close', rebalance: 10, max_positions: 12, overlay: false, retain: 0,
    allocation: 'equal', market: 'standard', defense: 'standard', exit_formula: null,
  };
  const show = patch => render({ rounds: [{ ...round(1), strategy: { ...strategy, ...patch } }] });
  const standard = show({});
  for (const word of ['等权', '0 名', '分档调仓', '标准减半', '未设置']) assert.ok(standard.includes(word), word);
  const off = show({ allocation: 'rank', market: 'off', defense: 'off' });
  assert.match(off, /按名次加权/);
  assert.equal((off.match(/关闭/g) || []).length, 2);
  const legacy = render({ portfolio_study: undefined, rounds: [{ ...round(1), strategy, node: undefined }] });
  assert.doesNotMatch(legacy, /六维诊断|名次缓冲|额外退出条件/);
});

function rebalanceRound(n, mode, passed = true) {
  const row = round(n, passed);
  row.strategy = {
    mode, rebalance: 20, max_positions: 12, retain: 2,
    batches: ['staggered', 'hybrid'].includes(mode) ? 4 : 1,
    review: mode === 'event' ? 5 : mode === 'hybrid' ? 2 : 1,
    trend_days: ['event', 'hybrid'].includes(mode) ? 40 : 0,
    allocation: 'rank', market: 'gradual', defense: 'staged',
  };
  row.node.evaluation = {
    scores: row.node.evaluation.scores, dimensions: { 跨起点稳定性: 73.8 },
    passed, improved: passed, reasons: passed ? [] : ['回撤合规起点不足'],
    summary: {
      mean_annual: .14 + n / 100, worst_annual: -.017, worst_drawdown: .321,
      within_limit: passed ? 19 : 0, double_wins: passed ? 16 : 2,
    },
  };
  return row;
}

function renderRebalance(rounds) {
  return render({ portfolio_study: undefined, portfolio_rebalance: { champions: info.champions }, rounds });
}

test('组合调仓按 20 个起点评价，每轮回放和原始对照仅代表偏移 0', () => {
  const html = renderRebalance([rebalanceRound(1, 'periodic'), rebalanceRound(2, 'staggered'),
    rebalanceRound(3, 'hybrid', false)]);
  for (const word of ['20 个起点', '年化均值', '15.00%', '16.00%', '最低年化', '-1.70%',
    '最差回撤', '32.10%', '回撤 ≤ 30%', '19 / 20', '0 / 20', '双倍成本胜 SPY', '16 / 20',
    '风格代表', '69.00', '52.00', '61.00', '数值通过', '数值未通过', '回撤合规起点不足',
    '固定池', '不可晋级', '组合管理研究员', '跨起点稳定性', '73.80',
    '#/portfolio/pool/v1', '#/portfolio/pool/v3', '偏移 0']) {
    assert.ok(html.includes(word), word);
  }
  assert.doesNotMatch(html, /同条件选股增量|单股择时研究员|已锁定|未达标|NaN|undefined/);
  assert.doesNotMatch(render({}), /20 个起点|偏移 0/);
});

test('调仓对照展示 A5 和 A6 的跨起点风险与收益，分开判断数值通过、专项改善和挑战', () => {
  const controls = {
    A5: { evaluation: { summary: { mean_annual: .1531, worst_drawdown: .3754, within_limit: 11 } } },
    A6: { evaluation: { summary: { mean_annual: .1476, worst_drawdown: .3522, within_limit: 17 } } },
  };
  const rounds = [rebalanceRound(1, 'periodic'), rebalanceRound(2, 'staggered'), rebalanceRound(3, 'event')];
  rounds.forEach(({ node }, i) => Object.assign(node.evaluation, { improved: i < 2, challenge: i === 1 }));
  const html = render({ portfolio_study: undefined, portfolio_rebalance: { champions: info.champions, controls }, rounds });
  assert.match(html, /对照 A5.*15\.31%.*37\.54%.*11 \/ 20/);
  assert.match(html, /对照 A6.*14\.76%.*35\.22%.*17 \/ 20/);
  const rows = html.split('</tr>').filter(row => row.includes('数值通过') && row.includes('回放'));
  assert.ok(rows.some(row => row.includes('专项改善通过') && row.includes('挑战 A5 未通过')));
  assert.ok(rows.some(row => row.includes('专项改善未通过') && row.includes('挑战 A5 未通过')));
  assert.ok(rows.some(row => row.includes('专项改善通过') && row.includes('挑战 A5 通过')));
  const legacy = renderRebalance([rebalanceRound(1, 'periodic')]);
  assert.doesNotMatch(legacy, /对照 A5|对照 A6|挑战 A5|NaN|undefined/);
});

test('周期、分批、事件与混合调仓参数可读，事件调仓区分整组更新和事件检查', () => {
  const show = mode => renderRebalance([rebalanceRound(1, mode)]);
  assert.match(show('periodic'), /定期调仓/);
  const batches = show('staggered');
  for (const value of ['分批调仓', '4 批', '20 个交易日', '12 只', '名次缓冲', '2 名']) {
    assert.ok(batches.includes(value), value);
  }
  const event = show('event');
  for (const value of ['事件调仓', '每 20 个交易日整组更新', '5 个交易日', '40 个交易日',
    '按名次加权', '渐进调仓', '分阶段减仓']) {
    assert.ok(event.includes(value), value);
  }
  assert.doesNotMatch(event, /每 20 个交易日调仓|独立选股|undefined|NaN/);
  const hybrid = rebalanceRound(1, 'hybrid');
  hybrid.strategy.trend_days = 0;
  hybrid.strategy.defense = 'blended';
  const html = renderRebalance([hybrid]);
  for (const word of ['混合调仓', '每批 3 只', '事件检查', '标准与分档取均值', '不按均线延长持有']) {
    assert.ok(html.includes(word), word);
  }
  assert.doesNotMatch(html, /0 个交易日均线|整组更新/);
});
