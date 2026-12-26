"""数据库持久化账户与可撤销登录会话。"""
import hashlib
import hmac
import os
from pathlib import Path
import secrets
import threading
import time

from fastapi import HTTPException, Request
from pydantic import BaseModel, Field
from starlette.concurrency import run_in_threadpool
from starlette.responses import JSONResponse


def hash_password(password: str, salt: str | None = None) -> str:
    salt = salt or secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac('sha256', password.encode(), bytes.fromhex(salt), 600000).hex()
    return f'{salt}${digest}'


def verify_password(password: str, encoded: str) -> bool:
    return hmac.compare_digest(hash_password(password, encoded.split('$')[0]), encoded)


class Login(BaseModel):
    username: str = Field(min_length=1, max_length=64, pattern=r'^[A-Za-z0-9_.-]+$')
    password: str = Field(min_length=1, max_length=128)


class UserCreate(Login):
    password: str = Field(min_length=8, max_length=128)


class UserUpdate(BaseModel):
    active: bool


class AuthService:
    def __init__(self, store):
        self.store = store
        with store.connection() as conn:
            conn.execute('''CREATE TABLE IF NOT EXISTS users (
                username TEXT PRIMARY KEY, password_hash TEXT NOT NULL,
                role TEXT NOT NULL CHECK(role IN ('admin', 'user')),
                active INTEGER NOT NULL DEFAULT 1, created_at DOUBLE PRECISION NOT NULL)''')
            conn.execute('''CREATE TABLE IF NOT EXISTS user_sessions (
                token_hash TEXT PRIMARY KEY, username TEXT NOT NULL REFERENCES users(username),
                expires_at DOUBLE PRECISION NOT NULL)''')
            if not conn.execute("SELECT username FROM users WHERE username = ?", ('admin',)).fetchone():
                password = os.environ.get('EVOQUANT_ADMIN_PASSWORD')
                path = Path(os.environ.get('EVOQUANT_ADMIN_PASSWORD_FILE', '.auth-admin-password'))
                if not password and path.is_file():
                    password = path.read_text().strip()
                if not password:
                    raise HTTPException(503, '请配置初始管理员密码')
                conn.execute('INSERT INTO users VALUES (?, ?, ?, ?, ?) ON CONFLICT(username) DO NOTHING',
                             ('admin', hash_password(password), 'admin', 1, time.time()))

    def current(self, token):
        if not token:
            raise HTTPException(401, '请先登录')
        with self.store.connection() as conn:
            row = conn.execute('''SELECT u.username, u.role, u.active, u.created_at FROM users u
                JOIN user_sessions s ON s.username = u.username
                WHERE s.token_hash = ? AND s.expires_at > ? AND u.active = 1''',
                (hashlib.sha256(token.encode()).hexdigest(), time.time())).fetchone()
        if row is None:
            raise HTTPException(401, '登录已过期，请重新登录')
        return dict(row)

    def login(self, data):
        with self.store.connection() as conn:
            row = conn.execute('SELECT * FROM users WHERE username = ?', (data.username,)).fetchone()
            # 不存在的用户名仍执行哈希，避免明显的计时差异。
            encoded = row['password_hash'] if row else hash_password('dummy')
            valid = verify_password(data.password, encoded)
            if not row or not valid or not row['active']:
                raise HTTPException(401, '用户名或密码错误')
            token = secrets.token_urlsafe(32)
            conn.execute('DELETE FROM user_sessions WHERE expires_at <= ?', (time.time(),))
            conn.execute('INSERT INTO user_sessions VALUES (?, ?, ?)',
                         (hashlib.sha256(token.encode()).hexdigest(), data.username, time.time() + 43200))
        return {'token': token, 'user': self.current(token)}


def register_auth(app, get_store):
    lock = threading.Lock()
    service = None

    def auth():
        nonlocal service
        with lock:
            if service is None:
                service = AuthService(get_store(app))
        return service

    def token(request):
        header = request.headers.get('authorization', '')
        return header[7:] if header.startswith('Bearer ') else ''

    @app.middleware('http')
    async def require_login(request: Request, call_next):
        if request.url.path.startswith('/api/') and request.url.path.rstrip('/') != '/api/auth/login' and request.method != 'OPTIONS':
            try:
                value = token(request)
                if not value:
                    raise HTTPException(401, '请先登录')
                request.state.user = await run_in_threadpool(lambda: auth().current(value))
            except HTTPException as exc:
                return JSONResponse({'detail': exc.detail}, status_code=exc.status_code)
        return await call_next(request)

    def admin(request):
        if request.state.user['role'] != 'admin':
            raise HTTPException(403, '仅管理员可管理用户')

    @app.post('/api/auth/login')
    def login(data: Login):
        return auth().login(data)

    @app.get('/api/auth/me')
    def me(request: Request):
        return request.state.user

    @app.post('/api/auth/logout')
    def logout(request: Request):
        with auth().store.connection() as conn:
            conn.execute('DELETE FROM user_sessions WHERE token_hash = ?',
                         (hashlib.sha256(token(request).encode()).hexdigest(),))
        return {'ok': True}

    @app.get('/api/users')
    def users(request: Request):
        admin(request)
        with auth().store.connection() as conn:
            return [dict(row) for row in conn.execute(
                'SELECT username, role, active, created_at FROM users ORDER BY created_at').fetchall()]

    @app.post('/api/users', status_code=201)
    def create_user(data: UserCreate, request: Request):
        admin(request)
        created_at = time.time()
        with auth().store.connection() as conn:
            result = conn.execute('INSERT INTO users VALUES (?, ?, ?, ?, ?) ON CONFLICT(username) DO NOTHING',
                                 (data.username, hash_password(data.password), 'user', 1, created_at))
            if result.rowcount == 0:
                raise HTTPException(409, '用户名已存在')
        return {'username': data.username, 'role': 'user', 'active': 1, 'created_at': created_at}

    @app.patch('/api/users/{username}')
    def update_user(username: str, data: UserUpdate, request: Request):
        admin(request)
        if username == 'admin':
            raise HTTPException(400, '不能停用管理员')
        with auth().store.connection() as conn:
            result = conn.execute('UPDATE users SET active = ? WHERE username = ?', (int(data.active), username))
            if result.rowcount == 0:
                raise HTTPException(404, '用户不存在')
            if not data.active:
                conn.execute('DELETE FROM user_sessions WHERE username = ?', (username,))
        return {'ok': True}
