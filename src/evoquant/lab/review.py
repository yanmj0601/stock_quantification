"""独立审阅只接受锁定身份。人工意见不写回研究事件和模型上下文。"""
from datetime import date, timedelta
import json
import os
from pathlib import Path

from evoquant.research.inputs import save
from .control import Journal, lock, now


def check_window(log: Journal, start: str, end: str) -> None:
    last = max((log.raw(item['id']).get('training_end', '') for item in log.list()), default='')
    if not (date.fromisoformat(start) <= date.fromisoformat(end) <= date.today()) or start <= last:
        raise ValueError('独立样本须晚于全部已登记的开发期，并且已经结束')


class Review:
    def __init__(self, journal: Journal):
        self.journal = journal
        self.folder = Path(os.getenv('EVOQUANT_REVIEW_ROOT', str(journal.root / 'private')))
        self.path = self.folder / 'reviews.json'

    def data(self) -> dict:
        return json.loads(self.path.read_bytes()) if self.path.exists() else {}

    def read(self, name: str) -> dict:
        s = self.journal.raw(name)
        if s['status'] != 'locked':
            raise RuntimeError('只能审阅锁定的候选')
        item = self.data().get(name, dict(status='pending', summary='等待独立复现和新增样本',
                                         version=s['selected'], snapshot=s['snapshot']))
        if item['version'] != s['selected'] or item['snapshot'] != s['snapshot']:
            raise RuntimeError('审阅身份已变化')
        if item['status'] in ('approved', 'passed') and item['expires'] < date.today().isoformat():
            item['status'] = 'expired'
        return item

    def record(self, name: str, version: str, snapshot: str, passed: bool,
               summary: str, start: str, end: str) -> dict:
        """供独立审阅进程登记一次性证据。所有课题共享样本消费登记。"""
        with lock(self.folder / 'review.lock'):
            item = self.read(name)
            data = self.data()
            check_window(self.journal, start, end)
            if (item['status'] != 'pending' or item['version'] != version or item['snapshot'] != snapshot
                    or not summary.strip() or type(passed) is not bool):
                raise RuntimeError('未锁定、已审阅或版本不一致')
            if any(not (end < r['start'] or start > r['end']) for r in data.values()):
                raise ValueError('样本期间无效、已使用或与开发期重叠')
            data[name] = dict(**{k: item[k] for k in ('version', 'snapshot')},
                              status='passed' if passed else 'failed', summary=summary,
                              recorded_at=now(), start=start, end=end, decisions=[],
                              expires=(date.today() + timedelta(days=30)).isoformat())
            save(self.path, data, replace=True)
            return data[name]

    def decide(self, name: str, action: str, user: str, note: str, version: str, snapshot: str) -> dict:
        with lock(self.folder / 'review.lock'):
            item = self.read(name)
            rules = {'approve': (('passed',), 'approved'), 'reject': (('passed', 'failed'), 'rejected'),
                     'revoke': (('approved',), 'revoked')}
            if (action not in rules or item['status'] not in rules[action][0] or not note.strip()
                    or version != item['version'] or snapshot != item['snapshot']):
                raise RuntimeError('状态、有效期或版本不允许此操作')
            if action == 'approve':
                from .artifacts import read_round
                from .evaluation_v2.study import protocol_for
                state = self.journal.raw(name)
                row = next(r for r in state['rounds'] if r['version'] == version)
                if not row['artifact'] or state.get('protocol', protocol_for(state)) != protocol_for(state):
                    raise RuntimeError('缺少研究产物或执行协议已更新')
                report = read_round(self.journal, name, version)
                if report.get('version') != version or report.get('snapshot') != snapshot:
                    raise RuntimeError('报告与批准对象不一致')
            item['status'] = rules[action][1]
            item['decisions'].append(dict(at=now(), user=user, action=action, note=note))
            save(self.path, {**self.data(), name: item}, replace=True)
            return item
