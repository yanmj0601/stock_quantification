import { useState } from 'react';
import { num, pct, type Candle, type Report } from './paperTypes';

export function ReturnChart({ report, select }: {report: Report; select: (session: string) => void}) {
  const { curve, account } = report;
  const [hover, setHover] = useState<number>();
  if (curve.length < 2) return <p>累计两个交易日后可查看收益曲线。</p>;
  const index = Math.min(hover ?? curve.length - 1, curve.length - 1);
  const returns = curve.map(p => p.equity / account.capital - 1);
  const benchmark = curve.map(p => p.benchmark - 1);
  const low = Math.min(-0.001, ...returns, ...benchmark);
  const high = Math.max(0.001, ...returns, ...benchmark);
  const x = (i: number) => 72 + 764 * i / (curve.length - 1);
  const y = (n: number) => 16 + 172 * (high - n) / (high - low);
  return <div className="paper-chart">
    <div className="paper-line"><b>{curve[index].session}</b><span className="paper-blue">策略 {pct(returns[index])}</span>
      <span>基准 {account.benchmark} {pct(benchmark[index])}</span><span>净值 {num(1 + returns[index], 4)}</span>
      <button className="small-button" onClick={() => select(curve[index].session)}>查看当日</button></div>
    <svg viewBox="0 0 860 218" role="img" aria-label="策略与基准累计收益对比"
      onPointerMove={e => {
        const rect = e.currentTarget.getBoundingClientRect();
        setHover(Math.max(0, Math.round(((e.clientX - rect.left) / rect.width * 860 - 72) / 764 * (curve.length - 1))));
      }}>
      {[high, (high + low) / 2, low].map(n => <g key={n}>
        <line x1={72} x2={836} y1={y(n)} y2={y(n)} stroke="var(--border)"/>
        <text x={65} y={y(n) + 4} textAnchor="end">{pct(n)}</text>
      </g>)}
      <line x1={72} x2={836} y1={y(0)} y2={y(0)} stroke="var(--border-strong)" strokeDasharray="4 4"/>
      {[benchmark, returns].map((values, j) => <polyline key={j} fill="none" strokeWidth={2}
        stroke={j ? 'var(--accent)' : '#8895a6'} points={values.map((v, i) => `${x(i)},${y(v)}`).join(' ')}/>)}
      <path d={`M${x(index)} 12v180`} stroke="var(--muted)" strokeDasharray="3 3"/>
      <circle cx={x(index)} cy={y(returns[index])} r={4} fill="var(--accent)"/>
      <text x={72} y={211}>{curve[0].session}</text>
      <text x={836} y={211} textAnchor="end">{curve.at(-1)!.session}</text>
    </svg>
    <input aria-label="收益曲线日期" type="range" min={0} max={curve.length - 1} value={index}
      onChange={e => setHover(Number(e.target.value))}/>
  </div>;
}

export function TradeChart({ report, symbol }: { report: Report; symbol: string }) {
  const [end, setEnd] = useState(0);
  const [hover, setHover] = useState<Candle>();
  const rows = report.candles.slice(Math.max(0, (end || report.candles.length) - 60), end || undefined);
  if (!rows.length) return null;
  const low = Math.min(...rows.map(b => b.low));
  const high = Math.max(...rows.map(b => b.high));
  const y = (n: number) => 30 + 148 * (high - n) / (high - low || 1);
  const dx = 768 / Math.max(rows.length, 3);
  const width = Math.min(18, dx * 0.65);
  const trades = new Map(report.fills.filter(f => f.symbol === symbol).map(f => [f.session, f]));
  const bar = hover ?? rows.at(-1)!;
  const trade = trades.get(bar.session);
  return <div className="paper-chart">
    <div className="paper-line"><b>{symbol} · {bar.session}</b>
      <span>开 {num(bar.open)}　高 {num(bar.high)}　低 {num(bar.low)}　收 {num(bar.close)}</span>
      <button className="small-button" disabled={(end || report.candles.length) <= 60}
        onClick={() => {setEnd((end || report.candles.length) - 60); setHover(undefined);}}>前 60 日</button>
      <button className="small-button" disabled={!end}
        onClick={() => {setEnd(end + 60 >= report.candles.length ? 0 : end + 60); setHover(undefined);}}>后 60 日</button>
    </div>
    <svg viewBox="0 0 860 218" role="img" aria-label={symbol + ' 日 K 线和买卖点'}>
      <text x={4} y={34}>{num(high)}</text><text x={4} y={180}>{num(low)}</text>
      {rows.map((b, i) => {
        const x = 68 + dx * (i + 0.5);
        const color = b.close >= b.open ? 'var(--ok)' : 'var(--danger)';
        const fill = trades.get(b.session);
        return <g key={b.session} onPointerEnter={() => setHover(b)} onClick={() => setHover(b)}>
          <rect x={x - dx / 2} y={0} width={dx} height={202} fill={b === bar ? '#f1f6fc' : 'transparent'}/>
          <path d={`M${x} ${y(b.high)}V${y(b.low)}`} stroke={color}/>
          <rect x={x - width / 2} y={y(Math.max(b.open, b.close))} width={width}
            height={Math.max(1, Math.abs(y(b.open) - y(b.close)))} fill={color}/>
          {fill && <text x={x} y={fill.side === 'buy' ? y(b.low) + 15 : y(b.high) - 7} textAnchor="middle">
            {fill.side === 'buy' ? '买' : '卖'}</text>}
        </g>;
      })}
      <text x={68} y={215}>{rows[0].session}</text><text x={836} y={215} textAnchor="end">{rows.at(-1)!.session}</text>
    </svg>
    <small>{trade ? `${trade.side === 'buy' ? '买入' : '卖出'} ${trade.quantity} 股 · ${trade.reason}` : '选择有买卖标记的交易日可查看决策原因。'}</small>
  </div>;
}
