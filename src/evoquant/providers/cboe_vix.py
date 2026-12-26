"""按上一交易日对齐 Cboe 官方 VIX 收盘，仅供锁定模型的增量模拟。"""
import csv
from datetime import date
from io import StringIO
from math import isfinite
from pathlib import Path

import requests

from evoquant.research.inputs import load_vix

_URL = 'https://cdn-api.cboe.com/api/global/us_indices/daily_prices/VIX_History.csv'
_MAX_BYTES = 2 * 1024 * 1024


def _download() -> bytes:
    payload = bytearray()
    try:
        with requests.get(_URL, stream=True, timeout=(5, 15), allow_redirects=False) as response:
            if response.status_code != 200:
                raise RuntimeError('Cboe VIX 行情暂不可用')
            for chunk in response.iter_content(chunk_size=65536):
                if len(payload) + len(chunk) > _MAX_BYTES:
                    raise RuntimeError('Cboe VIX 行情超过大小上限')
                payload.extend(chunk)
    except (requests.RequestException, OSError):
        raise RuntimeError('获取 Cboe VIX 行情失败') from None
    return bytes(payload)


def _closes(required: list[date]) -> dict[str, float]:
    # 只解析需要的收盘价，不能用最新值填缺口或让当日数据参与决策。
    keys = {day.strftime('%m/%d/%Y'): day.isoformat() for day in required}
    values = {}
    try:
        rows = csv.reader(StringIO(_download().decode('utf-8-sig')), strict=True)
        if next(rows, None) != ['DATE', 'OPEN', 'HIGH', 'LOW', 'CLOSE']:
            raise ValueError
        for row in rows:
            if not row or row[0] not in keys:
                continue
            day = keys[row[0]]
            if day in values or len(row) != 5:
                raise ValueError
            close = float(row[4])
            if not isfinite(close) or close <= 0:
                raise ValueError
            values[day] = close
    except (csv.Error, ValueError):
        raise ValueError('Cboe VIX 格式、日期唯一性或收盘价校验失败') from None
    for day in keys.values():
        if day not in values:
            raise ValueError(f'Cboe VIX 缺少 {day} 收盘价')
    return values


def load_increment(root: Path, dates: list[str]) -> dict[str, float]:
    """日期从训练末日至最新收盘日，返回各增量交易日所需的前一日原始收盘价。"""
    try:
        days = [date.fromisoformat(d) for d in dates]
    except (TypeError, ValueError):
        raise ValueError('VIX 增量日期无效') from None
    if not days or dates != [day.isoformat() for day in sorted(set(days))]:
        raise ValueError('VIX 增量日期必须唯一且升序')
    if len(days) == 1:
        return {}
    try:
        anchor = load_vix(root / 'inputs' / 'vix-research.csv')[days[0]]
    except (OSError, KeyError, TypeError, ValueError, csv.Error):
        raise ValueError('VIX 冻结衔接日缺失或收盘价无效') from None
    if len(days) == 2:
        return {dates[0]: anchor}
    values = _closes(days[:-1])
    if values[dates[0]] != anchor:
        raise ValueError('Cboe VIX 衔接日收盘价与冻结行情不符')
    return {d: values[d] for d in dates[:-1]}
