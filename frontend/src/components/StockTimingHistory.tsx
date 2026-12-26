import { useEffect, useRef } from 'react';
import { TargetHistory } from './TargetHistory';
import { useResult } from '../lab/studies';
import TradeCandleChart, { type Candle, type PointMark } from './TradeCandleChart';

type Quality = {
  gross_excess: number | null; entries: number; exits: number; reentries: number; entry_samples: number; exit_samples: number;
  reentry_samples: number; missed: number | null; false_entries: number | null; recaptured: number | null;
  giveback: number | null; lag: number | null; capture: number | null; avoidance: number | null;
  exposure: number; turnover: number;
};

function QualitySummary({ data: q }: { data: Quality }) {
  const pct = (v: number | null) => v === null ? '—' : (v * 100).toFixed(1) + '%';
  const items = [
    ['较持有超额（费前）', pct(q.gross_excess)], ['上涨捕获', pct(q.capture)], ['下跌规避', pct(q.avoidance)], ['平均多头仓位', pct(q.exposure)],
    ['买入距前 10 日低点', pct(q.lag)], ['退出回吐', pct(q.giveback)],
    [`假买点 · ${q.entry_samples} 笔`, pct(q.false_entries)],
    [`卖飞 · ${q.exit_samples} 笔`, pct(q.missed)],
    [`回补成功 · ${q.reentry_samples} 笔`, pct(q.recaptured)],
  ];
  return <details>
    <summary>机器人多头诊断 · 开仓 {q.entries} 次 · 退出 {q.exits} 次 · 10 日内回补 {q.reentries} 次</summary>
    <dl className="robot-quality">{items.map(([label, value]) =>
      <div key={label}><dt>{label}</dt><dd>{value}</dd></div>)}</dl>
    <p className="muted-copy">按模拟成交和固定股数估算费前收益，忽略空头、未成交触发和期末结算。假买点为 5 根内最低跌幅至少 3%，卖飞为第 5 根收盘涨幅至少 3%，回补成功为第 5 根收盘上涨。样本不足显示 —。</p>
  </details>;
}

type History = {
  mode?: string;
  study_id?: string;
  training_end?: string;
  quality?: Quality;
  candles: Candle[];
  points: PointMark[];
  rule_version: string | null;
  strategy_name?: string | null;
  publication_id?: string;
  as_of_date: string;
  latest: { state: string; expected_session: string | null; reason: string };
};

export function historyPath(market: string, symbol: string, publicationId?: string) {
  const path = `/api/timing/history/${encodeURIComponent(market)}/${encodeURIComponent(symbol)}`;
  return publicationId ? `${path}?publication_id=${encodeURIComponent(publicationId)}` : path;
}

export default function StockTimingHistory({ market, symbol, publicationId, onClose }: {
  market: string; symbol: string; publicationId?: string; onClose: () => void;
}) {
  const panel = useRef<HTMLElement>(null);
  useEffect(() => { panel.current?.scrollIntoView({ block: 'start' }); }, [market, symbol]);
  const { data, error, busy } = useResult<History>(historyPath(market, symbol, publicationId));
  return <section ref={panel} className="panel" aria-label={`${symbol} 买卖点`}>
    <div className="panel-header"><h2>{symbol} · 模拟买卖点</h2>
      <button type="button" className="small-button" onClick={onClose}>关闭</button></div>
    {error && <p role="alert">{error}</p>}
    {busy && <p role="status">正在读取机器人快照…</p>}
    {data && !error && <PublishedHistory symbol={symbol} history={data} />}
  </section>;
}

export function PublishedHistory({ symbol, history }: { symbol: string; history: History }) {
  const { strategy_name, publication_id, as_of_date, rule_version, latest, candles, points, quality } = history;
  if (!publication_id) return <p role="status">{symbol} 暂无正式机器人快照。</p>;
  return <>
    <div className="lab-meta">
      <strong>{strategy_name ?? '正式机器人'} · 截至 {as_of_date}</strong>
      {history.mode === 'locked_simulation' && <span>锁定版模拟 · 训练截至 {history.training_end}</span>}
      <span>快照 <code title={publication_id}>{publication_id.slice(0, 12)}</code></span>
      {rule_version && <span>策略版本 <code title={rule_version}>{rule_version.slice(0, 12)}</code></span>}
    </div>
    {latest.state === 'data_blocked' && <p role="status" className="lab-warning">
      以下为历史买卖点{latest.expected_session ? `，应覆盖收盘日 ${latest.expected_session}` : ''}。{latest.reason}
    </p>}
    {candles.length ? <>
      <p>{candles[0][0]} 至 {candles.at(-1)?.[0]} · 共 {candles.length.toLocaleString()} 根日线
        · 买点 {points.filter(point => !point.forced && point.side === 'buy').length} 个
        · 卖点 {points.filter(point => !point.forced && point.side === 'sell').length} 个</p>
      {quality && <QualitySummary data={quality} />}
      <TargetHistory points={points} />
      <TradeCandleChart symbol={symbol} candles={candles} points={points} />
    </> : <p>暂无历史日线。</p>}
  </>;
}
