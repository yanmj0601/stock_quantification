import { ArrowUpRight } from 'lucide-react';
import { CapabilitySummary, Comparison, FetchNotice, Refresh, Status } from '../lab/Shared';
import {
  basePath, researchLink, roundLink, roundNumber, roundStatus, shortId, trackName, useResult, type Catalog, type StudyRecord, type Track,
} from '../lab/studies';
import { PortfolioResult, type Portfolio } from '../lab/PortfolioResult';
import TimingResult, { type Timing } from '../lab/TimingResult';

function Replay({ path, track }: { path: string; track: Track }) {
  const result = useResult<Timing | Portfolio>(path);
  if (result.error || !result.data) return <FetchNotice {...result} />;
  if ('symbols' in result.data && track === 'timing') return <TimingResult path={path} report={result.data} />;
  if ('groups' in result.data && track === 'portfolio') return <PortfolioResult report={result.data} />;
  return <p role="alert" className="auth-error">该版本的回放与课题方向不符。</p>;
}

export default function StudyReplay({ track, id, version }: { track: Track; id?: string; version?: string }) {
  const catalog = useResult<Catalog>('/api/studies');
  const studies = catalog.data?.studies.filter(row => row.track === track) ?? [];
  const current = id ? studies.find(row => row.id === id) : studies.find(row => row.used > 0) ?? studies[0];
  const detail = useResult<StudyRecord>(current ? basePath(current.id) : undefined);
  const study = detail.data;
  const currentVersion = version ?? study?.selected ?? study?.rounds.at(-1)?.version;
  const round = study?.rounds.find(row => row.version === currentVersion);
  const path = study && round && basePath(study.id) + '/rounds/' + encodeURIComponent(round.version);
  return <div className="lab">
    <div className="lab-line">
      <div className="action-row">
        {!!studies.length && <label>课题 <select value={current?.id ?? ''} onChange={e => {
          const next = studies.find(row => row.id === e.target.value);
          if (next) window.location.hash = roundLink(next);
        }}>
          {!current && <option value="" disabled>选择课题</option>}
          {studies.map(row => <option key={row.id} value={row.id}>{row.title} · {row.id}</option>)}
        </select></label>}
        {!!study?.rounds.length && <label>版本 <select value={round?.version ?? ''}
          onChange={e => { window.location.hash = roundLink(study, e.target.value); }}>
          {!round && <option value="" disabled>选择版本</option>}
          {study.rounds.map((item, i) => <option value={item.version} key={item.version}>
            第 {roundNumber(study, item.version, i)} 轮 · {shortId(item.version)} · {roundStatus(study, item)}
          </option>)}
        </select></label>}
      </div>
      <Refresh busy={catalog.busy || detail.busy} refresh={() => { catalog.refresh(); detail.refresh(); }} />
    </div>
    <FetchNotice {...catalog} />
    <FetchNotice {...detail} />
    {catalog.data && !current && <div className="empty-state">
      <strong>{id ? '该方向未找到此课题。' : `尚无${trackName[track]}训练记录。`}</strong>
      <a className="lab-link" href="#/research">查看研究中心</a>
      {track === 'timing' && <a className="lab-link" href="#/stockPool">查看默认模拟策略的个股买卖点</a>}
    </div>}
    {study && <>
      <div className="lab-line">
        <div className="lab-meta"><Status status={study.status} />
          <span>训练回放 · {study.id}</span>
          {study.portfolio_rebalance && <span className="badge watch">20 个起点中仅展示偏移 0</span>}
          <span>快照 <code title={study.snapshot}>{shortId(study.snapshot)}</code></span>
        </div>
        <a className="lab-link" href={researchLink(study.id)}>查看研究过程 <ArrowUpRight size={13} /></a>
      </div>
      {round && path ? <>
        <details className="lab-diff" key={path + '-diff'}>
          <summary>{round.hypothesis} · 查看版本差异</summary>
          <p className="lab-copy">{round.changes}</p>
          {!!round.reasons.length && <p className="lab-warning">{round.reasons.join(' · ')}</p>}
          <CapabilitySummary profile={round.v2} />
          <Comparison metrics={round.metrics} baseline={round.baseline} />
        </details>
        <Replay key={path} track={track} path={path} />
      </> : <p role="status">{version ? '课题中没有此版本，请重新选择。' : '该课题尚未产出可回放的版本。'}</p>}
    </>}
  </div>;
}
