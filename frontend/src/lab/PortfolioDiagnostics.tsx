import { ArrowUpRight } from 'lucide-react';
import { Table } from './Shared';
import { number, percent, roundLink, roundStatus, type StudyRecord } from './studies';
import './portfolio-diagnostics.css';

const groups = { A: '串行迭代', B: '固定多分支', C: '自适应多分支' };
const styles = { growth: '进攻', balanced: '均衡', defensive: '稳健' };
const portfolioColumns = ['净年化', '最大回撤', '双倍成本年化', '同条件选股增量'];
const rebalanceColumns = ['年化均值', '最低年化', '最差回撤', '回撤 ≤ 30%', '双倍成本胜 SPY'];

function points(value?: number) {
  return value != null && Number.isFinite(value) ? (value > 0 ? '+' : '') + number(value * 100) + ' 个百分点' : '—';
}

function count(value?: number) {
  return Number.isFinite(value) ? value + ' / 20' : '—';
}

export default function PortfolioDiagnostics({ study }: { study: StudyRecord }) {
  const rebalance = study.portfolio_rebalance;
  const data = rebalance ?? study.portfolio_study;
  if (!data) return null;
  const columns = rebalance ? rebalanceColumns : portfolioColumns;
  const rounds = study.rounds.flatMap(row => row.node ? [{ ...row, node: row.node }] : []);
  return <section className="lab-section portfolio-diagnostics">
    <div className="lab-line">
      {study.portfolio_study
        ? <h2>组合诊断 · {study.portfolio_study.group} 组 {groups[study.portfolio_study.group]}</h2>
        : <h2>调仓诊断 · 20 个起点</h2>}
      <span className="badge watch">固定池仅供诊断，不可晋级</span>
    </div>
    {rebalance && <p className="muted-copy">各轮统计覆盖 20 个调仓起点，训练回放仅展示偏移 0 的账户。</p>}
    {rebalance?.controls && <div className="lab-meta">
      {(['A5', 'A6'] as const).map(name => {
        const control = rebalance.controls?.[name]?.evaluation.summary;
        return control && <span key={name}>
          <strong>对照 {name}</strong>　年化均值 {percent(control.mean_annual)} · 最差回撤 {percent(control.worst_drawdown)} · 回撤合规 {count(control.within_limit)}
        </span>;
      })}
    </div>}
    <div className="lab-meta">
      <strong>风格代表</strong>
      {(['growth', 'balanced', 'defensive'] as const).map(style => {
        const row = rounds.find(r => r.node.n === data.champions[style]);
        return <span key={style}>{styles[style]}　{row
          ? <a className="lab-link" href={roundLink(study, row.version)}>
            R{row.node.n} · {number(row.node.evaluation.scores[style])} 分
          </a>
          : '暂无代表'}</span>;
      })}
    </div>
    <Table size={6} headers={['轮次', '研究假设', ...columns]} empty="等待第一轮组合回放。"
      rows={rounds.reverse().map(row => {
        const { n, mode, style, metrics, evaluation, unique } = row.node;
        const summary = evaluation.summary;
        const checks = rebalance && [
          evaluation.improved != null && (evaluation.improved ? '较 A6 专项改善通过' : '较 A6 专项改善未通过'),
          evaluation.challenge != null && (evaluation.challenge ? '挑战 A5 通过' : '挑战 A5 未通过'),
        ].filter(Boolean).join(' · ');
        const values = rebalance
          ? [percent(summary?.mean_annual), percent(summary?.worst_annual), percent(summary?.worst_drawdown),
            count(summary?.within_limit), count(summary?.double_wins)]
          : [percent(metrics.annual), percent(metrics.max_drawdown),
            percent(evaluation.annual_double), points(evaluation.selection_edge)];
        return [
          <><a className="lab-link" href={roundLink(study, row.version)}>
            R{n} 回放 <ArrowUpRight size={13} aria-hidden="true" />
          </a><small>{mode} · {styles[style]}</small></>,
          <div className="lab-copy">{row.hypothesis}
            <small>{[roundStatus(study, row), ...evaluation.reasons,
              unique === false && '账户路径重复'].filter(Boolean).join(' · ')}</small>
            {checks && <small>{checks}</small>}
          </div>,
          ...values.map((value, i) => <><small className="metric-label">{columns[i]}</small>{value}</>),
        ];
      })} />
  </section>;
}
