"""策略身份仅由独立模型和参数决定；实验保留输入与父版本。"""
from dataclasses import asdict
from datetime import date
import json
from pathlib import Path
import re

import numpy as np

from evoquant.research import entry_filter, features, patterns, pullback, regimes, robot, segments, timing_entries
from evoquant.research.inputs import digest, fingerprint, load_bars, load_vix
from evoquant.research.robot import Rules, Strategy
from evoquant.services.timing_benchmarks import read_etf_closes
from evoquant.services.timing_experiment import replay_block, tradable
from evoquant.research.regimes import RegimeRules, RegimeStrategy

Config = pullback.PullbackRules | entry_filter.EntryFilter | timing_entries.TimingRules | Rules | RegimeRules | patterns.PatternRules


def prepare_inputs(days: list, group: dict, market: dict, configs: list[Config]) -> dict:
    x = _features(days, group, market, configs)
    if market.get('split_gaps'):
        x['spans'] = []
        for j, symbol in enumerate(x['symbols']):
            spans = segments.spans_for(days, group[symbol])
            x['spans'].append(spans)
            if len(spans) < 2:
                continue
            for start, stop in spans:
                window = days[start:stop]
                part = {symbol: {d: group[symbol][d] for d in window}}
                clean = _features(window, part, {}, configs)
                for kind in ('signals', 'detectors', 'pullback'):
                    for key, values in clean.get(kind, {}).items():
                        x[kind][key][start:stop, j] = values[:, 0]
    # 只取已经收盘的连续 20 根，额外流动性压力测试不改变原行情。
    turnover = np.zeros_like(x['close'])
    for j, rows in enumerate(group.values()):
        for a, b in x.get('spans', [[(0, len(days))]] * len(group))[j]:
            if b-a >= 20:
                values = np.array([rows[d].volume * rows[d].close if d in rows else np.nan for d in days[a:b]])
                turnover[a:b, j] = features._rolling(values, 20, np.median, lag=0)
    x['turnover20'] = turnover
    return x


def _features(days: list, group: dict, market: dict, configs: list[Config]) -> dict:
    x = features.prepare(days, group, market)
    if any(isinstance(cfg, pullback.PullbackRules) for cfg in configs):
        pullback.add_signals(x, group)
    if any(isinstance(cfg, (timing_entries.TimingRules, entry_filter.EntryFilter)) for cfg in configs):
        timing_entries.add_signals(x, group)
    if any(isinstance(cfg, (RegimeRules, patterns.PatternRules)) for cfg in configs):
        regimes.add_regimes(x, group)
    if any(isinstance(cfg, patterns.PatternRules) for cfg in configs):
        patterns.add_patterns(x, group)
    return x


def build_strategy(x: dict, cfg: Config) -> Strategy | RegimeStrategy | timing_entries.TimingStrategy | pullback.PullbackStrategy:
    if isinstance(cfg, pullback.PullbackRules):
        return pullback.PullbackStrategy(x, cfg)
    threshold = x['market'].get('min_turnover', 0.)
    if threshold:
        liquid = x['turnover20'] >= threshold
        signals = x['signals'].copy()
        for key in ('entry', 'pulse', 'spring', 'reclaim', 'add', 'retest', 'bounce', 'snapback'):
            if key in signals:
                signals[key] = signals[key] & liquid
        x = dict(x, signals=signals)
    if isinstance(cfg, entry_filter.EntryFilter):
        return timing_entries.TimingStrategy(entry_filter.filter_inputs(x, cfg), cfg.timing)
    if isinstance(cfg, timing_entries.TimingRules):
        return timing_entries.TimingStrategy(x, cfg)
    if isinstance(cfg, patterns.PatternRules):
        signals = dict(x['signals'], state=x['detectors'][cfg.detector])
        return RegimeStrategy(dict(x, signals=signals), cfg.rules)
    if isinstance(cfg, RegimeRules):
        return RegimeStrategy(x, cfg)
    return Strategy(x, cfg)


def config_from(parameters: dict) -> Config:
    if parameters.get('policy') == 'pullback':
        return pullback.PullbackRules(**parameters)
    if 'block_conflict' in parameters:
        timing = config_from(parameters['timing'])
        if not isinstance(timing, timing_entries.TimingRules):
            raise ValueError('买卖冲突过滤需要买卖点模型')
        return entry_filter.EntryFilter(timing, parameters['block_conflict'])
    if parameters.get('policy') == 'timing':
        return timing_entries.TimingRules(**dict(parameters, rules=Rules(**parameters['rules'])))
    if 'detector' in parameters:
        return patterns.PatternRules(parameters['detector'], RegimeRules(**parameters['rules']))
    cls = RegimeRules if 'policy' in parameters else Rules
    return cls(**parameters)


def model_id(cfg: Config | None = None) -> str:
    if isinstance(cfg, pullback.PullbackRules):
        return fingerprint([digest(Path(m.__file__)) for m in (features, pullback)])
    if isinstance(cfg, entry_filter.EntryFilter):
        return fingerprint([model_id(cfg.timing), digest(Path(entry_filter.__file__))])
    if isinstance(cfg, timing_entries.TimingRules):
        return fingerprint([digest(Path(m.__file__)) for m in (features, robot, timing_entries)])
    modules = (features, robot, regimes) if isinstance(cfg, RegimeRules) else (features, robot)
    if isinstance(cfg, patterns.PatternRules):
        modules = (features, robot, regimes, patterns)
    return fingerprint([digest(Path(m.__file__)) for m in modules])


def version(cfg: Config) -> str:
    return fingerprint([model_id(cfg), asdict(cfg)])


def batch_path(root: Path, name: str) -> Path:
    if not re.fullmatch(r'[a-zA-Z0-9][a-zA-Z0-9_-]{0,79}', name) or name in ('archive', 'inputs'):
        raise ValueError('批次名无效')
    path = root/name
    if path.is_symlink():
        raise ValueError('批次目录不能是符号链接')
    return path


def read_version(folder: Path) -> tuple[dict, Config]:
    meta = json.loads((folder/'version.json').read_bytes())
    cfg = config_from(meta['parameters'])
    if version(cfg) != meta['version'] or meta['model'] != model_id(cfg):
        raise ValueError('策略源码或参数已变更，请匹配冻结版本')
    return meta, cfg


def read_manifest(root: Path) -> dict:
    base = root/'inputs'
    data = json.loads((base/'manifest.json').read_bytes())
    for key, name in [('data_sha256', 'us-repaired.csv'), ('vix_sha256', 'vix-research.csv')]:
        if digest(base/name) != data[key]:
            raise ValueError(f'{name} 与冻结摘要不一致')
    split = data['symbol_split']
    names = split['train'] + split['validation']
    if not split['train'] or not split['validation'] or len(set(names)) != len(names):
        raise ValueError('训练验证组必须非空、互斥且无重复')
    sessions = data['session_dates']
    if not sessions or sessions != sorted(set(sessions)):
        raise ValueError('交易日不唯一或未排序')
    return data


def dataset(root: Path, manifest: dict) -> tuple:
    days = list(map(date.fromisoformat, manifest['session_dates']))
    bars = load_bars(root/'inputs/us-repaired.csv')
    vix = load_vix(root/'inputs/vix-research.csv')
    market = market_for(days, bars, vix, manifest)
    market['etf_closes'] = benchmark_inputs(root, manifest)
    return days, bars, market


def benchmark_inputs(root: Path, manifest: dict) -> dict:
    prices = manifest.get('etf_closes', {})
    path = root/'inputs/etf-benchmarks.csv'
    if not {'SPY', 'QQQ'}.issubset(prices) and path.is_file():
        return read_etf_closes(path, path.stat().st_mtime_ns)
    return prices


def market_for(days: list, bars: dict, vix: dict, manifest: dict) -> dict:
    split = manifest['symbol_split']
    missing = [s for names in split.values() for s in names
               if not any(tradable(b) for b in bars.get(s, {}).values())]
    if missing:
        raise ValueError(f'缺少可交易行情 {len(missing)} 只，包括 {missing[:5]}')
    train = {s: bars[s] for s in split['train']}
    threshold = manifest.get('min_turnover', 0.)
    if not np.isfinite(threshold) or threshold < 0:
        raise ValueError('流动性门槛无效')
    return dict(segments.market_for_segments(days, train, vix), min_turnover=threshold)


def replay_strategy(group: dict, x: dict, cfg: Config, manifest: dict, *, keep_open: bool = False) -> tuple:
    """研究和发布走同一执行入口，仅发布保留末日持仓与未成交触发。"""
    strategy = build_strategy(x, cfg)
    last = {}

    def decide(context):
        orders = strategy.decide(context)
        if keep_open and context.session == x['days'][-1]:
            for symbol, order in orders.items():
                side = 'buy' if order['weight'] > context.positions[symbol] else 'sell'
                last[symbol] = (order, side)
        return orders

    block = replay_block(x['days'], group, decide, initial_cash=manifest['initial_cash'],
                         fee_rate=manifest['fee_rate'], borrow_rate=manifest.get('borrow_rate', .08),
                         keep_open=keep_open, split_gaps='spans' in x, include_history=False)
    return block, last


def details(cfg: Config) -> dict:
    if isinstance(cfg, pullback.PullbackRules):
        return dict(entry=f'回踩 MA{cfg.anchor} 下方至少 {cfg.depth:g} ATR，趋势 {cfg.trend}，确认 {cfg.turn}，'
                          f'近 20 日成交额中位数至少 {cfg.liquid:g}，量比至少 {cfg.volume:g}。',
                    exit=f'{cfg.exit_rule}，目标 {cfg.target:g} ATR，止损 {cfg.stop:g} ATR，'
                         f'跟踪 {cfg.trail:g} ATR，持有上限 {cfg.hold} 根。',
                    position=f'目标 {cfg.weight:.0%}，宽度 {cfg.breadth:.0%} 至 {cfg.ceiling:.0%}，前日 VIX 低于 {cfg.stress:g}。')
    if isinstance(cfg, entry_filter.EntryFilter):
        info = details(cfg.timing)
        info['entry'] += '信号日已连续破位且均线确认转弱时禁止新开仓。'
        return info
    if isinstance(cfg, timing_entries.TimingRules):
        info = details(cfg.rules)
        if cfg.reclaim:
            info['entry'] += '回踩后收复 MA10，且未超过 MA20 加 1 ATR 时也可入场。'
        if cfg.limit_chase:
            info['entry'] += '超过前 10 根最低价 3 ATR 暂不开仓。'
        if cfg.exit_mode == 'bounce':
            info['exit'] += '低于 MA10 减 1 ATR 时暂缓均线退出，仍受等待上限约束。'
        elif cfg.exit_mode == 'weak_market':
            info['exit'] += '市场宽度至少 45% 且前日 VIX 低于 22 时暂缓均线退出，仍受等待上限约束。'
        return info
    if isinstance(cfg, patterns.PatternRules):
        info = regimes.details(cfg.rules)
        info['entry'] = f'形态判别采用{patterns.NAMES[cfg.detector]}。' + info['entry']
        return info
    if isinstance(cfg, RegimeRules):
        return regimes.details(cfg)
    return dict(
        entry=f'放量趋势突破或五日动量启动。下行暂停开多，震荡跌破箱底后收回可开{cfg.box_size:.0%}。',
        exit=f'初始止损 {cfg.stop:g} ATR，盈利达 3 ATR 后跟踪 {cfg.trail:g} ATR。趋势破位连续 '
             f'{cfg.confirm} 根后由 MA20 与 MA50 确认，最多再等 {cfg.wait} 根。箱体交易另有箱顶与箱底退出。',
        position=f'仅做多，MA20 未上行先试仓 {cfg.initial:.0%}，收涨站回 MA20 且无破位可加至全仓。'
                 f'宽度低于 {cfg.breadth:.0%} 或前日 VIX 达到 {cfg.stress:g} 时暂停买入。次日开盘成交。')
