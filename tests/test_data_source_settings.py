from cryptography.fernet import Fernet
from evoquant.services.data_sources import DataSourceSettings
from evoquant.storage import PostgreSQLStore


def test_all_sources_are_seeded_without_overwriting_credentials(monkeypatch):
    monkeypatch.setenv('EVOQUANT_CREDENTIAL_KEY', Fernet.generate_key().decode())
    store = PostgreSQLStore()
    settings = DataSourceSettings(store)
    settings.ensure_defaults()
    settings.save('tickdb', {'roles': {'US': 'backup'}}, 'example-secret')
    settings.ensure_defaults()
    assert settings.get('tickdb')['api_key'] == 'example-secret'
    assert settings.get('tiingo')['enabled'] is True
    assert settings.get('yahoo')['roles']['US'] == 'primary'
    assert settings.get('baostock')['roles']['CN'] == 'primary'
    with store.connection() as conn:
        row = conn.execute('SELECT encrypted_api_key FROM data_source_settings WHERE provider=?', ('tickdb',)).fetchone()
        assert row['encrypted_api_key'] and 'example-secret' not in row['encrypted_api_key']


def test_existing_credentials_are_preserved_while_switching_backup(monkeypatch):
    from evoquant.routes.dependencies import _default_provider_factory
    monkeypatch.setenv('EVOQUANT_CREDENTIAL_KEY', Fernet.generate_key().decode())
    store=PostgreSQLStore(); settings=DataSourceSettings(store)
    settings.save('tickdb', {'roles':{'US':'backup'},'enabled':True,'custom':'keep'}, 'tick-secret')
    settings.save('tiingo', {'roles':{},'enabled':False,'proxy':'http://proxy.example:8080'}, 'tiingo-secret')
    settings.ensure_defaults()
    assert settings.get('tickdb')['api_key']=='tick-secret'
    assert settings.get('tickdb')['enabled'] is False
    assert 'US' not in settings.get('tickdb')['roles']
    assert settings.get('tickdb')['custom']=='keep'
    assert settings.get('tiingo')['enabled'] is True
    assert settings.get('tiingo')['roles']['US']=='backup'
    provider=_default_provider_factory(__import__('evoquant.domain',fromlist=['Market']).Market.US,store)
    assert provider.name=='yfinance+tiingo'
    assert provider.backup.api_key=='tiingo-secret'
    assert provider.backup.proxy=='http://proxy.example:8080'
