"""三组全部封存后复核调仓实验。只读本次训练归档，另存跨起点配对结果。"""
from argparse import ArgumentParser
import json
import logging
from pathlib import Path
from statistics import fmean, median

from evoquant.lab.control import Journal
from evoquant.lab.data import DEFAULT_ROOT, snapshot
from evoquant.lab.evaluation_v2.batch import verified_report
from evoquant.lab.portfolio_exploration.policy import STYLES, champions
from evoquant.lab.portfolio_exploration.scoring import _verify_curve
from evoquant.lab.portfolio_rebalance.driver import identity
from evoquant.lab.portfolio_rebalance.models import NAMES, Plan, Rule, TRACKS
from evoquant.lab.portfolio_rebalance.proposals import version
from evoquant.lab.portfolio_rebalance.scoring import evaluate
from evoquant.research.inputs import digest, fingerprint, save

LOGGER = logging.getLogger(__name__)


def _sealed(log: Journal, plan: Plan) -> list[dict]:
    """先检查整批封存状态，再打开任一轮归档。"""
    states = []
    for group in TRACKS:
        name = f'{plan.id}-{group.lower()}'
        s = log.raw(name)
        info = s.get('portfolio_rebalance', {})
        if (s['id'] != name or s['track'] != 'portfolio' or info.get('group') != group
                or s['status'] != 'no_candidate' or s['selected'] is not None or s['inflight']
                or s['objective'] != plan.objective
                or not s['used'] == s['budget'] == len(s['rounds']) == plan.budget
                or s['attempts'] != [r['version'] for r in s['rounds']]
                or len(set(s['attempts'])) != plan.budget
                or any(r['qualified'] for r in s['rounds'])):
            raise ValueError(f'{name} 未完整封存或存在正式候选')
        states.append(s)
    return states


def _controls(states: list[dict], plan: Plan, protocol: str, prices: str) -> dict:
    controls = states[0]['portfolio_rebalance']['controls']
    if set(controls) != {'A5', 'A6'}:
        raise ValueError('缺少调仓对照')
    experiment = fingerprint([plan.model_dump(), protocol, prices, controls])
    for state in states:
        info = state['portfolio_rebalance']
        if (state['snapshot'] != prices or state['protocol'] != protocol
                or info['experiment'] != experiment or info['controls'] != controls):
            raise ValueError('调仓计划、训练快照、执行协议或组间对照不一致')
    for name, defense in [('A5', 'standard'), ('A6', 'staged')]:
        control = controls[name]
        expected = evaluate(control['phases'], controls['A5']['phases'], controls['A6']['phases'])
        if (control['strategy'] != Rule(defense=defense).model_dump()
                or control['evaluation'] != expected):
            raise ValueError(f'{name} 对照参数或评价不一致')
    return controls


def paired(phases: list[dict], reference: list[dict]) -> dict:
    """差值一律为候选减对照，回撤、换手和水下时长低于对照时为负。"""
    deltas = []
    for trial, base in zip(phases, reference, strict=True):
        if trial['offset'] != base['offset']:
            raise ValueError('调仓起点没有对齐')
        item = {k: trial['metrics'][k] - base['metrics'][k]
                for k in ('annual', 'max_drawdown', 'underwater_days', 'turnover', 'exposure')}
        deltas.append(dict(offset=trial['offset'], **item,
                           annual_double=trial['annual_double'] - base['annual_double']))
    return dict(deltas=deltas, annual_wins=sum(d['annual'] > 0 for d in deltas),
                double_wins=sum(d['annual_double'] > 0 for d in deltas),
                lower_drawdown=sum(d['max_drawdown'] < 0 for d in deltas),
                joint_wins=sum(d['annual'] > 0 and d['max_drawdown'] <= 0 for d in deltas),
                median_annual_delta=median(d['annual'] for d in deltas),
                mean_delta={k: fmean(d[k] for d in deltas) for k in deltas[0] if k != 'offset'})


def _summary(rows: list[dict]) -> dict:
    """同分优先保留按组、轮次顺序首次出现的诊断方案。"""
    distinct = {}
    for row in rows:
        distinct.setdefault(row['behavior'], row)
    new = [r for r in distinct.values() if r['unique']]
    valid = [r for r in new if r['passed']]
    representatives = {style: max(valid, key=lambda r: r['scores'][style])['label']
                       if valid else None for style in STYLES}
    counts = {k: sum(r[k] for r in rows) for k in ('passed', 'improved', 'challenge')}
    return dict(count=len(rows), distinct=len(distinct), unique=len(new), **counts,
                unique_counts={k: sum(r[k] for r in new) for k in counts},
                representatives=representatives)


def collect(log: Journal, plan: Plan, root: Path = DEFAULT_ROOT) -> dict:
    """复算封存摘要并校验跨起点评价、组内优选和首起点净值。"""
    states = _sealed(log, plan)
    protocol, prices = identity(), snapshot(root)
    controls = _controls(states, plan, protocol, prices)
    control_paths = {fingerprint(v['phases']): k for k, v in controls.items()}
    rows, seen, groups = [], dict(control_paths), {}
    for s in states:
        info = s['portfolio_rebalance']
        group = info['group']
        local = set(control_paths)
        start = len(rows)
        for n, r in enumerate(s['rounds'], 1):
            label = f'{group}-R{n}'
            doc = verified_report(log, s, r, prices)
            phases = doc['phases']
            ev = evaluate(phases, controls['A5']['phases'], controls['A6']['phases'])
            behavior = fingerprint(phases)
            node = r['node']
            rule = Rule.model_validate(doc['strategy'])
            if (rule.mode not in TRACKS[group] or rule.model_dump() != r['strategy']
                    or version(info, doc['strategy']) != r['version']
                    or doc['attempt'] != n or r['hypothesis'] != doc['hypothesis']
                    or node['style'] != STYLES[(n-1) % len(STYLES)] or node['mode'] != NAMES[rule.mode]
                    or doc['baseline'] != controls['A6']['phases'][0]['metrics']
                    or doc['eligible'] or not doc['research_only'] or doc['sector_mode'] != 'fixed'
                    or doc['metrics'] != phases[0]['metrics']
                    or doc['stress']['double']['annual'] != phases[0]['annual_double']
                    or node['n'] != n or node['metrics'] != doc['metrics']
                    or node['evaluation'] != ev or doc['portfolio_evaluation'] != ev
                    or node['behavior'] != behavior or node['unique'] != (behavior not in local)):
                raise ValueError(f'{label} 调仓参数、证据或跨起点评价不一致')
            _verify_curve(doc)
            rows.append(dict(label=label, study=s['id'], version=r['version'], artifact=r['artifact'],
                             mode=node['mode'], style=node['style'], hypothesis=r['hypothesis'],
                             strategy=doc['strategy'], behavior=behavior, unique=node['unique'],
                             duplicate_of=seen.get(behavior), phases=phases, **ev,
                             paired={k: paired(phases, c['phases']) for k, c in controls.items()}))
            local.add(behavior)
            seen.setdefault(behavior, label)
        if info['champions'] != champions([r['node'] for r in s['rounds']]):
            raise ValueError(f'{group} 组的风格代表与重评不一致')
        groups[group] = dict(calls=len(info['calls']), **_summary(rows[start:]))
    if protocol != identity() or prices != snapshot(root) or states != _sealed(log, plan):
        raise RuntimeError('复核期间训练归档、协议或快照发生变化')
    overall = _summary(rows)
    return dict(snapshot=prices, protocol=protocol, audit_code=digest(Path(__file__)),
                plan=plan.model_dump(), controls=controls, rows=rows, by_group=groups,
                overall=overall, representatives=overall['representatives'],
                research_only=True, data_eligible=False)


def write_report(log: Journal, report: dict) -> Path:
    """在独立评价目录按摘要去重，拒绝覆盖同名的不同报告。"""
    path = log.root / 'evaluations' / 'portfolio-rebalance' / fingerprint(report)[:20] / '调仓复核.json'
    try:
        save(path, report)
    except FileExistsError:
        if json.loads(path.read_bytes()) != report:
            raise RuntimeError('已存在的调仓复核报告与本次结果不一致')
    return path


def main() -> None:
    parser = ArgumentParser(description=__doc__)
    parser.add_argument('--plan', type=Path, default=Path('configs/lab/portfolio-rebalance.json'))
    parser.add_argument('--root', type=Path, default=DEFAULT_ROOT, help='冻结训练行情窗口')
    args = parser.parse_args()
    try:
        plan = Plan.model_validate_json(args.plan.read_bytes())
        log = Journal()
        report = collect(log, plan, args.root)
        path = write_report(log, report)
    except (KeyError, ValueError, RuntimeError, OSError) as exc:
        parser.error(str(exc))
    LOGGER.info('调仓诊断复核完成，汇总 %s，报告 %s', report['overall'], path)


if __name__ == '__main__':
    logging.basicConfig(level=logging.INFO, format='%(asctime)s %(message)s')
    main()
