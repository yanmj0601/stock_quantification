"""仅供展示的跨组训练对照。研究调度和交易评分不读取此模块。"""
from .control import Journal


def group_summary(state: dict) -> dict | None:
    data = state.get('exploration')
    if not data:
        return None
    seed, rows = data['seed'], data['nodes']
    gains = [r['n'] for r in rows if r['improved']]
    winner = next((r for r in rows if r['version'] == state['selected']), None)

    def brief(r: dict) -> dict:
        return {k: r[k] for k in ('n', 'version', 'score', 'metrics')}

    return dict(id=state['id'], experiment=data['experiment'], group=data['group'],
                used=state['used'], budget=state['budget'], completed=len(rows),
                calls=len(data['calls']), seconds=round(sum(c['seconds'] for c in data['calls']), 2),
                status=state['status'], seed=brief(seed), winner=brief(winner) if winner else None,
                passed=sum(r['qualified'] for r in rows), improved=len(gains),
                first_gain=gains[0] if gains else None,
                new_behaviors=len({r['behavior'] for r in rows}-{seed['behavior']}),
                near=sum(r['similarity'] >= .98 for r in rows))


def catalog(log: Journal) -> dict:
    studies = log.list()
    comparisons = [entry for s in studies if (entry := group_summary(log.raw(s['id'])))]
    return dict(studies=studies, explorations=comparisons)
