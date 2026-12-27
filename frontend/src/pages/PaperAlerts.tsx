import { useState } from 'react';
import { apiPost } from '../api';
import type { Report } from './paperTypes';

const names: Record<string, string> = {failure: '计算异常', missing: '行情待核', loss: '单日亏损', drawdown: '回撤', relative: '落后基准'};
export default function PaperAlerts({ report, admin }: { report: Report; admin: boolean }) {
  const [error, setError] = useState('');
  const [pending, setPending] = useState('');
  const [history, setHistory] = useState(false);
  const { alerts, account } = report;
  const open = alerts.filter(a => !a.resolved_at);
  const rows = history ? alerts : open;
  async function create(id: string) {
    if (pending) return;
    setPending(id); setError('');
    try {
      const target = await apiPost<{topic_id: string}>(`/api/paper-accounts/${account.key}/alerts/${id}/topic`, {});
      window.location.hash = '/research/' + target.topic_id;
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setPending('');
    }
  }
  if (!alerts.length) return null;
  return <section className="paper-alerts">
    <div className="paper-heading"><strong>运行提醒 · {open.length} 项未解除</strong>
      {alerts.length > open.length && <button className="small-button" onClick={() => setHistory(!history)}>
        {history ? '只看未解除' : '查看近期记录'}</button>}</div>
    {error && <p role="alert">{error}</p>}
    {rows.map(a => <div key={a.id} className="paper-notice">
      <span className={a.resolved_at ? 'badge' : 'badge watch'}>{a.resolved_at ? '已解除' :
        a.kind === 'failure' && a.occurrences >= 3 ? '连续失败' : names[a.kind] ?? '提醒'}</span>
      <div><b>{a.message}</b>
        <small>{new Date(a.updated_at).toLocaleString('zh-CN')} · 记录 {a.occurrences} 次</small></div>
      {a.topic_id ? <a href={'#/research/' + a.topic_id}>查看课题</a> :
        admin && <button className="small-button" disabled={!!pending} onClick={() => create(a.id)}>
          {pending === a.id ? '正在创建…' : '转为研究课题'}</button>}
    </div>)}
    <small>提醒只用于复盘，不会自动更换策略、启动研究或交易。</small>
  </section>;
}
