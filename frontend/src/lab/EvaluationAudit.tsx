import { useState } from 'react';
import { number, percent, roundLink, stamp, type Track } from './studies';
import { Table } from './Shared';

type Version = {
  id: string; study: string; version: string; reasons: string[]; annual: number; max_drawdown: number;
};
type Timing = Version & {
  v2: number | null; v3: number | null; rank: number | null; v2_rank: number | null;
  same_as: string | null; upside_capture: number | null; median_dd: number; net_20: number | null;
};
type Portfolio = Version & { excess: number; double_excess: number; worst_fold_excess: number };
type Alignment = { count: number; conflicts: number; comparable: number };
export type AuditRun = {
  id: string; rule_id: string; driver: string; at: string; start: string; end: string; stocks: number;
  plan: { rationale: string; weights: Record<string, number> }; previous: Alignment; admitted: Alignment;
  rows: Timing[]; portfolio: Portfolio[]; challengers: string[];
  sensitivity: Record<string, number>; joint_sensitivity: Record<string, number>;
};

const labels: Record<string, string> = {
  annual: '扣费年化', max_drawdown: '汇总回撤', median_dd: '单股回撤中位数', upside_capture: '整体上涨捕获',
  downside_avoidance: '下跌规避', entry_edge_20: '建仓表现', net_20: '卖出净损失', sizing_20: '加减仓贡献',
  paired_margin: '逐股净胜', p90_dd: '单股回撤 P90', weakest_period: '最弱分段',
  fee_drag: '双倍成本损耗', concentration: '贡献集中度',
};

function link(row: Version, track: Track) {
  return <a className="lab-link" href={roundLink({id: row.study, track}, row.version)}>{row.id}</a>;
}

const summary = (wins: Record<string, number>) =>
  Object.entries(wins).map(([id, count]) => id + ' ' + count + ' 次').join('，') || '暂无可比版本';

export default function EvaluationAudit({ runs }: { runs: AuditRun[] }) {
  const [selected, setSelected] = useState('');
  const run = runs.find(item => item.id === selected) ?? runs[0];
  if (!run) return null;
  const rows = [...run.rows].sort((a, b) => (a.rank ?? Infinity) - (b.rank ?? Infinity));
  const top = rows.find(r => r.rank === 1);
  const prior = rows.find(r => r.v2_rank === 1);
  return <section className="lab-section lab-audit">
    <div className="lab-line">
      <h2>评价体系研究员 <span className="badge watch">V3 候选</span></h2>
      <span className="lab-meta">仅训练重评 · V2 继续生效</span>
    </div>
    <div className="lab-meta">
      <span>单股 {rows.length} 条 · 组合 {run.portfolio.length} 条</span>
      <span>合格路径 <strong>{run.admitted.count}</strong> 条</span>
      <span>四项目标排序冲突 <strong>{run.previous.conflicts} → {run.admitted.conflicts}</strong> / {run.admitted.comparable} 对</span>
      {top && <span>候选首位 {link(top, 'timing')} · {number(top.v3)} 分</span>}
    </div>
    <details>
      <summary>查看审计记录、规则与全部版本</summary>
      <div className="lab-line">
        <label>报告记录
          <select value={run.id} onChange={e => setSelected(e.target.value)}>
            {runs.map(r => <option key={r.id} value={r.id}>
              {stamp(r.at)} · {r.driver === 'replay' ? '规则复验' : 'Codex 提案'} · {r.id.slice(0, 8)}
            </option>)}
          </select>
        </label>
        <span className="lab-meta">{run.start} 至 {run.end} · {run.stocks} 只训练股 · 规则 {run.rule_id}</span>
      </div>
      {run.driver === 'replay' && <p className="muted-copy">以下为冻结提案时的原始说明，其中样本数和统计仅对应设计批次。本次复验以表格和上方冲突统计为准。</p>}
      <p className="lab-copy">{run.plan.rationale}</p>
      <div className="lab-meta">{Object.entries(run.plan.weights).map(([k, weight]) =>
        <span key={k}>{labels[k] ?? k} <strong>{weight}%</strong></span>)}</div>
      <p className="muted-copy">在扣费年化、整体上涨捕获、汇总回撤和单股回撤中位数上，若一方均不差且至少一项更好，得分却更低，计为一次冲突。
        仅对原准入且数据完整的独立路径排名。分数变化不影响锁定和发布。</p>
      {prior && <p>四项占优于 V2 首位 {link(prior, 'timing')} 的版本为 {run.challengers.join('、') || '无'}。</p>}
      <Table key={run.id} size={8}
        headers={['单股版本', 'V2 → V3 名次', 'V2 分', 'V3 分', '扣费年化', '上涨捕获', '汇总回撤', '单股回撤中位', '卖出净损失 bp', '限制']}
        rows={rows.map(r => [link(r, 'timing'), (r.v2_rank ?? '—') + ' → ' + (r.rank ?? '—'),
          number(r.v2), <strong>{number(r.v3)}</strong>, percent(r.annual), percent(r.upside_capture),
          percent(r.max_drawdown), percent(r.median_dd), number(r.net_20, 3),
          <span className="lab-copy">{[r.same_as && '同路径 ' + r.same_as, ...r.reasons].filter(Boolean).join('、') || '—'}</span>])} />
      <p className="muted-copy">权重上下浮动 20% 后的首位次数仅反映排序敏感性。单项调整时为 {summary(run.sensitivity)}。
        全部同时调整时为 {summary(run.joint_sensitivity)}。</p>
      <h2>组合独立复核 · 不参与单股排名</h2>
      <Table key={'p'+run.id} headers={['组合版本', '扣费年化', '相对 SPY 年化超额', '双倍成本超额', '最弱分段超额', '最大回撤', '限制']}
        rows={run.portfolio.map(r => [link(r, 'portfolio'), percent(r.annual), percent(r.excess),
          percent(r.double_excess), percent(r.worst_fold_excess), percent(r.max_drawdown),
          <span className="lab-copy">{r.reasons.join('、') || '—'}</span>])} />
    </details>
  </section>;
}
