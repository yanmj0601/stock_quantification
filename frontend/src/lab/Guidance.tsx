import { useState } from 'react';
import { Copy } from 'lucide-react';
import { apiPost } from '../api';
import { basePath, type StudyRecord } from './studies';

export function CopyContext({ context }: { context: string }) {
  const [message, setMessage] = useState('');
  const [fallback, setFallback] = useState(false);
  async function copy() {
    try {
      await navigator.clipboard.writeText(context);
      setFallback(false); setMessage('已复制研究上下文，可粘贴到 Codex。');
    } catch {
      setFallback(true); setMessage('浏览器未允许自动复制，请手动复制以下内容。');
    }
  }
  return <div>
    <button type="button" className="small-button" onClick={copy} disabled={!context}>
      <Copy size={13} aria-hidden="true" />复制给 Codex
    </button>
    {message && <p className="muted-copy" role="status">{message}</p>}
    {fallback && <textarea rows={5} readOnly value={context} aria-label="研究上下文" onFocus={e => e.target.select()} />}
  </div>;
}

const studyControls = { guide: '提交引导', pause: '暂停课题', resume: '恢复课题', cancel: '终止课题' };
type Control = keyof typeof studyControls;

export default function Guidance({ study, onChange }: { study: StudyRecord; onChange: (next: StudyRecord) => void }) {
  return <Controls<StudyRecord> paused={study.status === 'paused'} onChange={onChange}
    url={basePath(study.id) + '/controls'} />;
}

export function Controls<T>({ paused, url, campaign, onChange }: {
  paused: boolean; url: string; campaign?: boolean; onChange: (next: T) => void;
}) {
  const controls = campaign
    ? { guide: '提交计划引导', pause: '暂停计划', resume: '恢复计划', cancel: '终止计划' } : studyControls;
  const [note, setNote] = useState('');
  const [pending, setPending] = useState(false);
  const [confirm, setConfirm] = useState(false);
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');

  async function control(action: Control) {
    if (pending || (action === 'guide' && !note.trim())) return;
    setPending(true); setError(''); setNotice('');
    try {
      const next = await apiPost<T>(url, { action, note: note.trim() });
      setNote(''); setConfirm(false); onChange(next); setNotice('已保存操作 · ' + controls[action]);
    } catch (e) { setError((e as Error).message); }
    finally { setPending(false); }
  }
  const toggle = paused ? 'resume' : 'pause';
  return <div className="lab-form">
    <label>人工引导与操作说明
      <textarea maxLength={1000} rows={2} disabled={pending} value={note} onChange={e => setNote(e.target.value)}
        placeholder="例如，下一轮只研究缩量回调中的减仓，保留原有建仓条件。" />
    </label>
    {confirm
      ? <div className="lab-line"><span>终止后保留研究记录且无法继续此{campaign ? '计划' : '课题'}。</span>
        <button type="button" className="small-button danger" disabled={pending} onClick={() => void control('cancel')}>确认终止</button>
        <button type="button" className="small-button" disabled={pending} onClick={() => setConfirm(false)}>返回</button></div>
      : <div className="action-row">
        <button type="button" className="primary-button" disabled={!note.trim() || pending} onClick={() => void control('guide')}>{controls.guide}</button>
        <button type="button" className="small-button" disabled={pending} onClick={() => void control(toggle)}>{controls[toggle]}</button>
        <button type="button" className="small-button danger" disabled={pending} onClick={() => setConfirm(true)}>{controls.cancel}</button>
      </div>}
    {error && <p role="alert" className="auth-error">{error}</p>}
    {notice && <p role="status">{notice}</p>}
  </div>;
}
