"""只读冻结后的形态实验，逐项检查训练组，留出组只核对父版与胜出配置。"""
import argparse
import json
import logging
from pathlib import Path

import numpy as np

from evoquant.research.frozen import read_frozen
from evoquant.research.inputs import save
from evoquant.research.patterns import PatternRules
from evoquant.research.regime_diagnostics import describe, evaluation_windows
from evoquant.research.regimes import DOWN, UP, RegimeRules
from evoquant.research.registry import (
    batch_path, config_from, dataset, prepare_inputs, read_manifest, version,
)


def direction_spread(x: dict, key: str, horizon: int = 10) -> dict:
    """按新进入趋势的首根收盘计，持平不算上涨；有效日数不足的片段不计。"""
    events = {UP: [], DOWN: []}
    for j, live in evaluation_windows(x):
        state = x['signals'][key][live, j]
        close = x['close'][live, j]
        starts = np.flatnonzero(state[1:] != state[:-1])+1
        starts = starts[(starts >= 20) & (starts+horizon < len(state))]
        for trend in events:
            idx = starts[state[starts] == trend]
            events[trend].extend((close[idx+horizon] > close[idx]).tolist())
    up, down = (float(np.mean(flags)) if flags else None for flags in events.values())
    return dict(up=up, down=down, spread=up-down if up is not None and down is not None else None)


def diagnose(root: Path, batch: str) -> dict:
    folder = batch_path(root, batch)
    manifest = read_manifest(root)
    meta, winner, report = read_frozen(folder, manifest)
    if not isinstance(winner, PatternRules) or not meta['parent']:
        raise ValueError('需要有父版本的形态模型')
    trials = report['summary']['train']['relative_rounds']
    del report
    _, parent, parent_report = read_frozen(batch_path(root, meta['parent']), manifest)
    del parent_report
    configs = [config_from(t['parameters']) for t in trials]
    if (not isinstance(parent, RegimeRules)
            or not all(isinstance(cfg, PatternRules) and cfg.rules == parent for cfg in configs)
            or [cfg for cfg, trial in zip(configs, trials) if trial['selected']] != [winner]):
        raise ValueError('父版、入选配置或交易参数不一致')
    result = dict(version=version(winner), selected=winner.detector)
    days, bars, market = dataset(root, manifest)
    for phase in ('train', 'validation'):
        group = {s: bars[s] for s in manifest['symbol_split'][phase]}
        choices = configs if phase == 'train' else [winner]
        x = prepare_inputs(days, group, market, choices)
        result[phase] = {}
        for name in ['original', *(cfg.detector for cfg in choices)]:
            if name != 'original':
                x['signals'][name] = x['detectors'][name]
            key = 'state' if name == 'original' else name
            data = describe(x, group, key)
            data['direction'] = {str(n): direction_spread(x, key, n) for n in (5, 10, 20)}
            result[phase][name] = data
        del x
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, default=Path('var/research/windows/us-10y-available'))
    parser.add_argument('--batch', required=True)
    args = parser.parse_args()
    result = diagnose(args.root, args.batch)
    path = batch_path(args.root, args.batch)/'pattern-diagnostics.json'
    if path.exists() and json.loads(path.read_bytes()) == result:
        return
    save(path, result)
    logging.basicConfig(level=logging.INFO)
    logging.info('形态诊断完成，批次 %s', args.batch)


if __name__ == '__main__':
    main()
