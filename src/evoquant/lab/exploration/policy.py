"""研究方向按独立课题分配。探索反馈只决定下一轮的父版本和研究动作。"""
import math
from hashlib import sha256

import numpy as np

MODES = ('深化', '创新', '融合', '消融')
FIXED = ('深化', '创新', '融合', '深化', '创新', '消融', '深化', '融合', '创新', '深化')
TRACKS = {'A': '串行迭代', 'B': '固定多分支', 'C': '自适应多分支'}


def encode(fills: list, days: list) -> np.ndarray:
    """通过股票序号、实际成交日和进出方向编码，忽略建仓量和中途调仓。"""
    dates = {day: i for i, day in enumerate(days)}
    bits = np.zeros((len(fills), len(days), 2), dtype=bool)
    for j, records in enumerate(fills):
        for trade in records:
            action = trade['action']
            if action in ('建仓', '清仓'):
                bits[j, dates[trade['session']], int(action == '清仓')] = True
    return np.packbits(bits)


def overlap(left: np.ndarray, right: np.ndarray) -> float:
    union = np.unpackbits(left | right).sum()
    return float(np.unpackbits(left & right).sum() / union) if union else 1.


def _quality(row: dict) -> tuple:
    return row['qualified'], row['score'] or 0., row['risk'] or 0., -row['n']


def population(nodes: list[dict]) -> list[int]:
    best = {}
    for row in sorted(nodes, key=_quality, reverse=True):
        best.setdefault(row['cell'], row['n'])
    return list(best.values())


def schedule(group: str, nodes: list[dict]) -> dict:
    if group not in TRACKS:
        raise ValueError('未知探索组')
    i = len(nodes)-1
    if group == 'A':
        # 保留原来的近期上下文和课题最佳版本。首轮使用共同起点。
        good = [x for x in nodes[1:] if x['qualified']]
        parent = max(good, key=_quality) if good else nodes[-1]
        return dict(mode='串行', parents=[parent['n']], reason='最近三轮与本课题最佳合格方案')
    if group == 'B':
        mode = FIXED[i % len(FIXED)]
        reason = '固定配额，深化、创新、融合、消融按 4/3/2/1 分配'
    else:
        # 前四轮各尝试一次。之后保留对低频动作的探索，收益不跨组累积。
        scores = {}
        for action in MODES:
            values = [x['credit'] for x in nodes[1:] if x['mode'] == action]
            if not values:
                mode, reason = action, '首次试验该动作'
                break
            scores[action] = sum(values)/len(values) + math.sqrt(2*math.log(i)/len(values))
        else:
            mode = max(scores, key=scores.get)
            reason = '平均反馈加探索项 ' + '、'.join(f'{k} {v:.3f}' for k, v in scores.items())
    pool = population(nodes)
    best = pool[0]
    # 不同分箱保留代表。融合优先借鉴不同买卖点，必要时保留未过线的机制作为研究素材。
    others = [x['n'] for x in nodes if x['n'] != best]
    others.sort(key=lambda j: (nodes[j]['behavior'] != nodes[best]['behavior'],
                               j in pool, _quality(nodes[j])), reverse=True)
    parents = [best]
    if mode == '融合' and others:
        parents.append(others[0])
    elif mode == '消融' and others:
        parents = [max(others, key=lambda j: len(nodes[j]['formula']))]
    elif mode == '创新':
        parents = [0]
    elif mode == '深化':
        count = {j: sum(j in x.get('parents', []) for x in nodes[1:]) for j in pool}
        parents = [min(pool, key=lambda j: (not nodes[j]['qualified'], count[j]))]
    return dict(mode=mode, parents=parents, reason=reason)


def attribute(row: dict, nodes: list[dict], step: dict, previous: list, bits: np.ndarray) -> dict:
    parent = nodes[step['parents'][0]]
    m, base = row['metrics'], nodes[0]['metrics']
    rates = [overlap(bits, old) for old in previous]
    nearest = max(range(len(rates)), key=rates.__getitem__)
    delta = {k: v-parent['metrics'][k] for k, v in m.items()
             if v is not None and parent['metrics'].get(k) is not None}
    unique = all(r['path'] != row['path'] for r in nodes)
    gain = (row['score']-parent['score'] if None not in (row['score'], parent['score']) else None)
    improved = bool(row['qualified'] and m['upside_capture'] > base['upside_capture']
                    and m['annual'] >= base['annual'] and m['max_drawdown'] <= base['max_drawdown']
                    and m['median_dd'] <= base['median_dd'])
    # 完全相同路径不给反馈，失败也可以用有限的探索机会检验新机制。
    novelty = min(1., (1-rates[nearest])/.10)
    credit = .15*novelty
    if row['qualified']:
        credit += .25 + .3*improved + .20*min(1., max(0., gain or 0.)/2)
        credit += .10*min(1., max(0., delta.get('upside_capture', 0.))/.01)
    return dict(row | step, delta=delta, gain=gain, nearest=nearest, similarity=rates[nearest],
                behavior=sha256(bits.tobytes()).hexdigest(), improved=improved, unique=unique,
                credit=round(credit, 6) if unique else 0.)
