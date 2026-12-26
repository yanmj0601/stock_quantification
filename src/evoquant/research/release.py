"""发布使用指定模型，保留末日触发和持仓，不将回测结算发布为卖点。"""
import json
from datetime import date
from pathlib import Path

from evoquant.lab.control import lock
from evoquant.research.inputs import fingerprint, save
from evoquant.research.registry import Config, market_for, prepare_inputs, replay_strategy, version
from evoquant.services.timing_experiment import tradable


def snapshot(days: list[date], bars: dict, vix: dict, manifest: dict, cfg: Config,
             name: str) -> dict:
    market = market_for(days, bars, vix, manifest)
    x = prepare_inputs(days, bars, market, [cfg])
    replay, last = replay_strategy(bars, x, cfg, manifest, keep_open=True)
    for symbol, (order, side) in last.items():
        replay['symbols'][symbol]['points'].append(dict(
            session=days[-1].isoformat(), price=bars[symbol][days[-1]].close, side=side,
            kind='trigger', target_weight=order['weight'], reason=order['reason']))
    history = {}
    for symbol, rows in bars.items():
        candles = [[row.session.isoformat(), row.open, row.high, row.low, row.close]
                   for day, row in sorted(rows.items()) if day in x['index'] and tradable(row)]
        row = replay['symbols'][symbol]
        history[symbol] = dict(candles=candles, points=row['points'], spans=row['spans'],
                               cancelled_orders=row['cancelled_orders'])
    result = dict(version=version(cfg), market='US', as_of_date=replay['end'], history=history,
                  name=name, robot_default=True)
    result['publication_id'] = fingerprint(result)
    return result


def promote_preview(preview: Path, destination: Path, *, preview_id: str, version: str,
                    session: str, symbols: set[str]) -> dict:
    """复核预览的身份和股票池后，将审核过的同一份内容原子发布。"""
    try:
        data = json.loads(preview.read_bytes())
    except FileNotFoundError as exc:
        raise ValueError('缺少发布预览，请先生成预览') from exc
    identity = data.pop('publication_id', None)
    if identity != preview_id or fingerprint(data) != identity:
        raise ValueError('发布预览已变化，请重新核对快照标识')
    if (data.get('version') != version or 'experiment_id' in data
            or data.get('market') != 'US' or data.get('robot_default') is not True):
        raise ValueError('发布预览与当前机器人不一致')
    if data.get('as_of_date') != session:
        raise ValueError('预览不是最近已收盘交易日，请重新生成')
    history = data.get('history', {})
    if set(history) != symbols or any(not row.get('candles') for row in history.values()):
        raise ValueError('预览的行情历史没有覆盖冻结股票池')
    data['publication_id'] = identity
    # 与锁定版选用及日更互斥，不能让在途的旧版本回放覆盖人工切换。
    with lock(destination.with_suffix('.lock'), block=False):
        save(destination, data, replace=True)
    return data
