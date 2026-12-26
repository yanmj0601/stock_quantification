"""从冻结行情与当前策略源码建立研究输入，训练程序不接收验证组。"""
from dataclasses import asdict, dataclass
from datetime import date
from hashlib import sha256
import json
from pathlib import Path

import numpy as np
import pandas as pd

from evoquant.research.inputs import digest, fingerprint
from evoquant.research.registry import model_id, read_manifest, version
from evoquant.research.robot import LABELS, Rules, Strategy

DEFAULT_ROOT = Path('var/research/windows/us-10y-available')


@dataclass(frozen=True)
class Panel:
    open: pd.DataFrame
    high: pd.DataFrame
    low: pd.DataFrame
    close: pd.DataFrame
    volume: pd.DataFrame
    spy: pd.Series
    qqq: pd.Series
    vix: pd.Series
    members: pd.DataFrame | None = None
    sectors: pd.DataFrame | None = None


def reference_digest(manifest: dict) -> str:
    """保留双策略课题的输入标识格式，只根据现行规则和清单计算，不读取历史实验。"""
    rules = Rules()
    # 已有课题的快照绑定以下字段顺序和中文编码。执行协议由 runner 另行校验。
    identity = dict(name='States 87 · 基线', model=model_id(rules), version=version(rules),
                    parameters=asdict(rules), manifest=fingerprint(manifest), parent=None)
    return sha256(json.dumps(identity, ensure_ascii=False).encode()).hexdigest()


def snapshot(root: Path, history: Path | None = None) -> str:
    base = root / 'inputs'
    manifest = json.loads((base / 'manifest.json').read_bytes())
    return fingerprint([digest(base / name) for name in (
        'manifest.json', 'us-repaired.csv', 'vix-research.csv', 'etf-benchmarks.csv'
    )] + [reference_digest(manifest), digest(history) if history else None])


def load(root: Path = DEFAULT_ROOT, history: Path | None = None) -> Panel:
    manifest = read_manifest(root)
    if manifest['market'] != 'US':
        raise ValueError('仅支持美股冻结行情')
    dates = pd.Index(manifest['session_dates'])
    symbols = pd.Index(manifest['symbol_split']['train'])
    base = root / 'inputs'
    raw = pd.read_csv(base / 'us-repaired.csv', keep_default_na=False, float_precision='round_trip')
    raw = raw[raw.symbol.isin(symbols) & raw.session.isin(dates) & (raw.volume > 0)]
    if set(raw.symbol) != set(symbols) or raw.duplicated(['session', 'symbol']).any():
        raise ValueError('训练股票缺失或日期重复')
    if not (np.isfinite(raw[['open', 'high', 'low', 'close', 'volume']]).all().all()
            and (raw.low > 0).all() and (raw.low <= raw[['open', 'close']].min(axis=1)).all()
            and (raw.high >= raw[['open', 'close']].max(axis=1)).all()):
        raise ValueError('日线无效')
    series = raw.set_index(['session', 'symbol']).unstack()
    bars = [series[key].reindex(index=dates, columns=symbols)
            for key in ('open', 'high', 'low', 'close', 'volume')]
    prices = pd.read_csv(base / 'etf-benchmarks.csv').pivot(index='session', columns='symbol', values='close')
    vix = pd.read_csv(base / 'vix-research.csv', index_col='session')['close'].sort_index()
    prior = vix.index[vix.index < dates[0]]
    if not len(prior) or not vix.index.is_unique:
        raise ValueError('VIX 先行日缺失或重复')
    lagged = vix.reindex([prior[-1], *dates[:-1]]).set_axis(dates)
    refs = [prices[s].reindex(dates) for s in ('SPY', 'QQQ')] + [lagged]
    if not all(np.isfinite(s).all() and (s > 0).all() for s in refs):
        raise ValueError('缺少完整基准行情')
    members = sectors = None
    if history:
        from evoquant.lab.universe import load_history
        members, sectors = load_history(history, dates, symbols)
    return Panel(*bars, *refs, members, sectors)


def reference(panel: Panel, root: Path, *,
              exit_reasons: dict[tuple[str, str], str] | None = None) -> pd.DataFrame:
    """由训练行情重算 States 87 意图，可按决策日记录清仓原因供成交后审计。"""
    from evoquant.research.inputs import load_vix
    from evoquant.research.registry import prepare_inputs
    from evoquant.research.segments import market_for_segments
    from evoquant.services.timing_experiment import DailyBar

    manifest = read_manifest(root)
    if (manifest['market'] != 'US' or manifest['symbol_split']['train'] != list(panel.close.columns)
            or manifest['session_dates'] != list(panel.close.index)):
        raise ValueError('研究面板与训练股票或交易日不匹配')
    cfg = Rules()
    days = list(map(date.fromisoformat, panel.close.index))
    bars = {}
    for name in panel.close:
        values = zip(*(getattr(panel, k)[name].values for k in ('open', 'high', 'low', 'close', 'volume')))
        bars[name] = {d: DailyBar(d, *map(float, row)) for d, row in zip(days, values) if row[4] > 0}
    market = market_for_segments(days, bars, load_vix(root / 'inputs/vix-research.csv'))
    x = prepare_inputs(days, bars, market, [cfg])
    del bars
    # 逐日按实际成交更新状态，缺线撤单。不读取次日行情或期末强制平仓点。
    robot = Strategy(x, cfg)
    targets = np.full(panel.close.shape, np.nan)
    position = np.zeros(len(panel.close.columns))
    for i, live in enumerate(x['live']):
        if i:
            traded = live & np.isfinite(targets[i-1])
            position[traded] = targets[i-1, traded]
        signals, weights = robot.plan(i, position)
        if exit_reasons is not None:
            for j in np.flatnonzero((signals != 0) & (weights == 0)):
                exit_reasons[panel.close.columns[j], panel.close.index[i]] = LABELS[signals[j]]
        targets[i, signals != 0] = weights[signals != 0]
    return pd.DataFrame(targets, index=panel.close.index, columns=panel.close.columns)
