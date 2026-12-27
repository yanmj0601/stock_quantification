import { useState } from 'react';
import { Copy, Pause, Play, RefreshCw } from 'lucide-react';
import { apiPatch } from '../api';
import { useResult } from '../useResult';
import { ReturnChart, TradeChart } from './PaperChart';
import { num, pct, tone, type Account, type Report, type Fill } from './paperTypes';
import PaperAlerts from './PaperAlerts';
import './Paper.css';

const root = '/api/paper-accounts';
const labels = { paused: '已暂停', ready: '等待计算', running: '计算中', waiting: '等待行情', current: '运行中', error: '计算异常' };
const timestamp = (value: string | null) => value ? new Date(value).toLocaleString('zh-CN', { hour12: false }) : '—';
const tabs = ['当日交易', '持仓明细', '收益分析', '历史成交'] as const;

export function Accounts({ list, active, select, admin, toggle, busy }: {
  list: Account[]; active: string; select: (v: string) => void; admin: boolean;
  toggle: (key: string, enabled: boolean) => void; busy: boolean;
}) {
  return <div className="table-wrap"><table className="data-table paper-table paper-list">
    <thead><tr><th>策略 / 版本</th><th>状态</th><th>最近交易日</th><th>总资产</th>
      <th>当日收益</th><th>累计收益</th>{admin && <th>操作</th>}</tr></thead>
    <tbody>{list.map(a => <tr key={a.key} className={active === a.key ? 'chosen' : ''}>
      <td><button className="paper-link" aria-pressed={active === a.key} onClick={() => select(a.key)}>{a.name}</button>
        <small>{a.market === 'US' ? '美股' : 'A 股'} · v{a.version}</small></td>
      <td><span className={'badge paper-' + a.status}>{!a.available ? '已归档' : labels[a.status]}</span>
        {a.open_alerts > 0 && <small className="alert-count">{a.open_alerts} 项提醒</small>}</td>
      <td>{a.last_session ?? '—'}</td><td>{num(a.equity)} {a.market === 'US' ? 'USD' : 'CNY'}</td>
      <td className={tone(a.daily_return)}>{pct(a.daily_return)}</td>
      <td className={tone(a.equity - a.capital)}>{a.last_session ? pct(a.equity / a.capital - 1) : '—'}</td>
      {admin && <td><div className="action-row">
        <button className={a.enabled ? 'small-button' : 'primary-button'} disabled={busy || (!a.available && !a.enabled)}
          onClick={() => toggle(a.key, !a.enabled)}>{a.enabled ? <><Pause size={13}/>暂停</> : <><Play size={13}/>启动</>}</button>
        {a.status === 'error' && <button className="small-button" disabled={busy} onClick={() => toggle(a.key, true)}>重试</button>}
      </div></td>}
    </tr>)}</tbody>
  </table></div>;
}

export function Trades({ fills, pick }: { fills: Fill[]; pick: (symbol: string) => void }) {
  return <div className="table-wrap"><table className="data-table paper-table">
    <thead><tr>{['成交日', '股票', '方向', '股数', '成交价', '成交额', '费用', '已实现盈亏', '决策日及原因'].map(h => <th key={h}>{h}</th>)}</tr></thead>
    <tbody>{fills.map(f => <tr key={f.session + f.symbol}>
      <td>{f.session}</td><td><button className="paper-link" onClick={() => pick(f.symbol)}>{f.symbol}</button></td>
      <td>{f.side === 'buy' ? '买入' : '卖出'}</td><td>{f.quantity}</td><td>{num(f.price, 4)}</td>
      <td>{num(f.amount)}</td><td>{num(f.fee)}</td><td className={tone(f.profit)}>{num(f.profit)}</td>
      <td className="paper-reason"><small>{f.decision}</small>{f.reason}</td>
    </tr>)}</tbody></table></div>;
}

function History({ report, symbol, pick }: { report: Report; symbol: string; pick: (s: string) => void }) {
  const [side, setSide] = useState('');
  const [session, setSession] = useState('');
  const [offset, setOffset] = useState(0);
  const chart = useResult<Report>(symbol ? `${root}/${report.account.key}?symbol=${encodeURIComponent(symbol)}` : undefined,
    false, 10000, undefined, report.curve.length);
  const rows = report.fills.filter(f => (!symbol || symbol === f.symbol) && (!side || side === f.side)
    && (!session || f.session === session)).reverse();
  return <>
    <div className="paper-line">
      <select aria-label="筛选股票" value={symbol} onChange={e => { pick(e.target.value); setOffset(0); }}>
        <option value="">全部股票</option>{report.account.symbols.map(s => <option key={s}>{s}</option>)}
      </select>
      <select aria-label="筛选方向" value={side} onChange={e => { setSide(e.target.value); setOffset(0); }}>
        <option value="">全部方向</option><option value="buy">买入</option><option value="sell">卖出</option>
      </select>
      <select aria-label="筛选成交日" value={session} onChange={e => { setSession(e.target.value); setOffset(0); }}>
        <option value="">全部成交日</option>
        {[...new Set(report.fills.map(f => f.session))].reverse().map(s => <option key={s}>{s}</option>)}
      </select>
      <small>共 {rows.length} 笔 · 选择股票查看日 K 线和买卖点</small>
    </div>
    {chart.error && <p role="alert">{chart.error}</p>}
    {symbol && chart.data && <TradeChart key={symbol} report={chart.data} symbol={symbol}/>}
    {rows.length ? <Trades fills={rows.slice(offset, offset + 20)} pick={s => {pick(s); setOffset(0);}}/> : <p>没有符合条件的成交。</p>}
    {rows.length > 20 && <div className="paper-line">
      <button className="small-button" disabled={!offset} onClick={() => setOffset(offset - 20)}>上一页</button>
      {offset / 20 + 1} / {Math.ceil(rows.length / 20)}
      <button className="small-button" disabled={offset + 20 >= rows.length} onClick={() => setOffset(offset + 20)}>下一页</button>
    </div>}
  </>;
}

function Details({ strategy, revision, admin }: { admin: boolean; strategy: string; revision: number }) {
  const [tab, setTab] = useState<typeof tabs[number]>('当日交易');
  const [date, setDate] = useState('');
  const [symbol, setSymbol] = useState('');
  const [copied, setCopied] = useState('');
  const params = new URLSearchParams();
  if (date) params.set('session', date);
  const result = useResult<Report>(`${root}/${strategy}?${params}`, true, 10000, undefined, revision);
  const data = result.data;
  if (!data) return result.error ? <p role="alert">{result.error} <button className="small-button" onClick={result.refresh}>重试</button></p>
    : <p role="status">正在加载账户…</p>;
  const { account: a, day: d, curve, metrics } = data;
  const positions = Object.entries(d?.positions ?? {});
  const pick = (s: string) => { setSymbol(s); setTab('历史成交'); };
  const daily = tab === '当日交易' || tab === '持仓明细';
  async function copy() {
    try {
      await navigator.clipboard.writeText(`请在 stock_quantification 项目分析模拟策略「${a.name}」v${a.version}（编号 ${a.key}）。先用 uv run python tools/research_log.py feedback ${a.key} 读取运行提醒与账户摘要，再用 uv run python tools/replay_strategy.py verify ${a.key} 核对模拟记录，核对回撤、费用及信号执行差异，提出下一步研究建议。不要改动或发布策略。`);
      setCopied('已复制分析请求');
    } catch { setCopied('复制失败，请检查浏览器剪贴板权限'); }
  }
  return <section className="paper-detail">
    {result.error && <p role="alert">{result.error}</p>}
    <div className="paper-heading"><h2>{a.name}</h2>
      <div className="paper-line"><small role="status">{copied}</small>
        <button className="small-button" onClick={copy}><Copy size={13}/>复制给 Codex 分析</button></div></div>
    <p>{a.description}</p>
    <div className="paper-line paper-note"><span>模拟本金 {num(a.capital)} {a.market === 'US' ? 'USD' : 'CNY'}</span>
      <span>单边费用 {num(a.fee_bps / 100, 3)}%</span><span>基准 {a.benchmark}</span>
      <span>最近检查 {timestamp(a.checked_at)}</span></div>
    <p className={'paper-info paper-' + a.status} role="status">
      {a.status === 'running' ? '正在计算' : a.message || (a.enabled ? '正在等待后台计算，页面会自动更新。' : '账户已暂停。启动后按最新已收盘日计算，暂停不会卖出持仓。')}
    </p>
    {a.enabled && Date.now() - Date.parse(a.checked_at ?? a.changed_at ?? '') > 180000 &&
      <p className="paper-warning">超过三分钟没有调度检查，请核对后台服务和策略开关。</p>}
    <PaperAlerts report={data} admin={admin}/>
    {!d ? <div className="paper-blank"><b>尚无交易日报</b>
      <p>首个交易日生成信号。下一交易日行情到齐后，按开盘价模拟成交，按收盘价更新收益。</p>
    </div> : <>
      <div className="paper-heading"><div className="paper-tabs">
        {tabs.map(name => <button key={name} aria-pressed={tab === name} onClick={() => setTab(name)}>{name}</button>)}
      </div>
      {daily && <select aria-label="日报日期" value={date} onChange={e => setDate(e.target.value)}>
        <option value="">最新 · {a.last_session}</option>
        {curve.slice().reverse().map(row => <option key={row.session}>{row.session}</option>)}
      </select>}</div>
      {daily && <>
        <div className="paper-stats">
          <div>总资产<b>{num(d.equity)}</b><small>现金 {num(d.cash)}</small></div>
          <div>当日盈亏<b className={tone(d.daily_pnl)}>{num(d.daily_pnl)}</b><small>{pct(d.daily_return)}</small></div>
          <div>累计收益<b className={tone(d.equity - a.capital)}>{pct(d.equity / a.capital - 1)}</b><small>盈亏 {num(d.equity - a.capital)}</small></div>
          <div>持仓市值<b>{num(d.equity - d.cash)}</b><small>{positions.length} 只 · 仓位 {num((1 - d.cash / d.equity) * 100)}%</small></div>
        </div>
        <small>{d.session} 收盘快照 · 记账时间 {timestamp(d.recorded_at)} · 累计已实现交易盈亏 {num(d.realized)}</small>
      </>}
      {tab === '当日交易' && <>
        <h3>模拟成交 · {d.fills.length} 笔</h3>
        {d.fills.length ? <Trades fills={d.fills} pick={pick}/> : <p>当日无交易</p>}
        {d.notices.map((n, i) => <p key={i} className="paper-warning">{n}</p>)}
        <h3>{d.session !== a.last_session ? '当日收盘指令' : a.enabled ? '下个交易日待成交' : '暂停前指令（已冻结）'} · {d.orders.length} 笔</h3>
        {d.orders.length ? d.orders.map(o => <div className="paper-order" key={o.symbol}>
          <button className="paper-link" onClick={() => pick(o.symbol)}>{o.symbol}</button>
          <b>{o.quantity > 0 ? '买入' : '卖出'} {Math.abs(o.quantity)} 股</b><span>{o.reason}</span>
        </div>) : <p>收盘后没有新指令</p>}
      </>}
      {tab === '持仓明细' && (positions.length ? <div className="table-wrap"><table className="data-table paper-table">
        <thead><tr>{['股票', '股数', '成本价', '收盘价', '市值', '浮动盈亏', '收益率', '仓位', '持有天数'].map(h => <th key={h}>{h}</th>)}</tr></thead>
        <tbody>{positions.map(([s, p]) => <tr key={s}><td><button className="paper-link" onClick={() => pick(s)}>{s}</button></td>
          <td>{p.quantity}</td><td>{num(p.cost, 4)}</td><td>{num(p.close, 4)}</td><td>{num(p.value)}</td>
          <td className={tone(p.profit)}>{num(p.profit)}</td><td>{pct(p.close / p.cost - 1)}</td>
          <td>{num(p.value / d.equity * 100)}%</td><td>{p.days}</td></tr>)}</tbody>
      </table></div> : <p>该日收盘时没有持仓。</p>)}
      {tab === '收益分析' && metrics && <>
        <div className="paper-stats">
          <div>累计收益<b>{pct(a.equity / a.capital - 1)}</b><small>基准 {pct(curve.at(-1)!.benchmark - 1)}</small></div>
          <div>最大回撤<b>{pct(metrics.drawdown)}</b><small>年化收益 {pct(metrics.annualized)}</small></div>
          <div>卖出胜率<b>{pct(metrics.win_rate).replace('+', '')}</b><small>盈亏比 {num(metrics.payoff)}</small></div>
          <div>累计成交<b>{data.fills.length} 笔</b><small>成交额 {num(metrics.turnover)}</small></div>
        </div>
        <ReturnChart report={data} select={s => {setDate(s); setTab('当日交易');}}/>
        <small>全周期统计 · 满 20 个收益区间后显示年化。胜率和盈亏比按卖出成交统计，缺少样本时显示「—」。</small>
      </>}
      {tab === '历史成交' && <History report={data} symbol={symbol} pick={pick}/>}
    </>}
    <footer>策略编号 {a.key} {a.account_id && ` · 账户 ${a.account_id} · 最近操作 ${a.changed_by} ${timestamp(a.changed_at)}`}</footer>
  </section>;
}

export default function Paper({ admin }: {admin: boolean}) {
  const [selected, select] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [revision, setRevision] = useState(0);
  const list = useResult<Account[]>(root, true, 10000);
  const active = selected || list.data?.[0]?.key;
  function refresh() { list.refresh(); setRevision(v => v + 1); }
  async function toggle(key: string, enabled: boolean) {
    setBusy(true); setError('');
    try {
      await apiPatch<Account>(root + '/' + key, { enabled });
      select(key); refresh();
    } catch (e) { setError((e as Error).message); }
    finally { setBusy(false); }
  }
  return <div className="paper">
    <div className="paper-heading"><h2>模拟账户 <small>{list.data?.length ?? '—'} 个</small></h2>
      <button className="small-button" disabled={busy || list.busy} onClick={refresh}><RefreshCw size={13}/>刷新</button>
    </div>
    {(list.error || error) && <p role="alert">{list.error || error}</p>}
    {!list.data && list.busy && <p role="status">正在读取策略…</p>}
    {list.data && (list.data.length ? <Accounts list={list.data} admin={admin} busy={busy} active={active ?? ''}
      toggle={toggle} select={select}/> : <p>暂无策略。请先让 Codex 部署已确认的策略版本。</p>)}
    {active && <Details admin={admin} strategy={active} key={active} revision={revision}/>}
  </div>;
}
