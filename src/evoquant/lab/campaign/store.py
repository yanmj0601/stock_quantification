"""每条研究链独立记账，文件锁只覆盖短事务，模型请求和回放期间可人工干预。"""
from contextlib import contextmanager
from datetime import datetime
import json
from typing import Callable, Iterator
from zoneinfo import ZoneInfo

from evoquant.research.inputs import save
from ..control import Journal, key, lock, now
from .lead import Plan


def local_day() -> str:
    return datetime.now(ZoneInfo('Asia/Shanghai')).date().isoformat()


def message(s: dict, text: str) -> None:
    s['updated_at'] = now()
    s['message'] = text


class Store:
    def __init__(self, log: Journal, name: str, today: Callable = local_day):
        self.log = log
        self.folder = log.root / 'campaigns' / key(name)
        self.path = self.folder / 'state.json'
        self.today = today

    def read(self) -> dict:
        try:
            return json.loads(self.path.read_bytes())
        except FileNotFoundError as exc:
            raise KeyError('持续研究不存在') from exc

    @contextmanager
    def edit(self) -> Iterator[dict]:
        with lock(self.folder / 'change.lock'):
            state = self.read()
            yield state
            save(self.path, state, replace=True)

    def current(self, s: dict) -> dict | None:
        if not s['batches'] or 'completed' in s['batches'][-1]:
            return None
        batch = s['batches'][-1]
        try:
            child = self.log.raw(batch['id'])
        except KeyError:
            if batch.get('registered'):
                raise RuntimeError('缺少当前批次归档，停止接续')
            return None
        if child.get('campaign') != s['plan']['id']:
            raise RuntimeError('课题归属冲突')
        return child

    def running(self) -> bool:
        try:
            with lock(self.folder / 'runner.lock', block=False):
                return False
        except RuntimeError:
            return True

    def describe(self) -> dict:
        s = self.read()
        plan = s['plan']
        child = self.current(s)
        batches = s['batches']
        if child:
            batches[-1].update(used=child['used'], status=child['status'])
        day = self.today()
        slots = s['slots'] if day == s['day'] else {}
        spent = sum(b['used'] - slots[b['id']] for b in batches if b['id'] in slots)
        status = s['status']
        if status == 'active':
            if child and child['status'] in ('paused', 'cancelled'):
                status = child['status']
            elif len(slots) >= plan['daily_batches'] and 'completed' in batches[-1]:
                status = 'waiting'
        return dict(id=plan['id'], running=self.running(), objective=plan['objective'],
                    daily_batches=plan['daily_batches'],
                    batch_size=plan['batch_size'], today_batches=len(slots), today_used=spent,
                    day=day, used=sum(b['used'] for b in batches), total=len(batches),
                    batches=batches[-20:], status=status, source=s['source'], version=s['version'],
                    guidance=s['guidance'][-5:], message=s['message'], updated_at=s['updated_at'],
                    stalled=s['stalled'], max_batches=plan['max_batches'])

    def ready(self, plan: Plan) -> bool:
        if self.folder.name != plan.id:
            raise RuntimeError('计划编号不一致')
        if not self.path.exists():
            return True
        state = self.read()
        if state['plan'] != plan.model_dump():
            raise RuntimeError('已登记的持续研究计划不可改写')
        if self.today() < state['day']:
            raise RuntimeError('本机日期倒退，停止分派')
        return self.describe()['status'] == 'active'

    def control(self, action: str, note: str, user: str) -> dict:
        if not self.path.is_file():
            raise KeyError('持续研究不存在')
        with self.edit() as s:
            child = self.current(s)
            status = s['status']
            if status in ('completed', 'cancelled') or (child and child['status'] == 'cancelled'):
                raise RuntimeError('已结束的持续研究不能重启')
            if len(note) > 1000:
                raise ValueError('引导过长')
            if action == 'guide' and note.strip():
                s['guidance'].append(note.strip())
                text = '已登记人工引导'
            elif action == 'pause' and status == 'active':
                s['status'], text = 'paused', '已暂停持续研究'
            elif action == 'resume' and (status == 'paused' or (child and child['status'] == 'paused')):
                s['status'], text = 'active', '已恢复，等待本机执行器接续'
            elif action == 'cancel':
                s['status'], text = 'cancelled', '已终止持续研究'
            else:
                raise ValueError('无效的持续研究操作')
            if child and child['status'] in ('active', 'paused'):
                if (action in ('guide', 'cancel') or (action == 'pause' and child['status'] == 'active')
                        or (action == 'resume' and child['status'] == 'paused')):
                    self.log.control(child['id'], action, note, user)
            s['revision'] += 1
            message(s, text)
            s['controls'].append(dict(at=s['updated_at'], user=user, action=action, note=note))
        return self.describe()


def campaigns(log: Journal) -> list[dict]:
    entries = [Store(log, path.parent.name).describe()
               for path in (log.root / 'campaigns').glob('*/state.json')]
    return sorted(entries, key=lambda x: x['updated_at'], reverse=True)
