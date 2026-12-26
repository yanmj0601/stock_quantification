"""只读 States 87 训练组，导出五档日信号、次日开盘后的分期反馈与连续同档首日统计。"""
import argparse
import gzip
import logging
from urllib.parse import quote
from zipfile import ZIP_DEFLATED, ZipFile
from pathlib import Path

import numpy as np
import pandas as pd

from evoquant.research.daily_signals import (
    LABELS, calibrate, conviction_points, daily_calls, episode_starts, feedback, hindsight, weighted_success,
)
from evoquant.research.frozen import BASELINE, read_frozen
from evoquant.research.registry import dataset, prepare_inputs, read_manifest
from evoquant.research.robot import Rules
from evoquant.services.timing_diagnostics import HORIZON_WEIGHTS

LOGGER = logging.getLogger(__name__)


def run(root: Path, out: Path) -> None:
    manifest = read_manifest(root)
    _, cfg, report = read_frozen(root/BASELINE, manifest)
    if not isinstance(cfg, Rules):
        raise ValueError('预研仅支持 States 87 基线')
    train = next(b['symbols'] for b in report['blocks'] if b['phase'] == 'train')
    days, bars, market = dataset(root, manifest)
    group = {s: bars[s] for s in manifest['symbol_split']['train']}
    if set(train) != set(group):
        raise ValueError('冻结训练股不一致')
    x = prepare_inputs(days, group, market, [cfg])
    del bars, group
    labels, positions, actions = daily_calls(x, train, cfg)
    del report, train
    dates = np.array([d.isoformat() for d in days])
    names = np.array([LABELS[k] for k in range(-2, 3)])
    out.mkdir(parents=True, exist_ok=True)

    def measure(j: int) -> dict[int, np.ndarray]:
        return feedback(labels[:, j], x['open'][:, j], x['close'][:, j],
                        x['signals']['atr'][:, j], positions[:, j], manifest['fee_rate'])

    outcomes = np.column_stack([weighted_success(measure(j)) for j in range(len(x['symbols']))])
    calibrated, rates = calibrate(labels, x['live'], outcomes)
    summary = []
    latest = []
    # 在逐股导出前汇总，避免为每个观察期复制全市场数据框。
    stats = {}
    scores = []
    for kind, calls in [('形态初判', labels), ('置信度校正', calibrated)]:
        starts = episode_starts(calls, x['live'])
        points = conviction_points(calls, outcomes)
        for code, name in LABELS.items():
            if code == 0:
                continue
            mask = starts & (calls == code)
            valid = mask & np.isfinite(points)
            scores.append(dict(口径=kind, 信号=name, 首日数=mask.sum(), 已成熟数=valid.sum(),
                               加权命中率=outcomes[valid].mean() if valid.any() else None,
                               平均奖惩分=points[valid].mean() if valid.any() else None))
    pd.DataFrame(scores).to_csv(out/'强弱信号奖惩.csv', index=False, encoding='utf-8-sig')
    pd.DataFrame({'日期': dates, '强烈买入历史命中率': rates[2], '强烈卖出历史命中率': rates[-2]}).to_csv(
        out/'每日历史置信度.csv', index=False, encoding='utf-8-sig')
    adjusted_first = episode_starts(calibrated, x['live'])
    first_points = conviction_points(calibrated, outcomes)
    counts = []
    with (
        gzip.open(out/'每日信号.csv.gz', 'wt', encoding='utf-8-sig', compresslevel=3) as stream,
        ZipFile(out/'逐股后视镜.zip', 'w', compression=ZIP_DEFLATED, compresslevel=3) as pack,
    ):
        for j, symbol in enumerate(x['symbols']):
            live = x['live'][:, j]
            level, pos = labels[:, j], positions[:, j]
            first = episode_starts(level, live)
            values = measure(j)
            adjusted = calibrated[:, j]
            detail = pd.DataFrame({'股票': symbol, '日期': dates[live], '日信号': names[adjusted[live]+2],
                                   '形态初判': names[level[live]+2],
                                   '同档首日': adjusted_first[live, j].astype(int), '收盘仓位': pos[live],
                                   '基线动作码': actions[live, j],
                                   '初判首日': first[live].astype(int),
                                   '首日奖惩分': np.where(adjusted_first[live, j], first_points[live, j], np.nan),
                                   **{f'{n}日反馈ATR': v[live] for n, v in values.items()}})
            detail.to_csv(stream, index=False, header=j == 0, float_format='%.6f')
            review = hindsight(adjusted, x['close'][:, j], x['open'][:, j], pos,
                               x['signals']['atr'][:, j], values)
            audit = detail.assign(**{key: col[live] for key, col in review.items()})
            pack.writestr(quote(symbol, safe='')+'.csv',
                          audit.to_csv(index=False, float_format='%.7f').encode('utf-8-sig'))
            counts.append(audit.groupby(['日信号', '同档首日', '复盘结论', '诊断']).size())
            if live[-1]:
                latest.append(detail.iloc[-1, :7].to_dict())
            for k, name in LABELS.items():
                subsets = [(name, level == k)]
                if k == 0:
                    subsets.extend([('持有·有仓', (level == 0) & (pos > 0)),
                                    ('持有·空仓', (level == 0) & (pos == 0))])
                for tag, selected in subsets:
                    for mode, mask in [('同档首日', first), ('全部日线', live)]:
                        used = selected & mask
                        for n, v in values.items():
                            samples = v[used & np.isfinite(v)]
                            passed = samples >= -.5 if k == 0 else samples > 0
                            strong = samples >= 1 if k != 0 else samples <= -1
                            key = (mode, tag, n)
                            total = stats.setdefault(key, np.zeros(5))
                            total += [used.sum(), len(samples), samples.clip(-3, 3).sum(),
                                      passed.sum(), strong.sum()]
    totals = pd.concat(counts).groupby(level=[0, 1, 2, 3]).sum().rename('次数').reset_index()
    totals.to_csv(out/'后视镜汇总.csv', index=False, encoding='utf-8-sig')
    for (mode, tag, n), (size, count, value, hit, large) in stats.items():
        summary.append(dict(口径=mode, 信号=tag, 交易日数=n, 信号数=int(size), 有效数=int(count),
                            反馈均值ATR=value/count if count else None, 达标率=hit/count if count else None,
                            大幅变动率=large/count if count else None))
    frame = pd.DataFrame(summary)
    frame.to_csv(out/'五档分期反馈.csv', index=False, encoding='utf-8-sig')
    combined = []
    for (mode, name), group in frame.groupby(['口径', '信号'], sort=False):
        weights = group['交易日数'].map(HORIZON_WEIGHTS)
        row = {'口径': mode, '信号': name, '信号数': group['信号数'].iloc[0]}
        for key in ('反馈均值ATR', '达标率', '大幅变动率'):
            row[key] = (group[key]*weights).sum(min_count=len(HORIZON_WEIGHTS))
        combined.append(row)
    pd.DataFrame(combined).to_csv(out/'五档加权反馈.csv', index=False, encoding='utf-8-sig')
    pd.DataFrame(latest).to_csv(out/'窗口末日信号.csv', index=False, encoding='utf-8-sig')
    LOGGER.info('已输出 %d 只训练股的 %d 个有效日信号', len(x['symbols']), x['live'].sum())


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, default=Path('var/research/windows/us-10y-available'))
    parser.add_argument('--out', type=Path, default=Path('var/research/diagnostics/daily-signals'))
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO)
    run(args.root, args.out)
