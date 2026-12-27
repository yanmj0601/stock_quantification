"""研究记录仅供协作，网页上的内容不会启动代码或冒充 Codex。"""
import pytest
from fastapi.testclient import TestClient

from evoquant.api import create_app
from evoquant.services.auth import AuthService
from evoquant.services.research_log import ResearchLog
from evoquant.storage import PostgreSQLStore


@pytest.fixture
def client(monkeypatch):
    user = dict(username='owner', role='admin')
    monkeypatch.setattr(AuthService, '__init__', lambda self, store: None)
    monkeypatch.setattr(AuthService, 'current', lambda self, token: user)
    app = create_app()
    return user, TestClient(app, headers={'Authorization': 'Bearer sample'}), app


def test_web_cannot_impersonate_agent_or_submit_empty_text(client):
    user, api, app = client
    # 鉴权本身需要 store。用无连接的替身检查拒绝请求不会写研究记录。
    app.state.store = object()
    for body in ({'content': '  '}, {'content': '测试', 'author': 'Codex'}, {'content': '提议', 'kind': 'plan'}):
        assert api.post('/api/research-topics/x/notes', json=body).status_code == 422
    user['role'] = 'user'
    assert api.post('/api/research-topics', json={'title': '研究', 'content': '方案'}).status_code == 403
    assert api.post('/api/research-topics/x/notes', json={'content': '更新'}).status_code == 403


def test_research_updates_and_comments_share_a_timeline(client):
    user, api, app = client
    url = '/api/research-topics'
    assert api.get(url+'/missing').status_code == 404
    topic = api.post(url, json={'title': ' 仓位 ', 'content': '核对波动来源'}).json()
    path = url + '/' + topic['id']
    book = ResearchLog(app.state.store)
    book.append(topic['id'], 'plan', 'Codex', '核对费用')
    note = api.post(path+'/notes', json={'content': '分阶段观察'}).json()
    assert note['kind'] == 'comment' and note['author'] == 'owner'
    book.append(topic['id'], 'finding', '单股研究员', '证据不足', reply_to=note['seq'])
    user['role'] = 'user'
    record = api.get(path).json()
    assert record['title'] == '仓位'
    assert [row['kind'] for row in record['notes']] == ['goal', 'plan', 'comment', 'finding']
    assert record['notes'][-1]['reply_to'] == 3
    assert book.read(topic['id'], after=2)['notes'] == record['notes'][2:]
    assert api.get(url).json()[0]['count'] == 4
    with pytest.raises(ValueError):
        book.append(topic['id'], 'plan', 'Codex', '不能回复不存在的消息', reply_to=10)
    assert len(book.read(topic['id'])['notes']) == 4


def test_concurrent_updates_have_distinct_sequence_numbers():
    from concurrent.futures import ThreadPoolExecutor

    store = PostgreSQLStore()
    book = ResearchLog(store)
    topic = book.create('成交记录', '对照行情', 'Codex')['id']
    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(lambda i: book.append(topic, 'progress', 'Codex', str(i)), range(12)))
    notes = book.read(topic, after=1)['notes']
    assert [note['seq'] for note in notes] == list(range(2, 14))
    assert {note['content'] for note in notes} == {str(i) for i in range(12)}


def test_codex_cli_reads_web_feedback_and_replies(client, capsys, monkeypatch):
    import io
    import json

    from tools.research_log import main

    _, api, _ = client

    def run(*args):
        main(list(args))
        return json.loads(capsys.readouterr().out)

    topic = run('create', '--title', '行情异常', '--text', '调查缺口')['id']
    assert run('list')[0]['id'] == topic
    path = '/api/research-topics/' + topic
    message = api.post(path + '/notes', json={'content': '先看停牌'}).json()
    assert run('show', topic, '--after', '1')['notes'] == [message]
    monkeypatch.setattr('sys.stdin', io.StringIO('先查证券事件，再查行情。'))
    plan = run('post', topic, '--kind', 'plan', '--reply-to', str(message['seq']))
    assert plan['author'] == 'Codex'
    assert plan['reply_to'] == message['seq']
    assert api.get(path, params={'after': message['seq']}).json()['notes'] == [plan]
    assert api.get(path, params={'after': -1}).status_code == 422
