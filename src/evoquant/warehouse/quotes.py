"""历史冻结和数据导出共用的数据源切换与日线校验。"""
from collections.abc import Iterable, Iterator
from math import isfinite


def checked_prices(rows: Iterable[tuple], index: dict[str, int]) -> Iterator[tuple]:
    """输入按标的及交易日排序。仅检查交易所日历上连续的换源相邻日。"""
    previous = None
    for row in rows:
        symbol, stamp, opening, high, low, close, volume, source = row
        i = index[stamp]
        if previous and previous[0] == symbol and i <= index[previous[1]]:
            raise ValueError(f'{symbol} 日期重复或顺序错乱')
        if (not source or not all(v is not None and isfinite(v) for v in row[2:7])
                or not 0 < low <= min(opening, close) <= max(opening, close) <= high or volume < 0):
            continue
        if (previous and previous[0] == symbol and i == index[previous[1]] + 1
                and source != previous[-1] and abs(opening/previous[5]-1) > .1):
            raise ValueError(f'{symbol} {stamp} 换源跳空超过 10%，请核对复权')
        previous = row
        yield row
