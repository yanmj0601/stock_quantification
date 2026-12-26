import { useEffect, useState, type FormEvent } from 'react';
import { apiGet, apiPost, apiPatch } from '../api';

export type User = { username: string; role: 'admin' | 'user'; active: number; created_at: number };

export default function Users() {
  const [users, setUsers] = useState<User[]>([]);
  const [username, setUsername] = useState('');
  const [password, setPassword] = useState('');
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const load = (signal?: AbortSignal) => apiGet<User[]>('/api/users', signal).then(setUsers);
  useEffect(() => {
    const controller = new AbortController();
    void load(controller.signal).catch(e => { if (!controller.signal.aborted) setError(e.message); });
    return () => controller.abort();
  }, []);
  async function create(event: FormEvent) {
    event.preventDefault(); setBusy(true); setError('');
    try { await apiPost('/api/users', { username, password }); setUsername(''); setPassword(''); await load(); }
    catch (e) { setError((e as Error).message); }
    finally { setBusy(false); }
  }
  async function toggle(user: User) {
    setBusy(true); setError('');
    try { await apiPatch(`/api/users/${encodeURIComponent(user.username)}`, { active: !user.active }); await load(); }
    catch (e) { setError((e as Error).message); }
    finally { setBusy(false); }
  }
  return <div className="user-management">
    <div className="auth-panel"><h2>添加用户</h2>
      <form className="user-create-form" onSubmit={create}>
        <label>用户名<input value={username} onChange={e => setUsername(e.target.value)} required pattern="[A-Za-z0-9_.-]+" maxLength={64} autoComplete="off" placeholder="英文、数字、下划线" /></label>
        <label>初始密码<input type="password" value={password} onChange={e => setPassword(e.target.value)} required minLength={8} maxLength={128} autoComplete="new-password" placeholder="至少 8 位" /></label>
        <button type="submit" disabled={busy}>{busy ? '处理中…' : '添加用户'}</button>
      </form>
      {error && <p role="alert" className="auth-error">{error}</p>}
    </div>
    <div className="auth-panel"><h2>用户列表</h2><div className="table-wrap"><table className="data-table"><thead><tr><th>用户名</th><th>角色</th><th>状态</th><th>创建时间</th><th>操作</th></tr></thead>
      <tbody>{users.map(user => <tr key={user.username}><td>{user.username}</td><td>{user.role === 'admin' ? '管理员' : '普通用户'}</td><td>{user.active ? '启用' : '停用'}</td><td>{new Date(user.created_at * 1000).toLocaleString('zh-CN')}</td><td>{user.role !== 'admin' && <button className="small-button" type="button" disabled={busy} onClick={() => toggle(user)}>{user.active ? '停用' : '启用'}</button>}</td></tr>)}</tbody>
    </table></div></div>
  </div>;
}
