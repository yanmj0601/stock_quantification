import { useMemo, useState } from 'react';

export type Candle = [string, number, number, number, number];
export type PointMark = { session: string; price: number; side: 'buy' | 'sell'; kind: 'trigger' | 'fill'; reason: string; signalSession?: string | null; forced?: boolean; target_weight?: number };
function pointLabel(p: PointMark) {
  if (p.forced) return '区间结算';
  return (p.side === 'buy' ? '买入' : '卖出') + (p.kind === 'trigger' ? '信号' : '模拟成交');
}
function weeklyCandles(daily: Candle[]) {
  const bars: Candle[] = [];
  const sessions = new Map<string, number>();
  let previousWeek = '';
  for (const [day, open, high, low, close] of daily) {
    const monday = new Date(day + 'T00:00:00Z');
    monday.setUTCDate(monday.getUTCDate() - (monday.getUTCDay() + 6) % 7);
    const week = monday.toISOString().slice(0, 10);
    if (week !== previousWeek) {
      bars.push([day, open, high, low, close]);
      previousWeek = week;
    } else {
      const bar = bars[bars.length - 1];
      bar[0] = day;
      bar[2] = Math.max(bar[2], high);
      bar[3] = Math.min(bar[3], low);
      bar[4] = close;
    }
    sessions.set(day, bars.length - 1);
  }
  return { bars, sessions };
}
const { format: money } = new Intl.NumberFormat('zh-CN', { maximumFractionDigits: 2, minimumFractionDigits: 2 });

type ChartProps = {
  symbol: string; candles: Candle[]; points: PointMark[];
  closes?: { session: string; close?: number | null }[];
};

export default function TradeCandleChart({ symbol, candles, points, closes }: ChartProps) {
  const [period, setPeriod] = useState<'day' | 'week'>('day');
  const [range, setRange] = useState<number | "all">(250);
  const [offset, setOffset] = useState(0);
  const [showSettlements, setShowSettlements] = useState(false);
  const [focus, setFocus] = useState<PointMark | null>(null);
  const line = !candles.length && !!closes;
  const { bars, sessions } = useMemo(() => {
    // 只存收盘价的归档用折线，价位上下界都取该收盘，不展示推测的开高低。
    const daily = line ? closes!.flatMap<Candle>(({ session, close }) =>
      close == null ? [] : [[session, close, close, close, close]]) : candles;
    return period === 'week' ? weeklyCandles(daily) : {
      bars: daily, sessions: new Map(daily.map(([day], index) => [day, index])),
    };
  }, [candles, period, line, closes]);
  const count = range === "all" ? bars.length : range;
  const end = Math.max(Math.min(count, bars.length), bars.length - offset);
  const start = Math.max(0, end - count);
  const visible = bars.slice(start, end);
  const visibleMarks = points.filter(mark => {
    if (mark.forced && !showSettlements) return false;
    const index = sessions.get(mark.session);
    return index !== undefined && index >= start && index < end;
  });
  const latest = points.reduce<PointMark | undefined>((last, point) => {
    if (point.forced || !sessions.has(point.session)) return last;
    return !last || point.session >= last.session ? point : last;
  }, undefined);
  function locateLatest(point: PointMark) {
    const index = sessions.get(point.session);
    if (index === undefined) return;
    // 保留成交日之后的少量走势，靠近边界时仍尽量展示完整窗口。
    const right = Math.min(bars.length, Math.max(count, index + 1 + Math.floor(count / 5)));
    setOffset(bars.length - right);
    setFocus(point);
  }
  if (!visible.length) return <p className="muted-copy">没有可绘制的日线。</p>;
  const min = Math.min(...visible.map(c => c[3]), ...visibleMarks.map(m => m.price));
  const max = Math.max(...visible.map(c => c[2]), ...visibleMarks.map(m => m.price));
  const pad = (max - min || max * .03 || 1) * .17;
  const lo = min - pad, hi = max + pad;
  const x = (index: number) => 33 + (index + .5) * 805 / visible.length;
  const y = (price: number) => 26 + (hi - price) * 253 / (hi - lo);
  const width = Math.min(11, 480 / visible.length);
  function page(offset: number) {
    setOffset(Math.min(Math.max(0, bars.length - count), Math.max(0, bars.length - end - offset)));
    setFocus(null);
  }
  return <div className="trade-chart">
    <div className="trade-chart-tools">
      <strong>{symbol}</strong>
      <label>周期 <select value={period} onChange={event => {
        setPeriod(event.target.value === 'week' ? 'week' : 'day');
        setOffset(0);
        setFocus(null);
      }}><option value="day">日线</option><option value="week">周线</option></select></label>
      <label>显示根数 <select value={range} onChange={event => {
        setRange(event.target.value === "all" ? "all" : Number(event.target.value));
        setOffset(0);
        setFocus(null);
      }}>{[50, 100, 250, 500].map(size => <option key={size} value={size}>{size}</option>)}<option value="all">全部</option></select></label>
      <span>B 买入 · S 卖出{points.some(p => p.kind === 'trigger') && ' · 虚线为未成交触发'}</span>
      {latest && <button type="button" className="small-button" onClick={() => locateLatest(latest)}>定位最近买卖点</button>}
      {points.some(p => p.forced) && <label><input type="checkbox" checked={showSettlements}
        onChange={event => { setShowSettlements(event.target.checked); setFocus(null); }} /> 显示结算 C</label>}
      <div><button type="button" className="small-button" disabled={!start} onClick={() => page(-count)}>较早</button>
        <button type="button" className="small-button" disabled={end === bars.length} onClick={() => page(count)}>较晚</button></div>
    </div>
    {!visibleMarks.some(mark => !mark.forced) &&
      <p className="muted-copy">{latest ? '当前区间没有买卖点，可定位到最近一次买卖记录。' : '这段历史中暂无买卖点。'}</p>}
    <div className="trade-chart-scroll">
      <svg viewBox="0 0 918 318" role="group" aria-label={`${symbol} ${period === 'week' ? '周' : '日'} ${line ? '收盘价' : 'K 线'}与买卖点`}>
        {[0, 1, 2, 3, 4].map(t => {
          const price = lo + (hi - lo) * t / 4;
          return <g key={t}><line x1="32" x2="838" y1={y(price)} y2={y(price)} stroke="#cbd5e1" strokeDasharray="3 5" />
            <text x="850" y={y(price) + 4} fill="#64748b" fontSize="12">{money(price)}</text></g>;
        })}
        {line ? <polyline fill="none" stroke="#2463d4" strokeWidth="1.5"
          points={visible.map((row, i) => x(i) + ',' + y(row[4])).join(' ')} /> : visible.map(([day, open, high, low, close], index) => {
          const color = close >= open ? '#df5b5b' : '#268572', at = x(index);
          return <g key={day}><title>{`${day} 开 ${money(open)} 高 ${money(high)} 低 ${money(low)} 收 ${money(close)}`}</title>
            <line x1={at} x2={at} y1={y(high)} y2={y(low)} stroke={color} />
            <rect x={at - width / 2} y={Math.min(y(open), y(close))} width={width} height={Math.max(1.5, Math.abs(y(open) - y(close)))} fill={color} />
          </g>;
        })}
        {visibleMarks.map((m, index) => {
          const isBuy = m.side === 'buy', color = m.forced ? '#526277' : isBuy ? '#2463d4' : '#8c43ad', at = x((sessions.get(m.session) ?? start) - start);
          const py = y(m.price) + (m.forced ? -17 : m.kind === 'trigger' ? 17 : 0);
          const tag = m.forced ? 'C' : isBuy ? 'B' : 'S';
          return <g key={`${m.session}-${m.kind}-${m.side}-${index}`} role="button" tabIndex={0}
            aria-label={`${m.session} ${pointLabel(m)} ${money(m.price)}`}
            onClick={() => setFocus(m)} onKeyDown={e => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); setFocus(m); } }}>
            <title>{`${m.session} ${tag} ${money(m.price)} · ${m.reason}`}</title>
            <rect x={at - 7} y={py - 8} width="14" height="16" rx="2" fill={m.kind === 'trigger' ? 'white' : color}
              stroke={color} strokeDasharray={m.kind === 'trigger' ? '3 2' : undefined} />
            <text x={at} y={py + 4} fill={m.kind === 'trigger' ? color : 'white'} textAnchor="middle" fontSize="12" fontWeight="700">{tag}</text>
          </g>;
        })}
        {[...new Set([0, Math.floor((visible.length - 1) / 2), visible.length - 1])].map(index =>
          <text key={index} x={x(index)} y="303" fill="#64748b" fontSize="12"
            textAnchor={index === 0 ? 'start' : index === visible.length - 1 ? 'end' : 'middle'}>{visible[index][0]}</text>,
        )}
      </svg>
    </div>
    <p className="inline-message" aria-live="polite">{focus
      ? `${focus.session} · ${pointLabel(focus)} ${money(focus.price)}${focus.signalSession ? ` · 决策日 ${focus.signalSession}` : ''} · ${focus.reason}`
      : `当前显示 ${visible.length} ${line ? '个收盘价' : '根 K 线'}，区间 ${visible[0][0]} 至 ${visible.at(-1)?.[0]}。点图中的标记看价格和原因。`}</p>
  </div>;
}
