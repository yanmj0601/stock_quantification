// 生产默认同源访问Nginx；源码开发时仍允许直连本机后端。
const API_BASE = import.meta.env.VITE_API_BASE ?? (import.meta.env.DEV ? "http://127.0.0.1:8000" : "");

export function setAuthToken(token: string | null) {
  if (token) sessionStorage.setItem('evoquant-token', token);
  else sessionStorage.removeItem('evoquant-token');
}

function authHeaders(): Record<string, string> {
  const token = sessionStorage.getItem('evoquant-token');
  return token ? { Authorization: `Bearer ${token}` } : {};
}

async function readError(response: Response, path: string): Promise<Error> {
  if (response.status === 401 && path !== 'POST /api/auth/login') {
    setAuthToken(null);
    window.dispatchEvent(new Event('auth-expired'));
  }
  try {
    const payload = await response.json();
    if (typeof payload.detail === "string") {
      return new Error(payload.detail);
    }
    if (Array.isArray(payload.detail)) {
      const labels: Record<string, string> = { username: '用户名', password: '密码' };
      const messages = payload.detail.slice(0, 5).map((item: { loc?: (string | number)[]; type?: string; msg?: string }) => {
        const field = String(item.loc?.at(-1) ?? '请求');
        const label = labels[field] ?? field;
        if (field === 'username' && item.type === 'string_pattern_mismatch') return '用户名只能包含英文字母、数字、下划线、点和连字符，请填写登录账号而非邮箱。';
        if (item.type === 'missing' || item.type === 'string_too_short') return `请填写${label}。`;
        if (item.type === 'string_too_long' && field === 'password') return '密码长度不能超过128个字符。';
        if (item.type === 'string_too_long' && field === 'username') return '用户名长度不能超过64个字符。';
        return `${label}：${item.msg ?? '字段格式不正确'}`;
      });
      if (messages.length) return new Error(messages.join('；'));
    }
  } catch {
    // 响应体不是 JSON 时，只保留当前失败请求的关键信息。
  }
  return new Error(`${path} failed with ${response.status}`);
}

export async function apiGet<T>(path: string, signal?: AbortSignal): Promise<T> {
  const response = await fetch(`${API_BASE}${path}`, { headers: authHeaders(), signal });
  if (!response.ok) throw await readError(response, `GET ${path}`);
  return response.json();
}

export async function apiPost<T>(path: string, body: unknown, signal?: AbortSignal): Promise<T> {
  const response = await fetch(`${API_BASE}${path}`, {
    method: "POST",
    headers: { "Content-Type": "application/json", ...authHeaders() },
    body: JSON.stringify(body),
    signal,
  });
  if (!response.ok) throw await readError(response, `POST ${path}`);
  return response.json();
}

export async function apiPatch<T>(path: string, body: unknown): Promise<T> {
  const response = await fetch(`${API_BASE}${path}`, {
    method: "PATCH",
    headers: { "Content-Type": "application/json", ...authHeaders() },
    body: JSON.stringify(body),
  });
  if (!response.ok) throw await readError(response, `PATCH ${path}`);
  return response.json();
}

export async function apiDelete(path: string): Promise<void> {
  const response = await fetch(`${API_BASE}${path}`, {
    method: "DELETE",
    headers: authHeaders(),
  });
  if (!response.ok) throw await readError(response, `DELETE ${path}`);
}
