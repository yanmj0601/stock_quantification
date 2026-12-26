"""基线与批次共用冻结流程，验证只回放训练选出的一个候选。"""
import fcntl
import json
from dataclasses import asdict
from pathlib import Path
from statistics import fmean, median

import numpy as np

from evoquant.research.evaluation import candles_for, evaluate, reconcile, simulate
from evoquant.research.frozen import BASELINE, ENGINE_VERSION, read_frozen
from evoquant.research.inputs import fingerprint, save
from evoquant.research.registry import (
    Config, batch_path, config_from, dataset, details, model_id, replay_strategy,
    prepare_inputs, read_manifest, version,
)
from evoquant.research.robot import Rules
from evoquant.research.scoring import controls
from evoquant.research.training import protocol, train
from evoquant.services.timing_benchmarks import compare_stocks
from evoquant.services.timing_diagnostics import signal_diagnostics


def audit(group: dict, x: dict, rules: Config, manifest: dict) -> tuple:
    fee, capital = manifest['fee_rate'], manifest['initial_cash']
    block, _ = replay_strategy(group, x, rules, manifest)
    eq, events = simulate(x, rules, fee, capital)
    reconcile(block, eq, events)
    metrics = evaluate(eq, events, candles_for(x['days'], group), x.get('spans'), controls(x, fee))
    values = block['symbols'].values()
    summary = dict(sessions=len(x['days']), observations=len(group), blocks=1,
                   unsettled=sum(row['ending_quantity'] != 0 for row in values),
                   cancelled_orders=sum(row['cancelled_orders'] for row in values),
                   stock_comparison=compare_stocks(block, group),
                   worst_drawdown=max(row['max_drawdown'] for row in values),
                   mean_net_return=metrics['mean_strategy_return'], evaluation=metrics)
    # 仅对冻结版本做成本、交易能力和未定价持仓的敏感性测试。
    def stressed(extra: float, threshold: float = 0.) -> float:
        market = dict(x['market'], min_turnover=max(threshold, x['market'].get('min_turnover', 0.)))
        curves, _ = simulate(dict(x, market=market), rules, fee+extra, capital)
        return float(np.mean(curves[-1]/capital) - 1)

    summary['stress'] = dict(slippage_5bp=stressed(.0005), slippage_15bp=stressed(.0015),
                             liquid_1m=stressed(0., 1_000_000),
                             zero_recovery=fmean(row['ending_cash']/capital - 1 for row in values))
    signals = signal_diagnostics(block, group, fee, manifest['borrow_rate'])
    return block, summary, signals


def parameter_distance(a: dict, b: dict) -> int:
    if a.keys() != b.keys():
        return 2
    return sum(parameter_distance(v, b[k]) if isinstance(v, dict) and isinstance(b[k], dict)
               else int(v != b[k]) for k, v in a.items())


def finish(folder: Path, manifest: dict, days: list, bars: dict, market: dict,
           training: dict, rows: list | None, parent: Path | None,
           reference: dict | None) -> dict:
    plan = None
    rules = Rules()
    name = 'States 87 · 基线'
    if parent:
        plan = json.loads((folder/'selection.json').read_bytes())
        best = rows[plan['selected']]
        rules = config_from(best['parameters'])
        if version(rules) != plan['version']:
            raise ValueError('候选版本与冻结记录不符')
        name = f"{folder.name} · 第 {best['round']} 轮"
        if reference['train']['evaluation']['path_sha256'] != rows[0]['path_sha256']:
            raise ValueError('父版本净值无法复现')
    meta = dict(name=name, model=model_id(rules), version=version(rules), parameters=asdict(rules),
                manifest=fingerprint(manifest), parent=parent.name if parent else None)
    report = {k: manifest[k] for k in ('data_sha256', 'symbol_split', 'market', 'etf_closes',
                                      'initial_cash', 'fee_rate', 'borrow_rate')}
    report.update(strategy_sha256=meta['version'], strategy_name=name, engine_version=ENGINE_VERSION,
                  strategy_details=details(rules), summary={}, blocks=[], signal_diagnostics={},
                  research=dict(**meta, protocol=protocol(), selected=plan['selected'] if plan else None))
    report['etf_closes'] = market['etf_closes']
    report['research']['benchmarks'] = fingerprint(market['etf_closes'])
    metrics = {}
    for phase in ('train', 'validation'):
        group = {s: bars[s] for s in manifest['symbol_split'][phase]}
        x = training if phase == 'train' else prepare_inputs(days, group, market, [rules])
        block, stats, signals = audit(group, x, rules, manifest)
        metrics[phase] = stats['evaluation']
        if plan and phase == 'train':
            if best['path_sha256'] != metrics[phase]['path_sha256']:
                raise ValueError('候选逐日净值无法复现')
            neighbors = [r for r in rows if r['eligible'] and parameter_distance(
                best['parameters'], r['parameters']) == 1]
            stats['neighbors'] = dict(count=len(neighbors),
                                      median_score=median(r['score'] for r in neighbors) if neighbors else None,
                                      positive=sum(r['score'] > rows[0]['score'] for r in neighbors))
            stats['relative_rounds'] = [dict(row, selected=row['round'] == best['round']) for row in rows[1:]]
        if reference:
            stats['reference'] = dict(reference[phase]['evaluation'], name=parent.name)
            changes = sorted(v['net_return'] - reference[phase]['returns'][s]
                             for s, v in block['symbols'].items())
            stats['robustness'] = dict(median_delta=median(changes), improved=sum(d>1e-12 for d in changes),
                                       excluding_best_5=fmean(changes[:-5]) if len(changes)>5 else None)
        report['summary'][phase] = stats
        report['signal_diagnostics'][phase] = signals
        report['blocks'].append(dict(block, phase=phase))
    # 先写元数据，最后原子创建可见报告。即使中断也不会出现半份网页报告。
    for key, value in [('version', meta), ('metrics', metrics)]:
        path = folder/f'{key}.json'
        if path.exists() and json.loads(path.read_bytes()) != value:
            raise ValueError('目录已有不同版本，请使用新批次')
        if not path.exists():
            save(path, value)
    save(folder/'result-report.json', report)
    return metrics


def run(root: Path, batch: str, plan: list | None = None, parent: str | None = None,
        through: int | None = None, freeze_only: bool = False) -> dict | None:
    folder = batch_path(root, batch)
    if batch == 'baseline' or (plan is None) != (batch == BASELINE) or (
            plan is None and parent is not None) or batch == parent:
        raise ValueError('基线只能初始化一次，实验须使用独立批次名和计划')
    folder.mkdir(parents=True, exist_ok=True)
    with (folder/'.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if (folder/'result-report.json').exists():
            raise FileExistsError('报告已冻结，请使用新批次')
        manifest = read_manifest(root)
        origin = batch_path(root, BASELINE if parent is None else parent) if plan is not None else None
        reference = None
        if origin:
            _, _, report = read_frozen(origin, manifest)
            # 仅保留对照所需的指标和逐股收益，训练期间不加载第二份父版报告。
            reference = {b['phase']: dict(
                evaluation=report['summary'][b['phase']]['evaluation'],
                returns={s: v['net_return'] for s, v in b['symbols'].items()},
            ) for b in report['blocks']}
            del report
        days, bars, market = dataset(root, manifest)
        group = {s: bars[s] for s in manifest['symbol_split']['train']}
        if origin:
            x, rows = train(folder, origin, plan, manifest, days, group, market, through)
            if not rows or freeze_only:
                return None
        else:
            x, rows = prepare_inputs(days, group, market, [Rules()]), None
        return finish(folder, manifest, days, bars, market, x, rows, origin, reference)
