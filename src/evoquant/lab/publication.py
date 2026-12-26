"""锁定的单股模型只做模拟推演。模型、训练窗口和当时的成交均不可在更新行情时更换。"""
import ast
from collections.abc import Iterable
import json
from pathlib import Path
import zipfile

import numpy as np
import pandas as pd

from evoquant.research.inputs import digest, fingerprint
from evoquant.research.quotes import checked_prices
from .artifacts import read_round
from .control import Journal, Proposal
from .data import Panel, load, snapshot
from .formula import calculate
from .runner import FEE, protocol
from .timing import Replay, simulate


def locked_model(state: dict, version: str) -> Proposal:
    if (not version or state['status'] != 'locked' or state['selected'] != version
            or state['track'] != 'timing' or state['slot'] != 'model' or state['protocol'] != protocol()):
        raise ValueError('必须指定已锁定且执行协议一致的单股模型')
    row = next((r for r in state['rounds'] if r['version'] == version), None)
    if not row or not row['qualified'] or row['strategy']['version'] != version:
        raise ValueError('锁定版本与准入记录不一致')
    proposal = Proposal.model_validate({k: v for k, v in row['strategy'].items() if k != 'version'})
    code = proposal.model_dump(exclude={'hypothesis', 'summaries'})
    if fingerprint([state['snapshot'], state['protocol'], state['track'], state['slot'],
                    state['hard_stop'], code])[:20] != version:
        raise ValueError('策略公式、仓位参数或训练快照已改变')
    # 当前日更只有 ETF 和个股的增量行情，禁止对需要新 VIX 的模型沿用旧值。
    if any(isinstance(node, ast.Name) and node.id == 'vix' for node in ast.walk(ast.parse(proposal.formula))):
        raise ValueError('该模型需要额外的 VIX 增量行情')
    return proposal


def extend(panel: Panel, dates: list[str], quotes: Iterable[tuple], etfs: dict, *,
           require_current: bool = True) -> Panel:
    """以冻结收盘日为锚，增量复权价换算到原价格基准，缺线不填充。"""
    if not dates or dates[0] != panel.close.index[-1] or dates != sorted(set(dates)):
        raise ValueError('增量交易日与冻结窗口不衔接')
    if len(dates) == 1:
        return panel
    # 冻结末日可能缺线，按每只股票的末次有效共同收盘衔接，不回填冻结期空洞。
    index = {d: i - len(panel.close) + 1 for i, d in enumerate(panel.close.index)}
    index.update({d: i for i, d in enumerate(dates)})
    columns = panel.close.columns
    extra = np.full((5, len(dates) - 1, len(columns)), np.nan)
    scales = {}
    for symbol, day, o, h, low, c, volume, _ in checked_prices(quotes, index):
        if symbol not in columns or volume <= 0:
            continue
        j = columns.get_loc(symbol)
        if day <= dates[0]:
            price = panel.close.at[day, symbol]
            if np.isfinite(price):
                scales[symbol] = price / c
        elif symbol in scales:
            factor = scales[symbol]
            extra[:, index[day] - 1, j] = (o * factor, h * factor, low * factor, c * factor, volume)
    if require_current and not np.isfinite(extra[3, -1]).any():
        raise ValueError('最新交易日没有可衔接的个股行情')
    frames = [pd.concat([f, pd.DataFrame(a, columns=columns, index=dates[1:])])
              for f, a in zip((panel.open, panel.high, panel.low, panel.close, panel.volume), extra)]
    refs = []
    for symbol, prior in [('SPY', panel.spy), ('QQQ', panel.qqq)]:
        current = pd.Series(etfs.get(symbol, {}), dtype=float).reindex(dates)
        if not (np.isfinite(current) & (current > 0)).all():
            raise ValueError(f'{symbol} 缺少复权收盘数据')
        refs.append(pd.concat([prior, current.iloc[1:] * (prior.iloc[-1] / current.iloc[0])]))
    return Panel(*frames, *refs, panel.vix.reindex(frames[0].index))


def history_for(panel: Panel, replay: Replay) -> dict:
    days = panel.close.index.to_numpy()
    prices = [x.to_numpy() for x in (panel.open, panel.high, panel.low, panel.close)]
    history = {}
    for j, symbol in enumerate(panel.close.columns):
        live = np.isfinite(prices[3][:, j]) & (panel.volume.values[:, j] > 0)
        starts = np.flatnonzero(live & ~np.r_[False, live[:-1]])
        ends = np.flatnonzero(live & ~np.r_[live[1:], False])
        spans = [[days[a], days[b]] for a, b in zip(starts, ends, strict=True)]
        candles = [list(row) for row in zip(days[live], *(a[live, j].tolist() for a in prices))]
        points = []
        previous = 0.
        for fill in replay.fills[j]:
            previous = fill['weight']
            reason = '硬止损' if fill['reason'] == '硬止损' else '模型目标仓位变化'
            points.append(dict(session=fill['session'], signalSession=fill['signal_date'], kind='fill',
                               side='buy' if fill['action'] in ('建仓', '加仓') else 'sell',
                               price=fill['price'], target_weight=previous,
                               reason=f"{fill['action']}至 {previous:.0%} · {reason}"))
        # 末日以模型给出的目标与上一次成交目标比较，持仓市值自然漂移不触发调仓。
        target = float(replay.signals.iat[-1, j])
        if live[-1] and np.isfinite(target) and target != previous:
            points.append(dict(session=days[-1], kind='trigger', side='buy' if target > previous else 'sell',
                               price=float(prices[3][-1, j]), target_weight=target,
                               reason=f'收盘目标 {target:.0%}，等待下一交易日开盘'))
        history[symbol] = dict(candles=candles, points=points, spans=spans)
    return history


def _verify_training(folder: Path, report: dict, panel: Panel, replay: Replay, end: str) -> None:
    """全量比对冻结期逐笔成交和最后目标，防止增量数据改变训练历史。"""
    path = folder / 'stocks.zip'
    if digest(path) != json.loads((folder / 'hashes.json').read_bytes())[path.name]:
        raise ValueError('训练成交文件校验失败')
    if report['symbols'] != list(panel.close.columns) or report['curve'][-1]['session'] != end:
        raise ValueError('训练股票或窗口已改变')
    with zipfile.ZipFile(path) as stocks:
        for j, sym in enumerate(report['symbols']):
            fills = [f for f in replay.fills[j] if f['session'] <= end]
            target = replay.signals.at[end, sym]
            if (fills != json.loads(stocks.read(f'{j}.json')) or
                    (float(target) if np.isfinite(target) else None) != report['latest_targets'][sym]):
                raise ValueError(f'{sym} 未复现锁定版本训练记录')


def build(log: Journal, root: Path, study: str, version: str, dates: list[str],
          quotes: list[tuple], etfs: dict, validation: list[str], *,
          quote_anchors: dict[str, str], quote_fingerprint: str) -> dict:
    state = log.raw(study)
    model = locked_model(state, version)
    report = read_round(log, study, version)
    if (state['snapshot'] != snapshot(root) or report['snapshot'] != state['snapshot']
            or report['version'] != version or report['engine'] != state['protocol']
            or state['training_end'] != dates[0]):
        raise ValueError('锁定报告或冻结输入与指定版本不符')
    train = load(root)
    history = {}
    # 验证股只在模型已经锁定后独立推演，不能参与训练、准入或特征计算。
    def run(group: Panel, *, verify: bool) -> None:
        # 当日覆盖在合并后检查。单组缺线时保留历史，不能继续显示此前失效的信号。
        panel = extend(group, dates, quotes, etfs, require_current=False)
        replay = simulate(panel, calculate(panel, model.formula), FEE,
                          reason=model.hypothesis, stop=state['hard_stop'])
        if verify:
            _verify_training(log.folder(study) / version, report, panel, replay, dates[0])
        history.update(history_for(panel, replay))

    run(train, verify=True)
    if validation:
        raw = pd.read_csv(root / 'inputs' / 'us-repaired.csv', keep_default_na=False,
                          float_precision='round_trip')
        raw = raw[raw.symbol.isin(validation) & (raw.volume > 0)].set_index(['session', 'symbol']).unstack()
        held_out = [raw[col].reindex(index=train.close.index, columns=validation)
                    for col in ('open', 'high', 'low', 'close', 'volume')]
        run(Panel(*held_out, train.spy, train.qqq, train.vix), verify=False)
    if snapshot(root) != state['snapshot'] or any(not row['candles'] for row in history.values()):
        raise ValueError('输入发生改变或历史行情不完整')
    current = sum(row['candles'][-1][0] == dates[-1] for row in history.values())
    if not current:
        raise ValueError('最新交易日没有可衔接的个股行情')
    number = state['attempts'].index(version) + 1
    result = dict(market='US', robot_default=True, mode='locked_simulation', study_id=study,
                  name=f"{state['title']} · 第 {number} 轮", version=version, as_of_date=dates[-1],
                  training_end=dates[0], snapshot=state['snapshot'], engine=state['protocol'], history=history,
                  quote_count=current, quote_anchors=quote_anchors, quote_fingerprint=quote_fingerprint)
    result['publication_id'] = fingerprint(result)
    return result
