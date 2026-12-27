"""只在独立临时目录和随机测试 schema 验证实验归档。"""
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path

from fastapi.testclient import TestClient
import pytest

from evoquant.api import create_app
from evoquant.services.auth import AuthService
from evoquant.services.experiments import Experiments, Results
from evoquant.services.research_log import ResearchLog
from evoquant.storage import PostgreSQLStore
from tools.experiments import initialize, prepare


def draft(monkeypatch, tmp_path, topic='topic_abcd12345678'):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr('tools.experiments.subprocess.check_output', lambda *a, **k: 'fixture')
    source = Path('bars.csv')
    source.write_text('session,close\n2026-01-05,100')
    directory = initialize(topic, '验证成本', [source])
    meta = json.loads((directory/'experiment.json').read_text())
    meta.update(hypothesis='减少换手减少费用', sample='固定样本', command='python scripts/test.py')
    (directory/'experiment.json').write_text(json.dumps(meta))
    (directory/'scripts/test.py').write_text('value = 3')
    (directory/'results.json').write_text('{"metrics":{"费用":3}}')
    (directory/'attachments/说明.txt').write_text('<b>测试</b>')
    (directory/'report.md').write_text('结果说明')
    return directory


def test_seal_detects_changed_files_and_inputs(monkeypatch, tmp_path):
    folder = draft(monkeypatch, tmp_path)
    first = prepare(folder, True)
    assert str(tmp_path) not in first.model_dump_json()
    assert first == prepare(folder)
    (folder/'scripts/test.py').write_text('value = 4')
    with pytest.raises(ValueError, match='封存后'):
        prepare(folder, True)
    Path('bars.csv').write_text('changed')
    with pytest.raises(ValueError, match='输入摘要'):
        prepare(folder)


def test_untrusted_attachments_and_curves_rejected(monkeypatch, tmp_path):
    folder = draft(monkeypatch, tmp_path)
    (folder/'attachments/共享.txt').symlink_to(Path('bars.csv').resolve())
    with pytest.raises(ValueError, match='符号链接'):
        prepare(folder, True)
    row = dict(session='2026-01-01', equity=1)
    for curve in ([row, row], [dict(row, equity=float('inf'))],
                  [row, dict(session='2026-01-02', equity=2, benchmark=1.2)]):
        with pytest.raises(ValueError):
            Results(curve=curve)


def test_publication_is_atomic_and_immutable(monkeypatch, tmp_path):
    store = PostgreSQLStore()
    book = ResearchLog(store)
    topic = book.create('课题', '目标', 'owner')['id']
    other = book.create('不同课题', '目标', 'owner')['id']
    folder = draft(monkeypatch, tmp_path, topic)
    exp = prepare(folder, True)
    service = Experiments(store)
    with ThreadPoolExecutor(max_workers=3) as pool:
        rows = list(pool.map(service.publish, [exp, exp, exp]))
    assert rows[0] == rows[1] == rows[2]
    assert len(service.list(topic)) == 1
    with pytest.raises(ValueError, match='编号已发布'):
        service.publish(exp.model_copy(update={'report': '改写'}))
    assert book.read(topic)['count'] == 2
    assert service.read(topic, exp.id)['experiment']['report'] == '结果说明'
    with pytest.raises(KeyError):
        service.read(other, exp.id)
    monkeypatch.setattr(AuthService, '__init__', lambda self, db: None)
    monkeypatch.setattr(AuthService, 'current', lambda self, token: dict(username='user', role='user'))
    api = TestClient(create_app(store=store), headers={'Authorization': 'Bearer test'})
    path = '/api/research-topics/' + topic + '/experiments'
    assert api.get(path).json()[0]['seq'] == 2
    assert api.get(path + '/' + exp.id).json()['experiment']['attachments']['说明.txt'] == '<b>测试</b>'
    assert api.post(path, json={}).status_code == 405
    assert api.get(path.replace(topic, other) + '/' + exp.id).status_code == 404


def test_cli_publication_and_readback(monkeypatch, tmp_path, capsys):
    from tools.experiments import main
    store = PostgreSQLStore()
    topic = ResearchLog(store).create('课题', '验证', 'user')['id']
    folder = draft(monkeypatch, tmp_path, topic)

    def call(*args):
        main(list(args))
        return json.loads(capsys.readouterr().out)

    for action in ('seal', 'verify'):
        assert call(action, str(folder))['verified']
    record = call('publish', str(folder))
    assert call('list', topic) == [record]
    assert call('show', topic, record['id'])['experiment']['results']['metrics']['费用'] == 3
