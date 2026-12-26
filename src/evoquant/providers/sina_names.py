"""新浪美股显示名称查询，仅补充名称，不参与行情定价。"""
import logging
import re

import requests

LOGGER = logging.getLogger(__name__)
_CHINESE = re.compile(r'[\u3400-\u9fff]')


def has_chinese(value: str) -> bool:
    return bool(_CHINESE.search(value))


def _quote_code(symbol: str) -> str:
    return 'gb_' + symbol.lower().replace('-', '$').replace('.', '$')


def parse_names(payload: str, symbols: list[str]) -> dict[str, str]:
    expected = {_quote_code(symbol): symbol for symbol in symbols}
    result = {}
    for code, value in re.findall(r'var\s+hq_str_(gb_[a-z0-9_$]+)\s*=\s*"([^"\r\n]*)"\s*;', payload):
        name = value.split(',', 1)[0].strip()
        if code in expected and 0 < len(name) <= 120:
            result[expected[code]] = name
    return result


class SinaNameProvider:
    def fetch_names(self, symbols: list[str]) -> dict[str, str]:
        # 每批最多 50 个代码；失败后停止本次查询，避免持续拖延行情任务。
        symbols = list(dict.fromkeys(s for s in symbols if re.fullmatch(r'[A-Z][A-Z0-9.-]{0,19}', s)))
        result = {}
        with requests.Session() as session:
            for offset in range(0, len(symbols), 50):
                batch = symbols[offset:offset + 50]
                try:
                    response = session.get('https://hq.sinajs.cn/list=' + ','.join(_quote_code(s) for s in batch),
                        headers={'Referer': 'https://finance.sina.com.cn/', 'User-Agent': 'Mozilla/5.0'},
                        timeout=(5, 8))
                    response.raise_for_status()
                    response.encoding = 'gb18030'
                    result.update(parse_names(response.text, batch))
                except requests.RequestException:
                    LOGGER.warning('新浪显示名称查询失败，保留已有名称，待后续同步补齐')
                    break
        return result
