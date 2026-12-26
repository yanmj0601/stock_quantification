"""统一任务状态与协作停止的行为契约。"""
from datetime import timedelta
import pytest
from evoquant.domain import utc_now
from evoquant.storage import PostgreSQLStore


def service():
    from evoquant.services.task_runs import TaskRunService
    return TaskRunService(PostgreSQLStore())


def test_queued_cancel_is_terminal_and_cannot_be_claimed():
    tasks = service()
    task = tasks.create('signal_scan', {'markets': ['US']})
    assert tasks.cancel(task['id'])['status'] == 'cancelled'
    assert tasks.claim(task['id']) is None
    assert tasks.cancel(task['id'])['status'] == 'cancelled'


def test_running_cancel_is_cooperative_and_late_finish_is_rejected():
    from evoquant.services.task_runs import TaskStopped
    tasks = service()
    task = tasks.create('signal_scan', {})
    token = tasks.claim(task['id'])
    assert tasks.cancel(task['id'])['status'] == 'cancelling'
    with pytest.raises(TaskStopped):
        tasks.checkpoint(task['id'], token, phase='computing')
    assert tasks.get(task['id'])['status'] == 'cancelled'
    assert not tasks.finish(task['id'], token, 'succeeded')


def test_deadline_and_heartbeat_recovery_persist_for_all_reads():
    tasks = service()
    task = tasks.create('signal_scan', {})
    token = tasks.claim(task['id'])
    with tasks.store.connection() as conn:
        conn.execute('UPDATE task_runs SET deadline_at=? WHERE id=?', ((utc_now()-timedelta(seconds=1)).isoformat(), task['id']))
    assert tasks.get(task['id'])['status'] == 'timed_out'
    assert not tasks.finish(task['id'], token, 'succeeded')
    other = tasks.create('signal_scan', {})
    with tasks.store.connection() as conn:
        conn.execute("UPDATE task_runs SET owner='old-process' WHERE id=?", (other['id'],))
    assert tasks.get(other['id'])['status'] == 'queued'
    assert tasks.claim(other['id']) is None
    with tasks.store.connection() as conn:
        conn.execute("UPDATE task_runs SET heartbeat_at=? WHERE id=?",
                     ((utc_now()-timedelta(minutes=3)).isoformat(), other['id']))
    assert tasks.get(other['id'])['status'] == 'interrupted'
    live = tasks.create('signal_scan', {})
    assert tasks.get(live['id'])['status'] == 'queued'


@pytest.mark.parametrize('kind', ['signal_scan', 'backtest'])
def test_origin_of_disabled_task_is_preserved_and_retry_returns_gone(kind):
    from evoquant.api import create_app
    from test_api import TestClient

    tasks = service()
    client = TestClient(create_app(store=tasks.store))
    payload = {'markets': ['US'], 'parameters': {'_data_quality': {'input_symbols': 1}}}
    task = tasks.create(kind, payload)
    path = f"/api/tasks/{task['id']}"
    assert client.post(f'{path}/retry', json={}).status_code == 400
    tasks.cancel(task['id'])
    response = client.post(f'{path}/retry', json={})
    assert response.status_code == 410
    assert '停用' in response.json()['detail']
    results = client.get('/api/tasks', params={'kind': kind}).json()
    assert [row['id'] for row in results] == [task['id']]
    assert 'input' not in results[0]
    original = client.get(path).json()
    assert original['status'] == 'cancelled' and original['input'] == payload


def test_stale_heartbeat_is_interrupted_and_publication_is_atomic():
    tasks = service()
    task = tasks.create('signal_scan',{})
    token = tasks.claim(task['id'])
    with tasks.store.connection() as conn:
        conn.execute('UPDATE task_runs SET heartbeat_at=? WHERE id=?',((utc_now()-timedelta(minutes=3)).isoformat(),task['id']))
    assert tasks.list()[0]['status'] == 'interrupted'
    calls = []
    assert not tasks.finish(task['id'],token,'succeeded',publish=lambda conn:calls.append(True))
    assert calls == []


def test_bar_retry_with_one_connection_reuses_active_attempt(monkeypatch):
    from evoquant.api import create_app
    from evoquant.domain import Market
    from evoquant.services.bar_sync import BarSyncJobService
    from evoquant.services.instruments import InstrumentMaster
    from test_api import TestClient
    from test_auto_bar_sync import _instrument

    monkeypatch.setenv('EVOQUANT_DB_POOL_SIZE', '1')
    tasks = service()
    client = TestClient(create_app(store=tasks.store))
    InstrumentMaster(tasks.store).upsert_many([_instrument('AAA')])
    source = BarSyncJobService(tasks.store).create_job(Market.US, mode='initial')
    origin = tasks.for_resource(source.id)
    path = f"/api/tasks/{origin['id']}/retry"
    assert client.post(path, json={}).status_code == 400
    tasks.cancel(origin['id'])
    started = []
    monkeypatch.setattr('evoquant.routes.tasks._run_bar_sync_job',
                        lambda app, job, market: started.append(job))

    # 单连接配置禁止嵌套借出，避免错误用例等待实际的 30 秒池超时。
    acquire = tasks.store._pool_slots.acquire
    monkeypatch.setattr(tasks.store._pool_slots, 'acquire', lambda timeout: acquire(timeout=0))
    first = client.post(path, json={})
    assert first.status_code == 202
    retry = first.json()
    assert retry['retry_of'] == origin['id']
    assert retry['resource_id'] != source.id
    assert client.post(path, json={}).json()['id'] == retry['id']
    assert started == [retry['resource_id']]
    assert tasks.get(origin['id'])['status'] == 'cancelled'


def test_retry_failure_rolls_back_bar_job_and_link(monkeypatch):
    from evoquant.domain import Market
    from evoquant.services.bar_sync import BarSyncJobService
    from evoquant.services.instruments import InstrumentMaster
    from evoquant.services.task_runs import TaskRunService
    from test_auto_bar_sync import _instrument

    tasks = service()
    InstrumentMaster(tasks.store).upsert_many([_instrument('AAA')])
    bars = BarSyncJobService(tasks.store)
    source = bars.create_job(Market.US, mode='initial')
    parent = tasks.for_resource(source.id)['id']
    tasks.cancel(parent)
    create = TaskRunService.create

    def interrupt(self, *args, **kwargs):
        create(self, *args, **kwargs)
        if kwargs.get('retry_of') == parent:
            raise RuntimeError('中断重试事务')

    monkeypatch.setattr(TaskRunService, 'create', interrupt)
    with pytest.raises(RuntimeError, match='中断重试事务'):
        bars.create_retry_job(source.id)
    assert [job.id for job in bars.list_jobs()] == [source.id]
    assert [item['id'] for item in tasks.list()] == [parent]


def test_failed_publication_rolls_back_business_and_task():
    tasks = service()
    task = tasks.create('signal_scan',{})
    token = tasks.claim(task['id'])
    def publish(conn):
        conn.execute("UPDATE task_runs SET phase='wrong' WHERE id=?",(task['id'],))
        raise ValueError('模拟结果落库失败')
    with pytest.raises(ValueError):
        tasks.finish(task['id'],token,'succeeded',publish=publish)
    assert tasks.get(task['id'])['status'] == 'running'
    assert tasks.get(task['id'])['phase'] != 'wrong'


def test_initialize_backfills_legacy_tasks_once_and_recovers_stale_work():
    tasks = service()
    now = utc_now().isoformat()
    with tasks.store.connection() as conn:
        conn.execute("""INSERT INTO signal_scans(id,strategy_template,parameters,market_scope,as_of_date,coverage,status,error_message,created_at)
            VALUES ('old-scan','cross_sectional_momentum','{}','[\"US\"]','2026-01-01','{}','success','',?)""",(now,))
    tasks.store.initialize()
    task = tasks.for_resource('old-scan')
    assert task['status'] == 'succeeded'
    assert task['input']['markets'] == ['US']
    tasks.store.initialize()
    assert len(tasks.list()) == 1


def test_bar_cancel_keeps_written_bars_and_retry_includes_unprocessed_targets():
    from evoquant.domain import Market
    from evoquant.services.bar_sync import BarSyncJobService
    from evoquant.services.instruments import InstrumentMaster
    from test_auto_bar_sync import Provider, _instrument
    tasks = service()
    InstrumentMaster(tasks.store).upsert_many([_instrument('AAA'),_instrument('BBB')])
    bars = BarSyncJobService(tasks.store)
    job = bars.create_job(Market.US,mode='incremental',batch_size=1)
    task = tasks.for_resource(job.id)
    class CancellingProvider(Provider):
        def sync_bars(self,*args,**kwargs):
            result = super().sync_bars(*args,**kwargs)
            tasks.cancel(task['id'])
            return result
    result = bars.run_job(job.id,CancellingProvider())
    assert result.status == 'cancelled'
    assert tasks.get(task['id'])['status'] == 'cancelled'
    assert tasks.get(task['id'])['progress_completed'] == 1
    retried = bars.create_retry_job(job.id)
    assert result.completed_symbols == 1
    assert result.success_symbols == 1
    assert set(retried.target_symbols) == {'BBB'}
    with tasks.store.connection() as conn:
        assert conn.execute('SELECT COUNT(*) AS n FROM market_bars').fetchone()['n'] > 0




def test_provider_initialization_failure_finishes_task_and_business():
    from evoquant.domain import Market
    from evoquant.services.bar_sync import BarSyncJobService
    from evoquant.services.instruments import InstrumentMaster
    from test_auto_bar_sync import _instrument
    tasks = service()
    InstrumentMaster(tasks.store).upsert_many([_instrument('AAA')])
    bars = BarSyncJobService(tasks.store)
    job = bars.create_job(Market.US,mode='incremental')
    called = []
    def broken_provider():
        called.append(True)
        raise RuntimeError('供应商配置不可用')
    assert bars.run_job(job.id,broken_provider).status == 'failed'
    assert called == [True]
    assert tasks.for_resource(job.id)['status'] == 'failed'






def test_duplicate_claim_runs_only_once():
    tasks = service()
    task = tasks.create('signal_scan',{})
    assert tasks.claim(task['id'])
    assert tasks.claim(task['id']) is None


def test_bar_execution_and_retry_keep_creation_targets_after_pool_changes():
    from evoquant.domain import Market
    from evoquant.services.bar_sync import BarSyncJobService
    from evoquant.services.instruments import InstrumentMaster
    from test_auto_bar_sync import Provider, _instrument
    tasks = service()
    master = InstrumentMaster(tasks.store)
    master.upsert_many([_instrument('AAA'),_instrument('BBB')])
    bars = BarSyncJobService(tasks.store)
    job = bars.create_job(Market.US,mode='incremental',batch_size=1)
    task = tasks.for_resource(job.id)
    assert job.target_symbols == ('AAA','BBB')
    master.upsert_many([_instrument('CCC')])
    with tasks.store.connection() as conn:
        conn.execute("UPDATE instruments SET tradable=0 WHERE market='US' AND symbol='BBB'")
    calls = []
    class CancellingProvider(Provider):
        def sync_bars(self,symbols,*args,**kwargs):
            calls.append(list(symbols))
            result = super().sync_bars(symbols,*args,**kwargs)
            tasks.cancel(task['id'])
            return result
    result = bars.run_job(job.id,CancellingProvider())
    assert result.total_symbols == 2
    assert result.completed_symbols == 1
    assert tasks.get(task['id'])['input']['target_symbols'] == ['AAA','BBB']
    retried = bars.create_retry_job(job.id)
    assert retried.target_symbols == ('BBB',)
    class RecordingProvider(Provider):
        def sync_bars(self,symbols,*args,**kwargs):
            calls.append(list(symbols))
            return super().sync_bars(symbols,*args,**kwargs)
    assert bars.run_job(retried.id,RecordingProvider()).status == 'success'
    assert calls == [['AAA'],['BBB']]




def test_expired_bar_attempt_writes_neither_bars_nor_batch_progress():
    from evoquant.domain import Market
    from evoquant.services.bar_sync import BarSyncJobService
    from evoquant.services.instruments import InstrumentMaster
    from test_auto_bar_sync import Provider, _instrument

    tasks = service()
    InstrumentMaster(tasks.store).upsert_many([_instrument('AAA'), _instrument('BBB')])
    bars = BarSyncJobService(tasks.store)
    job = bars.create_job(Market.US, mode='incremental', batch_size=2)
    task_id = tasks.for_resource(job.id)['id']

    class SlowProvider(Provider):
        calls = 0

        def sync_bars(self, *args, **kwargs):
            self.calls += 1
            result = super().sync_bars(*args, **kwargs)
            with tasks.store.connection() as conn:
                conn.execute('UPDATE task_runs SET heartbeat_at=? WHERE id=?',
                             ((utc_now()-timedelta(minutes=3)).isoformat(), task_id))
            return result

    provider = SlowProvider()
    result = bars.run_job(job.id, provider)
    assert provider.calls == 1
    assert result.status == tasks.get(task_id)['status'] == 'interrupted'
    assert result.completed_symbols == 0
    with tasks.store.connection() as conn:
        for table in ('market_bars', 'market_sync_jobs'):
            assert conn.execute(f'SELECT COUNT(*) AS n FROM {table}').fetchone()['n'] == 0


def test_simultaneous_retry_dispatches_once_across_both_entrypoints():
    from concurrent.futures import ThreadPoolExecutor
    from evoquant.domain import Market
    from evoquant.services.bar_sync import BarSyncJobService
    from evoquant.services.instruments import InstrumentMaster
    from test_auto_bar_sync import _instrument

    tasks = service()
    InstrumentMaster(tasks.store).upsert_many([_instrument('AAA')])
    bars = BarSyncJobService(tasks.store)
    source = bars.create_job(Market.US, mode='initial')
    parent = tasks.for_resource(source.id)['id']
    tasks.cancel(parent)
    with ThreadPoolExecutor(max_workers=2) as workers:
        calls = [workers.submit(bars.retry_or_reuse, source.id, task_id=origin)
                 for origin in [parent, None]]
        results = [call.result(timeout=15) for call in calls]
    assert len({job.id for job, _ in results}) == 1
    assert sum(created for _, created in results) == 1
    assert len(tasks.list()) == 2
