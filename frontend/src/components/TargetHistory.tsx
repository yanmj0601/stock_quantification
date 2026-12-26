import { useState } from 'react';
import type { PointMark } from './TradeCandleChart';

const pct = (value: number) => (value * 100).toFixed(2) + '%';

function movement(previous: number, weight: number, side: string) {
  if (!weight) return previous < 0 ? '回补空头' : '清仓';
  if (weight < 0) return previous < 0 ? '调整空头' : '开空';
  if (previous <= 0) return '建仓';
  return side === 'buy' ? '加仓' : '减仓';
}

export function TargetHistory({ points }: { points: PointMark[] }) {
  const [showAll, setShowAll] = useState(false);
  let previous = 0;
  const changes = points.flatMap(point => {
    const weight = point.target_weight;
    if (point.forced || weight == null || !Number.isFinite(weight)) return [];
    const item = { ...point, previous, weight, action: movement(previous, weight, point.side) };
    if (point.kind === 'fill') previous = weight;
    return [item];
  }).reverse();
  if (!changes.length) return null;
  return <details className="target-history">
    <summary>目标仓位变动 · 末次模拟成交后目标 {pct(previous)} · {changes.length} 条记录</summary>
    <p className="muted-copy">相邻成交的目标权重供对照。持仓市值随价格变化。未成交触发和期末结算均不更新此处的目标。</p>
    <div className="table-wrap"><table className="lab-table">
      <thead><tr><th>日期</th><th>动作</th><th>上次目标</th><th>本次目标</th><th>价格</th><th>成交状态</th><th>原因</th></tr></thead>
      <tbody>{changes.slice(0, showAll ? undefined : 10).map((point, i) => <tr key={i}>
        <td>{point.session}</td><td>{point.action}</td><td>{pct(point.previous)}</td><td>{pct(point.weight)}</td>
        <td>{point.price.toFixed(2)}</td><td>{point.kind === 'trigger' ? '未成交' : '模拟成交'}</td>
        <td className="lab-copy">{point.reason}</td>
      </tr>)}</tbody>
    </table></div>
    {changes.length > 10 && <button className="small-button" onClick={() => setShowAll(!showAll)}>{showAll ? '只看最近 10 条' : '显示全部'}</button>}
  </details>;
}
