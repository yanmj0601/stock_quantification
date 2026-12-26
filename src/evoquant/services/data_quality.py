"""保存实际输入的可验证质量摘要，不把覆盖率解释为策略合格率。"""
from collections import Counter
from datetime import date
from math import isfinite
from typing import Mapping

from evoquant.domain import Market
from evoquant.services.market_data import MarketBar


def summarize_data_quality(
    bars: list[MarketBar], *, universe: Mapping[Market, list[str]],
    as_of_date: date | None = None, minimum_bars: int = 1,
    excluded: list[dict] | None = None,
) -> dict:
    """异常分类可重叠；排除数只接受执行方明确传入的实际分类。"""
    cutoff = as_of_date or date.today()
    requested = {(market, symbol) for market, symbols in universe.items() for symbol in symbols}
    grouped = {key: [] for key in requested}
    for bar in bars:
        key = (bar.market, bar.symbol)
        if key in grouped and bar.session <= cutoff:
            grouped[key].append(bar)
    observed = [rows for rows in grouped.values() if rows]
    actual = [bar for rows in observed for bar in rows]
    sources = Counter((bar.source, bar.adjusted) for bar in actual)
    invalid = sum(any(not isfinite(v) or v <= 0 for bar in rows
                      for v in (bar.open, bar.high, bar.low, bar.close)) for rows in observed)
    duplicates = sum(len({bar.session for bar in rows}) != len(rows) for rows in observed)
    mixed = sum(len({(bar.source, bar.adjusted) for bar in rows}) > 1 for rows in observed)
    unadjusted = sum(any(not bar.adjusted for bar in rows) for rows in observed)
    insufficient = sum(len({bar.session for bar in rows}) < minimum_bars for rows in observed)
    exclusions = Counter(row['code'] for row in excluded or [])
    warnings = []
    for count, message in ((len(requested) - len(observed), '只原始范围股票未加载输入日K（可能已被排除，不表示全库无缓存）'),
                           (insufficient, '只有行情股票未达到策略最低历史根数'),
                           (invalid, '只股票存在非有限或非正价格'),
                           (duplicates, '只股票存在重复交易日期'),
                           (mixed, '只股票的来源或复权口径混用'),
                           (unadjusted, '只股票包含未复权日K')):
        if count:
            warnings.append(f'{count}{message}。')
    return dict(version=1, as_of_date=cutoff.isoformat(),
        start_date=min((bar.session for bar in actual), default=None).isoformat() if actual else None,
        end_date=max((bar.session for bar in actual), default=None).isoformat() if actual else None,
        bar_count=len(actual), input_symbols=len(requested), observed_symbols=len(observed),
        missing_symbols=len(requested) - len(observed), minimum_bars=minimum_bars,
        insufficient_history_symbols=insufficient, invalid_price_symbols=invalid,
        duplicate_session_symbols=duplicates, inconsistent_source_symbols=mixed,
        unadjusted_symbols=unadjusted,
        source_adjustment_distribution=[dict(source=source, adjusted=adjusted, bars=count)
            for (source, adjusted), count in sorted(sources.items())],
        excluded_symbols=len(excluded) if excluded is not None else None,
        exclusion_summary=[dict(code=code, count=count) for code, count in sorted(exclusions.items())],
        warnings=warnings)


def summarize_data_admission(universe, flags_by_symbol) -> dict:
    """复用策略实际输出的数据风险标记；每股仅计首个原因。"""
    labels = {'no_input': '无时点内输入', 'insufficient_data': '历史不足',
              'needs_resync': '价格、日期重复或来源复权检查未达标', 'stale_data': '时点过旧'}
    counts = Counter()
    eligible = 0
    for key in {(market, symbol) for market, symbols in universe.items() for symbol in symbols}:
        flags = flags_by_symbol.get(key)
        code = 'no_input' if flags is None or 'missing_data' in flags else next(
            (code for code in ('insufficient_data', 'needs_resync', 'stale_data') if code in flags), None)
        if code:
            counts[code] += 1
        else:
            eligible += 1
    return dict(data_eligible_symbols=eligible, data_excluded_symbols=sum(counts.values()),
                data_exclusion_summary=[dict(code=code, label=label, count=counts[code])
                    for code, label in labels.items() if counts[code]])
