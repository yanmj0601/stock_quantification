import { useEffect, useState } from 'react';
import { apiGet } from '../api';
import './SecurityLifecycle.css';

type Action = {
  symbol: string; kind: string; effective_on: string; related: string[];
  activated: string[]; evidence: string; note: string;
};
type Report = {
  session: string | null; counts: Record<string, number>; events: Action[];
  review: Record<string, string>; halted: string[]; warnings: string[];
};
const labels: Record<string, string> = {
  rename: '改码', continuation: '合并后接续', conversion: '股份转换', spinoff: '分拆',
  exchange: '换股收购', cash: '现金收购', reuse: '代码复用', hold: '隔离待核', delisted: '退市',
};

function relation(event: Action) {
  if (event.activated.length) return '接续 ' + event.activated.join('、');
  if (!event.related.length) return '—';
  return (event.kind === 'exchange' ? '对价股 ' : '关联 ') + event.related.join('、');
}

export function LifecycleSummary({ report }: { report: Report }) {
  const pending = Object.entries(report.review);
  return <section className="panel lifecycle" aria-label="美股公司行动">
    <details>
      <summary>美股公司行动 <span>累计 {report.events.length} 条 · {report.session ?? '尚未核查'}</span></summary>
      <p className="inline-message">已归档或隔离的旧代码停止日常更新，原有历史行情仍保留。对价股不接入原股历史。</p>
      {report.halted.length > 0 && <p>全日停牌　{report.halted.join('、')}</p>}
      {pending.map(([symbol, reason]) => <p key={symbol}><strong>{symbol}</strong>　{reason}</p>)}
      {report.events.length > 0 && <div className="lifecycle-scroll"><table>
        <thead><tr><th>原代码</th><th>生效或核实日</th><th>处理方式</th><th>相关股票</th><th>核查说明</th></tr></thead>
        <tbody>{report.events.map(event => <tr key={event.symbol}>
          <th scope="row">{event.symbol}</th><td>{event.effective_on}</td>
          <td>{labels[event.kind] ?? event.kind}</td><td>{relation(event)}</td>
          <td>{event.note} <a href={event.evidence} rel="noopener noreferrer" target="_blank">查看依据</a></td>
        </tr>)}</tbody>
      </table></div>}
    </details>
    <div className="lifecycle-summary">{Object.entries(report.counts).map(([kind, n]) =>
      <span key={kind}>{labels[kind] ?? kind} {n}</span>)}
      <span>全日停牌 {report.halted.length}</span><span>目录待核 {pending.length}</span>
    </div>
    {report.warnings.map(message => <p role="status" key={message}>{message}</p>)}
  </section>;
}

export default function SecurityLifecycle({ refresh }: { refresh: number }) {
  const [report, setReport] = useState<Report>();
  const [error, setError] = useState('');
  useEffect(() => {
    const controller = new AbortController();
    apiGet<Report>('/api/data-sync/lifecycle', controller.signal).then(data => {
      if (!controller.signal.aborted) { setReport(data); setError(''); }
    }).catch((e: Error) => { if (!controller.signal.aborted) setError(e.message); });
    return () => controller.abort();
  }, [refresh]);
  if (error) return <p role="alert" className="auth-error">美股公司行动加载失败　{error}</p>;
  return report ? <LifecycleSummary report={report} /> : null;
}
