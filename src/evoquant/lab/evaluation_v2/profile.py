"""V2 训练评分与历史重评共用的能力档案，不依赖离线汇总与出榜。"""
from hashlib import sha256

from .. import timing
from ..runner import Engine, FEE
from .measures import Market, analyze
from .rules import score


def _profile(m: Market, r: timing.Replay, ref: timing.Replay, base: dict, stress: dict) -> dict:
    d = timing.diagnostics(m.p, r)
    wins = sum(a['net_return'] > b['net_return'] for a, b in zip(d['folds'], base['folds'], strict=True))
    profile = analyze(m, r, ref)
    metrics = dict(**d['metrics'], **profile['metrics'], relative_wins=int(wins),
                   price_missed=d['breakdown'].get('exit_errors'),
                   price_sample=d['breakdown']['exit_samples_5'])
    for k in ('zero', 'double'):
        metrics[f'annual_{k}'] = float((1 + stress[k]) ** (252 / len(r.equity)) - 1)
    path = sha256(r.equity.astype('<f8', copy=False).tobytes())
    path.update(r.exposure.astype('<f8', copy=False).tobytes())
    profile.update(metrics=metrics, folds=d['folds'], path_digest=path.hexdigest())
    return profile


def reference_account(engine: Engine, m: Market) -> tuple[timing.Replay, dict, dict]:
    """离线重评与研究课题共用同一套基线成交及压力测试。"""
    r = timing.simulate(m.p, engine.signals, FEE, sparse=True)
    base = timing.diagnostics(m.p, r)
    stress = {name: float(timing.simulate(m.p, engine.signals, rate, sparse=True).equity[-1].mean()-1)
              for name, rate in (('zero', 0.), ('double', FEE*2))}
    reference = _profile(m, r, r, base, stress)
    reference.update(score(reference['metrics'], reference['metrics']))
    return r, base, reference
