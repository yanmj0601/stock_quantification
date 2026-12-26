"""连续区间独立预热；每股仅有一个本金账户，仓位和现金延续。"""
from evoquant.services.timing_experiment import tradable

from evoquant.research.features import market_inputs
from evoquant.services.robot_quality import diagnose


def spans_for(days: list, rows: dict) -> list[tuple[int, int]]:
    """以交易所日历切分半开区间，周末和休市日不算缺失。"""
    spans = []
    start = None
    for i, day in enumerate(days):
        if day in rows and tradable(rows[day]):
            if start is None:
                start = i
        elif start is not None:
            spans.append((start, i))
            start = None
    if start is not None:
        spans.append((start, len(days)))
    return spans


def market_for_segments(days: list, train: dict, vix: dict) -> dict:
    # 同一股票各段互斥，同一日最多计一次宽度。缺口后重新累积 50 根。
    parts = {}
    for symbol, rows in train.items():
        spans = spans_for(days, rows)
        for i, (a, b) in enumerate(spans):
            parts[symbol, i] = rows if len(spans) == 1 else {d: rows[d] for d in days[a:b]}
    return dict(market_inputs(days, parts, vix), split_gaps=True)


def segment_metrics(candles: list, events: list, spans: list) -> tuple[float, dict]:
    """缺口仅截断信号观察窗口，持仓和标的对照均承受复牌跳空。"""
    offset, breaks = 0, set()
    for start, stop in spans:
        if offset:
            breaks.add(candles[offset][0])
        offset += stop-start
    if offset != len(candles):
        raise ValueError('区间和有效日线数量不一致')
    return candles[-1][4]/candles[0][1]-1, diagnose(candles, events, breaks=breaks)
