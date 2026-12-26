import { useState, type FormEvent } from 'react';
import { Activity, ShieldCheck } from 'lucide-react';
import { apiPost, setAuthToken } from '../api';
import { loginCredentials, loginValidationMessage } from '../loginForm';
import type { User } from './Users';

export default function Login({ onLogin }: { onLogin: (user: User) => void }) {
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const credentials = loginCredentials(new FormData(event.currentTarget));
    const validation = loginValidationMessage(credentials);
    if (validation) { setError(validation); return; }
    setBusy(true); setError('');
    try {
      const result = await apiPost<{ token: string; user: User }>('/api/auth/login', credentials);
      setAuthToken(result.token); onLogin(result.user);
    } catch (e) { setError((e as Error).message); }
    finally { setBusy(false); }
  }
  return <main className="login-screen"><div className="login-intro"><div className="login-brand"><Activity size={32} /> EvoQuant</div><p className="login-kicker">QUANTITATIVE RESEARCH</p><h1>从研究出发，<br />让决策有据可依。</h1><p>单股择时与组合持仓 · 策略研究与回放</p></div>
    <section className="login-card"><ShieldCheck size={28} /><h2>登录研究平台</h2><form onSubmit={submit}>
      <label>用户名<input name="username" autoFocus autoComplete="username" required maxLength={64} /></label>
      <label>密码<input name="password" type="password" autoComplete="current-password" required maxLength={128} /></label>
      {error && <p className="auth-error" role="alert">{error}</p>}
      <button disabled={busy} type="submit">{busy ? '正在登录…' : '登录'}</button>
    </form><div className="login-note">需要账户？请联系平台管理员。</div></section></main>;
}
