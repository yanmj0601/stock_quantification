import { useState } from 'react';
import { FetchNotice, Kpis, Table } from './Shared';
import { number, percent, shortId, useResult, type Fold, type Metrics, type Sample } from './studies';
import TradeCandleChart, { type Candle, type PointMark } from '../components/TradeCandleChart';
import Curve from './Curve';

export type Timing = {
  metrics: Metrics; curve: Sample[]; symbols: string[]; breakdown: Metrics;
  latest_targets?: Metrics; folds: Fold[]; baseline_folds?: Fold[]; stress?: Metrics;
};
type Fill = { session: string; signal_date: string; action: string; price: number; weight: number; reason: string; fee: number };
type SymbolReport = { symbol: string; version: string; candles?: Candle[]; curve: Sample[]; fills: Fill[] };

export function SymbolResult({ report }: { report: SymbolReport }) {
  const last = report.curve.at(-1);
  const points = report.fills.map<PointMark>(fill => ({
    session: fill.session, signalSession: fill.signal_date, kind: 'fill', price: fill.price,
    side: fill.action === '建仓' || fill.action === '加仓' ? 'buy' : 'sell', target_weight: fill.weight,
    reason: `${fill.action}至 ${percent(fill.weight)} · ${fill.reason}`,
  }));
  return <>
    <h3>{report.symbol} · 训练买卖点{report.version && <code title={report.version}> · {shortId(report.version)}</code>}</h3>
    <p><strong>{report.symbol}</strong> · 末日仓位 {percent(last?.exposure)} · 账户净值 {number(last?.equity, 4)} · 模拟成交 {report.fills.length} 笔</p>
    <p className="muted-copy">按此版本的模拟成交日标记建仓、加仓、减仓和清仓。{!report.candles?.length && '缺少匹配的冻结日线，图中显示归档收盘价。'}</p>
    <TradeCandleChart symbol={report.symbol} candles={report.candles ?? []} closes={report.curve} points={points} />
    <Curve curve={report.curve} />
    <Table headers={['决策日', '成交日', '动作', '目标仓位', '成交价', '费用 / 初始资金', '原因']}
      rows={[...report.fills].reverse().map(row => [
        row.signal_date, row.session, row.action, percent(row.weight), number(row.price), percent(row.fee),
        <div className="lab-copy">{row.reason}</div>,
      ])} empty="该股票在此训练区间内没有模拟成交。" />
  </>;
}

function StockLookup({ path, report }: { path: string; report: Timing }) {
  const { symbols, latest_targets: targets } = report;
  const [query, setQuery] = useState('');
  const [symbol, setSymbol] = useState('');
  const value = query.trim().toUpperCase();
  const allowed = symbols.includes(value);
  const [filter, setFilter] = useState('');
  const names = Object.entries(targets ?? {}).filter(([name, weight]) => name.includes(value)
    && (!filter || filter === (weight == null ? 'missing' : weight === 0 ? 'cash' : 'held')));
  function lookup(code: string) {
    setQuery(code);
    if (symbol === code) stock.refresh();
    else setSymbol(code);
  }
  const stock = useResult<SymbolReport>(symbol ? path + '?symbol=' + encodeURIComponent(symbol) : undefined);
  return <section className="lab-section">
    <h2>逐股回放 · {symbols.length} 只训练股</h2>
    <form className="lab-line" onSubmit={e => {
      e.preventDefault();
      if (allowed && !stock.busy) lookup(value);
    }}>
      <label>股票代码 <input type="search" list="training-symbols" placeholder="输入或选择股票代码" autoComplete="off"
        value={query} onChange={e => setQuery(e.target.value)} /></label>
      <datalist id="training-symbols">{symbols.map(s => <option key={s} value={s} />)}</datalist>
      <button className="primary-button" disabled={!allowed || stock.busy}>查看买卖点与仓位</button>
    </form>
    {value && !allowed && <p className="muted-copy">请输入此版本覆盖的完整训练股代码。</p>}
    {targets && <details>
      <summary>训练末日目标 · {report.curve.at(-1)?.session} · 仅供历史复盘</summary>
      <div className="lab-line">
        <p className="muted-copy">按上方代码筛选。目标来自冻结日收盘，实际仓位以成交记录为准。</p>
        <select value={filter} aria-label="末日目标" onChange={event => setFilter(event.target.value)}>
          <option value="">全部目标</option><option value="held">持仓</option>
          <option value="cash">空仓</option><option value="missing">缺线</option>
        </select>
      </div>
      <Table key={value + filter} headers={['代码', '目标仓位', '状态', '明细']} size={8}
        rows={names.map(([name, weight]) => [
          name, percent(weight), weight == null ? '缺线' : weight === 0 ? '空仓' : '持仓',
          <button type="button" className="small-button" disabled={stock.busy} onClick={() => lookup(name)}>查看买卖点</button>,
        ])} />
    </details>}
    <FetchNotice {...stock} />
    {stock.data && <SymbolResult key={stock.data.symbol} report={stock.data} />}
  </section>;
}

function Breakdown({ values }: { values: Metrics }) {
  const [days, setDays] = useState(5);
  const actions = { entry: '建仓', add: '加仓', reduce: '减仓', exit: '清仓' };
  return <section className="lab-section">
    <div className="lab-line"><h2>成交后诊断</h2>
      <label>观察期 <select value={days} onChange={e => setDays(Number(e.target.value))}>
        {[1, 3, 5, 10].map(n => <option value={n} key={n}>{n} 个交易日</option>)}
      </select></label>
    </div>
    <Table headers={['动作', '总次数', '完整样本', '方向净收益均值', '命中率']}
      rows={Object.entries(actions).map(([key, label]) => [
        label, number(values[key + '_count'], 0), number(values[`${key}_samples_${days}`], 0),
        percent(values[`${key}_edge_${days}`]), percent(values[`${key}_hit_${days}`]),
      ])} />
    <p className="muted-copy">比较成交开盘价与观察期末收盘价。减仓和清仓按反向收益扣除交易成本，结果仅用于事后复盘。</p>
  </section>;
}

export default function TimingResult({ report, path }: { report: Timing; path: string }) {
  const m = report.metrics;
  return <>
    <Kpis items={[
      ['累计净收益', percent(m.net_return)], ['最大回撤', percent(m.max_drawdown)],
      ['跑赢持有的个股', percent(m.beat_hold)], ['平均仓位', percent(m.exposure)],
    ]} />
    <p className="muted-copy">每只训练股独立开户，按初始资金等权汇总。SPY 仅供对照，分段超额相对同组股票持有计算。</p>
    <Curve curve={report.curve} />
    <details className="lab-section">
      <summary>分段表现与成本压力</summary>
      <Table headers={['开始', '结束', '本轮净收益', 'States 87', '持有', '相对持有超额']}
        rows={report.folds.map((row, i) => [row.start, row.end, percent(row.net_return),
          percent(report.baseline_folds?.[i]?.net_return), percent(row.hold), percent(row.excess)])} />
      {report.stress && <div className="lab-meta"><strong>累计净收益</strong>
        <span>零成本 {percent(report.stress.zero)}</span><span>本轮成本 {percent(m.net_return)}</span>
        <span>双倍成本 {percent(report.stress.double)}</span>
      </div>}
    </details>
    <Breakdown values={report.breakdown} />
    <StockLookup path={path} report={report} />
  </>;
}
