import { RefreshCw } from 'lucide-react';

export function FetchNotice({ error, busy, refresh, data }: {
  error?: string; busy: boolean; refresh: () => void; data?: unknown;
}) {
  if (error) return <div className="fetch-feedback" role="alert">
    <span>{error}{data != null && '。下方保留上次读取的内容。'}</span>
    <button type="button" disabled={busy} className="small-button" onClick={refresh}>重试</button></div>;
  if (busy && !data) return <p className="muted-copy" role="status">正在读取数据…</p>;
  return null;
}

export function Refresh({ busy, refresh }: { busy: boolean; refresh: () => void }) {
  return <button type="button" className="small-button" disabled={busy} onClick={refresh}>
    <RefreshCw size={13} aria-hidden="true" />刷新
  </button>;
}
