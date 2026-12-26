import { useMemo, useState } from 'react';
import { number, percent, type Sample } from './studies';

const options = { equity: '净值', exposure: '持仓比例', drawdown: '回撤' };
const series = { equity: '策略', spy: 'SPY', qqq: 'QQQ', exposure: '持仓比例', drawdown: '回撤' };
type Axis = keyof typeof options;
type Line = keyof typeof series;
const colors = { equity: 'var(--accent)', spy: 'var(--warn)', qqq: 'var(--ok)', exposure: 'var(--accent)', drawdown: 'var(--danger)' };

function paths(curve: Sample[], axis: Axis) {
  const keys: Line[] = axis === 'equity' ? ['equity', 'spy', 'qqq'] : [axis];
  const lines = keys.filter(k => curve.some(row => Number.isFinite(row[k])));
  let min = Infinity, max = -Infinity;
  for (const sample of curve) for (const key of lines) {
    const v = sample[key];
    if (v != null && Number.isFinite(v)) { min = Math.min(v, min); max = Math.max(v, max); }
  }
  if (axis !== 'equity') {
    min = 0; max = Math.max(max, axis === 'exposure' ? 1 : .01);
  } else if (max === min) {
    min -= .01; max += .01;
  }
  const x = (index: number) => index * 1000 / Math.max(1, curve.length - 1);
  const y = (v: number) => 5 + (max - v) * 190 / (max - min);
  const entries = lines.map(key => {
    let start = true;
    const d = curve.map((sample, i) => {
      const value = sample[key];
      if (value == null || !Number.isFinite(value)) { start = true; return ''; }
      const path = (start ? 'M' : 'L') + x(i).toFixed(1) + ' ' + y(value).toFixed(1);
      start = false;
      return path;
    }).join(' ');
    return { key, d };
  });
  return { entries, max, min, x };
}

export default function Curve({ curve, account = false }: { curve: Sample[]; account?: boolean }) {
  const [axis, setAxis] = useState<Axis>('equity');
  const [position, setPosition] = useState<number>();
  const { entries, min, max, x } = useMemo(() => paths(curve, axis), [curve, axis]);
  if (!curve.length || !entries.length) return <p className="muted-copy">暂无可绘制的回放记录。</p>;
  const index = Math.min(position ?? curve.length - 1, curve.length - 1);
  const row = curve[index];
  const format = (value?: number | null) => axis === 'equity' ? number(value, account ? 2 : 4) : percent(value);
  return <div className="lab-curve">
    <div className="lab-line">
      <div className="action-row">
        {Object.entries(options).map(([key, label]) =>
          <button key={key} type="button" className="small-button" aria-pressed={key === axis}
            onClick={() => setAxis(key as Axis)}>{account && key === 'equity' ? '账户净值' : label}</button>)}
      </div>
      <div className="lab-meta">
        <strong>{row.session}</strong>
        {entries.map(({ key }) => <span key={key} style={{ color: colors[key] }}>{series[key]} {format(row[key])}</span>)}
        {row.close !== undefined && <span>收盘 {number(row.close)}</span>}
        {row.cash !== undefined && <span>现金 {number(row.cash)}</span>}
      </div>
    </div>
    <div className="lab-plot">
      <div className="lab-scale">{[max, (min + max) / 2, min].map((v, i) => <span key={i}>{format(v)}</span>)}</div>
      <svg viewBox="0 0 1000 200" preserveAspectRatio="none" role="img"
        aria-label={`${options[axis]}变化，${curve[0].session} 至 ${curve.at(-1)?.session}`}
        onPointerMove={event => {
          const box = event.currentTarget.getBoundingClientRect();
          const fraction = Math.max(0, Math.min(1, (event.clientX - box.left) / box.width));
          setPosition(Math.round(fraction * (curve.length - 1)));
        }}>
        {[5, 100, 195].map(y => <path key={y} d={`M0 ${y} H1000`} stroke="var(--border)" />)}
        {entries.map(({ key, d }) => <path key={key} d={d} fill="none" stroke={colors[key]}
          vectorEffect="non-scaling-stroke" strokeWidth={key === axis ? 1.8 : 1.2} />)}
        <path d={`M${x(index)} 0 V200`} stroke="var(--muted)" strokeDasharray="4 3" vectorEffect="non-scaling-stroke" />
      </svg>
      <input type="range" aria-label="回放交易日" aria-valuetext={row.session} min={0} max={curve.length - 1}
        value={index} onChange={e => setPosition(Number(e.target.value))} />
      <div className="lab-line"><span>{curve[0].session}</span><span>{curve.at(-1)?.session}</span></div>
    </div>
  </div>;
}
