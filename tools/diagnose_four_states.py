"""冻结后复核四状态识别、单日判定对照和下行反弹的交易样本。"""
import argparse
import json
import logging
from pathlib import Path

from evoquant.research.evaluation import candles_for, evaluate, simulate
from evoquant.research.frozen import read_frozen
from evoquant.research.inputs import save
from evoquant.research.regime_diagnostics import describe
from evoquant.research.regimes import RegimeRules
from evoquant.research.registry import batch_path, dataset, prepare_inputs, read_manifest
from evoquant.research.scoring import controls


def diagnose(root: Path, batch: str) -> dict:
    folder = batch_path(root, batch)
    manifest = read_manifest(root)
    meta, cfg, report = read_frozen(folder, manifest)
    if not isinstance(cfg, RegimeRules):
        raise ValueError('需要匹配当前行情与四状态模型的冻结报告')
    days, bars, market = dataset(root, manifest)
    result = dict(version=meta['version'])
    for phase in ('train', 'validation'):
        group = {s: bars[s] for s in manifest['symbol_split'][phase]}
        x = prepare_inputs(days, group, market, [cfg])
        result[phase] = {'confirmed': describe(x, group, 'state')}
        if phase == 'validation':
            continue
        result[phase]['quick'] = describe(x, group, 'quick')
        quick = dict(x, signals=dict(x['signals'], state=x['signals']['quick']))
        fee, capital = manifest['fee_rate'], manifest['initial_cash']
        candles = candles_for(days, group)
        comparisons = controls(x, fee)
        result[phase]['quick_trades'] = evaluate(
            *simulate(quick, cfg, fee, capital), candles, x.get('spans'), comparisons,
        )
        # 只统计默认开启反弹的对照，15% 目标在此配置中唯一指向下行反弹。
        default = RegimeRules(oversold=True)
        matched = next((r for r in report['summary']['train']['relative_rounds']
                        if RegimeRules(**r['parameters']) == default), None)
        if matched:
            eq, events = simulate(x, default, fee, capital)
            if evaluate(eq, events, candles, x.get('spans'), comparisons)['path_sha256'] != matched['path_sha256']:
                raise ValueError('反弹对照无法复现')
            counts = [sum(p['target_weight'] == .15 for p in points) for points in events]
            result[phase]['snapbacks'] = dict(entries=sum(counts), symbols=sum(n > 0 for n in counts))
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, default=Path('var/research/windows/us-10y-available'))
    parser.add_argument('--batch', required=True)
    args = parser.parse_args()
    result = diagnose(args.root, args.batch)
    out = batch_path(args.root, args.batch)/'regime-diagnostics.json'
    if out.exists() and json.loads(out.read_bytes()) == result:
        return
    save(out, result)
    logging.basicConfig(level=logging.INFO)
    logging.info('四状态诊断已完成，批次 %s', args.batch)


if __name__ == '__main__':
    main()
