import { LoaderCircle, Plus, Star } from 'lucide-react';
import { useEffect, useState, type FormEvent } from 'react';
import { apiDelete, apiPost } from '../api';
import { FetchNotice, Refresh } from '../components/FetchNotice';
import { useResult } from '../useResult';

type Market = 'US' | 'CN';
type Scope = 'all' | 'manual' | 'favorites' | 'members' | 'pending' | 'exits';
type Instrument = {
  symbol: string;
  market: Market | 'CRYPTO';
  name: string;
  name_zh: string;
  index_membership: string;
  is_manual: boolean;
  is_favorite: boolean;
  reason?: string;
  member?: boolean;
  history_status?: string;
  archive_first?: string | null;
  archive_last?: string | null;
  archive_state?: string | null;
  archive_count?: number | null;
  archive_reason?: string | null;
  archive_missing?: number | null;
  change?: string;
  bar_count: number;
  first_session: string | null;
  latest_session: string | null;
};
type InstrumentPage = { items: Instrument[]; total: number; pages: number; session?: string; effective_on?: string; phase?: string };
type PoolQuery = { market: Market | ''; scope: Scope; query: string; page: number; pageSize: number };
const marketName = { US: '美股', CN: 'A 股', CRYPTO: '数字货币' };
const indexName: Record<string, string> = {
  SP500: '标普 500', SP400: '标普中盘 400', SP600: '标普小盘 600',
  CSI800: '中证 800', CSI1000: '中证 1000',
};
const rowKey = (row: Instrument) => `${row.market}:${row.symbol}`;

export function poolPagePath({ market, scope, query, page, pageSize }: PoolQuery) {
  const params = new URLSearchParams({ page: String(page), page_size: String(pageSize), q: query });
  if (scope === 'members' || scope === 'pending' || scope === 'exits') params.set('dynamic', scope);
  else if (market) params.set('market', market);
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

type TableProps = {
  rows: Instrument[];
  pending: string;
  disabled: boolean;
  onManual: (row: Instrument) => void;
  onFavorite: (row: Instrument) => void;
};

export function StockPoolTable({ rows, pending, disabled, onManual, onFavorite }: TableProps) {
  const dynamic = rows.some(row => !!row.history_status);
  return <div className="table-wrap">
    <table className="pool-table" aria-label="股票池">
      <thead><tr><th>股票代码</th><th>名称</th><th>市场</th><th>{dynamic ? '名单变化 / 待核原因' : '入池来源'}</th>
        <th>{dynamic ? '长桥日线' : '日线条数'}</th><th>起始日期</th><th>最新日期</th>
        {dynamic && <th>Nasdaq 十年存档</th>}<th>{dynamic ? '行情状态' : '操作'}</th></tr></thead>
      <tbody>{rows.map(row => {
        const key = rowKey(row);
        const favorite = row.is_favorite ? '取消收藏' : '收藏';
        const manual = row.is_manual ? '移出自选' : '加入自选';
        const supported = row.market === 'US' || row.market === 'CN';
        return <tr key={key}>
          <td><div className="stock-symbol-with-favorite">
            {!dynamic && <button type="button" className={`icon-button stock-favorite-button${row.is_favorite ? ' is-favorite' : ''}`}
              aria-label={`${favorite} ${row.symbol}`} aria-pressed={row.is_favorite}
              title={favorite} disabled={disabled} onClick={() => onFavorite(row)}>
              {pending === 'favorite:' + key ? <LoaderCircle className="stock-loading-spinner" size={16} />
                : <Star size={16} fill={row.is_favorite ? 'currentColor' : 'none'} />}
            </button>}
            <strong>{row.symbol}</strong>
          </div></td>
          <td className="pool-name" title={row.name}>{row.name_zh || row.name || '—'}</td>
          <td>{marketName[row.market]}</td>
          <td title={row.index_membership || undefined}>
            {dynamic ? (row.reason || (row.change === 'join' ? '新入池' : row.change === 'exit' ? '跌破门槛' : '持续达标')) :
              [indexName[row.index_membership] ?? row.index_membership, row.is_manual && '自选'].filter(Boolean).join(' · ') || '—'}
          </td>
          <td>{row.bar_count.toLocaleString()}</td>
          <td>{row.first_session || '—'}</td>
          <td>{row.latest_session || '—'}</td>
          {dynamic && <td title={row.archive_reason || undefined}>
            {row.archive_count ? <>{row.archive_first} 至 {row.archive_last}<br />
              {row.archive_count.toLocaleString()} 根{row.archive_missing ? ` · 缺 ${row.archive_missing} 根` : ''}</>
              : row.archive_state === 'review' ? `待核 · ${row.archive_reason}` : row.archive_state === 'retry' ? '待重试'
                : row.reason || !row.member ? '—' : '待回补'}
          </td>}
          <td><div className="action-row">
            {dynamic ? row.history_status : supported && <button type="button" className="small-button" aria-label={`${manual} ${row.symbol}`}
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
  const [query, setQuery] = useState('');
  const [search, setSearch] = useState('');
  const [page, setPage] = useState(1);
  const [pageSize, setPageSize] = useState(50);
  const [jumpPage, setJumpPage] = useState('1');
  const [pending, setPending] = useState('');
  const [notice, setNotice] = useState<{ text: string; failed?: boolean }>();
  const [showAdd, setShowAdd] = useState(false);
  const dynamic = scope === 'members' || scope === 'pending' || scope === 'exits';
  const path = poolPagePath({ market, scope, query: search, page, pageSize });
  const result = useResult<InstrumentPage>(path);
  const { data, busy, error, refresh } = result;
  const pages = data?.pages ?? 0;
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

  return <div className="stock-pool">
    <div className="pool-header">
      <div className="action-row">
        <select aria-label="股票市场" disabled={dynamic} value={dynamic ? 'US' : market} onChange={e => { setMarket(e.target.value as Market | ''); setPage(1); }}>
          <option value="">全部市场</option><option value="US">美股</option><option value="CN">A 股</option>
        </select>
        <select aria-label="股票池范围" value={scope} onChange={e => { setScope(e.target.value as Scope); setPage(1); }}>
          <option value="all">全部股票</option>
          <option value="members">美股动态池</option><option value="pending">动态池待核</option>
          <option value="exits">本次移出</option><option value="manual">自选</option><option value="favorites">收藏</option>
        </select>
        <input type="search" size={32} aria-label="搜索股票代码、名称或板块" placeholder="搜索股票代码、名称或板块"
          maxLength={100} value={query} onChange={e => setQuery(e.target.value)} />
      </div>
      <div className="action-row">
        <Refresh busy={busy} refresh={refresh} />
        <button type="button" className="primary-button" aria-expanded={showAdd} disabled={!!pending}
          onClick={() => setShowAdd(open => !open)}><Plus size={15} />添加自选</button>
      </div>
    </div>
    <p className="muted-copy">{dynamic ? <>
      按未复权收盘价 ≥ 2 美元且总市值 ≥ 10 亿美元筛选。待核时沿用上次资格，暂停研究使用。
      {data?.session && <><br />{data.session} {data.phase === 'final' ? '复核' : '初筛'} · {data.effective_on} 生效 · 与指数和自选独立维护</>}
    </> : '自选全平台共享，随所属市场同步行情。星标收藏仅自己可见。'}</p>
    {showAdd && <section className="pool-section">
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
    {notice && <p className={notice.failed ? 'fetch-feedback' : 'muted-copy'} role={notice.failed ? 'alert' : 'status'}>{notice.text}</p>}
    {error && <FetchNotice {...result} />}
    {!data && busy && <p className="muted-copy" role="status">正在加载股票池…</p>}
    {data && !error && !data.total && <p className="muted-copy" role="status">暂无匹配的股票，可调整筛选条件或添加自选。</p>}
    {data && !error && data.total > 0 && <>
      <StockPoolTable rows={data.items} pending={pending} disabled={!!pending || busy || !!error}
        onManual={toggleManual} onFavorite={toggleFavorite} />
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
