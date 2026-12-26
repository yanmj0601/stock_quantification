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

test('课题和股票池链接直达，旧榜单和已移除的报告链接回到研究中心', async () => {
  const { readPage } = await server.ssrLoadModule('/src/navigation.ts');
  assert.equal(readPage('').page, 'research');
  assert.equal(readPage('#/stockPool').section, 'stocks');
  for (const hash of ['#/signals', '#/strength', '#/experiments', '#/backtests', '#/backtests/xx%2Fv5/rounds', '#/experiments/xx%2Fv5/rounds']) {
    assert.deepEqual(readPage(hash), { page: 'research' });
  }
  const page = readPage('#/timing/study_3/v4');
  assert.equal(page.page, 'timing');
  assert.equal(page.study, 'study_3');
  assert.equal(page.version, 'v4');
  assert.equal(readPage('#/research/xx%2Fv5').study, 'xx/v5');
  assert.doesNotThrow(() => readPage('#/research/%'));
});

test('目标仓位区分建仓、减仓和未成交，排除强制结算', async () => {
  const { TargetHistory } = await server.ssrLoadModule('/src/components/TargetHistory.tsx');
  const points = [.3, 1, .4, .0, .5, 0].map((target_weight, i) => ({
    session: '2026-01-0' + (i + 1), kind: i === 4 ? 'trigger' : 'fill', target_weight,
    side: [0,1,4].includes(i) ? 'buy' : 'sell', price: 10, forced: i === 5, reason: '原因' + i,
  }));
  const html = render(TargetHistory, { points });
  for (const value of ['建仓','加仓','减仓','清仓','未成交','40.00%', '原因4']) assert.ok(html.includes(value), value);
  assert.doesNotMatch(html, /原因5|undefined|NaN/);
  assert.equal(render(TargetHistory, { points: [{ kind: 'fill' }] }), '');
});

const study = {
  id: 'first', track: 'portfolio', title: '比较市场宽度', objective: '控制回撤',
  status: 'locked', used: 2, budget: 3, selected: 'v2', snapshot: 'abc',
  context: '仅研究上下文', events: [{ kind: 'hypothesis', role: 'market', summary: '市场走弱时降低仓位' }],
  memory: ['震荡行情过度换手'], rounds: [
    { version: 'v2', hypothesis: '减少换手', qualified: true, reasons: [], changes: '减少交易频次',
      baseline: { annual: .1, max_drawdown: .125 }, metrics: { annual: .13, max_drawdown: .08 } },
  ],
};

test('研究总览只展示进度与课题，工作记录保留在课题详情', async () => {
  const { Overview, StudyDetail } = await server.ssrLoadModule('/src/pages/Research.tsx');
  const roles = [{ id: 'market', name: '市场环境研究员', duty: '判断市场' }];
  const html = render(Overview, { catalog: { studies: [study], roles } });
  assert.match(html, /比较市场宽度/);
  assert.doesNotMatch(html, /Agent 分工|判断市场|市场环境研究员/);
  assert.match(render(StudyDetail, { study, roles, admin: false }), /Agent 工作摘要/);
});

test('研究中心展示版本差异与不合格原因，普通用户没有审批和课题操作', async () => {
  const { StudyDetail } = await server.ssrLoadModule('/src/pages/Research.tsx');
  const html = render(StudyDetail, { study, roles: [{ id:'market', name:'市场环境研究员', duty:'判断市场' }], admin: false });
  for (const text of ['市场环境研究员','市场走弱时降低仓位','减少交易频次','震荡行情过度换手','#/portfolio/first/v2','+3.00','-4.50']) {
    assert.ok(html.includes(text), text);
  }
  assert.doesNotMatch(html, /提交引导|批准发布|暂停课题|NaN|undefined/);
  const paused = render(StudyDetail, { study: { ...study, status: 'paused' }, admin: true, roles: [] });
  assert.match(paused, /恢复课题/);
  assert.doesNotMatch(paused, /批准发布|暂停课题/);
});

test('独立评审只允许通过且版本、快照匹配时批准，拒绝后无法批准', async () => {
  const { ReviewDecision } = await server.ssrLoadModule('/src/lab/Review.tsx');
  const review = { status: 'passed', version: 'v2', snapshot:'abc', summary:'通过' };
  const show = patch => render(ReviewDecision, { study, review: { ...review, ...patch } });
  assert.match(show({}), /记录批准/);
  for (const patch of [{status:'rejected'},{status:'pending'},{snapshot:'def'},{version:'v7'}]) {
    assert.doesNotMatch(show(patch), /记录批准/);
  }
  assert.match(show({status:'approved'}), /撤销批准/);
});

const curve = [{ session:'2023-12-12', equity:1, exposure:0, drawdown:0, spy:1 },
  { session:'2023-12-13', equity:1.1, exposure:.6, drawdown:.02, spy:1.03 }];

test('组合结果标明固定池限制、调仓计划、成本和净值，现金仓位无股票也能查看', async () => {
  const { PortfolioResult } = await server.ssrLoadModule('/src/lab/PortfolioResult.tsx');
  const metrics = { net_return:.1, annual:.13, excess:.02, max_drawdown:.1 };
  const report = { group:'G', groups:{SPY:metrics,G:metrics}, attribution:{'G-C':.015}, metrics, curve,
    sector_mode:'fixed', eligible:false, holdings:[], snapshots:[], fills:[], limitations:['行业数据不齐'], folds:[],
    plans:[{session:'2023-12-13', action:'rebalance', weights:{SOXX:.5}, budget:.7,reason:'市场回升'}] };
  const html = render(PortfolioResult, { report });
  for (const text of ['曲线末日现金和仓位按模拟结算后计算','持仓表保留结算前的份额与现金占比','固定池','行业数据不齐','SOXX','市场回升','50.00%','净值','SPY','1.50','现金']) assert.ok(html.includes(text),text);
  assert.doesNotMatch(html,/NaN|undefined/);
});

test('单股明细保留实际仓位、交易时间和减仓原因', async () => {
  const { SymbolResult } = await server.ssrLoadModule('/src/lab/TimingResult.tsx');
  const html = render(SymbolResult, { report: { symbol:'SOXX', curve, fills:[
    {session:'2023-12-13', signal_date:'2023-12-12', action:'减仓', weight:.6, price:100, fee:1, reason:'趋势减弱'},
  ] } });
  for (const text of ['SOXX','2023-12-12','减仓','趋势减弱','60.00%']) assert.ok(html.includes(text),text);
  assert.doesNotMatch(html,/NaN|undefined/);
});

test('组合回放列出当时可见的市场宽度与成本压力，区分未知和空仓', async () => {
  const { PortfolioResult } = await server.ssrLoadModule('/src/lab/PortfolioResult.tsx');
  const metrics = { net_return:.1, annual:.13, excess:.02, max_drawdown:.1 };
  const report = { group:'G', groups:{SPY:metrics,G:metrics}, attribution:{'G-C':.015}, metrics, curve,
    sector_mode:'historical', eligible:true, holdings:[], snapshots:[], fills:[], limitations:[], folds:[],
    stress:{zero:{net_return:.2}, double:{net_return:.055}}, risk:{breach_days:5, max_sector:.4,unknown_days:0,max_unknown:0},
    plans:[{session:'2023-12-13', action:'rebalance', weights:{}, budget:0,reason:'市场走弱',
        vix:39, breadth:.17, eligible_count:20, coverage:.99, industries:['能源'] }] };
  const html = render(PortfolioResult, { report });
  for (const text of ['市场宽度','17.00%','VIX','39.00','能源','99.00%','双倍成本','5.50%','风险检查','0.00%']) {
    assert.ok(html.includes(text),text);
  }
  assert.doesNotMatch(html,/NaN|undefined/);
});

test('课题详情可核对本轮公式、频率和风险限制，不能把公式当 HTML 执行', async () => {
  const { StudyDetail } = await server.ssrLoadModule('/src/pages/Research.tsx');
  const modified = { ...study, hard_stop:.18, max_drawdown:.275, min_improvement:.002,slot:'rank',
    rounds: [{...study.rounds[0], strategy: { formula: 'close < mean(close,20)', rebalance:10, max_positions:12, overlay:false }}] };
  const html = render(StudyDetail, { study:modified, admin:false, roles:[] });
  for (const text of ['仅调整排名','27.50%','0.20%','close &lt; mean(close,20)','10 个交易日','12 只']) assert.ok(html.includes(text),text);
});

test('训练末日目标与实时信号分开，缺线不算清仓，并展示基线分段和成本压力', async () => {
  const { default: TimingResult } = await server.ssrLoadModule('/src/lab/TimingResult.tsx');
  const fold = {start:'2023-12-12',end:'2023-12-13',net_return:.03,excess:-.02,hold:.05};
  const report = { metrics:{net_return:.03}, curve, symbols:['SOXX','NONE','FLAT'], breakdown:{},
      folds:[fold], baseline_folds:[{...fold,net_return:.011}], latest_targets:{NONE:null,SOXX:.66,FLAT:0}, stress:{zero:.08,double:-.03} };
  const html = render(TimingResult, { report, path:'/example' });
  for (const label of ['训练末日目标','66.00%','缺线','空仓','States 87','1.10%','双倍成本','-3.00%']) assert.ok(html.includes(label),label);
  assert.doesNotMatch(html,/NaN|undefined/);
});

test('四个一级菜单，旧地址归入合并页，普通用户无法打开用户管理', async () => {
  const { readPage, visibleRoute } = await server.ssrLoadModule('/src/navigation.ts');
  const { WorkspaceNav, SectionNav } = await server.ssrLoadModule('/src/App.tsx');
  assert.deepEqual(readPage('#/robot-signals'), readPage('#/stockPool'));
  assert.deepEqual(readPage('#/system'), readPage('#/data'));
  assert.deepEqual(readPage('#/system/users'), readPage('#/users'));
  assert.deepEqual(visibleRoute(readPage('#/users'),false), readPage('#/system'));
  assert.equal(visibleRoute(readPage('#/users'),true).section,'users');
  const html = render(WorkspaceNav, { active:'system' });
  assert.equal((html.match(/<button/g) || []).length,4);
  for (const label of ['研究中心','单股择时','组合持仓','系统管理']) assert.ok(html.includes(label));
  assert.doesNotMatch(html,/数据中心|系统设置/);
  assert.match(render(SectionNav, {page:'system',admin:true}),/数据中心.*用户管理/);
  assert.doesNotMatch(render(SectionNav, {page:'system',admin:false}),/用户管理/);
  const tabs = render(SectionNav, {page:'timing',section:'stocks',admin:false});
  assert.match(tabs,/股票池与每日信号/);
  assert.doesNotMatch(tabs,/robot-signals/);
});

test('Agent 摘要中的粗体使用文本组件渲染，保留转义', async () => {
  const { StudyDetail } = await server.ssrLoadModule('/src/pages/Research.tsx');
  const note = '**工作摘要**\n\n收益 < 10%\n**下一步**\n<script>abc</script>';
  const html = render(StudyDetail, {
    study:{...study,events:[{role:'market',kind:'summary',summary:note}], memory:[note]},
    roles:[{id:'market',name:'市场环境研究员',duty:'观察宽度'}],admin:false,
  });
  assert.match(html, /<strong>工作摘要<\/strong>/);
  assert.match(html, /&lt;script&gt;abc/);
  assert.doesNotMatch(html, /\*\*工作摘要|<script>/);
});

test('单股 V2 摘要区分趋势参与与整体捕获，旧课题保留原展示', async () => {
  const { Versions } = await server.ssrLoadModule('/src/lab/Shared.tsx');
  const v2 = {
    total: 58.609, dimensions: { 趋势持有: 60.5, 动态仓位: 45.7 },
    metrics: { trend_capture: .9948, upside_capture: .6225, trend_net_20: .00004549, median_dd: .539 },
    trend_sales: { count: 344 },
  };
  const row = { ...study.rounds[0], v2 };
  const html = render(Versions, { study: { ...study, track: 'timing', rounds: [row] } });
  for (const value of ['V2 综合分', '58.61', '趋势持有', '动态仓位', '99.48%', '62.25%', '0.00005', '344']) {
    assert.ok(html.includes(value), value);
  }
  assert.doesNotMatch(render(Versions, { study }), /V2 综合分/);
  const missing = { ...row, v2: { ...v2, total: null, metrics: {}, dimensions: { 趋势持有: null } } };
  const empty = render(Versions, { study: { ...study, track: 'timing', rounds: [missing] } });
  assert.doesNotMatch(empty, /undefined|NaN/);
  assert.match(empty, /样本不足/);
});

test('训练逐股买卖点取本轮模拟成交，分清决策日、成交日及四类动作', async () => {
  const { SymbolResult } = await server.ssrLoadModule('/src/lab/TimingResult.tsx');
  const days = ['01', '02', '03', '04', '05'].map(day => '2023-12-' + day);
  const report = {
    symbol:'ABC', version:'study_round', curve:days.map(session => ({session, equity:1, exposure:.5, drawdown:0, close:21})),
    candles:days.map(day => [day, 20, 22, 19, 21]),
    fills:['建仓','加仓','减仓','清仓'].map((action, i) => ({
      session:days[i+1], signal_date:days[i], action, weight:[.5,1,.4,0][i], price:20, fee:0, reason:'训练信号',
    })),
  };
  const html = render(SymbolResult, { report });
  assert.match(html, /ABC 日 K 线与买卖点/);
  assert.match(html, /定位最近买卖点/);
  for (const d of days.slice(1)) assert.ok(html.includes(d + (d < days[3] ? ' 买入模拟成交' : ' 卖出模拟成交')));
  assert.doesNotMatch(html, /2023-12-01 买入模拟成交|正式机器人|NaN|undefined/);
  const fallback = render(SymbolResult, { report: { ...report, candles:[] } });
  assert.match(fallback, /收盘价与买卖点/);
  assert.doesNotMatch(fallback, /日 K 线与买卖点/);
});

test('第九位评价研究员只读展示候选排名、规则、回放与组合限制', async () => {
  const { default: EvaluationAudit } = await server.ssrLoadModule('/src/lab/EvaluationAudit.tsx');
  const run = {id:'audit',rule_id:'rule',driver:'replay',start:'2016',end:'2026',stocks:1430,
    previous:{conflicts:15,comparable:15},admitted:{count:2,conflicts:0,comparable:15},
    plan:{rationale:'减少重复计分',weights:{annual:20}},sensitivity:{},joint_sensitivity:{},challengers:['x/R1'],
    rows:[{id:'x/R1',study:'x',version:'z',v2:58,v3:61,rank:1,v2_rank:2,annual:.09,reasons:[]},
      {id:'x/R2',study:'x',version:'q',v2:59,v3:50,rank:2,v2_rank:1,annual:.08,reasons:[]}],
    portfolio:[{id:'p/R1',study:'p',version:'y',reasons:['行业证据不足']}]};
  const html = render(EvaluationAudit, {runs:[run]});
  for (const value of ['评价体系研究员','V3 候选','V2 继续生效','减少重复计分','行业证据不足',
    '#/timing/x/z','#/portfolio/p/y','9.00%','61.00','扣费年化']) assert.ok(html.includes(value),value);
  assert.doesNotMatch(html,/批准发布|套用规则|NaN|undefined/);
  assert.equal(render(EvaluationAudit,{runs:[]}), '');
});

test('L3+ 可追溯父版本、调度依据、买卖点重合与程序复盘，隐藏未参与的研究员', async () => {
  const { StudyDetail, Overview } = await server.ssrLoadModule('/src/pages/Research.tsx');
  const metrics = {annual:.091, max_drawdown:.21, median_dd:.52, upside_capture:.66};
  const seed = {n:0,version:'s',score:56,metrics,cell:'中仓·中频',qualified:true};
  const trial = {...seed,n:1,version:'v2',parents:[0],mode:'创新',similarity:.95,nearest:0,
    delta:{annual:.001,upside_capture:.02,max_drawdown:-.004},hypothesis:'试验开盘缺口',reason:'首次尝试',
    improved:true, unique:true,credit:.6, reasons:[],gain:1};
  const exploration={source:'seed',group:'B',nodes:[trial],seed,elites:[1],calls:[{seconds:7,valid:true}]};
  const roles=[{id:'portfolio',name:'组合管理研究员',duty:'组合管理'},{id:'timing',name:'单股择时研究员',duty:'单股择时'}];
  const timed={...study, track:'timing',exploration,events:[{role:'timing',kind:'summary',summary:'练习'}]};
  const detail=render(StudyDetail,{study:timed,roles,admin:false});
  for(const word of ['研究进化','试验开盘缺口','中仓·中频','首次尝试','95.00%','#/timing/first/v2','单股择时研究员']) assert.ok(detail.includes(word),word);
  assert.doesNotMatch(detail,/组合管理研究员|NaN|undefined/);
  const group={id:'first',experiment:'one',group:'B',budget:10,used:1,passed:1,improved:1,new_behaviors:1,
    near:0,calls:1,first_gain:1,winner:trial,seed};
  const html=render(Overview,{catalog:{studies:[timed],roles,explorations:[group]}});
  for(const word of ['L3+','固定多分支','9.10%','66.00%','研究机会']) assert.ok(html.includes(word),word);
});

test('持续研究展示预算、研究方向变更和批次复盘，管理员能控制整条计划', async () => {
  const { Overview } = await server.ssrLoadModule('/src/pages/Research.tsx');
  const campaign = { id: 'flow', status: 'active', objective: '降低回撤', daily_batches: 10, batch_size: 20,
    today_batches: 2, today_used: 24, used: 24, total: 2, stalled: 1, day: '2026-12-26',
    message: '研究方向调整为仓位管理', source: 'alpha', version: 'abc', guidance: [],
    batches: [{id:'flow-b0002-c', focus:'仓位管理', changed:true, reason:'回调后清仓过早',
      instruction:'减少卖飞', used:4, status:'active', source:'alpha'}]};
  const props = {catalog:{studies:[],roles:[],campaigns:[campaign]}};
  const html = render(Overview, {...props, admin:true});
  for (const title of ['持续研究','2 / 10','24 / 200','回调后清仓过早','暂停计划','提交计划引导','#/research/flow-b0002-c'])
    assert.ok(html.includes(title),title);
  assert.doesNotMatch(render(Overview,props),/暂停计划|提交计划引导/);
});
