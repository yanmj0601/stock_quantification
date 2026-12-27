"""NAS 测试包和测试库隔离约束。"""
import tarfile

import pytest


def test_test_package_only_carries_code_and_required_files(tmp_path):
    from tools.run_nas_tests import pack_source

    expected = {'src/evoquant/a.py', 'tests/test_b.py', 'tools/tool.py',
                'pyproject.toml', 'docs/sql/初始化.sql'}
    for name in expected | {'configs/strategies/new.json', '.env', '.git/config', 'var/research/report.json', 'src/evoquant/.env',
                            'tests/password.txt', 'deploy/secret.env', 'tools/__pycache__/helper.pyc'}:
        path = tmp_path/name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text('stub')
    (tmp_path/'tools/link.py').symlink_to(tmp_path/'.env')
    archive = tmp_path/'source.tar.gz'
    pack_source(tmp_path, archive)
    with tarfile.open(archive) as package:
        assert set(package.getnames()) == expected


@pytest.mark.parametrize('dsn', ['dbname=evoquant', 'postgresql://stock_quantification_app@localhost/test'])
def test_database_fixture_refuses_business_connections(monkeypatch, dsn):
    from evoquant.storage import PostgreSQLStore

    monkeypatch.setattr('psycopg2.connect', lambda *args, **kwargs: pytest.fail('不应建立连接'))
    monkeypatch.setenv('EVOQUANT_TEST_DB_URL', dsn)
    with pytest.raises(ValueError, match='业务'):
        PostgreSQLStore()
