import { useEffect, useRef, useState } from 'react';
import { apiGet, apiPost } from '../api';

export type Task = {
  id: string; kind: string; resource_id: string | null; status: string; phase?: string;
  progress_completed?: number; progress_total?: number | null; progress_unit?: string | null;
  progress?: number | null; error_message?: string | null; error_code?: string | null;
  created_at: string; retry_of?: string | null;
};
export const taskActive = (status: string) => ['queued', 'running', 'cancelling'].includes(status);
const retryable = (task: Task) => task.kind === 'bar_sync'
  && ['partial', 'failed', 'cancelled', 'timed_out', 'interrupted'].includes(task.status);

export function visibleTasks(tasks: Task[]) {
  const bars = tasks.filter(task => task.kind === 'bar_sync');
  const retried = new Set(bars.map(task => task.retry_of));
  return bars.filter(task => taskActive(task.status) || (retryable(task) && !retried.has(task.id)));
}

export const taskNames: Record<string, string> = {
  queued: '等待开始', running: '正在运行', cancelling: '正在取消', succeeded: '已完成',
  partial: '部分完成', blocked: '条件不满足', failed: '执行失败', cancelled: '已取消',
  timed_out: '执行超时', interrupted: '已中断',
};
const phases: Record<string, string> = {
  loading: '读取行情', preparing: '准备数据', computing: '计算中',
  saving: '保存结果', syncing: '同步行情', downloading: '同步行情', checked: '数据检查完成', running: '计算中',
};

export function TaskStatus({ task, pending, onCancel, onRetry }: {
  task: Task; pending?: boolean; onCancel: () => void; onRetry: () => void;
}) {
  const active = task.kind === 'bar_sync' && taskActive(task.status);
  const ratio = task.progress != null && Number.isFinite(task.progress) ? Math.min(1, Math.max(0, task.progress)) : null;
  return <div className="data-detail" aria-label="任务状态">
    <p><strong>{taskNames[task.status] ?? task.status}</strong>{task.phase ? ` · ${phases[task.phase] ?? task.phase}` : ''}
      {ratio != null && task.progress_total ? ` · ${task.progress_completed ?? 0} / ${task.progress_total} · ${Math.round(ratio * 100)}%` : ''}</p>
    {active && ratio != null && !!task.progress_total && <progress aria-label="任务进度" value={ratio} max={1} />}
    <p className="inline-message">任务编号：{task.id}{task.retry_of ? ` · 重试自 ${task.retry_of}` : ''}</p>
    {task.error_message && <p role="alert" className="inline-message">{task.error_message}</p>}
    {!task.error_message && task.error_code && <p role="alert" className="inline-message">{['process_restarted', 'worker_lost'].includes(task.error_code) ? '服务重启或执行心跳丢失，任务已中断。' : task.error_code === 'deadline_exceeded' ? '任务已达到服务端执行期限。' : task.error_code}</p>}
    {active && task.status === 'cancelling' && <p className="inline-message">取消请求已保存，等待当前计算步骤或外部请求结束。</p>}
    <div className="action-row">
      {active && task.status !== 'cancelling' && <button type="button" className="small-button" disabled={pending} onClick={onCancel}>取消任务</button>}
      {retryable(task) && <button type="button" className="small-button" disabled={pending} onClick={onRetry}>重试任务</button>}
    </div>
    {retryable(task) && <p className="inline-message">重试会使用当前缓存为失败和未处理的标的新建同步任务，保留原记录。</p>}
  </div>;
}

/** 页面切换后仍从持久任务列表恢复状态；网络失败不等同任务失败。 */
export default function TaskCenter({ refreshKey = 0, onFinished, onRetried }: {
  refreshKey?: number; onFinished?: (task: Task) => void;
  onRetried?: (task: Task) => void;
}) {
  const [tasks, setTasks] = useState<Task[]>([]);
  const [error, setError] = useState('');
  const [pending, setPending] = useState<string | null>(null);
  const [revision, setRevision] = useState(0);
  const previous = useRef(new Map<string, string>());
  const callbacks = useRef({ onFinished, onRetried });
  callbacks.current = { onFinished, onRetried };
  useEffect(() => {
    const controller = new AbortController();
    let timer: ReturnType<typeof setTimeout>;
    async function read() {
      if (document.hidden) {
        timer = setTimeout(read, 5000);
        return;
      }
      try {
        const rows = await apiGet<Task[]>('/api/tasks?kind=bar_sync&limit=10', controller.signal);
        if (controller.signal.aborted) return;
        setTasks(rows); setError('');
        for (const row of rows) {
          const prior = previous.current.get(row.id);
          previous.current.set(row.id, row.status);
          if (!taskActive(row.status) && prior && taskActive(prior)) callbacks.current.onFinished?.(row);
        }
        if (rows.some(row => taskActive(row.status))) timer = setTimeout(read, 2000);
      } catch (e) {
        if (controller.signal.aborted) return;
        setError(`任务状态读取失败：${(e as Error).message}。将自动重试。`);
        timer = setTimeout(read, 5000);
      }
    }
    void read();
    return () => { controller.abort(); clearTimeout(timer); };
  }, [refreshKey, revision]);
  async function act(task: Task, action: 'cancel' | 'retry') {
    setPending(task.id); setError('');
    try {
      const next = await apiPost<Task>(`/api/tasks/${encodeURIComponent(task.id)}/${action}`, {});
      if (action === 'retry') callbacks.current.onRetried?.(next);
      setRevision(value => value + 1);
    } catch (e) { setError((e as Error).message); }
    finally { setPending(null); }
  }
  const visible = visibleTasks(tasks);
  if (!visible.length && !error) return null;
  return <>
    {error && <p role="alert" className="auth-error">{error}</p>}
    {visible.length > 0 && <strong>后台任务 · 最近 10 条中的活动任务和可重试记录</strong>}
    {visible.map(task => <TaskStatus key={task.id} task={task} pending={pending !== null}
      onCancel={() => void act(task, 'cancel')} onRetry={() => void act(task, 'retry')} />)}
  </>;
}
