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
from .evaluation_v2.batch import verified_report
from .evaluation_v2.study import protocol_for
from .formula import calculate
from .runner import FEE
from .timing import Replay, simulate


def locked_model(state: dict, version: str) -> Proposal:
    if (not version or state['status'] != 'locked' or state['selected'] != version
            or state['track'] != 'timing' or state['slot'] != 'model' or state['protocol'] != protocol_for(state)):
        raise ValueError('必须指定已锁定且执行协议一致的单股模型')
    row = next((r for r in state['rounds'] if r['version'] == version), None)
    if not row or not row['qualified'] or row['strategy']['version'] != version:
        raise ValueError('锁定版本与准入记录不一致')
    proposal = Proposal.model_validate({k: v for k, v in row['strategy'].items() if k != 'version'})
    code = proposal.model_dump(exclude={'hypothesis', 'summaries'})
    if fingerprint([state['snapshot'], state['protocol'], state['track'], state['slot'],
                    state['hard_stop'], code])[:20] != version:
        raise ValueError('策略公式、仓位参数或训练快照已改变')
    return proposal


def requires_vix(model: Proposal) -> bool:
    """公式实际引用 VIX 时才要求增量收盘资料。"""
    return any(isinstance(node, ast.Name) and node.id == 'vix' for node in ast.walk(ast.parse(model.formula)))


def extend(panel: Panel, dates: list[str], quotes: Iterable[tuple], etfs: dict, *,
           require_current: bool = True, vix: dict[str, float] | None = None) -> Panel:
    """以冻结收盘日为锚，增量复权价换算到原价格基准，缺线不填充。"""
    if not dates or dates[0] != panel.close.index[-1] or dates != sorted(set(dates)):
        raise ValueError('增量交易日与冻结窗口不衔接')
    if vix is not None and (set(vix) != set(dates[:-1]) or
                            not all(np.isfinite(x) and x > 0 for x in vix.values())):
        raise ValueError('VIX 必须逐日覆盖前一交易日，且不得包含当前日或未来值')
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
    lagged = panel.vix.reindex(frames[0].index)
    if vix is not None:
        # 新增交易日读取前一股票交易日的收盘。冻结段已滞后，不能再次平移。
        lagged.loc[dates[1:]] = [vix[day] for day in dates[:-1]]
    return Panel(*frames, *refs, lagged)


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


def _stocks(folder: Path) -> Path:
    path = folder / 'stocks.zip'
    if not path.is_file() or digest(path) != json.loads((folder / 'hashes.json').read_bytes())[path.name]:
        raise ValueError('训练成交文件校验失败')
    return path


def _locked_archive(log: Journal, root: Path, state: dict, study: str, version: str) -> tuple[dict, str]:
    """只认本轮原始准入和锁定时保留的逐股文件，离线重评不参与选用。"""
    if state['id'] != study or not (log.folder(study) / version / 'stocks.zip').is_file():
        raise ValueError('缺少锁定版原始训练成交文件')
    row = next(r for r in state['rounds'] if r['version'] == version)
    if state.get('evaluation') != 'v2':
        report = read_round(log, study, version)
        if (state['snapshot'] != snapshot(root) or report['snapshot'] != state['snapshot']
                or report['version'] != version or report['engine'] != state['protocol']):
            raise ValueError('锁定报告或冻结输入与指定版本不符')
        return report, row['artifact']
    report = verified_report(log, state, row, snapshot(root))
    profile = report.get('evaluation_v2') or {}
    if (report.get('research_only') or profile.get('qualified') is not True
            or row['rank'] != [profile['total'], profile['dimensions']['风险控制']]
            or row['changes'] != row['strategy']['formula']):
        raise ValueError('V2 锁定记录与训练准入或排名不一致')
    return report, row['artifact']


def locked_report(log: Journal, root: Path, study: str, version: str) -> tuple[Proposal, dict]:
    """离线核对模拟资格和原始文件，不连接行情库、不生成预览或重建逐股归档。"""
    state = log.raw(study)
    model = locked_model(state, version)
    report, _ = _locked_archive(log, root, state, study, version)
    if report['curve'][-1]['session'] != state['training_end']:
        raise ValueError('训练窗口已改变')
    _stocks(log.folder(study) / version)
    return model, report


def verify_preview(log: Journal, root: Path, study: str, version: str, data: dict) -> None:
    """预览和人工选用可能跨进程，选用时重新核对锁定身份与原始归档。"""
    state = log.raw(study)
    model = locked_model(state, version)
    if requires_vix(model) != bool(data.get('vix_fingerprint')):
        raise ValueError('预览的 VIX 依赖与锁定模型不一致')
    if data['snapshot'] != state['snapshot'] or data['engine'] != state['protocol']:
        raise ValueError('快照或协议不匹配')
    if state.get('evaluation') == 'v2':
        _, artifact = _locked_archive(log, root, state, study, version)
        if data.get('artifact') != artifact or data.get('training_end') != state['training_end']:
            raise ValueError('预览与 V2 锁定归档不一致')
        _stocks(log.folder(study) / version)


def _verify_training(folder: Path, report: dict, panel: Panel, replay: Replay, end: str) -> None:
    """全量比对冻结期逐笔成交和最后目标，防止增量数据改变训练历史。"""
    path = _stocks(folder)
    if report['symbols'] != list(panel.close.columns) or report['curve'][-1]['session'] != end:
        raise ValueError('训练股票或窗口已改变')
    with zipfile.ZipFile(path) as stocks:
        for j, sym in enumerate(report['symbols']):
            fills = [f for f in replay.fills[j] if f['session'] <= end]
            target = replay.signals.at[end, sym]
            if (fills != json.loads(stocks.read(f'{j}.json')) or
                    (float(target) if np.isfinite(target) else None) != report['latest_targets'][sym]):
                raise ValueError(f'{sym} 未复现锁定版本训练记录')


def check_locked(log: Journal, root: Path, *, replay: bool = False) -> list[dict]:
    """离线逐个核对已锁定的单股完整模型，不读取验证股，不写入课题或模拟快照。"""
    rows = []
    panel = None
    for item in log.list():
        if item['track'] != 'timing' or item['status'] != 'locked':
            continue
        name, version = item['id'], item['selected']
        state = log.raw(name)
        if state['slot'] != 'model':
            continue
        row = dict(study=name, version=version, evaluation=state.get('evaluation') or 'v1',
                   eligible_for_preview=False)
        try:
            model, report = locked_report(log, root, name, version)
            row['requires_vix'] = requires_vix(model)
            if replay:
                if panel is None:
                    panel = load(root)
                account = simulate(panel, calculate(panel, model.formula), FEE,
                                   reason=model.hypothesis, stop=state['hard_stop'])
                _verify_training(log.folder(name) / version, report, panel, account, state['training_end'])
                row.update(symbols=len(account.fills), fills=sum(map(len, account.fills)))
                del account
            row['eligible_for_preview'] = True
        except (ValueError, RuntimeError) as exc:
            row['reason'] = str(exc)
        except (OSError, KeyError, IndexError, TypeError, zipfile.BadZipFile):
            row['reason'] = '缺少原始归档或文件格式异常'
        rows.append(row)
    return rows


def build(log: Journal, root: Path, study: str, version: str, dates: list[str],
          quotes: list[tuple], etfs: dict, validation: list[str], *,
          quote_anchors: dict[str, str], quote_fingerprint: str,
          vix: dict[str, float] | None = None) -> dict:
    state = log.raw(study)
    model = locked_model(state, version)
    if requires_vix(model) != (vix is not None):
        raise ValueError('VIX 增量输入与锁定模型不匹配')
    report, artifact = _locked_archive(log, root, state, study, version)
    if state['training_end'] != dates[0]:
        raise ValueError('锁定报告或冻结输入与指定版本不符')
    train = load(root)
    history = {}
    # 验证股只在模型已经锁定后独立推演，不能参与训练、准入或特征计算。
    def run(group: Panel, *, verify: bool) -> None:
        # 当日覆盖在合并后检查。单组缺线时保留历史，不能继续显示此前失效的信号。
        panel = extend(group, dates, quotes, etfs, require_current=False, vix=vix)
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
    if state.get('evaluation') == 'v2':
        result['artifact'] = artifact
    if vix is not None:
        result['vix_fingerprint'] = fingerprint(vix)
    result['publication_id'] = fingerprint(result)
    return result
