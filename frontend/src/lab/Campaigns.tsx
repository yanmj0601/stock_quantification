import { Table } from './Shared';
import { Controls, CopyContext } from './Guidance';
import { number, researchLink, shortId, stamp, statusName, type Study } from './studies';

type Batch = {
  id: string; source: string; status: Study['status']; used: number; focus: string; reason: string;
  instruction: string; changed: boolean; summary?: string; passed?: number; near?: number;
  winner?: { score: number; version: string } | null;
};

const labels = { active: '已启用', waiting: '已达今日上限', paused: '已暂停', completed: '已完成', cancelled: '已终止' };
export type Campaign = {
  id: string; running: boolean; status: keyof typeof labels; objective: string; source: string; version: string;
  daily_batches: number; batch_size: number; today_batches: number; today_used: number;
  used: number; total: number; stalled: number; day: string; message: string; updated_at: string;
  guidance: string[]; batches: Batch[];
};

export default function Campaigns({ items, admin, refresh }: {
  items: Campaign[]; admin: boolean; refresh: () => void;
}) {
  return <>{items.map(item => {
    const recent = [...item.batches].reverse();
    const latest = recent[0];
    const changed = recent.find(b => b.changed);
    const history = JSON.stringify({ objective: item.objective, guidance: item.guidance, source: item.source,
      version: item.version, batches: recent.slice(0, 5) }, null, 2);
    const running = !['completed', 'cancelled'].includes(item.status);
    return <section className="lab-section" key={item.id}>
      <div className="lab-line">
        <h2>持续研究 · 单股择时　<span className={item.status === 'active' ? 'badge running' : 'badge watch'}>
          {item.status === 'active' ? (item.running ? '执行中' : '等待本机接续') : labels[item.status]}</span></h2>
        <CopyContext context={history} />
      </div>
      <p className="lab-copy">{item.objective}</p>
      <div className="lab-meta">
        <strong>今日 {item.today_batches} / {item.daily_batches} 批</strong>
        <strong>{item.today_used} / {item.daily_batches * item.batch_size} 轮</strong>
        <span>每批 {item.batch_size} 轮 · 北京时间 {item.day}</span>
        <span>累计 {item.total} 批 · {item.used} 轮</span>
      </div>
      <div className="lab-meta">
        <span>{item.id}</span>
        <span>研究起点 <a className="lab-link" href={researchLink(item.source)}>{shortId(item.version)}</a></span>
        <span>连续 {item.stalled} 批未更新起点</span>
        <span>计划更新 {stamp(item.updated_at)}</span>
      </div>
      <p className="lab-copy" role="status">{item.message}</p>
      {latest && <p className="lab-copy"><strong>第 {item.total} 批 · {latest.focus}　</strong>{latest.instruction}</p>}
      {changed && <p className="lab-copy">最近调整至{changed.focus} · {changed.reason}</p>}
      {item.guidance.length > 0 && <p className="lab-copy">最近引导 · {item.guidance[item.guidance.length - 1]}</p>}
      <Table size={4} headers={['批次与方向', '进度', '负责人判断', '合格 / 近似重复', 'V2 锁定分', '复盘']}
        empty="等待研究负责人确定首批方向。"
        rows={recent.map((b, i) => [
          <a className="lab-link" href={researchLink(b.id)}>第 {item.total - i} 批 · {b.focus}</a>,
          <>{b.used} / {item.batch_size}<small>{statusName[b.status]}</small></>,
          <div className="lab-copy">{b.reason}</div>, b.passed == null ? '—' : b.passed + ' / ' + b.near,
          b.winner ? number(b.winner.score, 3) : '—', <div className="lab-copy">{b.summary ?? '待复盘'}</div>,
        ])} />
      {admin && running && <details><summary>引导与控制整个计划</summary>
        <Controls campaign paused={item.status === 'paused'} onChange={refresh}
          url={'/api/research-campaigns/' + encodeURIComponent(item.id) + '/controls'} />
      </details>}
    </section>;
  })}</>;
}
