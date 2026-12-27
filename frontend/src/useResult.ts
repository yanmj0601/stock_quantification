import { useEffect, useState } from 'react';
import { apiGet } from './api';

/** 页面可见时轮询。切换地址时不复用上一课题的结果，不让迟到响应覆盖当前详情。 */
export function useResult<T>(path?: string, poll = false, interval = 15000,
  load: (url: string, signal: AbortSignal, previous?: T) => Promise<T> = apiGet<T>, refreshKey = 0) {
  const [result, setResult] = useState<{ path: string; data?: T; error?: string }>();
  const [revision, setRevision] = useState(0);
  const [busy, setBusy] = useState(false);
  const refresh = () => setRevision(value => value + 1);

  useEffect(() => {
    if (!path) return;
    const controller = new AbortController();
    let timer: ReturnType<typeof setTimeout>;
    let previous: T | undefined;
    async function read(url: string) {
      if (!document.hidden || !poll) {
        setBusy(true);
        try {
          const data = await load(url, controller.signal, previous);
          previous = data;
          if (!controller.signal.aborted) setResult({ path: url, data });
        } catch (e) {
          if (!controller.signal.aborted) setResult(previous => ({
            path: url, error: (e as Error).message, data: previous?.path === url ? previous.data : undefined,
          }));
        } finally {
          if (!controller.signal.aborted) setBusy(false);
        }
      }
      if (poll && !controller.signal.aborted) timer = setTimeout(() => void read(url), interval);
    }
    void read(path);
    return () => { controller.abort(); clearTimeout(timer); };
  }, [path, revision, poll, interval, load, refreshKey]);
  const current = result?.path === path ? result : undefined;
  return { data: current?.data, error: current?.error, busy: !!path && (busy || !current), refresh };
}
