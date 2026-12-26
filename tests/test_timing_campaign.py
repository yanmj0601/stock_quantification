"""跨批次只消费自身的训练反馈，预算以本地自然日为界。"""
import json
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np
import pandas as pd
import pytest
from fastapi.testclient import TestClient

from evoquant.api import create_app
from evoquant.lab.control import Journal, Proposal, lock
from evoquant.lab.data import Panel
from evoquant.lab.evaluation_v2 import study
from evoquant.lab.evaluation_v2.study import V2Engine, V2Ticket


@pytest.fixture
def setup(tmp_path, monkeypatch):
    from evoquant.lab.campaign import Campaign, Plan, driver
    # NAS 用受限临时文件系统，保护逻辑应由指定的可用空间决定。
    monkeypatch.setattr(driver, 'shutil', SimpleNamespace(
        disk_usage=lambda _: SimpleNamespace(free=5 * 1024**3)))
    prices = pd.DataFrame(np.exp(np.random.default_rng(7).normal(.001, .025, (420, 9)).cumsum(axis=0)),
                          index=pd.date_range('2010-01-01', periods=420).strftime('%Y-%m-%d'),
                          columns=list('ABCDEFGHI'))
    engine = V2Engine.__new__(V2Engine)
    engine.root, engine.history, engine.identity = tmp_path, None, 'prices'
    engine.panel = Panel(prices.shift().fillna(1), prices, prices, prices, prices, prices.A, prices.A, prices.A)
    engine.baselines, engine._reference = {}, (prices > prices.shift()).astype(float)
    monkeypatch.setattr(study, 'snapshot', lambda *_: 'prices')
    log = Journal(tmp_path)
    engine.register(log, V2Ticket(id='seed', title='起点', track='timing', evaluation='v2',
                                  objective='不可传递的原组记忆', budget=1))
    # 使用真实账户归档，固定准入以便覆盖晋级和无候选两种路径。
    gate = {'qualified': True, 'reasons': [], 'checks': {}}
    judge = study.judge
    monkeypatch.setattr(study, 'judge', lambda *a, **kw: judge(*a, **kw) | gate)
    version = engine.execute(log, 'seed', Proposal(hypothesis='起点', formula='where(close>mean(close,6),1,0)'))
    plan = Plan(id='demo', source='seed', version=version, objective='控制回撤', batch_size=2,
                daily_batches=2, max_batches=3, reserve_gib=1)
    date = ['2026-12-25']
    campaign = Campaign(log, 'demo', today=lambda: date[0])
    contexts = []
    def model(prompt, payload):
        assert '不可传递的原组记忆' not in payload and 'v3' not in payload.lower()
        contexts.append(json.loads(payload))
        if '研究负责人' in prompt:
            return json.dumps(dict(focus='仓位管理', reason='按照回撤检验恢复', instruction='研究仓位分档'))
        return json.dumps(dict(hypothesis='独立假设', formula=f'where(close>mean(close,{20+len(contexts)}),1,0)'))
    return campaign, plan, engine, model, date, contexts, gate


def test_api_requires_admin_and_has_no_launch_endpoint(tmp_path, monkeypatch):
    monkeypatch.setenv('EVOQUANT_LAB_ROOT', str(tmp_path))
    with patch('evoquant.services.auth.AuthService') as auth:
        auth.return_value.current.return_value = {'username': 'u', 'role': 'user'}
        client = TestClient(create_app(store=object()), headers={'Authorization': 'Bearer x'})
        assert client.get('/api/studies').json()['campaigns'] == []
        path = '/api/research-campaigns/unknown/controls'
        assert client.post(path, json={'action': 'pause'}).status_code == 403
        auth.return_value.current.return_value['role'] = 'admin'
        assert client.post(path, json={'action': 'guide', 'note': ' '}).status_code == 422
        assert client.post(path, json={'action': 'pause'}).status_code == 404
        assert client.post(path, json={'action': 'run'}).status_code == 422


def test_daily_budget_history_and_no_candidate(setup):
    c, plan, engine, model, date, calls, gate = setup
    gate.update(qualified=False, reasons=['趋势卖出净损失'])
    c.run(plan, engine, model)
    v = c.describe()
    assert (v['today_batches'], v['today_used'], v['used']) == (2, 4, 4)
    assert v['status'] == 'waiting' and v['source'] == 'seed'
    assert len(calls) == 6 and calls[3]['history'][0]['passed'] == 0
    assert '趋势卖出净损失' in json.dumps(calls[3], ensure_ascii=False)
    c.run(plan, engine, model)
    assert len(calls) == 6
    date[0] = '2026-12-26'
    c.run(plan, engine, model)
    assert c.describe()['status'] == 'completed' and c.describe()['today_used'] == 2
    assert len(calls) == 9 and c.describe()['used'] == 6
    with pytest.raises(RuntimeError):
        c.control('resume', '', 'u')


def test_resume_overnight_and_intervention(setup):
    c, plan, engine, model, date, calls, _ = setup
    c.run(plan, engine, model, limit=1)
    name = c.describe()['batches'][0]['id']
    c.control('pause', '', '管理员')
    c.control('guide', '缩量时暂缓减仓', '管理员')
    assert not c.ready(plan)
    date[0] = '2026-12-26'
    c.control('resume', '', '管理员')
    c.run(plan, engine, model)
    v = c.describe()
    assert (v['today_batches'], v['today_used'], v['used']) == (2, 3, 4)
    assert '缩量时暂缓减仓' in str(calls[2]) and '缩量时暂缓减仓' in str(calls[3])
    assert c.log.raw(name)['status'] == 'locked'
    assert v['batches'][1]['source'] in ('seed', name)
    assert v['batches'][1]['source'] == (name if v['batches'][0]['advanced'] else 'seed')
    c.control('cancel', '', 'u')
    assert not c.ready(plan)


def test_pause_during_model_rejects_stale_proposal(setup):
    c, plan, engine, model, _, calls, _ = setup
    def interrupt(prompt, payload):
        if calls:
            c.control('pause', '', 'u')
        return model(prompt, payload)
    c.run(plan, engine, interrupt)
    assert c.describe()['status'] == 'paused' and c.describe()['used'] == 0
    c.control('resume', '', 'u')
    c.run(plan, engine, model, limit=1)
    assert c.describe()['used'] == 1


def test_guardrails_and_error_pause(setup):
    c, plan, engine, model, _, calls, _ = setup
    with pytest.raises(RuntimeError):
        c.run(plan.model_copy(update={'version': 'unlocked'}), engine, model)
    assert not calls
    with pytest.raises(ValueError):
        c.run(plan, engine, lambda *_: '{"budget": 999}')
    assert c.describe()['status'] == 'paused' and not c.describe()['used']
    with pytest.raises(RuntimeError):
        c.ready(plan.model_copy(update={'daily_batches': 5}))
    c.control('resume', '', 'u')
    with lock(c.folder / 'runner.lock'), pytest.raises(RuntimeError):
        c.run(plan, engine, model)
    assert not calls


def test_actual_ten_batch_limit_and_restarts(setup):
    c, plan, engine, model, date, calls, gate = setup
    plan = plan.model_copy(update={'daily_batches': 10, 'batch_size': 1, 'max_batches': None})
    c.run(plan, engine, model)
    assert c.describe()['today_batches'] == c.describe()['used'] == 10
    assert not c.ready(plan)
    date[0] = '2026-12-26'
    c.run(plan, engine, model, limit=1)
    assert (c.describe()['today_batches'], c.describe()['used']) == (1, 11)
    date[0] = '2026-12-25'
    with pytest.raises(RuntimeError):
        c.run(plan, engine, model)


def test_quota_and_storage_guards(setup, monkeypatch):
    from evoquant.lab.campaign import Plan
    c, plan, engine, model, date, calls, gate = setup
    for field, value in [('daily_batches', 11), ('batch_size', 21), ('max_batches', 0)]:
        with pytest.raises(ValueError):
            Plan.model_validate({**plan.model_dump(), field: value})
    with pytest.raises(RuntimeError, match='磁盘'):
        c.run(plan.model_copy(update={'reserve_gib': 10}), engine, model)
    assert not calls and c.describe()['status'] == 'paused'


def test_interrupted_attempt_keeps_its_quota(setup):
    c, plan, engine, model, _, calls, gate = setup
    c.run(plan, engine, model, limit=1)
    name = c.describe()['batches'][0]['id']
    c.log.start(name, Proposal(hypothesis='模拟已经扣费的中断', formula='0.6'))
    c.run(plan, engine, model)
    view = c.describe()
    assert view['used'] == 4 and view['batches'][0]['completed'] == 1
    assert not c.log.raw(name)['inflight']


def test_campaign_controls_and_visibility(setup, monkeypatch):
    c, plan, engine, model, _, calls, gate = setup
    c.run(plan, engine, model, limit=1)
    monkeypatch.setenv('EVOQUANT_LAB_ROOT', str(c.log.root))
    with patch('evoquant.services.auth.AuthService') as auth:
        auth.return_value.current.return_value = {'username': 'u', 'role': 'admin'}
        client = TestClient(create_app(store=object()), headers={'Authorization': 'Bearer x'})
        path = '/api/research-campaigns/demo/controls'
        assert client.post(path, json={'action': 'pause'}).json()['status'] == 'paused'
        assert client.get('/api/studies').json()['campaigns'][0]['batches'][0]['focus'] == '仓位管理'
        assert client.post(path, json={'action': 'resume'}).json()['status'] == 'active'
        assert client.post(path, json={'action': 'cancel'}).json()['status'] == 'cancelled'
        assert client.post(path, json={'action': 'resume'}).status_code == 400


def test_cross_batch_identical_formula_is_rejected(setup):
    c, plan, engine, model, _, calls, gate = setup
    gate.update(qualified=False, reasons=['换手'])
    plan = plan.model_copy(update={'batch_size': 1})
    c.run(plan, engine, model, limit=1)
    formula = c.log.raw(c.describe()['batches'][0]['id'])['rounds'][0]['changes']
    def repeat(prompt, payload):
        if '研究负责人' in prompt:
            return model(prompt, payload)
        return json.dumps({'hypothesis': '换个名称', 'formula': formula})
    with pytest.raises(RuntimeError, match='连续四次'):
        c.run(plan, engine, repeat)
    assert c.describe()['used'] == 1 and c.describe()['status'] == 'paused'


def test_mac_task_is_local_and_only_runs_named_plan(tmp_path):
    from tools.install_timing_campaign import configuration
    cfg = configuration(tmp_path)
    assert cfg['RunAtLoad'] and cfg['StartInterval'] == 300
    assert cfg['ProgramArguments'] == [str(tmp_path / '.venv/bin/python'),
                                       'tools/run_timing_campaign.py', 'run',
                                       '--plan', 'configs/lab/timing-campaign.json']
    assert cfg['WorkingDirectory'] == str(tmp_path)
    assert 'EVOQUANT_DB_URL' not in str(cfg)


def test_cli_uses_registered_plan_and_control(setup, tmp_path, monkeypatch):
    from tools.run_timing_campaign import main
    c, plan, engine, model, _, calls, gate = setup
    c.run(plan, engine, model, limit=1)
    monkeypatch.setenv('EVOQUANT_LAB_ROOT', str(tmp_path))
    main(['pause', '--id', 'demo'])
    assert c.describe()['status'] == 'paused'
    main(['resume', '--id', 'demo'])
    assert c.ready(plan)
    main(['guide', '--id', 'demo', '--note', '关注长期趋势'])
    assert c.describe()['guidance'] == ['关注长期趋势']
    main(['cancel', '--id', 'demo'])
    assert not c.ready(plan)


def test_lead_can_inspect_folds_and_live_process_but_never_choose_its_own_seed(setup):
    c, plan, engine, model, _, calls, _ = setup
    def inspect(prompt, payload):
        assert c.describe()['running']
        return model(prompt, payload)
    c.run(plan, engine, inspect, limit=3)
    assert not c.describe()['running']
    assert len(calls[0]['training_folds']) == 3
    assert len(calls[3]['history'][0]['fold_delta']) == 3
    assert 'review' not in calls[3] and 'validation' not in calls[3]


def test_lead_retries_echoed_metrics_without_spending_another_round(setup):
    c, plan, engine, model, _, calls, _ = setup
    def echo_once(prompt, payload):
        answer = model(prompt, payload)
        if len(calls) == 1:
            return json.dumps(dict(json.loads(answer), training_folds=[.23], fold_delta=[]))
        return answer
    c.run(plan, engine, echo_once, limit=1)
    assert len(calls) == 3
    assert c.describe()['used'] == c.describe()['today_batches'] == 1
    assert c.describe()['batches'][0]['lead_calls'] == 2
