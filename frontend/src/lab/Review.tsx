import { useState } from 'react';
import { apiPost } from '../api';
import { basePath, stamp, useResult, type StudyRecord } from './studies';
import { FetchNotice, Refresh } from './Shared';

const reviewLabel = {
  pending: '待评审', passed: '评审通过', failed: '评审未通过', approved: '人工已批准',
  rejected: '人工已拒绝', revoked: '批准已撤销', expired: '已过期',
};
type Review = {
  status: keyof typeof reviewLabel; summary: string; snapshot: string; version: string;
  start?: string; end?: string; expires?: string;
  decisions?: { action: Decision; at: string; user: string; note: string }[];
};
const decisionLabel = { approve: '记录批准', reject: '记录拒绝', revoke: '撤销批准' };
type Decision = keyof typeof decisionLabel;

export function ReviewDecision({ study, review, refresh }: {
  study: StudyRecord; review: Review; refresh: () => void;
}) {
  const [action, setAction] = useState<Decision>();
  const [note, setNote] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [updated, setUpdated] = useState<Review>();
  const current = updated ?? review;
  const same = current.version === study.selected && current.snapshot === study.snapshot;
  const allowed: Decision[] = !same || study.status !== 'locked' ? []
    : current.status === 'approved' ? ['revoke'] : current.status === 'passed' ? ['approve', 'reject']
      : current.status === 'failed' ? ['reject'] : [];

  async function submit() {
    if (!action || !allowed.includes(action) || !note.trim() || busy) return;
    setBusy(true); setError('');
    try {
      const next = await apiPost<Review>(basePath(study.id) + '/decisions', {
        action, note: note.trim(), version: current.version, snapshot: current.snapshot,
      });
      setUpdated(next); setAction(undefined); setNote(''); refresh();
    } catch (e) { setError((e as Error).message); }
    finally { setBusy(false); }
  }

  return <>
    <p role="status"><strong>{reviewLabel[current.status]}</strong> · {current.summary}</p>
    <p className="muted-copy">版本 <code>{current.version}</code><br/>快照 <code>{current.snapshot}</code></p>
    {current.start && <p className="muted-copy">评审区间 {current.start} 至 {current.end} · 有效期至 {current.expires}</p>}
    {!!current.decisions?.length && <ol>{current.decisions.map((row, i) =>
      <li key={i}>{stamp(row.at)} · {row.user} · {decisionLabel[row.action]} · {row.note}</li>)}</ol>}
    {!same && <p className="lab-warning">评审记录与当前锁定版本或快照不一致，请刷新后再次核对。</p>}
    <p className="muted-copy">人工决定仅记入审阅记录。不会替换正式机器人、发送委托或回传至研究上下文。</p>
    <div className="action-row">
      {allowed.map(key => <button key={key} type="button" className="small-button" disabled={busy}
        aria-pressed={key === action} onClick={() => setAction(key)}>{decisionLabel[key]}</button>)}
    </div>
    {action && allowed.includes(action) && <form className="lab-form" onSubmit={event => { event.preventDefault(); void submit(); }}>
      <label>决定理由<textarea required maxLength={1000} disabled={busy} value={note} onChange={e => setNote(e.target.value)} /></label>
      <div className="action-row">
        <button className="primary-button" disabled={busy || !note.trim()}>确认{decisionLabel[action]}</button>
        <button className="small-button" disabled={busy} type="button" onClick={() => setAction(undefined)}>取消操作</button>
      </div>
    </form>}
    {error && <p className="auth-error" role="alert">{error}</p>}
  </>;
}

export default function ReviewPanel({ study }: { study: StudyRecord }) {
  const [open, setOpen] = useState(false);
  const result = useResult<Review>(open ? basePath(study.id) + '/review' : undefined);
  return <details className="lab-section" onToggle={e => setOpen(e.currentTarget.open)}>
    <summary>独立评审与人工决定 · 仅管理员可见</summary>
    {open && <>
      <Refresh {...result} />
      <FetchNotice {...result} />
      {!result.error && result.data && <ReviewDecision
        key={result.data.version + result.data.snapshot + result.data.status} study={study} review={result.data} refresh={result.refresh} />}
    </>}
  </details>;
}
