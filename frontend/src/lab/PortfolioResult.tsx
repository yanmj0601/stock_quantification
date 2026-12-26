import { useState } from 'react';
import { number, percent, type Fold, type Metrics, type Sample } from './studies';
import { Kpis, Table, Folds } from './Shared';
import Curve from './Curve';

type Holding = {
  symbol: string; sector: string | null; shares: number; price: number; value: number; weight: number; frozen: boolean;
};
type Plan = {
  session: string; weights: Record<string, number>; reason: string; budget: number; action: string;
  industries?: string[]; coverage?: number | null; vix?: number; breadth?: number | null;
  eligible_count?: number | null; selected_fraction?: number | null; cash_weight?: number;
};
type Fill = {
  session: string; signal_date: string; symbol: string; side: string; forced?: boolean;
  shares: number; price: number; fee: number; slippage: number; reason: string;
};
type Cancel = Pick<Fill, 'session' | 'signal_date' | 'symbol' | 'reason'> & {
  target_weight: number; filled_fraction?: number;
};
export type Portfolio = {
  metrics: Metrics; groups: Record<string, Metrics>; group: string; attribution: Metrics;
  sector_mode: 'fixed' | 'historical'; eligible: boolean; limitations: string[]; curve: Sample[];
  holdings: Holding[]; fills: Fill[]; snapshots: { session: string; holdings: Holding[] }[];
  plans: Plan[]; folds: Fold[]; cancellations?: Cancel[];
  stress?: { zero: Metrics; double: Metrics };
  risk?: { breach_days: number; max_sector?: number | null; unknown_days: number; max_unknown: number };
  config?: { initial_cash: number; position_cap: number; sector_cap: number; fee_rate: number; slippage: number };
};

const controls: Record<string, string> = {
  SPY: 'SPY', QQQ: 'QQQ', B: '个股等权', C: '等权 + 市场择时', D: '行业等权', E: '行业筛选',
  F: '行业内选股', G0: '精选组合', G: '精选 + 市场择时', H: '精选 + 市场与单股择时',
};

const effects: Record<string, string> = {
  'C-B': '等权组合的市场择时', 'G0-B': '精选相对等权', 'G-G0': '精选组合的市场择时',
  'G-C': '相同市场择时下的精选效果', 'E-D': '行业筛选', 'F-D': '行业内选股', 'G-E': '相对行业筛选的增量',
  'G-E-F+D': '行业和选股交互', 'H-G': '叠加单股择时',
};

function Positions({ report }: { report: Portfolio }) {
  const sessions = [...new Set([...report.snapshots.map(row => row.session), ...report.plans.map(row => row.session)])].sort();
  const [day, setDay] = useState(sessions.at(-1));
  const index = sessions.indexOf(day ?? '');
  const ranks = report.plans.filter(row => row.session <= (day ?? '') && row.breadth != null);
  const ranked = ranks.at(-1);
  const latest = index === sessions.length - 1;
  const plan = report.plans.find(row => row.session === day);
  const positions = report.snapshots.find(row => row.session === day)?.holdings ?? (latest ? report.holdings : undefined);
  const held = new Map(positions?.map(row => [row.symbol, row]));
  const names = [...new Set([...held.keys(), ...Object.keys(plan?.weights ?? {})])];
  const sectors = new Map<string, number>();
  for (const row of held.values()) {
    const name = row.sector || '未分类';
    sectors.set(name, (sectors.get(name) ?? 0) + row.weight);
  }
  return <section className="lab-section">
    <div className="lab-line">
      <h2>历史持仓与调仓计划</h2>
      {day && <div className="action-row">
        <button className="small-button" disabled={index < 1} onClick={() => setDay(sessions[index - 1])}>前一日</button>
        <select value={day} aria-label="持仓日期" onChange={event => setDay(event.target.value)}>
          {[...sessions].reverse().map(date => <option key={date}>{date}</option>)}
        </select>
        <button className="small-button" disabled={latest} onClick={() => setDay(sessions[index + 1])}>后一日</button>
      </div>}
    </div>
    {ranked && <div className="lab-meta">
      <strong>市场环境 · {ranked.session}</strong>
      <span>市场宽度 {percent(ranked.breadth)}</span><span>滞后 VIX {number(ranked.vix)}</span>
      <span>候选 {number(ranked.eligible_count, 0)} 只</span>
      <span>入选比例 {percent(ranked.selected_fraction)}</span>
    </div>}
    {report.sector_mode === 'historical' && ranked && <p className="muted-copy">
      候选行业 {ranked.industries?.join('、') || '—'} · 覆盖率 {percent(ranked.coverage)}
    </p>}
    {plan && <>
      <p><strong>{plan.action === 'hold' ? '维持持仓' : '计划调仓'}</strong> · 仓位预算 {percent(plan.budget)} · {plan.reason}</p>
    </>}
    {!plan && <p className="muted-copy">当日无新调仓计划。市场环境沿用上次排名日的记录。</p>}
    {!!positions && <div className="lab-meta">
      <span>持有 {positions.length} 只</span>
      <span>现金占比 {percent(Math.max(0, 1 - positions.reduce((sum, row) => sum + row.weight, 0)))}</span>
      {report.sector_mode === 'historical' && [...sectors].map(([name, weight]) => <span key={name}>{name} {percent(weight)}</span>)}
    </div>}
    <Table key={day} size={15} headers={['代码', '行业', '股数', '估值价', '持仓市值', '收盘权重', '计划权重', '状态']}
      empty={positions ? '当日持有现金，暂无股票或待调整目标。' : '该日缺少持仓明细。'}
      rows={names.map(symbol => {
        const row = held.get(symbol);
        return [symbol, row?.sector || '—', number(row?.shares, 4), number(row?.price), number(row?.value),
          percent(row?.weight ?? (positions ? 0 : null)), plan ? percent(plan.weights[symbol] ?? 0) : '—',
          row?.frozen ? '冻结' : row ? '已持有' : '待建仓'];
      })} />
    <p className="muted-copy">计划按收盘信息生成，交易按次日开盘模拟。末日显示模拟结算前持仓，账户曲线计入期末结算费用。</p>
  </section>;
}

function Ledger({ report }: { report: Portfolio }) {
  const [query, setQuery] = useState('');
  const [side, setSide] = useState('');
  const symbol = query.trim().toUpperCase();
  const fills = report.fills.filter(row => row.symbol.includes(symbol) &&
    (!side || (row.forced ? 'settlement' : row.side) === side)).reverse();
  const cancellations = report.cancellations?.filter(row => row.symbol.includes(symbol)).reverse() ?? [];
  return <section className="lab-section">
    <div className="lab-line"><h2>模拟成交 · {fills.length} 笔</h2>
      <div className="action-row">
        <input type="search" placeholder="按代码筛选" aria-label="交易代码" value={query} onChange={e => setQuery(e.target.value)} />
        <select aria-label="成交方向" value={side} onChange={e => setSide(e.target.value)}>
          <option value="">全部成交</option><option value="buy">买入</option>
          <option value="sell">卖出</option><option value="settlement">期末结算</option>
        </select>
      </div>
    </div>
    <Table key={symbol + side} headers={['决策日', '成交日', '代码', '动作', '股数', '价格', '费用', '滑点', '原因']}
      rows={fills.map(row => [row.signal_date, row.session, row.symbol, row.forced ? '期末结算' : row.side === 'buy' ? '买入' : '卖出',
        number(row.shares, 4), number(row.price), number(row.fee), number(row.slippage), row.reason])} />
    {!!cancellations.length && <details>
      <summary>未成交及部分成交 · {cancellations.length} 条</summary>
      <Table key={symbol} headers={['决策日', '交易日', '代码', '目标权重', '完成比例', '原因']}
        rows={cancellations.map(row => [row.signal_date, row.session, row.symbol, percent(row.target_weight),
          percent(row.filled_fraction ?? 0), row.reason])} />
    </details>}
  </section>;
}

function Risk({ report }: { report: Portfolio }) {
  const { stress, risk, metrics: m, config } = report;
  if (!risk && !stress) return null;
  return <details className="lab-section">
    <summary>风险检查与成本压力</summary>
    {config && <div className="lab-meta">
      <span>初始资金 {number(config.initial_cash)}</span>
      <span>单边费率 {percent(config.fee_rate)}</span><span>滑点 {percent(config.slippage)}</span>
      <span>单股上限 {percent(config.position_cap)}</span>
      {report.sector_mode === 'historical' && <span>行业上限 {percent(config.sector_cap)}</span>}
    </div>}
    {risk && <div className="lab-meta">
      <span>收盘持仓超限 {risk.breach_days} 日</span>
      <span>最高个股权重 {percent(m.max_weight)}</span>
      <span>冻结 {number(m.frozen_days, 0)} 日</span>
      <span>未结算市值 {number(m.unsettled)}</span>
      {risk.max_sector != null && <>
        <span>最高行业权重 {percent(risk.max_sector)}</span>
        <span>存在未分类资产 {risk.unknown_days} 日</span>
      </>}
    </div>}
    {stress && <Table headers={['模拟口径', '累计净收益', '年化收益', '最大回撤', '零回收收益']}
      rows={([['零成本', stress.zero], ['本轮成本', m], ['双倍成本', stress.double]] as [string, Metrics][]).map(([key, row]) =>
        [key, percent(row.net_return), percent(row.annual), percent(row.max_drawdown), percent(row.zero_recovery_return)])} />}
    <p className="muted-copy">零回收假设把期末未结算的持仓价值计为零。</p>
  </details>;
}

function Attribution({ report }: { report: Portfolio }) {
  return <section className="lab-section">
    <h2>基准与归因</h2>
    <Table headers={['组别', '对照方案', '累计净收益', '年化', '年化超额', '最大回撤', '平均仓位', 'β', '成本占本金']}
      rows={Object.entries(report.groups).map(([key, m]) => [key, (key === report.group ? '当前 · ' : '') + (controls[key] || key),
        percent(m.net_return), percent(m.annual), percent(m.excess), percent(m.max_drawdown), percent(m.exposure),
        number(m.beta), percent(m.cost)])} />
    <p className="muted-copy">各项贡献按对照组的年化收益差计算，不可直接相加。</p>
    <Table headers={['对照', '来源', '年化差值（百分点）']}
      rows={Object.entries(report.attribution).map(([key, value]) =>
        [key, effects[key] || '组间差', value == null ? '—' : number(100 * value)])} />
  </section>;
}

export function PortfolioResult({ report }: { report: Portfolio }) {
  const m = report.metrics;
  return <>
    <Kpis items={[
      ['累计净收益', percent(m.net_return)], ['相对 SPY 年化超额', percent(m.excess)],
      ['最大回撤', percent(m.max_drawdown)], ['平均仓位', percent(m.exposure)],
    ]} />
    <div className={report.eligible ? 'muted-copy' : 'lab-warning'}>
      <strong>{report.sector_mode === 'fixed' ? '固定池对照' : '历史行业与成分'}</strong>
      {!report.eligible && ' · 仅供诊断'}
      {report.limitations.map((message, i) => <div key={i}>{message}</div>)}
    </div>
    <Curve curve={report.curve} account />
    <p className="muted-copy">曲线末日现金和仓位按模拟结算后计算，持仓表保留结算前的份额与现金占比。</p>
    <Folds folds={report.folds} />
    <Risk report={report} />
    <Positions report={report} />
    <Ledger report={report} />
    <Attribution report={report} />
  </>;
}
