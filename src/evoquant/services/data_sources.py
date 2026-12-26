"""数据库保存数据源资料；凭据使用部署环境提供的主密钥加密。"""
import os
from cryptography.fernet import Fernet

from evoquant.domain import utc_now
from evoquant.storage import dumps, loads

DEFAULT_SOURCE_CONFIGS = {
    'yahoo': {'website': 'https://finance.yahoo.com', 'documentation': 'https://ranaroussi.github.io/yfinance/',
              'base_url': 'https://query1.finance.yahoo.com', 'markets': ['US', 'CN'],
              'roles': {'US': 'primary', 'CN': 'backup'}, 'requires_api_key': False,
              'timeframe': '1d', 'adjustment': 'yfinance:ohlc-v2', 'primary_attempts': 2},
    'baostock': {'website': 'http://www.baostock.com', 'documentation': 'http://www.baostock.com',
                 'host': 'www.baostock.com', 'port': 10030, 'markets': ['CN'],
                 'roles': {'CN': 'primary'}, 'requires_api_key': False,
                 'timeframe': '1d', 'adjustment': 'forward', 'primary_attempts': 2},
    'tickdb': {'website': 'https://tickdb.ai', 'documentation': 'https://docs.tickdb.ai/zh-Hans/rest/api_kline',
               'base_url': 'https://api.tickdb.ai', 'markets': ['US'], 'roles': {}, 'enabled': False,
               'note': '仅保留配置与凭据，当前下载流程不启用',
               'requires_api_key': True, 'timeframe': '1d', 'adjustment': 'forward'},
    'tiingo': {'website': 'https://www.tiingo.com', 'documentation': 'https://www.tiingo.com/documentation/general/overview',
               'base_url': 'https://api.tiingo.com', 'markets': ['US'], 'roles': {'US': 'backup'},
               'requires_api_key': True, 'timeframe': '1d', 'adjustment': 'adjusted',
               'enabled': True, 'note': '美股历史日K备用源，支持按日期补取近五年数据'},
}


class DataSourceSettings:
    def __init__(self, store):
        self.store = store

    def _cipher(self):
        key = os.environ.get('EVOQUANT_CREDENTIAL_KEY', '')
        if not key:
            raise RuntimeError('未配置 EVOQUANT_CREDENTIAL_KEY，无法读写数据源密钥')
        return Fernet(key.encode())

    def ensure_defaults(self):
        with self.store.connection() as conn:
            conn.executemany('''INSERT INTO data_source_settings(provider,config,encrypted_api_key,updated_at)
                VALUES(?,?,NULL,?) ON CONFLICT(provider) DO NOTHING''',
                [(provider, dumps(config), utc_now().isoformat()) for provider, config in DEFAULT_SOURCE_CONFIGS.items()])

            # 固定路由升级只调整角色和说明，保留已有密钥、代理及其他自定义配置。
            for provider in ('tickdb', 'tiingo'):
                row = conn.execute('SELECT config FROM data_source_settings WHERE provider=?', (provider,)).fetchone()
                previous = loads(row['config'])
                config = dict(previous)
                roles = dict(config.get('roles', {}))
                if provider == 'tickdb':
                    roles.pop('US', None)
                else:
                    roles['US'] = 'backup'
                config.update(roles=roles, enabled=provider == 'tiingo', note=DEFAULT_SOURCE_CONFIGS[provider]['note'])
                if config != previous:
                    conn.execute('UPDATE data_source_settings SET config=?,updated_at=? WHERE provider=?',
                                 (dumps(config), utc_now().isoformat(), provider))

    def save(self, provider: str, config: dict, api_key: str | None = None):
        secret = self._cipher().encrypt(api_key.encode()).decode() if api_key is not None else None
        with self.store.connection() as conn:
            conn.execute('''INSERT INTO data_source_settings(provider, config, encrypted_api_key, updated_at)
                VALUES(?,?,?,?) ON CONFLICT(provider) DO UPDATE SET
                config=excluded.config,
                encrypted_api_key=COALESCE(excluded.encrypted_api_key,data_source_settings.encrypted_api_key),
                updated_at=excluded.updated_at''',
                (provider, dumps(config), secret, utc_now().isoformat()))

    def get(self, provider: str) -> dict:
        with self.store.connection() as conn:
            row = conn.execute('SELECT config, encrypted_api_key FROM data_source_settings WHERE provider=?', (provider,)).fetchone()
        if row is None:
            return {}
        result = loads(row['config'])
        if row['encrypted_api_key']:
            result['api_key'] = self._cipher().decrypt(row['encrypted_api_key'].encode()).decode()
        return result
