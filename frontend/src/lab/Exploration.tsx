import { useState } from 'react';
import { Table } from './Shared';
import { number, percent, researchLink, roundLink, type Metrics } from './studies';

type Candidate = { n: number; version: string; score: number | null; metrics: Metrics };
type Branch = Candidate & {
  hypothesis: string; qualified: boolean; reasons: string[]; cell: string; parents: number[];
  mode: string; reason: string; delta: Metrics; improved: boolean; unique: boolean;
  similarity: number; nearest: number; gain: number | null; credit: number;
};
type Group = 'A' | 'B' | 'C';
export type Exploration = {
  experiment: string; source: string; group: Group; seed: Candidate & { cell: string; qualified: boolean };
  calls: {seconds: number; valid: boolean}[]; nodes: Branch[]; elites: number[];
};
export type GroupSummary = {
  id: string; experiment: string; group: Group; budget: number; used: number; completed: number;
  calls: number; seconds: number; winner: Candidate | null; seed: Candidate; passed: number;
  new_behaviors: number; near: number; first_gain: number | null; improved: number;
};

const groups = { A: '串行迭代', B: '固定多分支', C: '自适应多分支' };
const label = (i: number) => i ? 'R' + i : '起点';
const delta = (v: number | null) => v == null ? '—' : (v > 0 ? '+' : '') + number(v * 100, 3);
const jump = (id: string, r: Candidate) => roundLink({ id, track: 'timing' }, r.version);

export function Comparison({ entries }: { entries: GroupSummary[] }) {
  const [selection, setSelection] = useState('');
  const ids = [...new Set(entries.map(r => r.experiment))];
  const current = ids.includes(selection) ? selection : ids[0];
  const rows = entries.filter(r => r.experiment === current).sort((a, b) => a.group.localeCompare(b.group));
  if (!rows.length) return null;
  const seed = rows[0].seed;
  return <section className="lab-section">
    <div className="lab-line">
      <h2>L3+ · 单股探索对照</h2>
      {ids.length > 1 && <select aria-label="切换探索批次" value={current} onChange={e => setSelection(e.target.value)}>
        {ids.map(value => <option key={value} value={value}>{value.slice(0, 12)}</option>)}
      </select>}
      <span className="lab-meta">每组 {rows[0].budget} 次研究机会 · V2 选优</span>
    </div>
    <Table headers={['研究组', '完成 / 预算', 'Codex 调用', 'V2 合格', '新买卖点组合', '近似重复', '专项改善', 'V2 锁定', '扣费年化', '上涨捕获', '汇总回撤', '单股回撤中位']}
      rows={rows.map(r => [
        <a className="lab-link" href={researchLink(r.id)}>{r.group} · {groups[r.group]}</a>,
        (r.completed ?? r.used) + ' / ' + r.budget, r.calls, r.passed, r.new_behaviors, r.near,
        <span title={r.first_gain ? '首次在 R' + r.first_gain : '尚无改善'}>{r.improved}</span>,
        r.winner ? <a className="lab-link" href={jump(r.id, r.winner)}>{label(r.winner.n)} · {number(r.winner.score)}</a> : '—',
        percent(r.winner?.metrics.annual), percent(r.winner?.metrics.upside_capture),
        percent(r.winner?.metrics.max_drawdown), percent(r.winner?.metrics.median_dd),
      ])} />
    <p className="muted-copy">专项改善要求通过 V2 且相对共同起点的上涨捕获高于 {percent(seed.metrics.upside_capture)}，
      年化不低于 {percent(seed.metrics.annual)}，汇总及单股回撤中位数不高于 {percent(seed.metrics.max_drawdown)} 和 {percent(seed.metrics.median_dd)}。
      比较采用未舍入值。建仓与清仓时点和任一已有版本重合至少 98% 计为近似重复。点击组名查看研究过程。</p>
  </section>;
}

export function Evolution({ id, data }: {id: string; data: Exploration}) {
  const [selected, setSelected] = useState<number | null>(null);
  const { seed, nodes, calls } = data;
  const all = [seed, ...nodes];
  const current = nodes.find(r => r.n === selected) ?? nodes.at(-1);
  const actions = [...new Set(nodes.map(r => r.mode))];
  return <section className="lab-section">
    <div className="lab-line">
      <h2>研究进化 · {data.group} 组 {groups[data.group]}</h2>
      <div className="lab-meta">单股择时研究员 · {calls.length} 次 Codex 调用 · {calls.filter(c => !c.valid).length} 次未进入回测</div>
    </div>
    <div className="lab-meta">
      <a className="lab-link" href={jump(data.source, seed)}>共同起点 · {number(seed.score)} 分</a>
      {actions.map(action => {
        const trials = nodes.filter(r => r.mode === action);
        return <span key={action}>{action} {trials.length} 轮 · {trials.filter(x => x.qualified).length} 合格</span>;
      })}
    </div>
    {current && <>
      <div className="experiment-branches" aria-label="选择研究分支">
        {nodes.map(r => <button key={r.version} type="button" aria-pressed={current.n === r.n}
          onClick={() => setSelected(r.n)}>
          <small>{r.parents.map(label).join(' + ')} →</small>
          <strong>{label(r.n)} · {r.mode}</strong>
          <span>{r.improved ? '专项改善' : r.qualified ? 'V2 合格' : '未过线'}</span>
        </button>)}
      </div>
      <div className="lab-diff">
        <div className="lab-line">
          <strong>{current.parents.map(label).join(' + ')} → {label(current.n)} · {current.cell}</strong>
          <a className="lab-link" href={jump(id, current)}>查看成交和公式</a>
        </div>
        <p>{current.hypothesis}</p>
        <p className="lab-meta">{current.reason} · 与{label(current.nearest)}买卖点重合 {percent(current.similarity)}
          {!current.unique && ' · 账户路径重复'} · 调度反馈 {number(current.credit, 3)}</p>
        <p>相对首个父版本，年化 {delta(current.delta.annual)}、上涨捕获 {delta(current.delta.upside_capture)}、
          汇总回撤 {delta(current.delta.max_drawdown)} 个百分点。{current.reasons.join('、')}</p>
      </div>
    </>}
    <details>
      <summary>策略种群与研究经验 · {data.elites.length} 个行为分组</summary>
      <p className="muted-copy">按实际仓位和每股清仓频率分组，优先保留 V2 合格版本。未过线的代表只供研究。调度反馈不计入 V2 分数。</p>
      <div className="lab-meta">{data.elites.map(i => {
        const r = all[i];
        return <a key={i} className="lab-link" href={jump(i ? id : data.source, r)}>
          {r.cell} · {label(i)} · {r.qualified ? number(r.score) : '仅诊断'}
        </a>;
      })}</div>
      <Table headers={['版本', '父版本', '动作', 'V2 分', '上涨捕获', '回撤中位数', '买卖点重合', '研究假设', '限制']}
        rows={nodes.map(r => [<a className="lab-link" href={jump(id, r)}>{label(r.n)}</a>,
          r.parents.map(label).join(' + '), r.mode, number(r.score), percent(r.metrics.upside_capture),
          percent(r.metrics.median_dd), percent(r.similarity), <span className="lab-copy">{r.hypothesis}</span>,
          <span className="lab-copy">{r.reasons.join('、') || '—'}</span>])} />
    </details>
  </section>;
}
