"""公开指数成分名单；数据源全部完整取得后才允许替换股票池。"""
from io import BytesIO, StringIO
import os
import re
import pandas as pd

from evoquant.domain import Market
from evoquant.providers.base import ProviderInstrument

US_INDEXES = {'SP500': 500, 'SP400': 400, 'SP600': 600}
CN_INDEXES = {'CSI800': ('000906', 800), 'CSI1000': ('000852', 1000)}
UNIVERSE_IDS = {Market.US: 'SP1500', Market.CN: 'CSI1800'}
UNIVERSE_LABELS = {Market.US: '标普500＋标普400＋标普600', Market.CN: '中证800＋中证1000'}


def parse_us(frame: pd.DataFrame, index: str) -> list[ProviderInstrument]:
    result = []
    for row in frame.to_dict('records'):
        symbol = str(row['Symbol']).strip().replace('.', '-')
        if not re.fullmatch(r'[A-Z][A-Z0-9-]{0,14}', symbol):
            raise ValueError(f'{index}成分代码格式异常')
        name = str(row.get('Security', row.get('Company', symbol))).strip()
        result.append(ProviderInstrument(symbol, Market.US, name, name, 'US', 'USD',
                      str(row.get('GICS Sector', '')), index, True, 1))
    return result


def parse_cn(frame: pd.DataFrame, index: str) -> list[ProviderInstrument]:
    result = []
    for row in frame.to_dict('records'):
        symbol = str(row['成份券代码Constituent Code']).strip().removesuffix('.0').zfill(6)
        exchange = str(row['交易所Exchange'])
        exchange = 'SH' if '上海' in exchange else 'SZ' if '深圳' in exchange else ''
        if not re.fullmatch(r'\d{6}', symbol) or not exchange:
            raise ValueError(f'{index}包含未支持的证券代码或交易所')
        name = str(row['成份券名称Constituent Name']).strip()
        result.append(ProviderInstrument(symbol, Market.CN, name, name, exchange, 'CNY', '', index, True, 100))
    return result


def validate_components(rows: list[ProviderInstrument], index: str) -> None:
    size = len({row.symbol for row in rows})
    expected = US_INDEXES[index] if index in US_INDEXES else CN_INDEXES[index][1]
    valid = expected * .95 <= size <= expected * 1.05 if index in US_INDEXES else size == expected
    if not valid:
        raise ValueError(f'{index}成分数量异常（{size}），保留原股票池')


class IndexUniverseProvider:
    def fetch(self, market: Market) -> list[ProviderInstrument]:
        from curl_cffi.requests import Session
        proxy = os.environ.get('EVOQUANT_US_PROXY') if market is Market.US else None
        session = Session(impersonate='chrome', proxy=proxy)
        result = {}
        try:
            indexes = US_INDEXES if market is Market.US else CN_INDEXES
            for index in indexes:
                if market is Market.US:
                    number = index.removeprefix('SP')
                    url = f'https://en.wikipedia.org/wiki/List_of_S%26P_{number}_companies'
                else:
                    url = f'https://oss-ch.csindex.com.cn/static/html/csindex/public/uploads/file/autofile/cons/{CN_INDEXES[index][0]}cons.xls'
                response = None
                for attempt in range(2):
                    try:
                        response = session.get(url, timeout=35)
                        response.raise_for_status()
                        break
                    except Exception as exc:
                        if attempt:
                            raise RuntimeError(f'{index}成分名单获取失败，保留原股票池') from exc
                if market is Market.US:
                    tables = pd.read_html(StringIO(response.text))
                    frame = next((table for table in tables if 'Symbol' in table.columns and 'Security' in table.columns), None)
                    if frame is None:
                        raise ValueError(f'{index}成分表结构变化')
                    rows = parse_us(frame, index)
                else:
                    frame = pd.read_excel(BytesIO(response.content), dtype=str, engine='xlrd')
                    rows = parse_cn(frame, index)
                validate_components(rows, index)
                for row in rows:
                    if row.symbol in result:
                        # 各名单更新可能不同步；股票池取并集，优先保留先读到的大盘/中盘标签。
                        continue
                    result[row.symbol] = row
        finally:
            session.close()
        minimum = 1490 if market is Market.US else 1800
        maximum = 1520 if market is Market.US else 1800
        if not minimum <= len(result) <= maximum:
            raise ValueError('指数成分并集数量异常，保留原股票池')
        return list(result.values())
