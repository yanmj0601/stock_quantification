import { useEffect, useRef, useState, type FormEvent } from 'react';
import { Check, Copy, MessageSquare, Plus, Reply, Send, X } from 'lucide-react';
import { apiGet, apiPost } from '../api';
import { FetchNotice, Refresh } from '../components/FetchNotice';
import { useResult } from '../useResult';
import Experiments from './Experiments';
import './Research.css';

type Topic = { id: string; title: string; count: number; updated_at: string };
type Note = { seq: number; author: string; content: string; kind: string; created_at: string; reply_to: number | null };
type Detail = Topic & { notes: Note[] };
const base = '/api/research-topics';
const labels = new Map(Object.entries({
  experiment: '实验结果', goal: '研究目标', plan: '研究方案', progress: '进展', finding: '发现',
  decision: '方向调整', question: '待讨论', comment: '留言', summary: '结论',
}));
const time = (date: string) => new Date(date).toLocaleString('zh-CN', {
  month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', hour12: false,
});

function NewTopic({ close, created }: { close: () => void; created: (topic: Topic) => void }) {
  const [error, setError] = useState('');
  const [saving, setSaving] = useState(false);
  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    setSaving(true);
    try {
      created(await apiPost<Topic>(base, Object.fromEntries(form)));
    } catch (e) {
      setError((e as Error).message);
      setSaving(false);
    }
  }
  return <form className="topic-form" onSubmit={submit}>
    <h2>新建课题</h2>
    <label>课题名称<input name="title" maxLength={180} required autoFocus placeholder="用一句话描述研究问题" /></label>
    <label>研究目标<textarea name="content" required maxLength={20000} rows={5}
      placeholder="你想验证什么？有哪些资料、约束或衡量标准？" /></label>
    <p className="muted-copy">保存后可复制课题信息给 Codex。创建课题不会自动启动任务。</p>
    {error && <p className="auth-error" role="alert">{error}</p>}
    <div className="action-row">
      <button type="submit" className="primary-button" disabled={saving}>{saving ? '保存中…' : '保存课题'}</button>
      <button type="button" className="small-button" disabled={saving} onClick={close}>取消</button>
    </div>
  </form>;
}

export function Conversation({ topic, admin, refresh }: { topic: Detail; admin: boolean; refresh: () => void }) {
  const [content, setContent] = useState('');
  const [reply, setReply] = useState<Note>();
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState('');
  const [copy, setCopy] = useState<'idle' | 'done' | 'failed'>('idle');
  const input = useRef<HTMLTextAreaElement>(null);
  const goal = topic.notes[0];
  const prompt = '请接续本项目研究课题 ' + topic.id + '「' + topic.title + '」。先用 uv run python tools/research_log.py show '
    + topic.id + ' 阅读目标和讨论，按需要委派子智能体。请通过同一工具记录方案、关键证据、转向原因和结论，在重要决策前检查并回应最新留言。'
    + '用 uv run python tools/experiments.py list ' + topic.id + ' 核对已发布实验，重要实验保留复现材料并发布可公开的结果。';
  async function submit(event: FormEvent) {
    event.preventDefault();
    if (saving || !content.trim()) return;
    setSaving(true);
    setError('');
    try {
      await apiPost(base + '/' + topic.id + '/notes', { content, reply_to: reply?.seq });
      setContent('');
      setReply(undefined);
      refresh();
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setSaving(false);
    }
  }
  const notes = topic.notes.slice(1).reverse();
  return <article className="conversation">
    <header>
      <div><h2>{topic.title}</h2><span className="muted-copy">{topic.id} · {topic.count} 条记录</span></div>
      <button className="small-button" type="button" onClick={async () => {
        try { await navigator.clipboard.writeText(prompt); setCopy('done'); }
        catch { setCopy('failed'); }
      }}>{copy === 'done' ? <Check size={14} /> : <Copy size={14} />}{copy === 'done' ? '已复制' : '复制给 Codex'}</button>
    </header>
    {copy === 'failed' && <div role="alert">无法使用剪贴板，请手动复制<textarea readOnly value={prompt} /></div>}
    <section className="topic-goal" id="note-1"><strong>研究目标</strong><p>{goal?.content}</p></section>
    {notes.some(note => note.kind === 'experiment') && <Experiments topic={topic.id} revision={topic.count}/>}
    {admin && <form onSubmit={submit} className="comment-form">
      {reply && <div className="reply-preview"><span>回复 #{reply.seq} · {reply.author}　{reply.content}</span>
        <button type="button" aria-label="取消回复" disabled={saving} onClick={() => setReply(undefined)}><X size={14} /></button></div>}
      <textarea aria-label="参与讨论" ref={input} value={content} maxLength={20000} disabled={saving} required
        placeholder="补充资料、提出问题，或建议一个研究方向…" rows={2} onChange={e => setContent(e.target.value)} />
      <div><span className="muted-copy">留言对团队可见，Codex 下次读取时可查看。</span>
        <button type="submit" className="primary-button" disabled={saving || !content.trim()}>
          <Send size={14} />{saving ? '保存中…' : '发送留言'}</button></div>
      {error && <p className="auth-error" role="alert">{error}</p>}
    </form>}
    <h3>研究记录 <small>最近更新在前</small></h3>
    {!notes.length && <p className="muted-copy">尚无进展。将课题复制给 Codex 后，可在这里查看它提交的研究记录。</p>}
    <ol>{notes.map(note => <li id={'note-' + note.seq} key={note.seq} data-kind={note.kind}>
      <div className="note-head">
        <strong>{labels.get(note.kind) ?? note.kind}</strong><span>{note.author}</span>
        <time dateTime={note.created_at}>{time(note.created_at)} · #{note.seq}</time>
        {admin && <button type="button" disabled={saving} onClick={() => { setReply(note); input.current?.focus(); }}>
          <Reply size={13} />回复</button>}
      </div>
      {note.reply_to && <button className="note-ref" type="button" onClick={() =>
        document.getElementById('note-' + note.reply_to)?.scrollIntoView({ block: 'center' })}>
        ↳ #{note.reply_to}　{topic.notes[note.reply_to - 1]?.content}
      </button>}
      <p>{note.content}</p>
    </li>)}</ol>
  </article>;
}

// 长程课题只追加记录。轮询按上次读到的序号取增量，切换课题或手动刷新时重读全文。
export async function readDiscussion(url: string, signal: AbortSignal, previous?: Detail): Promise<Detail> {
  if (!previous) return apiGet<Detail>(url, signal);
  const next = await apiGet<Detail>(url + '?after=' + previous.count, signal);
  if (next.count < previous.count) return apiGet<Detail>(url, signal);
  if (!next.notes.length) return previous;
  return { ...next, notes: [...previous.notes, ...next.notes] };
}

function TopicView({ id, admin, reload, reloadKey }: { id: string; admin: boolean; reload: () => void; reloadKey: number }) {
  const result = useResult<Detail>(base + '/' + encodeURIComponent(id), true, 10000, readDiscussion);
  useEffect(() => { if (reloadKey) result.refresh(); }, [reloadKey]);
  return <><FetchNotice {...result} />
    {result.data && <Conversation topic={result.data} admin={admin && !result.error}
      refresh={() => { result.refresh(); reload(); }} />}</>;
}

export default function Research({ id, admin }: { id?: string; admin: boolean }) {
  const topics = useResult<Topic[]>(base, true);
  const [reloadKey, setReloadKey] = useState(0);
  const [newTopic, setNewTopic] = useState(false);
  const [search, setSearch] = useState('');
  // 刷新列表时维持正在阅读的课题，避免新留言顶替当前讨论。
  const [chosen, setChosen] = useState<string>();
  const first = topics.data?.[0]?.id;
  useEffect(() => { if (first && !chosen) setChosen(first); }, [first, chosen]);
  const active = id ?? chosen ?? first;
  return <div className="research-board">
    <aside className="topics">
      <header><h2>研究课题</h2><Refresh busy={topics.busy} refresh={() => { topics.refresh(); setReloadKey(k => k + 1); }} /></header>
      {admin && <button className="primary-button" type="button" onClick={() => setNewTopic(true)}>
        <Plus size={15} />新建课题</button>}
      <FetchNotice {...topics} />
      {topics.data && topics.data.length > 0 && <>
        <input type="search" value={search} aria-label="搜索课题" placeholder="搜索课题" onChange={e => setSearch(e.target.value)} />
        <nav aria-label="研究课题列表">{topics.data.filter(t => (t.title + t.id).toLowerCase().includes(search.trim().toLowerCase()))
          .map(t => <a key={t.id} href={'#/research/' + t.id} onClick={() => setNewTopic(false)}
            aria-current={!newTopic && t.id === active ? 'page' : undefined}>
            <strong>{t.title}</strong><span>{time(t.updated_at)} · {t.count} 条记录</span></a>)}</nav>
      </>}
    </aside>
    <section className="research-body">
      {newTopic && admin ? <NewTopic close={() => setNewTopic(false)} created={t => {
        setNewTopic(false); setSearch(''); topics.refresh(); window.location.hash = '/research/' + t.id;
      }} /> : active ? <TopicView key={active} id={active} admin={admin} reload={topics.refresh} reloadKey={reloadKey} />
        : topics.data && <div className="board-empty"><MessageSquare size={28} /><h2>还没有研究课题</h2>
          <p>{admin ? '新建一个课题，记录你想验证的问题。' : '管理员创建课题后，研究方案和进展会显示在这里。'}</p></div>}
    </section>
  </div>;
}
