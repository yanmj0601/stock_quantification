import Campaigns from '../lab/Campaigns';
import { useState } from 'react';
import { ArrowLeft, ArrowUpRight } from 'lucide-react';
import {
  basePath, percent, researchLink, shortId, stamp, trackName, useResult, type Catalog, type Role, type StudyRecord,
} from '../lab/studies';
import { FetchNotice, Kpis, Refresh, Status, Table, Versions } from '../lab/Shared';
import Guidance, { CopyContext } from '../lab/Guidance';
import { Comparison, Evolution } from '../lab/Exploration';
import EvaluationAudit, { type AuditRun } from '../lab/EvaluationAudit';
import PortfolioDiagnostics from '../lab/PortfolioDiagnostics';
import ReviewPanel from '../lab/Review';

const events: Record<string, string> = {
  created: '创建课题', hypothesis: '提出假设', started: '开始实验', failed: '实验失败',
  result: '实验结果', insight: '复盘', paused: '暂停', resumed: '恢复', cancelled: '终止',
  guide: '人工引导', locked: '锁定策略', no_candidate: '无合格候选', summary: '工作摘要', recovered: '恢复进度',
};

// 只识别摘要中常用的粗体文本，不解析 HTML、图片或远程链接。
function Summary({ text }: { text: string }) {
  return <>{text.replace(/\n{2,}/g, '\n').split(/\*\*([^*\n]+)\*\*/g).map((part, i) =>
    i % 2 ? <strong key={i}>{part}</strong> : part)}</>;
}

function Roles({ roles, study }: { roles: Role[]; study: StudyRecord }) {
  const [roleId, setRoleId] = useState('');
  const log = [...study.events].reverse();
  const researcher = study.portfolio_study || study.portfolio_rebalance ? 'portfolio' : study.exploration ? 'timing' : null;
  const studyRoles = roles.filter(role => role.id !== 'evaluator' && (!researcher || role.id === researcher));
  const timeline = log.filter(row => !roleId || row.role === roleId);
  const automatic: Record<string, string> = researcher
    ? { lead: '研究调度', analyst: '自动复盘', market: '行情核验', engineer: '公式执行' } : {};
  const roleName = (id: string) => automatic[id] ?? roles.find(item => item.id === id)?.name ??
    ({ human: '人工', system: '执行器' } as Record<string, string>)[id] ?? id;
  return <section className="lab-section">
    <div className="lab-line"><h2>Agent 工作摘要</h2>
      <select aria-label="筛选工作记录" value={roleId} onChange={e => setRoleId(e.target.value)}>
        <option value="">全部工作记录</option>
        {[...new Set([...studyRoles.map(row => row.id), ...log.map(row => row.role)])].map(id =>
          <option value={id} key={id}>{roleName(id)}</option>)}
      </select>
    </div>
    <div className="lab-roles">{studyRoles.map(role => {
      const latest = log.find(row => row.role === role.id);
      return <button type="button" key={role.id} aria-pressed={role.id === roleId}
        onClick={() => setRoleId(role.id === roleId ? '' : role.id)}>
        <strong>{role.name}</strong>
        <span><Summary text={latest?.summary ?? role.duty} /></span>
        <small>{latest ? stamp(latest.at) : role.id === 'reviewer' ? '独立审阅' : '暂无工作记录'}</small>
      </button>;
    })}</div>
    <Table key={roleId} size={8} headers={['时间', '参与者', '动作', '工作内容', '版本']}
      empty="本筛选条件下暂无公开工作记录。"
      rows={timeline.map(row => [stamp(row.at), roleName(row.role), events[row.kind] ?? row.kind,
        <div className="lab-copy"><Summary text={row.summary} /></div>, row.version ? <code title={row.version}>{shortId(row.version)}</code> : '—'])} />
  </section>;
}

export function Overview({ catalog, runs = [], admin = false, refresh = () => {} }: {
  catalog: Catalog; runs?: AuditRun[]; admin?: boolean; refresh?: () => void;
}) {
  const [query, setQuery] = useState('');
  const [track, setTrack] = useState('');
  const studies = catalog.studies;
  const filtered = studies.filter(row => (!track || row.track === track)
    && (row.title + ' ' + row.id).toLowerCase().includes(query.trim().toLowerCase()));
  return <>
    <Kpis items={[
      ['研究课题', studies.length], ['研究中', studies.filter(row => row.status === 'active').length],
      ['已暂停', studies.filter(row => row.status === 'paused').length],
      ['已锁定版本', studies.filter(row => row.status === 'locked').length],
    ]} />
    <Campaigns items={catalog.campaigns ?? []} admin={admin} refresh={refresh} />
    <Comparison entries={catalog.explorations ?? []} />
    <EvaluationAudit runs={runs} />
    <section className="lab-section">
      <div className="lab-line"><h2>课题列表</h2>
        <div className="action-row">
          <select aria-label="研究方向" value={track} onChange={e => setTrack(e.target.value)}>
            <option value="">全部方向</option><option value="timing">单股择时</option><option value="portfolio">组合持仓</option>
          </select>
          <input type="search" aria-label="按标题或编号搜索" placeholder="搜索课题标题或编号" value={query} onChange={e => setQuery(e.target.value)} />
        </div>
      </div>
      <Table key={track + query} headers={['课题 / 编号', '研究方向', '状态', '已用 / 预算', '锁定版本', '最近更新', '详情']}
        rows={filtered.map(study => [
          <><a className="lab-link lab-copy" href={researchLink(study.id)}>{study.title}</a><small>{study.id}</small></>,
          trackName[study.track], <Status status={study.status} />, `${study.used} / ${study.budget}`,
          study.selected ? <code title={study.selected}>{shortId(study.selected)}</code> : '—', stamp(study.updated_at),
          <a href={researchLink(study.id)} className="lab-link">查看课题 <ArrowUpRight size={13} /></a>,
        ])} empty={studies.length ? '没有匹配的课题。' : '尚未创建课题。请在 Codex 中描述研究目标和实验预算，创建后在此查看进展。'} />
    </section>
  </>;
}

export function StudyDetail({ study, roles, admin, onChange }: {
  study: StudyRecord; roles: Role[]; admin: boolean; onChange: (next: StudyRecord) => void;
}) {
  return <>
    <div className="lab-line">
      <h2>{study.title}　<Status status={study.status} /></h2>
      <CopyContext key={study.context} context={study.context} />
    </div>
    {study.campaign && <p className="lab-copy">所属计划 <a className="lab-link" href="#/research">{study.campaign}</a>
      ，跨批次引导和暂停请在研究总览操作。</p>}
    <p className="lab-copy">{study.objective}</p>
    <div className="lab-meta">
      <span>{trackName[study.track]} · {study.id}</span><span>预算 {study.used} / {study.budget}</span>
      <span>数据快照 <code title={study.snapshot}>{shortId(study.snapshot)}</code></span>
      <span>更新于 {stamp(study.updated_at)}</span>
    </div>
    {study.slot && <div className="lab-meta">
      <span>{{ model: '独立模型', rank: '仅调整排名', exit: '仅调整普通退出' }[study.slot]}</span>
      <span>最大回撤上限 {percent(study.max_drawdown)}</span>
      <span>最小年化改善 {percent(study.min_improvement)}</span>
      {study.track === 'timing' && <span>硬止损 {percent(study.hard_stop)}</span>}
      {study.patience != null && <span>连续无改善 {study.stale ?? 0} / {study.patience}</span>}
    </div>}
    {admin && ['active', 'paused'].includes(study.status) && <Guidance study={study} onChange={onChange} />}
    {study.exploration && <Evolution data={study.exploration} id={study.id} />}
    <PortfolioDiagnostics study={study} />
    <Roles roles={roles} study={study} />
    <section className="lab-section">
      <h2>实验版本与对照</h2>
      <Versions study={study} />
    </section>
    <section className="lab-section">
      <h2>研究经验 · {study.memory.length} 条</h2>
      {study.memory.length > 0 ? <ol>{study.memory.map((text, i) => <li className="lab-copy" key={i}><Summary text={text} /></li>)}</ol>
        : <p className="muted-copy">尚无沉淀的研究经验。</p>}
    </section>
    {admin && study.status === 'locked' && <ReviewPanel study={study} />}
  </>;
}

export default function Research({ id, admin }: { id?: string; admin: boolean }) {
  const audits = useResult<{ runs: AuditRun[] }>(id ? undefined : '/api/evaluation-audits');
  const catalog = useResult<Catalog>('/api/studies', !id);
  const detail = useResult<StudyRecord>(id ? basePath(id) : undefined, true);
  return <div className="lab">
    <div className="lab-line">
      {id ? <a className="lab-link" href="#/research"><ArrowLeft size={14} />全部课题</a>
        : <h2>研究总览</h2>}
      <Refresh busy={catalog.busy || detail.busy || audits.busy} refresh={() => { catalog.refresh(); detail.refresh(); audits.refresh(); }} />
    </div>
    <FetchNotice {...catalog} />
    <FetchNotice {...detail} />
    {!id && audits.error && <FetchNotice {...audits} />}
    {!id && catalog.data && <Overview catalog={catalog.data} runs={audits.data?.runs} admin={admin && !catalog.error} refresh={catalog.refresh} />}
    {id && detail.data && <StudyDetail key={id} study={detail.data}
      roles={catalog.data?.roles ?? []} admin={admin && !detail.error} onChange={detail.replace} />}
  </div>;
}
