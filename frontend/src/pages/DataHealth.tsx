import { RefreshCw } from 'lucide-react';
import { useEffect, useRef, useState } from 'react';
import { apiGet, apiPost } from '../api';
import SecurityLifecycle from '../components/SecurityLifecycle';
import TaskCenter, { taskNames } from '../components/TaskCenter';

type Market = 'US' | 'CN';
type Job = {
  id: string; market: Market; mode: string; status: string; total_symbols: number;
  completed_symbols: number; success_symbols: number; failed_symbols: number; progress: number;
};
type MarketData = {
  market: Market; total_symbols: number; covered_symbols: number; bar_count: number;
  history_250_symbols: number; coverage: number; first_session: string | null;
  latest_session: string | null; oldest_latest_session: string | null; active_job: Job | null;
  target_session: string | null; expected: number; arrived: number; missing: number; exempt: number;
  maintenance: { session: string; phase: string; state: string; error: string; attempts: number;
    updated_at: string; failures: number; checked: number } | null;
  pool: { session: string; phase: string; known_at: string; effective_on: string; scanned: number;
    members: number; companies: number; pending: number; joins: number; exits: number; checked: number;
    expected: number; failed: number; gaps: number; reasons: Record<string, number> } | null;
  completeness: {
    calendar_available: boolean; window_start: string | null; as_of_session: string | null;
    assessed_symbols: number; unknown_listing_symbols: number; not_yet_listed_symbols: number;
    listing_date_source: string;
    thresholds: {threshold: number; symbols: number; ratio: number}[];
  };
};
const stateNames: Record<string, string> = {done: '完成', partial: '部分完成', running: '进行中', blocked: '已暂停', retry: '等待重试'};
type Overview = { markets: MarketData[] };
const running = (job?: Job) => !!job && ['queued', 'running', 'cancelling'].includes(job.status);
const count = (value: number) => value.toLocaleString('zh-CN');

export default function DataHealth() {
  const [data, setData] = useState<Overview | null>(null);
  const [jobs, setJobs] = useState<Partial<Record<Market, Job>>>({});
  const [pending, setPending] = useState<Partial<Record<Market, boolean>>>({});
  const [error, setError] = useState('');
  const [refresh, setRefresh] = useState(0);
  const [taskRefresh, setTaskRefresh] = useState(0);
  const [rebuild, setRebuild] = useState<Market | null>(null);
  const lastOverviewRead = useRef(0);
  useEffect(() => {
    const controller = new AbortController();
    apiGet<Overview>('/api/data-health', controller.signal).then(value => {
      if (controller.signal.aborted) return;
      setData(value); setError(''); lastOverviewRead.current = Date.now();
      setJobs(current => {
        const next = {...current};
        value.markets.forEach(row => { if (row.active_job) next[row.market] = row.active_job; });
        return next;
      });
    }).catch((e: Error) => { if (!controller.signal.aborted) setError(e.message); });
    return () => controller.abort();
  }, [refresh]);
  useEffect(() => {
    const active = Object.values(jobs).filter(running);
    if (!active.length) return;
    const controller = new AbortController();
    let inFlight = false;
    const timer = window.setInterval(async () => {
      if (inFlight || document.hidden) return;
      inFlight = true;
      try {
        const results = await Promise.all(active.map(job => apiGet<Job>(`/api/data-sync/bar-jobs/${encodeURIComponent(job.id)}`, controller.signal)));
        if (controller.signal.aborted) return;
        setError('');
        setJobs(current => {
          const next = {...current};
          results.forEach(job => { if (next[job.market]?.id === job.id) next[job.market] = job; });
          return next;
        });
        if (results.some(job => !running(job)) || Date.now() - lastOverviewRead.current >= 30000) setRefresh(value => value + 1);
      } catch (e) { if (!controller.signal.aborted) setError(`进度刷新失败：${(e as Error).message}，将自动重试。`); }
      finally { inFlight = false; }
    }, 3000);
    return () => { window.clearInterval(timer); controller.abort(); };
  }, [jobs]);

  async function update(market: Market, mode: 'incremental' | 'initial') {
    setPending(current => ({...current, [market]: true})); setError(''); setRebuild(null);
    try {
      const job = await apiPost<Job>(`/api/data-sync/${market}/bars/jobs`, {mode});
      setJobs(current => ({...current, [market]: job}));
      setTaskRefresh(value => value + 1);
    } catch (e) { setError((e as Error).message); }
    finally { setPending(current => ({...current, [market]: false})); }
  }
  return <div className="page-stack">
    <div className="action-row">
      <button className="icon-button" type="button" aria-label="刷新数据概况" title="刷新数据概况" onClick={() => setRefresh(value => value + 1)}><RefreshCw size={16} /></button></div>
    {error && <p className="auth-error" role="alert">{error}</p>}
    {!data && <div className="empty-state">{error ? '数据概况加载失败，请刷新重试。' : '正在读取数据概况…'}</div>}
    <div className="panel-grid market-data-grid">{data?.markets.map(row => {
      const job = jobs[row.market];
      const fresh = !!row.target_session && row.expected > 0 && row.missing === 0;
      const pool = row.pool;
      const check = row.maintenance;
      const busy = !!pending[row.market] || running(job);
      const progress = Math.round(Math.min(1, Math.max(0, job?.progress ?? 0)) * 100);
      return <section className="panel" key={row.market}>
        <div className="panel-header"><h2>{row.market === 'US' ? '美股' : 'A股'}</h2><span className={`badge ${fresh ? 'active' : 'watch'}`}>{fresh ? '目标日到齐' : '待补齐'}</span></div>
        <p className="inline-message">{row.market === 'US' ? '标普500＋标普400＋标普600 · Yahoo 主源 / Tiingo 备用' : '中证800＋中证1000 · BaoStock 主源 / Yahoo 备用'}</p>
        <p className="inline-message">{row.target_session ?? '日历不可用'} · 实到 {row.arrived} / 应到 {row.expected} · 缺 {row.missing} · 豁免 {row.exempt}</p>
        {check && <p className="inline-message">{check.session} {row.market === 'US' ? '动态池' : '日线'}{check.phase === 'final' ? '复核' : '初筛'}{stateNames[check.state]} · 第 {check.attempts} 次 · 失败 {check.failures}
          {check.error && ` · ${check.error}`} · {new Date(check.updated_at).toLocaleString('zh-CN')}</p>}
        {pool && <section className="kline-completeness" aria-label="美股动态池">
          <div className="panel-header"><h3>美股动态池</h3><span className="inline-message">{pool.session} {pool.phase === 'final' ? '复核' : '初筛'}</span></div>
          <p className="inline-message">{pool.effective_on} 生效 · 价格 ≥ 2 美元 · 市值 ≥ 10 亿美元</p>
          <div className="metric-grid">
            <div><span>入池代码 / 公司</span><strong>{count(pool.members)} / {count(pool.companies)}</strong></div>
            <div><span>日线已核 / 应核</span><strong>{count(pool.checked)} / {count(pool.expected)}</strong></div>
            <div><span>本次加入 / 移出</span><strong>{count(pool.joins)} / {count(pool.exits)}</strong></div>
            <div><span>待核 / 扫描</span><strong>{count(pool.pending)} / {count(pool.scanned)}</strong></div>
          </div>
          <p className="inline-message">回补失败 {pool.failed} 只 · 已存区间缺 {count(pool.gaps)} 根 · 在股票池中查看明细</p>
          {pool.pending > 0 && <details><summary>待核原因</summary><p className="inline-message">
            {Object.entries(pool.reasons).map(([reason, n]) => `${reason} ${n}`).join(' · ')}</p></details>}
        </section>}
        <div className="metric-grid">
          <div><span>历史有数据占比</span><strong>{(row.coverage * 100).toFixed(1)}%</strong></div>
          <div><span>有行情 / 可交易股票</span><strong>{count(row.covered_symbols)} / {count(row.total_symbols)}</strong></div>
          <div><span>已缓存日K</span><strong>{count(row.bar_count)} 条</strong></div>
          <div><span>至少250根日K</span><strong>{count(row.history_250_symbols)} 只</strong></div>
        </div>
        <section className="kline-completeness" aria-label={`${row.market === 'US' ? '美股' : 'A股'} K线完善度`}>
          <div className="panel-header"><h3>K线完善度</h3><span className="inline-message">近5年 · 累计达标占比</span></div>
          {row.completeness.calendar_available ? <>
            <div className="completeness-grid">{row.completeness.thresholds.map(tier => <div key={tier.threshold}>
              <span>完善度 ≥{Math.round(tier.threshold * 100)}%</span>
              <strong>{(tier.ratio * 100).toFixed(1)}<small>%</small></strong>
              <progress value={tier.ratio} max={1} aria-label={`完善度至少${Math.round(tier.threshold * 100)}%的股票占比`} />
              <span>{count(tier.symbols)} / {count(row.total_symbols)} 只</span>
            </div>)}</div>
            <p className="inline-message">统计至 {row.completeness.as_of_session}（已收盘交易日）；已评估 {count(row.completeness.assessed_symbols)} 只，上市日期待确认 {count(row.completeness.unknown_listing_symbols)} 只
              {row.completeness.not_yet_listed_symbols > 0 ? `，尚无应有交易日 ${count(row.completeness.not_yet_listed_symbols)} 只` : ''}。</p>
          </> : <p className="inline-message" role="status">交易日历不可用，暂时无法计算完善度。</p>}
        </section>
        <p className="inline-message data-detail">历史范围：{row.first_session ?? '暂无'} 至 {row.latest_session ?? '暂无'}<br />已覆盖股票最早的末条日期：{row.oldest_latest_session ?? '暂无'}</p>
        <div className="action-row"><button className="primary-button" type="button" disabled={busy} onClick={() => update(row.market, 'incremental')}>{busy ? '正在更新…' : '增量更新'}</button>
          <button className="small-button" type="button" disabled={busy} onClick={() => setRebuild(row.market)}>重建历史数据</button></div>
        {rebuild === row.market && <div className="data-detail" role="group" aria-label="确认重建历史数据"><p className="inline-message">将重新拉取近5年日K并覆盖相同日期，耗时较长；不会预先清空已有数据。</p><div className="action-row"><button className="small-button" type="button" onClick={() => update(row.market, 'initial')}>确认重建</button><button className="small-button" type="button" onClick={() => setRebuild(null)}>取消</button></div></div>}
        {running(job) && <div className="data-detail" aria-live="polite"><p className="inline-message">{job?.status === 'queued' ? '等待开始' : '正在拉取'} · {job?.completed_symbols} / {job?.total_symbols} 只 · {progress}%</p>
          <progress className="data-progress" aria-label={`${row.market} 数据更新进度`} value={progress} max={100} />
          <p className="inline-message">成功 {job?.success_symbols} 只，失败 {job?.failed_symbols} 只</p></div>}
        {job && !running(job) && <p className="inline-message data-detail" role="status">本次更新{job.status === 'success' ? '完成' : taskNames[job.status] ?? job.status}：成功 {job.success_symbols} 只，失败 {job.failed_symbols} 只。{job.failed_symbols > 0 || job.status === 'interrupted' ? '可从后台任务重试失败与未处理股票。' : ''}</p>}
      </section>;
    })}</div>
    <SecurityLifecycle refresh={refresh} />
    <TaskCenter refreshKey={refresh + taskRefresh} onFinished={() => setRefresh(value => value + 1)} onRetried={() => setRefresh(value => value + 1)} />
  </div>;
}
