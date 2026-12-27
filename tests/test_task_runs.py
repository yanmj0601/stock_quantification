"""统一任务状态与协作停止的行为契约。"""
from datetime import timedelta
import pytest
from evoquant.domain import utc_now
from evoquant.storage import PostgreSQLStore, dumps


def service():
    from evoquant.services.task_runs import TaskRunService
    return TaskRunService(PostgreSQLStore())


def test_queued_cancel_is_terminal_and_cannot_be_claimed():
    tasks = service()
    task = tasks.create('bar_sync', {'market': 'US'})
    assert tasks.cancel(task['id'])['status'] == 'cancelled'
    assert tasks.claim(task['id']) is None
    assert tasks.cancel(task['id'])['status'] == 'cancelled'


def test_running_cancel_is_cooperative_and_late_finish_is_rejected():
    from evoquant.services.task_runs import TaskStopped
    tasks = service()
    task = tasks.create('bar_sync', {})
    token = tasks.claim(task['id'])
    assert tasks.cancel(task['id'])['status'] == 'cancelling'
    with pytest.raises(TaskStopped):
        tasks.checkpoint(task['id'], token, phase='computing')
    assert tasks.get(task['id'])['status'] == 'cancelled'
    assert not tasks.finish(task['id'], token, 'succeeded')


def test_deadline_and_heartbeat_recovery_persist_for_all_reads():
    tasks = service()
    task = tasks.create('bar_sync', {})
    token = tasks.claim(task['id'])
    with tasks.store.connection() as conn:
        conn.execute('UPDATE task_runs SET deadline_at=? WHERE id=?', ((utc_now()-timedelta(seconds=1)).isoformat(), task['id']))
    assert tasks.get(task['id'])['status'] == 'timed_out'
    assert not tasks.finish(task['id'], token, 'succeeded')
    other = tasks.create('bar_sync', {})
    with tasks.store.connection() as conn:
        conn.execute("UPDATE task_runs SET owner='old-process' WHERE id=?", (other['id'],))
    assert tasks.get(other['id'])['status'] == 'queued'
    assert tasks.claim(other['id']) is None
    with tasks.store.connection() as conn:
        conn.execute("UPDATE task_runs SET heartbeat_at=? WHERE id=?",
                     ((utc_now()-timedelta(minutes=3)).isoformat(), other['id']))
    assert tasks.get(other['id'])['status'] == 'interrupted'
    live = tasks.create('bar_sync', {})
    assert tasks.get(live['id'])['status'] == 'queued'


@pytest.mark.parametrize('kind', ['signal_scan', 'backtest'])
def test_creation_of_retired_tasks_is_rejected(kind):
    from evoquant.services.task_runs import TaskRunService

    with pytest.raises(ValueError, match='不支持'):
        TaskRunService(object()).create(kind, {})


def insert_history(tasks, kind, status, payload):
    old = (utc_now() - timedelta(days=1)).isoformat()
    with tasks.store.connection() as conn:
        conn.execute("""INSERT INTO task_runs
            (id,kind,resource_id,status,input_payload,owner,created_at,updated_at,heartbeat_at,deadline_at)
            VALUES ('history',?,'shared',?,?,'legacy',?,?,?,?)""",
            (kind, status, dumps(payload), old, old, old, old))


@pytest.mark.parametrize('kind', ['signal_scan', 'backtest'])
@pytest.mark.parametrize('status', ['running', 'succeeded'])
def test_task_routes_only_access_bar_jobs_and_leave_history_untouched(kind, status):
    from evoquant.api import create_app
    from test_api import TestClient

    tasks = service()
    payload = {'markets': ['US'], 'parameters': {'_data_quality': {'input_symbols': 1}}}
    insert_history(tasks, kind, status, payload)
    client = TestClient(create_app(store=tasks.store))
    path = '/api/tasks/history'
    assert tasks.list() == []
    assert tasks.for_resource('shared') is None
    assert client.get('/api/tasks').json() == []
    assert client.get('/api/tasks', params={'kind': kind}).status_code == 422
    assert client.get(path).status_code == 404
    for action in ('cancel', 'retry'):
        assert client.post(f'{path}/{action}', json={}).status_code == 404
    with tasks.store.connection() as conn:
        original = conn.execute("SELECT status, input_payload FROM task_runs WHERE id='history'").fetchone()
    assert original['status'] == status
    assert original['input_payload'] == dumps(payload)


@pytest.mark.parametrize('kind', ['signal_scan', 'backtest'])
def test_archived_task_blocks_worker_even_with_current_owner_and_token(kind):
    from evoquant.services.task_runs import PROCESS_ID, TaskStopped

    tasks = service()
    insert_history(tasks, kind, 'queued', {})
    now = utc_now()
    with tasks.store.connection() as conn:
        conn.execute("""UPDATE task_runs SET owner=?, heartbeat_at=?, deadline_at=?
                        WHERE id='history'""",
                     (PROCESS_ID, now.isoformat(), (now + timedelta(hours=1)).isoformat()))
    assert tasks.claim('history') is None
    with pytest.raises(KeyError):
        tasks.get('history')

    # 模拟切换版本时旧执行器仍持有有效令牌，不能提交结果或推进状态。
    with tasks.store.connection() as conn:
        conn.execute("""UPDATE task_runs SET status='running', attempt_token='valid'
                        WHERE id='history'""")
        with pytest.raises(TaskStopped):
            tasks.require_active_attempt(conn, 'history', 'valid')
    with pytest.raises(TaskStopped):
        tasks.checkpoint('history', 'valid', completed=1)
    assert not tasks.finish('history', 'valid', 'succeeded',
                            publish=lambda conn: pytest.fail('历史任务不应发布结果'))
    with tasks.store.connection() as conn:
        original = conn.execute("SELECT * FROM task_runs WHERE id='history'").fetchone()
    assert original['status'] == 'running'
    assert original['progress_completed'] == 0


def test_stale_heartbeat_is_interrupted_and_publication_is_atomic():
    tasks = service()
    task = tasks.create('bar_sync',{})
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
    task = tasks.create('bar_sync',{})
    token = tasks.claim(task['id'])
    def publish(conn):
        conn.execute("UPDATE task_runs SET phase='wrong' WHERE id=?",(task['id'],))
        raise ValueError('模拟结果落库失败')
    with pytest.raises(ValueError):
        tasks.finish(task['id'],token,'succeeded',publish=publish)
    assert tasks.get(task['id'])['status'] == 'running'
    assert tasks.get(task['id'])['phase'] != 'wrong'


def test_initialize_does_not_reconstruct_jobs_or_import_old_tasks():
    tasks = service()
    insert_history(tasks, 'backtest', 'succeeded', {})
    now = utc_now().isoformat()
    with tasks.store.connection() as conn:
        conn.execute("""INSERT INTO bar_sync_jobs
            (id,market,mode,status,batch_size,total_symbols,completed_symbols,success_symbols,
             failed_symbols,progress,failures,target_symbols,created_at,updated_at)
            VALUES ('shared','US','initial','success',1,1,1,1,0,1,'[]','["AAA"]',?,?)""", (now, now))
    tasks.store.initialize()
    tasks.store.initialize()
    assert tasks.for_resource('shared') is None
    assert tasks.list() == []
    from evoquant.services.bar_sync import BarSyncJobService

    bars = BarSyncJobService(tasks.store)
    with pytest.raises(KeyError):
        bars.run_job('shared', lambda: pytest.fail('没有关联任务时不能调用行情源'))
    with pytest.raises(KeyError):
        bars.retry_or_reuse('shared')
    with tasks.store.connection() as conn:
        rows = conn.execute("SELECT id FROM task_runs").fetchall()
        assert [row['id'] for row in rows] == ['history']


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
    task = tasks.create('bar_sync',{})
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
