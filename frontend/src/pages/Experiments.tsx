import { useState } from 'react';
import { Download } from 'lucide-react';
import { FetchNotice } from '../components/FetchNotice';
import { useResult } from '../useResult';
import { pct } from './paperTypes';
import './Experiments.css';

type Summary = { id: string; seq: number; title: string; created_at: string; digest: string };
type Cell = string | number;
type Row = Record<string, Cell>;
type Observation = {session: string; equity: number; benchmark: number | null};
type Experiment = {
  id: string; topic_id: string; title: string; hypothesis: string; sample: string; command: string;
  limitations: string; next_step: string; bottleneck: string; report: string; revision: string;
  inputs: Record<string, string>; files: Record<string, string>; attachments: Record<string, string>;
  strategy_key: string | null; results: {metrics: Row; curve: Observation[]; sensitivity: Row[]; examples: Row[]};
};
type Publication = Summary & {experiment: Experiment};
const valueText = (v?: Cell) => typeof v === 'number' ? v.toLocaleString('zh-CN', { maximumFractionDigits: 8 }) : typeof v === 'string' ? v : '—';

export function performance(rows: Observation[]) {
  if (!rows.length) return [];
  let peak = rows[0].equity;
  return rows.map(row => {
    peak = Math.max(peak, row.equity);
    return { session: row.session, growth: row.equity / rows[0].equity - 1, drop: row.equity / peak - 1,
      baseline: row.benchmark != null && rows[0].benchmark != null ? row.benchmark / rows[0].benchmark - 1 : null };
  });
}

function Plot({ main, compare }: {main: Experiment; compare?: Experiment}) {
  const [mode, setMode] = useState<'growth' | 'drop'>('growth');
  const [chosen, setChosen] = useState<number>();
  const a = performance(main.results.curve);
  const b = performance(compare?.results.curve ?? []);
  if (a.length < 2) return <small>至少需要两个交易日才能绘图。</small>;
  const same = b.length === a.length && a.every((row, i) => b[i].session === row.session);
  const index = Math.min(chosen ?? a.length - 1, a.length - 1);
  const series = [{ label: '当前实验', values: a.map(p => p[mode]), color: 'var(--accent)' }];
  if (same) series.push({ label: '对照实验', values: b.map(p => p[mode]), color: '#a45318' });
  if (mode === 'growth' && a[0].baseline != null) {
    series.push({ label: '当前基准', values: a.map(p => p.baseline!), color: '#65778c' });
  }
  const values = series.flatMap(line => line.values);
  const low = Math.min(...values, 0);
  const high = Math.max(...values, 0);
  const x = (n: number) => 78 + n * 642 / (a.length - 1);
  const y = (v: number) => 16 + (high - v) * 157 / (high - low || 1);
  return <section className="exp-plot">
    <div className="exp-row"><div className="exp-modes">
      <button aria-pressed={mode === 'growth'} onClick={() => setMode('growth')}>累计收益</button>
      <button aria-pressed={mode === 'drop'} onClick={() => setMode('drop')}>回撤</button>
    </div><span>{a[index].session}</span>
      {series.map(s => <b key={s.label} style={{color:s.color}}>{s.label} {pct(s.values[index])}</b>)}
    </div>
    {compare && !same && <div className="exp-caution">观察日期不一致，图中仅展示当前实验。</div>}
    <div className="exp-scroll"><svg viewBox="0 0 740 204" role="img" aria-label={mode === 'growth' ? '累计收益曲线' : '回撤曲线'}
      onPointerMove={e => {
        const box = e.currentTarget.getBoundingClientRect();
        setChosen(Math.max(0, Math.round(((e.clientX - box.left) * 740 / box.width - 78) * (a.length - 1) / 642)));
      }}>
      {[...new Set([low, (low + high) / 2, high, 0])].filter(n => n === 0 || Math.abs(y(n) - y(0)) > 14)
        .map(n => <g key={n}><line x1={78} x2={720} y1={y(n)} y2={y(n)}
          stroke={n === 0 ? 'var(--border-strong)' : 'var(--border)'}/>
          <text x={68} y={y(n) + 4} textAnchor="end">{pct(n)}</text></g>)}
      <line x1={x(index)} x2={x(index)} y1={10} y2={180} stroke="var(--muted)" strokeDasharray="3 3"/>
      {series.slice().reverse().map(s => <g key={s.label}>
        <polyline fill="none" points={s.values.map((v, i) => `${x(i)},${y(v)}`).join(' ')} strokeWidth={2} stroke={s.color}/>
        <circle cx={x(index)} cy={y(s.values[index])} r={3.5} fill={s.color}/>
      </g>)}
      <text x={78} y={199}>{a[0].session}</text><text x={720} textAnchor="end" y={199}>{a.at(-1)!.session}</text>
    </svg></div>
    <input type="range" min={0} max={a.length - 1} value={index} aria-label="选取观测日"
      onChange={e => setChosen(Number(e.target.value))}/>
  </section>;
}

function Sheet({ title, rows }: { title: string; rows: Row[] }) {
  const [count, setCount] = useState(10);
  if (!rows.length) return null;
  const columns = [...new Set(rows.flatMap(r => Object.keys(r)))];
  return <details className="exp-fold"><summary>{title} · {rows.length} 条</summary>
    <div className="exp-scroll"><table><thead><tr>{columns.map(k => <th key={k}>{k}</th>)}</tr></thead>
      <tbody>{rows.slice(0, count).map((r, i) => <tr key={i}>
        {columns.map(k => <td key={k}>{valueText(r[k])}</td>)}</tr>)}</tbody></table></div>
    {count < rows.length && <button className="small-button" onClick={() => setCount(count + 30)}>显示更多</button>}
  </details>;
}

function download(name: string, content: string) {
  const url = URL.createObjectURL(new Blob([content], {type: 'text/plain;charset=utf-8'}));
  const link = document.createElement('a');
  link.href = url;
  link.download = name.endsWith('.txt') ? name : name + '.txt';
  link.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

function numbers(exp: Experiment) {
  const curve = performance(exp.results.curve);
  if (!curve.length) return [];
  return [pct(curve.at(-1)!.growth), pct(Math.min(...curve.map(d => d.drop))), curve.length];
}

export function Findings({ publication, comparison }: { publication: Publication; comparison?: Publication }) {
  const a = publication.experiment;
  const b = comparison?.experiment;
  const stats = numbers(a);
  const paired = b ? numbers(b) : [];
  const keys = [...new Set([...Object.keys(a.results.metrics), ...Object.keys(b?.results.metrics ?? {})])];
  const different = b && (a.sample !== b.sample || JSON.stringify(a.inputs) !== JSON.stringify(b.inputs));
  return <div className="exp-findings">
    <div><strong>研究假设</strong><p>{a.hypothesis}</p><small>样本　{a.sample}</small></div>
    {different && <div className="exp-caution">样本说明或输入摘要不同，请先核对可比性。对照样本为 {b.sample}。</div>}
    {(keys.length > 0 || stats.length > 0 || paired.length > 0) && <div className="exp-scroll">
      <table><thead><tr><th>指标</th><th>{a.title}</th>{b && <th>{b.title}</th>}</tr></thead>
        <tbody>{(stats.length > 0 || paired.length > 0) && ['区间收益', '最大回撤', '观测日数'].map((name, i) =>
          <tr key={name}><td>{name}</td><td>{stats[i] ?? '—'}</td>{b && <td>{paired[i] ?? '—'}</td>}</tr>)}
        {keys.map(k => <tr key={k}><td>{k}</td><td>{valueText(a.results.metrics[k])}</td>
          {b && <td>{valueText(b.results.metrics[k])}</td>}</tr>)}</tbody>
      </table></div>}
    {stats.length > 0 && <Plot main={a} compare={b}/>}
    {a.bottleneck && <div><strong>当前瓶颈</strong><p>{a.bottleneck}</p></div>}
    {a.next_step && <div><strong>下一步</strong><p>{a.next_step}</p></div>}
    {a.limitations && <div className="exp-caution">局限　{a.limitations}</div>}
    <Sheet title="参数敏感性" rows={a.results.sensitivity}/>
    <Sheet title="典型交易与案例" rows={a.results.examples}/>
    <details className="exp-fold"><summary>实验报告与附件</summary>
      <p>{a.report}</p><div className="exp-row">
        <button className="small-button" onClick={() => download(a.id + '.md', a.report)}><Download size={13}/>报告</button>
        {Object.entries(a.attachments).map(([name, text]) =>
          <button className="small-button" key={name} onClick={() => download(name, text)}><Download size={13}/>{name}</button>)}
      </div></details>
    <details className="exp-fold"><summary>复现信息 · {a.id}</summary>
      <p>发布于 {new Date(publication.created_at).toLocaleString('zh-CN')} · 记录 #{publication.seq}</p>
      {a.strategy_key && <p>策略 {a.strategy_key}</p>}<p>命令</p><code>{a.command}</code>
      <p>Git 版本　{a.revision}</p><p>结果摘要　{publication.digest}</p>
      {Object.entries({...a.inputs, ...a.files}).map(([name, sha]) => <p key={name}>{name}　<code>{sha}</code></p>)}
      <button className="small-button" onClick={() => download(a.id + '.json', JSON.stringify(publication, null, 2))}>
        <Download size={13}/>导出完整实验记录</button>
    </details>
  </div>;
}

export default function Experiments({ topic, revision }: { topic: string; revision: number }) {
  const path = '/api/research-topics/' + encodeURIComponent(topic) + '/experiments';
  const list = useResult<Summary[]>(path, false, 0, undefined, revision);
  const [open, setOpen] = useState(true);
  const [primary, setPrimary] = useState('');
  const [other, setOther] = useState('');
  const selected = primary || list.data?.[0]?.id;
  const current = useResult<Publication>(selected ? path + '/' + selected : undefined);
  const comparison = useResult<Publication>(other ? path + '/' + other : undefined);
  return <section className="exp-panel" aria-label="实验结果">
    <div className="exp-header"><h3>实验结果 <small>{list.data?.length ?? '—'} 份</small></h3>
      <button className="small-button" aria-expanded={open} onClick={() => setOpen(!open)}>
        {open ? '收起实验' : '展开实验'}</button>
    </div>
    <FetchNotice {...list}/>
    {list.data && list.data.length > 0 && <div className="exp-body" hidden={!open}>
      <div className="exp-selects">
        <label>当前实验<select value={selected} onChange={e => {
          setPrimary(e.target.value); if (other === e.target.value) setOther('');
        }}>{list.data.map(s => <option value={s.id} key={s.id}>#{s.seq}　{s.title}</option>)}</select></label>
        <label>对照实验<select value={other} onChange={e => {setPrimary(selected!); setOther(e.target.value);}}>
          <option value="">不对比</option>{list.data.filter(s => s.id !== selected).map(s =>
            <option value={s.id} key={s.id}>#{s.seq}　{s.title}</option>)}</select></label>
      </div>
      <FetchNotice {...current}/><FetchNotice {...comparison}/>
      {current.data && <Findings key={current.data.id} publication={current.data} comparison={comparison.data}/>}
    </div>}
  </section>;
}
