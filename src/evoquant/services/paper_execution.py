"""离线回放与日线模拟共用的账户推进规则。"""
from collections.abc import Callable
from functools import lru_cache
import hashlib
from pathlib import Path

from evoquant.services.paper_ledger import instructions, settle
from evoquant.storage import dumps
from evoquant.strategies import Strategy


@lru_cache(maxsize=1)
def execution_version() -> str:
    directory = Path(__file__).parent
    return hashlib.sha256(b'\0'.join(p.read_bytes() for p in (
        directory/'paper_execution.py', directory/'paper_ledger.py',
        directory.parent/'strategies'/'worker.py'))).hexdigest()


def fingerprint(session: str, bars: dict, evidence: dict) -> str:
    return hashlib.sha256(dumps([session, bars, evidence]).encode()).hexdigest()


def check_jump(previous: dict | None, bars: dict) -> None:
    for symbol in bars:
        if previous and symbol in previous['bars'] and bars[symbol]['split'] in (0, 1):
            change = bars[symbol]['close'] / previous['bars'][symbol]['close']
            if change < 0.6 or change > 1.6:
                raise ValueError(f"{bars[symbol]['session']} {symbol} 价格跳变，需核对拆合股或行情来源")


def advance_day(spec: Strategy, session: str, previous: dict | None, history: dict, bars: dict,
                lots: dict, allow_fills: bool, decide: bool,
                run: Callable[[Strategy, dict], list]) -> dict:
    day = settle(spec, session, previous, bars, lots, allow_fills)
    if decide:
        context = dict(session=session, history=history, bars=bars, cash=day['cash'],
                       shares={s: p['quantity'] for s, p in day['positions'].items()},
                       lots=lots, equity=day['equity'])
        day['orders'] = instructions(spec, run(spec, context), day['positions'], lots)
    else:
        day['notices'].append('暂停期间仅补估值')
    return day
