import { after, test } from 'node:test';
import assert from 'node:assert/strict';
import { createServer } from 'vite';

const server = await createServer({ server: { middlewareMode: true, hmr: false }, appType: 'custom', optimizeDeps: { noDiscovery: true } });
after(() => server.close());

test('登录从表单实际值读取，用户名去首尾空白，密码保持原样', async () => {
  const { loginCredentials } = await server.ssrLoadModule('/src/loginForm.ts');
  const data = new FormData();
  data.set('username', '  admin\t'); data.set('password', ' secret with spaces ');
  assert.deepEqual(loginCredentials(data), { username: 'admin', password: ' secret with spaces ' });
});

test('无效登录字段在提交前给出中文原因', async () => {
  const { loginValidationMessage } = await server.ssrLoadModule('/src/loginForm.ts');
  assert.match(loginValidationMessage({ username: '', password: 'x' }), /用户名/);
  assert.match(loginValidationMessage({ username: 'admin@example.com', password: 'x' }), /用户名.*字母/);
  assert.match(loginValidationMessage({ username: 'admin', password: '' }), /密码/);
  assert.equal(loginValidationMessage({ username: 'admin', password: ' valid ' }), '');
});

test('422响应显示字段校验原因，不泄露服务端返回的input', async () => {
  const { apiPost } = await server.ssrLoadModule('/src/api.ts');
  const originalFetch = globalThis.fetch;
  const originalStorage = globalThis.sessionStorage;
  globalThis.sessionStorage = { getItem: () => null };
  globalThis.fetch = async () => new Response(JSON.stringify({ detail: [{ loc: ['body', 'username'], type: 'string_pattern_mismatch', msg: 'String should match pattern', input: 'never-display-this-secret' }] }), { status: 422, headers: { 'Content-Type': 'application/json' } });
  try {
    await assert.rejects(apiPost('/api/auth/login', {}), error => {
      assert.match(error.message, /用户名.*字母/);
      assert.doesNotMatch(error.message, /never-display-this-secret|failed with 422/);
      return true;
    });
  } finally { globalThis.fetch = originalFetch; globalThis.sessionStorage = originalStorage; }
});
