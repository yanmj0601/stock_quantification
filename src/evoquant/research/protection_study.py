"""买卖保护实验。使用现有账户与 V5 评估，仅离线选优和出报告，不支持发布。"""
from dataclasses import asdict
import fcntl
import json
import logging
from pathlib import Path
from statistics import median

import numpy as np

from evoquant.research import protection
from evoquant.research.evaluation import candles_for, evaluate
from evoquant.research.frozen import BASELINE, ENGINE_VERSION, read_frozen
from evoquant.research.inputs import digest, fingerprint, save
from evoquant.research.protection import (
    Guard, Protection, assess, breadth, fill_accuracy, opportunities, participation,
)
from evoquant.research.registry import batch_path, dataset, prepare_inputs, read_manifest
from evoquant.research.robot import Rules
from evoquant.research.scoring import controls
from evoquant.research.training import protocol
from evoquant.services.timing_benchmarks import compare_stocks
from evoquant.services.timing_diagnostics import signal_diagnostics
from evoquant.services.timing_experiment import replay_block

LOGGER = logging.getLogger(__name__)


def select(rows: list[dict]) -> dict:
    """综合达标后同时检查两侧方向、可交易性及实际保护设置。"""
    pool = []
    for row in rows:
        p = Guard(**row['parameters'])
        if (row['passed'] and p.liquid >= 1e6 and p.stop and p.arm and (p.trail or p.retreat)
                and all((row['accuracy'][side]['hit'] or 0) >= .5 for side in ('buy', 'sell'))):
            pool.append(row)
    if not pool:
        raise ValueError('没有同时满足评分、买卖准确性、流动性和止损止盈要求的候选')
    return max(pool, key=lambda row: row['adjusted'])


def describe(cfg: Guard) -> dict:
    return dict(entry=f'{cfg.enter} 宽度低于 {cfg.low:.1%}，自低位回升 {cfg.bounce:.1%}，'
                      f'前日 VIX 低于 {cfg.resume:g}，ATR 占比不超过 {cfg.cap:.0%}。',
                exit=f'{cfg.leave} 宽度达到 {cfg.high:.1%} 后回落 {cfg.rollover:.1%}，'
                     f'或 VIX 达到 {cfg.panic:g}。成本止损 {cfg.stop:g} ATR，盈利 {cfg.arm:g} ATR '
                     f'后跟踪回撤 {cfg.trail:g} ATR，确认 {cfg.confirm} 日。',
                position=f'单股账户目标 {cfg.weight:.0%}，20 日成交额中位数下限 {cfg.liquid:g} 美元，'
                         f'退出后冷静期 {cfg.cooldown} 个有效交易日。')


def identity(manifest: dict, market: dict, plan: list, parent: str) -> dict:
    return dict(manifest=fingerprint(manifest), parent=parent, protocol=protocol(),
                benchmarks=fingerprint(market['etf_closes']), plan=plan,
                model=fingerprint([digest(Path(module)) for module in (protection.__file__, __file__)]))


def replay(group: dict, x: dict, cfg: Guard, manifest: dict, extra: float = 0.) -> dict:
    return replay_block(x['days'], group, Protection(x, cfg).decide,
                        initial_cash=manifest['initial_cash'], fee_rate=manifest['fee_rate']+extra,
                        borrow_rate=manifest['borrow_rate'], split_gaps=True, include_history=False)


def metrics(block: dict, x: dict, candles: list, comparison: dict, windows: dict) -> dict:
    symbols = [block['symbols'][s] for s in x['symbols']]
    eq = np.array([s['equity'] for s in symbols], float).T.copy()
    orders = [s['points'] for s in symbols]
    result = evaluate(eq, orders, candles, x['spans'], comparison)
    result.update(assess(result, *participation(windows, eq)))
    result['accuracy'] = fill_accuracy(x, orders, comparison['fee'])
    return result


def as_row(i: int, cfg: Guard, result: dict) -> dict:
    changes = {k: v for k, v in asdict(cfg).items() if v != getattr(Guard(), k)}
    label = '、'.join(f'{k}={v}' for k, v in changes.items()) or '基础配置'
    return dict(round=i, parameters=asdict(cfg), test=f'市场宽度 · {label}', **result)


def freeze(folder: Path, source: dict, rows: list[dict]) -> dict:
    winner = select(rows)
    version = fingerprint([source['model'], winner['parameters']])
    lock = dict(identity=source, selected=winner['round'], checksum=fingerprint(rows), version=version)
    path = folder/'selection.json'
    if path.exists():
        if json.loads(path.read_bytes()) != lock:
            raise ValueError('保护策略选优记录已冻结')
    else:
        save(path, lock)
    return lock


def run_protection(root: Path, batch: str, plan: list, through: int | None = None,
                   freeze_only: bool = False) -> dict | None:
    if not isinstance(plan, list) or not plan or not all(isinstance(row, dict) for row in plan):
        raise ValueError('需要非空保护策略计划')
    if batch in (BASELINE, 'baseline') or (through is not None and not 0 <= through <= len(plan)):
        raise ValueError('批次或轮次无效')
    try:
        configs = [Guard(**row) for row in plan]
    except TypeError as exc:
        raise ValueError('不支持的保护策略参数') from exc
    if len(set(configs)) != len(configs):
        raise ValueError('保护策略计划不能重复')
    folder = batch_path(root, batch)
    folder.mkdir(parents=True, exist_ok=True)
    with (folder/'.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if (folder/'result-report.json').exists():
            raise FileExistsError('实验已冻结，请指定新的批次')
        m = read_manifest(root)
        meta, _, parent = read_frozen(root/BASELINE, m)
        days, bars, market = dataset(root, m)
        train = {s: bars[s] for s in m['symbol_split']['train']}
        keys = {key for cfg in configs for key in (cfg.enter, cfg.leave)}
        market['guard'] = breadth(days, train, keys)
        source = identity(m, market, plan, meta['version'])
        path = folder/'progress.json'
        rows = []
        if path.exists():
            prog = json.loads(path.read_bytes())
            rows = prog['rounds']
            if (source != prog['identity'] or fingerprint(rows) != prog['checksum']
                    or len(rows) > len(configs) or any(
                        row['round'] != i+1 or row['parameters'] != asdict(configs[i])
                        for i, row in enumerate(rows))):
                raise ValueError('计划、行情、模型或训练记录不一致')
        x = prepare_inputs(days, train, market, [Rules()])
        windows = opportunities(x)
        comparison = controls(x, m['fee_rate'])
        candles = candles_for(days, train)
        for i, cfg in enumerate(configs, 1):
            if i <= len(rows):
                continue
            if through is not None and i > through:
                return None
            block = replay(train, x, cfg, m)
            result = metrics(block, x, candles, comparison, windows)
            rows.append(as_row(i, cfg, result))
            save(path, dict(identity=source, rounds=rows, checksum=fingerprint(rows)), replace=True)
            LOGGER.info('%s 第 %d 个保护配置，调整后 %.2f', batch, i, result['adjusted'])
        selection = freeze(folder, source, rows)
        if freeze_only:
            return None
        index = selection['selected']
        cfg = configs[index-1]
        version = selection['version']
        info = dict(name=f'{batch} · 保护策略 {index} 号', parameters=asdict(cfg),
                    version=version, parent=BASELINE, model=source['model'], manifest=source['manifest'])
        report = {k: m[k] for k in ('data_sha256', 'symbol_split', 'market', 'fee_rate',
                                    'borrow_rate', 'initial_cash')}
        report.update(strategy_name=info['name'], strategy_details=describe(cfg), strategy_sha256=version,
                      engine_version=ENGINE_VERSION, etf_closes=market['etf_closes'], blocks=[],
                      summary={}, signal_diagnostics={}, research=dict(**info, selected=index,
                      protocol=source['protocol'], benchmarks=source['benchmarks'], research_only=True))
        evaluations = {}
        for phase in ('train', 'validation'):
            group = train
            if phase == 'validation':
                group = {s: bars[s] for s in m['symbol_split'][phase]}
                x = prepare_inputs(days, group, market, [Rules()])
                windows = opportunities(x)
                comparison = controls(x, m['fee_rate'])
                candles = candles_for(days, group)
            block = replay(group, x, cfg, m)
            result = metrics(block, x, candles, comparison, windows)
            if phase == 'train' and fingerprint(as_row(index, cfg, result)) != fingerprint(rows[index-1]):
                raise ValueError('逐日成交回放的训练结果不一致，停止验证')
            ref = next(b for b in parent['blocks'] if b['phase'] == phase)
            reference = metrics(ref, x, candles, comparison, windows)
            if reference['path_sha256'] != parent['summary'][phase]['evaluation']['path_sha256']:
                raise ValueError('基线逐日净值不一致')
            delta = sorted(r['net_return'] - ref['symbols'][s]['net_return']
                           for s, r in block['symbols'].items())
            accounts = block['symbols'].values()
            def stressed(extra: float) -> float:
                other = replay(group, x, cfg, m, extra)
                return float(np.mean([s['net_return'] for s in other['symbols'].values()]))
            stats = dict(sessions=len(days), observations=len(group), blocks=1, evaluation=result,
                         reference=dict(reference, name=BASELINE), mean_net_return=result['mean_strategy_return'],
                         cancelled_orders=sum(s['cancelled_orders'] for s in accounts),
                         unsettled=sum(s['ending_quantity'] != 0 for s in accounts),
                         worst_drawdown=max(s['max_drawdown'] for s in accounts),
                         stock_comparison=compare_stocks(block, group),
                         robustness=dict(improved=sum(v>1e-12 for v in delta), median_delta=median(delta),
                                         excluding_best_5=float(np.mean(delta[:-5])) if len(delta)>5 else None),
                         stress=dict(slippage_5bp=stressed(.0005), slippage_15bp=stressed(.0015),
                                     liquid_1m=result['mean_strategy_return'],
                                     zero_recovery=float(np.mean([s['ending_cash']/m['initial_cash']-1
                                                                  for s in accounts]))))
            if phase == 'train':
                stats['relative_rounds'] = [dict(r, selected=r['round']==index) for r in rows]
            evaluations[phase] = result
            report['summary'][phase] = stats
            report['blocks'].append(dict(block, phase=phase))
            report['signal_diagnostics'][phase] = signal_diagnostics(block, group, m['fee_rate'], m['borrow_rate'])
            LOGGER.info('%s %s 评分 %.3f，同仓位超额 %.4f', batch, phase, result['adjusted'], result['timing_excess'])
        for name, data in [('metrics', evaluations), ('version', info), ('result-report', report)]:
            out = folder/f'{name}.json'
            if out.exists() and fingerprint(json.loads(out.read_bytes())) != fingerprint(data):
                raise ValueError('已存在不同的实验文件')
            if not out.exists():
                save(out, data)
        return evaluations
