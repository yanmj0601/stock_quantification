"""训练阶段只接收训练股。进度每轮保存，冻结后选优结果不再变化。"""
from dataclasses import asdict, replace
import json
import logging
from pathlib import Path

from evoquant.research import entry_filter, evaluation, inputs, patterns, point_quality, pullback, registry, scoring, segments, timing_entries
from evoquant.research.evaluation import candles_for, evaluate, simulate
from evoquant.research.inputs import digest, fingerprint, save
from evoquant.research.registry import Config, model_id, prepare_inputs, read_version, version
from evoquant.research.regimes import RegimeRules
from evoquant.research.robot import Rules
from evoquant.services import robot_quality, timing_benchmarks, timing_diagnostics, timing_experiment

LOGGER = logging.getLogger(__name__)
NAMES = dict(stop='止损', trail='移动保护', confirm='破位确认', wait='等待',
             initial='试仓', box_size='箱体仓位', breadth='宽度', stress='VIX',
             policy='四状态', oversold='下行反弹')


def protocol() -> str:
    return fingerprint([digest(Path(__file__)), *(digest(Path(m.__file__)) for m in
                        (evaluation, inputs, timing_experiment, robot_quality, registry, segments, scoring, point_quality, timing_diagnostics, timing_benchmarks))])


def candidates(parent: Config, plan: list[dict]) -> list[Config]:
    if not isinstance(plan, list) or not plan:
        raise ValueError('试验计划必须为非空列表')
    configs = [parent]
    for changes in plan:
        if isinstance(changes, dict) and (changes.get('policy') == 'pullback'
                                         or isinstance(parent, pullback.PullbackRules)):
            base = pullback.PullbackRules() if isinstance(parent, Rules) else parent
            if not isinstance(base, pullback.PullbackRules) or set(changes) - asdict(base).keys():
                raise ValueError('回踩实验参数或父版无效')
            configs.append(replace(base, **changes))
            continue
        if isinstance(parent, entry_filter.EntryFilter):
            if not isinstance(changes, dict):
                raise ValueError('候选参数未注册')
            configs.append(entry_filter.EntryFilter(timing_entries.candidate(parent.timing, changes)))
            continue
        if isinstance(changes, dict) and 'block_conflict' in changes:
            if not isinstance(parent, timing_entries.TimingRules) or len(changes) != 1:
                raise ValueError('买卖冲突过滤只能单独用于买卖点父版')
            configs.append(entry_filter.EntryFilter(parent, changes['block_conflict']))
            continue
        if isinstance(changes, dict) and 'detector' in changes:
            rules = parent.rules if isinstance(parent, patterns.PatternRules) else parent
            if not isinstance(rules, RegimeRules) or len(changes) != 1:
                raise ValueError('形态实验须以四状态模型为父版并固定交易参数')
            configs.append(patterns.PatternRules(changes['detector'], rules))
            continue
        if isinstance(parent, patterns.PatternRules):
            raise ValueError('形态对照只允许切换判别器')
        if isinstance(changes, dict) and (changes.get('policy') == 'timing'
                                         or isinstance(parent, timing_entries.TimingRules)):
            if not isinstance(parent, (Rules, timing_entries.TimingRules)):
                raise ValueError('买卖点实验需要 States 87 或买卖点父版')
            configs.append(timing_entries.candidate(parent, changes))
            continue
        base = parent
        if isinstance(changes, dict) and changes.get('policy') == 'four_states' and isinstance(parent, Rules):
            base = RegimeRules(breadth=parent.breadth, stress=parent.stress)
        if not isinstance(changes, dict) or set(changes) - asdict(base).keys():
            raise ValueError('候选参数未注册')
        configs.append(replace(base, **changes))
    if len(set(configs)) != len(configs):
        raise ValueError('计划包含重复配置或父版本自身')
    return configs


def train(folder: Path, parent: Path, plan: list, manifest: dict,
          days: list, group: dict, market: dict, through: int | None = None) -> tuple:
    meta, cfg = read_version(parent)
    if meta['manifest'] != fingerprint(manifest) or list(group) != manifest['symbol_split']['train']:
        raise ValueError('训练集或输入摘要与父版本不一致')
    configs = candidates(cfg, plan)
    if through is not None and not 0 <= through <= len(plan):
        raise ValueError('轮次超出计划')
    identity = dict(parent=meta['version'], manifest=meta['manifest'], protocol=protocol(), plan=plan,
                    benchmarks=fingerprint(market['etf_closes']),
                    models=sorted({model_id(rules) for rules in configs}))
    path = folder/'progress.json'
    progress = json.loads(path.read_bytes()) if path.exists() else dict(identity=identity, rounds=[])
    rows = progress['rounds']
    if (progress['identity'] != identity or len(rows) > len(configs)
            or any(row['round'] != i or row['parameters'] != asdict(configs[i]) for i, row in enumerate(rows))
            or (rows and progress.get('checksum') != fingerprint(rows))):
        raise ValueError('续跑参数、源码、数据或轮次记录已改变')
    x = prepare_inputs(days, group, market, configs)
    candles = candles_for(days, group)
    comparisons = scoring.controls(x, manifest['fee_rate'])
    for i, rules in enumerate(configs):
        if i < len(rows):
            continue
        if through is not None and i > through:
            return x, None
        eq, marks = simulate(x, rules, manifest['fee_rate'], manifest['initial_cash'])
        result = evaluate(eq, marks, candles, x.get('spans'), comparisons)
        label = '父版本'
        if i and isinstance(rules, pullback.PullbackRules):
            label = pullback.label(rules)
        elif i and isinstance(rules, patterns.PatternRules):
            label = patterns.NAMES[rules.detector]
        elif i and isinstance(rules, entry_filter.EntryFilter):
            label = '禁止破位确认时开仓' if 'block_conflict' in plan[i-1] else str(plan[i-1])
        elif i and isinstance(rules, timing_entries.TimingRules):
            modes = {'normal': '常规退出', 'bounce': '超跌暂缓退出', 'weak_market': '等待市场转弱'}
            label = '、'.join(filter(None, ['收复 MA10' if rules.reclaim else '',
                                          '限制追高' if rules.limit_chase else '',
                                          modes[rules.exit_mode], f'确认 {rules.rules.confirm} 根']))
        elif i:
            label = '、'.join(NAMES[k] if k == 'policy' else f'{NAMES[k]} {v}'
                             for k, v in plan[i-1].items())
        rows.append(dict(round=i, test=label, parameters=asdict(rules), **result))
        progress['checksum'] = fingerprint(rows)
        save(path, progress, replace=True)
        LOGGER.info('%s 第 %d 轮 收益 %.4f 回撤 %.4f 评分 %.4f', folder.name, i,
                    result['mean_strategy_return'], result['max_drawdown'], result['score'])
    # 父版本单独对照，即使候选全败也如实报告最佳新候选，不自动发布。
    eligible = [row for row in rows[1:] if row['eligible']]
    if not eligible:
        raise ValueError('没有候选满足主动退出和独立成交日要求，停止验证')
    best = max(eligible, key=lambda row: row['score'])
    record = dict(identity=identity, checksum=progress['checksum'], selected=best['round'],
                  version=version(configs[best['round']]))
    lock = folder/'selection.json'
    if lock.exists():
        if json.loads(lock.read_bytes()) != record:
            raise ValueError('已冻结的选优记录不一致')
    else:
        save(lock, record)
    return x, rows
