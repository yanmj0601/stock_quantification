import { ChartCandlestick, LoaderCircle, Plus, Star } from 'lucide-react';
import { lazy, Suspense, useEffect, useState, type FormEvent } from 'react';
import { apiDelete, apiPost } from '../api';
import { FetchNotice, Refresh } from '../lab/Shared';
import { useResult, roundLink, shortId } from '../lab/studies';

const StockTimingHistory = lazy(() => import('../components/StockTimingHistory'));

type Market = 'US' | 'CN';
type Scope = 'all' | 'manual' | 'favorites';
type Instrument = {
  symbol: string;
  market: Market | 'CRYPTO';
  name: string;
  name_zh: string;
  index_membership: string;
  is_manual: boolean;
  is_favorite: boolean;
  signal: string | null;
  has_history: boolean;
  last_fill: { side: 'buy' | 'sell'; session: string } | null;
};
type Timing = {
  study_id?: string;
  version?: string;
  training_end?: string;
  mode?: string;
  name: string | null;
  publication_id: string | null;
  as_of_date: string | null;
  expected_date: string | null;
  stale: boolean;
  unavailable?: boolean;
  covered: number;
  total: number;
  counts: Record<string, number>;
};
type InstrumentPage = { items: Instrument[]; total: number; pages: number; timing: Timing };
type PoolQuery = { market: Market | ''; scope: Scope; query: string; page: number; pageSize: number; filter: string };
const marketName = { US: '美股', CN: 'A 股', CRYPTO: '数字货币' };
const indexName: Record<string, string> = {
  SP500: '标普 500', SP400: '标普中盘 400', SP600: '标普小盘 600',
  CSI800: '中证 800', CSI1000: '中证 1000',
};
const rowKey = (row: Instrument) => `${row.market}:${row.symbol}`;

export function poolPagePath({ market, scope, query, page, pageSize, filter }: PoolQuery) {
  const params = new URLSearchParams({ page: String(page), page_size: String(pageSize), q: query, include_signals: 'true' });
  if (filter === 'history') params.set('history_only', 'true');
  else if (filter) params.set('signal', filter);
  if (market) params.set('market', market);
  if (scope === 'manual') params.set('manual_only', 'true');
  if (scope === 'favorites') params.set('favorites_only', 'true');
  return `/api/instruments/page?${params}`;
}

export async function addManualStock(market: Market, symbol: string, name = '') {
  const result = await apiPost<{ symbol: string; already_added: boolean }>('/api/instruments/manual', {
    market, symbol: symbol.trim(), name: name.trim(),
  });
  return result.already_added ? `${result.symbol} 已在自选中` : `${result.symbol} 已加入自选`;
}

function current(timing: Timing) {
  return !!timing.publication_id && !timing.stale && !!timing.expected_date && timing.as_of_date === timing.expected_date;
}

export function SignalSummary({ timing, market, filter, onFilter }: {
  market: Market | ''; timing: Timing; filter: string; onFilter: (next: string) => void;
}) {
  if (market === 'CN') return <div className="lab-meta" role="status">
    <strong>共 {timing.total.toLocaleString()} 只</strong>当前模拟策略仅覆盖美股，A 股暂无买卖点。
  </div>;
  const fresh = current(timing);
  const choices: [string, string, number][] = [['', '全部', timing.total], ['history', '仅看有回放', timing.covered]];
  if (fresh) {
    for (const [state, count] of Object.entries(timing.counts)) choices.push([state, state, count]);
  }
  return <section className="pool-summary" aria-label="每日信号">
    <div className="lab-meta" role="status">
      <strong>每日信号</strong>
      {timing.publication_id ? <>
        <span>{timing.name || '正式机器人'} · 美股</span>
        {timing.mode === 'locked_simulation' && timing.study_id && timing.version && <>
          <span>锁定版模拟 · 训练截至 {timing.training_end}</span>
          <a className="lab-link" href={roundLink({ track:'timing', id:timing.study_id }, timing.version)}>
            查看训练版本 {shortId(timing.version)}
          </a>
        </>}
        {fresh ? <span>收盘日 {timing.as_of_date}</span> : <span className="pool-stale">
          {timing.expected_date ? timing.expected_date + ' 信号待更新' : '最近收盘日待确认'}，可查看截至 {timing.as_of_date} 的历史买卖点
        </span>}
      </> : <span>{timing.unavailable ? '快照读取失败，可刷新重试。' : '暂无已发布的机器人快照。'}仍可管理股票池和自选。</span>}
    </div>
    {(!!timing.publication_id || !!filter) && <div className="pool-choices" role="group" aria-label="按信号或回放筛选">
      {choices.map(([key, label, count]) => <button type="button" key={key} aria-pressed={filter === key}
        onClick={() => onFilter(key)}>{label} <span>{count.toLocaleString()}</span></button>)}
      {filter && !choices.some(([key]) => key === filter) &&
        <button type="button" aria-pressed="true" onClick={() => onFilter('')}>清除信号筛选 ×</button>}
    </div>}
  </section>;
}

type TableProps = {
  timing: Timing;
  rows: Instrument[];
  pending: string;
  disabled: boolean;
  onManual: (row: Instrument) => void;
  onFavorite: (row: Instrument) => void;
  onHistory: (row: Instrument) => void;
};

export function StockPoolTable({ rows, timing, pending, disabled, onManual, onFavorite, onHistory }: TableProps) {
  const fresh = current(timing);
  return <div className="table-wrap">
    <table className="lab-table pool-table" aria-label="股票池">
      <thead><tr><th>股票代码</th><th>名称</th><th>市场</th><th>入池来源</th>
        {fresh && <th>每日信号</th>}<th>最近模拟成交</th><th>操作</th></tr></thead>
      <tbody>{rows.map(row => {
        const key = rowKey(row);
        const favorite = row.is_favorite ? '取消收藏' : '收藏';
        const manual = row.is_manual ? '移出自选' : '加入自选';
        const supported = row.market === 'US' || row.market === 'CN';
        const covered = !!timing.publication_id && row.market === 'US' && row.has_history;
        const trade = covered && row.last_fill;
        return <tr key={key}>
          <td><div className="stock-symbol-with-favorite">
            <button type="button" className={`icon-button stock-favorite-button${row.is_favorite ? ' is-favorite' : ''}`}
              aria-label={`${favorite} ${row.symbol}`} aria-pressed={row.is_favorite}
              title={favorite} disabled={disabled} onClick={() => onFavorite(row)}>
              {pending === 'favorite:' + key ? <LoaderCircle className="stock-loading-spinner" size={16} />
                : <Star size={16} fill={row.is_favorite ? 'currentColor' : 'none'} />}
            </button>
            <strong>{row.symbol}</strong>
          </div></td>
          <td className="lab-copy" title={row.name}>{row.name_zh || row.name || '—'}</td>
          <td>{marketName[row.market]}</td>
          <td title={row.index_membership || undefined}>
            {[indexName[row.index_membership] ?? row.index_membership, row.is_manual && '自选'].filter(Boolean).join(' · ') || '—'}
          </td>
          {fresh && <td>{covered && row.signal ? <strong>{row.signal}</strong>
            : <span className="muted-copy">{covered ? '当日缺线' : '未覆盖'}</span>}</td>}
          <td>{trade ? <span className="pool-trade">
            <strong data-side={trade.side}>{trade.side === 'buy' ? '买入' : '卖出'}</strong>{trade.session}
          </span> : <span className="muted-copy">{covered ? '暂无成交' : '未覆盖'}</span>}</td>
          <td><div className="action-row">
            {covered && <button type="button" className="small-button pool-history" aria-label={`查看 ${row.symbol} 买卖点`}
              disabled={disabled} onClick={() => onHistory(row)}><ChartCandlestick size={14} />买卖点</button>}
            {supported && <button type="button" className="small-button" aria-label={`${manual} ${row.symbol}`}
              disabled={disabled} onClick={() => onManual(row)}>
              {pending === 'manual:' + key ? (row.is_manual ? '移出中…' : '添加中…') : manual}
            </button>}
          </div></td>
        </tr>;
      })}</tbody>
    </table>
  </div>;
}

export default function StockAnalysis() {
  const [market, setMarket] = useState<Market | ''>('');
  const [scope, setScope] = useState<Scope>('all');
  const [filter, setFilter] = useState('');
  const [query, setQuery] = useState('');
  const [search, setSearch] = useState('');
  const [page, setPage] = useState(1);
  const [pageSize, setPageSize] = useState(50);
  const [jumpPage, setJumpPage] = useState('1');
  const [pending, setPending] = useState('');
  const [notice, setNotice] = useState<{ text: string; failed?: boolean }>();
  const [showAdd, setShowAdd] = useState(false);
  const [robot, setRobot] = useState<Instrument | null>(null);
  const path = poolPagePath({ market, scope, query: search, page, pageSize, filter });
  const result = useResult<InstrumentPage>(path);
  const { data, busy, error, refresh } = result;
  const pages = data?.pages ?? 0;
  const publicationId = data?.timing.publication_id;
  useEffect(() => { setRobot(null); }, [path, publicationId]);
  function selectFilter(next: string) {
    setFilter(next);
    setPage(1);
  }

  useEffect(() => {
    const next = query.trim();
    if (next === search) return;
    const timer = window.setTimeout(() => { setSearch(next); setPage(1); }, 300);
    return () => window.clearTimeout(timer);
  }, [query, search]);

  // 删除末页的最后一只自选或收藏后，回到仍有数据的页码。
  useEffect(() => {
    if (data && page > Math.max(1, data.pages)) setPage(Math.max(1, data.pages));
  }, [data, page]);
  useEffect(() => { setJumpPage(String(page)); }, [page]);

  async function updatePool(key: string, action: () => Promise<string>) {
    setPending(key);
    setNotice(undefined);
    try {
      const text = await action();
      setNotice({ text });
      refresh();
    } catch (e) {
      setNotice({ text: (e as Error).message, failed: true });
    } finally {
      setPending('');
    }
  }

  function submitStock(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    const targetMarket = form.get('market') as Market;
    void updatePool('add', async () => {
      const message = await addManualStock(targetMarket, String(form.get('symbol')), String(form.get('name')));
      setShowAdd(false);
      setFilter('');
      setScope('manual');
      setMarket(targetMarket);
      setQuery('');
      setSearch('');
      setPage(1);
      return message;
    });
  }

  function toggleManual(row: Instrument) {
    const { market, symbol, is_manual } = row;
    if (market === 'CRYPTO') return;
    if (is_manual && !window.confirm(`将 ${symbol} 从全平台自选中移出？历史行情会保留。仍属于指数的股票会继续留在池中并更新。`)) return;
    void updatePool('manual:' + rowKey(row), async () => {
      if (!is_manual) return addManualStock(market, symbol);
      await apiDelete(`/api/instruments/manual/${market}/${encodeURIComponent(symbol)}`);
      setRobot(current => current && rowKey(current) === rowKey(row) ? null : current);
      return `${symbol} 已移出自选，历史行情已保留`;
    });
  }

  function toggleFavorite(row: Instrument) {
    void updatePool('favorite:' + rowKey(row), async () => {
      const path = `/api/instruments/${row.market}/${encodeURIComponent(row.symbol)}/favorite`;
      if (row.is_favorite) await apiDelete(path);
      else await apiPost(path, {});
      return `${row.symbol} ${row.is_favorite ? '已取消收藏' : '已收藏'}`;
    });
  }

  function jump(event: FormEvent) {
    event.preventDefault();
    const value = Number(jumpPage);
    if (Number.isInteger(value) && value >= 1 && value <= pages) setPage(value);
  }

  return <div className="lab">
    <div className="lab-line">
      <div className="action-row">
        <select aria-label="股票市场" value={market} onChange={e => { setMarket(e.target.value as Market | ''); selectFilter(''); }}>
          <option value="">全部市场</option><option value="US">美股</option><option value="CN">A 股</option>
        </select>
        <select aria-label="股票池范围" value={scope} onChange={e => { setScope(e.target.value as Scope); setPage(1); }}>
          <option value="all">全部股票</option><option value="manual">自选</option><option value="favorites">收藏</option>
        </select>
        <input type="search" size={32} aria-label="搜索股票代码、名称或板块" placeholder="搜索股票代码、名称或板块"
          maxLength={100} value={query} onChange={e => setQuery(e.target.value)} />
      </div>
      <div className="action-row">
        <Refresh busy={busy} refresh={() => { setRobot(null); refresh(); }} />
        <button type="button" className="primary-button" aria-expanded={showAdd} disabled={!!pending}
          onClick={() => setShowAdd(open => !open)}><Plus size={15} />添加自选</button>
      </div>
    </div>
    {data && !error && <SignalSummary market={market} timing={data.timing} filter={filter} onFilter={selectFilter} />}
    <p className="muted-copy">自选全平台共享，随所属市场同步行情。星标收藏仅自己可见。</p>
    {showAdd && <section className="lab-section">
      <h2>添加自选股票</h2>
      <form className="action-row" onSubmit={submitStock} aria-busy={pending === 'add'}>
        <label>市场<select name="market" defaultValue={market || 'US'} disabled={!!pending}>
          <option value="US">美股</option><option value="CN">A 股</option>
        </select></label>
        <label>代码<input name="symbol" required pattern=".*\S.*" maxLength={20} placeholder="如 TSLA 或 600519" disabled={!!pending} /></label>
        <label>名称（选填）<input name="name" maxLength={120} disabled={!!pending} /></label>
        <button className="primary-button" type="submit" disabled={!!pending}>
          {pending === 'add' ? '正在添加…' : '确认添加'}
        </button>
        <button className="small-button" type="button" disabled={!!pending} onClick={() => setShowAdd(false)}>取消</button>
      </form>
      <p className="muted-copy">池内股票直接标为自选。池外股票会先拉取并校验近五年可用日线，成功后加入股票池。</p>
    </section>}
    {notice && <p className={notice.failed ? 'lab-feedback' : 'muted-copy'} role={notice.failed ? 'alert' : 'status'}>{notice.text}</p>}
    {robot && publicationId && !error && <Suspense fallback={<p role="status">正在加载买卖点…</p>}>
      <StockTimingHistory key={rowKey(robot) + publicationId} publicationId={publicationId} market={robot.market} symbol={robot.symbol} onClose={() => setRobot(null)} />
    </Suspense>}
    {error && <FetchNotice {...result} />}
    {!data && busy && <p className="muted-copy" role="status">正在加载股票池…</p>}
    {data && !error && !data.total && <p className="muted-copy" role="status">{filter
      ? '当前范围内没有匹配的股票，请切换至全部或调整筛选条件。' : '暂无匹配的股票，可调整筛选条件或添加自选。'}</p>}
    {data && !error && data.total > 0 && <>
      <StockPoolTable timing={data.timing} rows={data.items} pending={pending} disabled={!!pending || busy || !!error}
        onManual={toggleManual} onFavorite={toggleFavorite} onHistory={setRobot} />
      <div className="pagination-bar" aria-label="股票池分页">
        <span>共 {data.total.toLocaleString()} 只 · 第 {page} / {pages} 页</span>
        <label>每页 <select value={pageSize} onChange={e => { setPageSize(Number(e.target.value)); setPage(1); }}>
          {[25, 50, 100].map(size => <option key={size} value={size}>{size}</option>)}
        </select> 条</label>
        <button className="small-button" disabled={busy || page <= 1} type="button" onClick={() => setPage(page - 1)}>上一页</button>
        <button className="small-button" disabled={busy || page >= pages} type="button" onClick={() => setPage(page + 1)}>下一页</button>
        <form onSubmit={jump}>
          <input aria-label="跳转页码" type="number" min={1} max={pages} value={jumpPage} onChange={e => setJumpPage(e.target.value)} />
          <button className="small-button" type="submit" disabled={busy}>跳转</button>
        </form>
      </div>
    </>}
  </div>;
}
