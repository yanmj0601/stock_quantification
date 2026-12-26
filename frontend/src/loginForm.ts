export type LoginCredentials = { username: string; password: string };

/** 读取提交时的真实表单值，兼容浏览器自动填充；密码不做空白清理。 */
export function loginCredentials(form: FormData): LoginCredentials {
  return { username: String(form.get('username') ?? '').trim(), password: String(form.get('password') ?? '') };
}

export function loginValidationMessage({ username, password }: LoginCredentials): string {
  if (!username) return '请输入用户名。';
  if (username.length > 64 || !/^[A-Za-z0-9_.-]+$/.test(username)) return '用户名只能包含英文字母、数字、下划线、点和连字符，请填写登录账号而非邮箱。';
  if (!password) return '请输入密码。';
  if (password.length > 128) return '密码长度不能超过128个字符。';
  return '';
}
