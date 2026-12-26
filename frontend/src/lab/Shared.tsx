import { useState, type ReactNode } from 'react';
import { ArrowUpRight, RefreshCw } from 'lucide-react';
import {
  number, percent, roundLink, roundNumber, roundStatus, shortId, statusName,
  type EvaluationV2, type Fold, type Metrics, type Round, type Study, type StudyRecord,
} from './studies';

export function FetchNotice({ error, busy, refresh, data }: {
  error?: string; busy: boolean; refresh: () => void; data?: unknown;
}) {
  if (error) return <div className="lab-feedback" role="alert">
    <span>{error}{data != null && '。下方保留上次读取的内容。'}</span>
    <button type="button" disabled={busy} className="small-button" onClick={refresh}>重试</button></div>;
  if (busy && !data) return <p className="muted-copy" role="status">正在读取研究记录…</p>;
  return null;
}

export function Refresh({ busy, refresh }: { busy: boolean; refresh: () => void }) {
  return <button type="button" className="small-button" disabled={busy} onClick={refresh}>
    <RefreshCw size={13} aria-hidden="true" />刷新
  </button>;
}

export function Status({ status }: Pick<Study, 'status'>) {
  const style = { active: 'running', locked: 'success', cancelled: '', no_candidate: 'watch', paused: 'watch' };
  return <span className={`badge ${style[status]}`}>{statusName[status]}</span>;
}

export function Kpis({ items }: { items: [string, ReactNode][] }) {
  return <dl className="lab-kpis">
    {items.map(([label, value]) => <div key={label}><dt>{label}</dt><dd>{value}</dd></div>)}
  </dl>;
}

export function Table({ headers, rows, empty = '暂无记录', size = 12 }: {
  headers: string[]; rows: ReactNode[][]; empty?: string; size?: number;
}) {
  const [offset, setOffset] = useState(0);
  if (!rows.length) return <p className="muted-copy" role="status">{empty}</p>;
  const pages = Math.ceil(rows.length / size);
  const page = Math.min(offset, pages - 1);
  return <>
    <div className="table-wrap"><table className="lab-table">
      <thead><tr>{headers.map(h => <th key={h}>{h}</th>)}</tr></thead>
      <tbody>{rows.slice(page * size, (page + 1) * size).map((row, i) => <tr key={i}>
        {row.map((item, j) => <td key={j}>{item}</td>)}
      </tr>)}</tbody>
    </table></div>
    {pages > 1 && <div className="pagination-bar">
      <span>共 {rows.length} 条 · 第 {page + 1} / {pages} 页</span>
      <button type="button" className="small-button" disabled={!page} onClick={() => setOffset(page - 1)}>上一页</button>
      <button type="button" className="small-button" disabled={page === pages - 1} onClick={() => setOffset(page + 1)}>下一页</button>
    </div>}
  </>;
}

export function Folds({ folds }: { folds: Fold[] }) {
  if (!folds.length) return null;
  return <details className="lab-section"><summary>分段表现 · {folds.length} 个训练区间</summary>
    <Table headers={['起始日', '结束日', '净收益', 'SPY', '超额收益']}
      rows={folds.map(f => [f.start, f.end, percent(f.net_return), percent(f.benchmark), percent(f.excess)])} />
  </details>;
}

const labels: Record<string, string> = {
  net_return: '累计净收益', hold: '同期持有', traded_symbols: '交易股票数', cancelled: '撤单数', annual: '年化收益', excess: '年化超额', max_drawdown: '最大回撤',
  relative_wins: '胜过 States 87 的区间数', exposure: '平均仓位', turnover: '换手倍数', cost: '成本占本金', beta: 'β',
  median_return: '个股收益中位数', beat_hold: '跑赢持有占比', upside_capture: '上涨捕获',
  downside_avoidance: '下跌规避', worst_fold_excess: '最弱区间超额', winning_folds: '胜出区间数',
  missed_rate: '卖飞率', false_entry_rate: '假买点比例', entries: '建仓次数', additions: '加仓次数',
  reductions: '减仓次数', exits: '清仓次数', active_days: '活跃交易日',
};
const counts = ['relative_wins', 'cancelled', 'traded_symbols', 'entries', 'additions', 'reductions', 'exits', 'active_days', 'winning_folds'];

export function Comparison({ metrics, baseline }: { metrics: Metrics; baseline: Metrics }) {
  const names = Object.keys(labels).filter(name => name in metrics || name in baseline);
  const display = (key: string, value: number | null, delta = false) => {
    if (value == null || !Number.isFinite(value)) return '—';
    const sign = delta && value > 0 ? '+' : '';
    if (counts.includes(key)) return sign + number(value, 0);
    if (['beta', 'turnover'].includes(key)) return sign + number(value);
    return sign + (delta ? number(value * 100) + ' 个百分点' : percent(value));
  };
  return <Table headers={['指标', '对照', '本轮', '变化']} size={30} rows={names.map(key => {
    const base = baseline[key], current = metrics[key];
    return [labels[key], display(key, base), display(key, current),
      display(key, base == null || current == null ? null : current - base, true)];
  })} />;
}

export function CapabilitySummary({ profile }: { profile?: EvaluationV2 }) {
  if (!profile) return null;
  const { total, dimensions, metrics, trend_sales } = profile;
  return <section className="capability-summary" aria-label="单股 V2 训练评价">
    <div className="lab-line">
      <strong>V2 综合分　{total == null ? '样本不足' : number(total)}</strong>
      <span className="lab-meta">50 分与 States 87 持平 · 达标后按综合分择优</span>
    </div>
    <dl>{Object.entries(dimensions).map(([label, value]) =>
      <div key={label}>
        <dt>{label}</dt>
        <dd>{number(value, 1)}</dd>
        {value != null && <span className="capability-track" aria-hidden="true">
          <span style={{ width: `${value}%` }} />
        </span>}
      </div>)}
    </dl>
    <div className="lab-meta">
      <span>趋势上涨参与 <strong>{percent(metrics.trend_capture)}</strong></span>
      <span>整体上涨捕获 <strong>{percent(metrics.upside_capture)}</strong></span>
      <span>单股回撤中位数 <strong>{percent(metrics.median_dd)}</strong></span>
      <span>趋势卖出净损失 <strong>{number(metrics.trend_net_20, 5)}</strong> 基点/股日</span>
      <span>20 日独立窗口 <strong>{number(trend_sales.count, 0)}</strong></span>
    </div>
  </section>;
}

const allocations = { equal: '等权', inverse_vol: '波动率倒数加权', rank: '按名次加权' };
const markets = { standard: '分档调仓', gradual: '渐进调仓', off: '关闭' };
const defenses = { standard: '标准减半', staged: '分阶段减仓', blended: '标准与分档取均值', off: '关闭' };
const rebalanceModes = { periodic: '定期调仓', staggered: '分批调仓', event: '事件调仓', hybrid: '混合调仓' };

function RebalanceRules({ strategy }: { strategy: NonNullable<Round['strategy']> }) {
  const { mode, rebalance, max_positions: limit, batches, review, trend_days: trend } = strategy;
  if (!mode) return null;
  return <div className="lab-meta">
    <strong>{rebalanceModes[mode]}</strong><span>最多 {limit} 只</span>
    {mode === 'periodic' && <span>每 {rebalance} 个交易日调仓</span>}
    {mode === 'event' && <span>每 {rebalance} 个交易日整组更新</span>}
    {(mode === 'staggered' || mode === 'hybrid') && batches && <span>
      {rebalance} 个交易日分 {batches} 批，每 {rebalance / batches} 个交易日轮换，每批 {limit / batches} 只
    </span>}
    {(mode === 'event' || mode === 'hybrid') && <>
      <span>每 {review} 个交易日做一次事件检查，定期调整日跳过</span>
      {trend === 0 ? <span>不按均线延长持有</span>
        : <span>收盘价不低于 {trend} 个交易日均线时可延长持有</span>}
    </>}
  </div>;
}

function PortfolioVersion({ round, rebalance }: { round: Round; rebalance: boolean }) {
  const strategy = round.strategy;
  const dimensions = round.node?.evaluation.dimensions;
  const title = rebalance ? '跨起点评分' : '六维诊断';
  return <>
    {rebalance && strategy && <RebalanceRules strategy={strategy} />}
    {strategy && <div className="lab-meta">
      {strategy.allocation && <span>资金分配 <strong>{allocations[strategy.allocation]}</strong></span>}
      {strategy.retain != null && <span>名次缓冲 <strong>{strategy.retain} 名</strong></span>}
      {strategy.market && <span>市场仓位 <strong>{markets[strategy.market]}</strong></span>}
      {strategy.defense && <span>回撤保护 <strong>{defenses[strategy.defense]}</strong></span>}
    </div>}
    {strategy?.exit_formula !== undefined && <p className="lab-copy">
      <strong>额外退出条件　</strong>{strategy.exit_formula ? <code>{strategy.exit_formula}</code> : '未设置'}
    </p>}
    {dimensions && <section className="capability-summary" aria-label={'组合' + title}>
      <strong>{title} · 满分 100 分</strong>
      <dl>{Object.entries(dimensions).map(([name, score]) =>
        <div key={name}><dt>{name}</dt><dd>{number(score)}</dd></div>)}</dl>
    </section>}
  </>;
}

export function Versions({ study }: { study: StudyRecord }) {
  const [version, setVersion] = useState('');
  const round = study.rounds.find(row => row.version === (version || study.selected)) ?? study.rounds.at(-1);
  if (!round) return <p className="muted-copy">尚未产出回测版本。</p>;
  return <>
    <div className="lab-line">
      <label>选择版本 <select value={round.version} onChange={e => setVersion(e.target.value)}>
        {study.rounds.map((r, i) => <option key={r.version} value={r.version}>
          第 {roundNumber(study, r.version, i)} 轮 · {shortId(r.version)} · {roundStatus(study, r)}
        </option>)}
      </select></label>
      <a className="lab-link" href={roundLink(study, round.version)}>查看训练回放 <ArrowUpRight size={14} /></a>
    </div>
    <p className="lab-copy"><strong>假设　</strong>{round.hypothesis}</p>
    {round.strategy?.formula
      ? <p className="lab-copy"><strong>公式　</strong><code>{round.strategy.formula}</code></p>
      : !study.portfolio_rebalance && <p className="lab-copy"><strong>改动　</strong>{round.changes}</p>}
    {study.track === 'portfolio' && !study.portfolio_rebalance && round.strategy && <p>每 {round.strategy.rebalance} 个交易日调仓 · 最多 {round.strategy.max_positions} 只 ·
      {round.strategy.overlay ? ' 叠加 States 87' : ' 独立选股'}</p>}
    {(study.portfolio_study || study.portfolio_rebalance) && round.node
      && <PortfolioVersion round={round} rebalance={!!study.portfolio_rebalance} />}
    {!!round.reasons.length && <p className="lab-warning">{round.reasons.join(' · ')}</p>}
    <CapabilitySummary profile={round.v2} />
    {study.portfolio_rebalance && <p className="muted-copy">下表和训练回放仅展示偏移 0 的账户。</p>}
    <Comparison metrics={round.metrics} baseline={round.baseline} />
  </>;
}
