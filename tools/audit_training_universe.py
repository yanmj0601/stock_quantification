"""只读核验训练名单、可观察行情跨度和组合末日资金风险。"""
from __future__ import annotations

import argparse
from datetime import date
import json
from math import isclose, isfinite
from pathlib import Path
from typing import Literal

import numpy as np
import pandas as pd
from pydantic import BaseModel, ConfigDict, Field, HttpUrl, TypeAdapter

from evoquant.lab.artifacts import read_round
from evoquant.lab.control import Journal
from evoquant.lab.data import DEFAULT_ROOT, reference_digest
from evoquant.lab.universe import load_history
from evoquant.research.inputs import digest, fingerprint


DEFAULT_EVENTS = Path(__file__).resolve().parents[1] / 'configs/evidence/cash-events.json'


class CashEvent(BaseModel):
    """已核验的普通股现金对价，绑定本次研究清单中的末条记录日期。"""
    model_config = ConfigDict(extra='forbid', strict=True, allow_inf_nan=False)

    market: Literal['US']
    currency: Literal['USD']
    symbol: str = Field(min_length=1)
    issuer: str = Field(min_length=1)
    last_quote_on: date
    effective_on: date
    known_on: date
    cash_per_share: float = Field(gt=0)
    source: HttpUrl


def _events(path: Path) -> dict[str, CashEvent]:
    items = TypeAdapter(list[CashEvent]).validate_json(path.read_bytes())
    result = {}
    for event in items:
        if event.symbol in result or event.effective_on <= event.last_quote_on:
            raise ValueError(f'{event.symbol} 现金对价重复或生效日期不晚于末条记录')
        result[event.symbol] = event
    return result


def _cash_scenario(report: dict, frozen: list[dict], days: list[str], events: dict[str, CashEvent]) -> dict:
    """仅复算期末残值，任何证据缺口都保留原估值。"""
    end = date.fromisoformat(days[-1])
    positions = []
    delta = retained = 0.
    for holding in frozen:
        symbol = holding['symbol']
        event = events.get(symbol)
        item = dict(symbol=symbol, value=holding['value'])
        if event is None:
            item['status'] = 'missing'
        elif event.known_on > end:
            item['status'] = 'not_known'
        elif event.effective_on > end:
            item['status'] = 'not_effective'
        elif event.last_quote_on.isoformat() != holding['last']:
            item['status'] = 'quote_mismatch'
        else:
            cash = holding['shares'] * event.cash_per_share
            if not isfinite(cash) or cash <= 0:
                raise ValueError(f'{symbol} 现金对价金额异常')
            gap = [d for d in days if holding['last'] < d < event.effective_on.isoformat()]
            item.update(event.model_dump(mode='json'), status='matched', intervening_sessions=gap,
                        assumed_cash=cash, delta=cash-holding['value'])
            delta += item['delta']
        if item['status'] != 'matched':
            retained += holding['value']
        positions.append(item)
    equity = report['curve'][-1]['equity'] + delta
    return dict(delta=delta, equity=equity, net_return=equity/report['config']['initial_cash']-1,
                retained_value=retained, positions=positions,
                assumptions='期末敏感性。假设持有至合并，复权份额等于普通股数，无税费、利息和再投资。'
                            '缺失交易日的价格和交易行为未知，未匹配部分保留原估值。')


def _manifest(window: Path) -> tuple[dict, list]:
    """用原清单声明的行情摘要绑定课题。不打开包含验证股票的价格文件。"""
    source = window / 'inputs' / 'manifest.json'
    manifest = json.loads(source.read_bytes())
    days = manifest['session_dates']
    split = manifest['symbol_split']
    train = split['train']
    if (manifest['market'] != 'US' or not days or days != sorted(set(days))
            or any(date.fromisoformat(d).isoformat() != d for d in days)):
        raise ValueError('需要美股分段窗口和严格递增的 ISO 交易日')
    if not train or set(train) & set(split['validation']) or len(set(train)) != len(train):
        raise ValueError('训练分组为空、重复或与验证分组重叠')
    identity = [digest(source), manifest['data_sha256'], manifest['vix_sha256'],
                digest(source.parent / 'etf-benchmarks.csv'), reference_digest(manifest)]
    return manifest, identity


def _coverage(manifest: dict) -> tuple[dict, np.ndarray]:
    symbols = manifest['symbol_split']['train']
    days = manifest['session_dates']
    dates = {d: i for i, d in enumerate(days)}
    quoted = np.zeros((len(days), len(symbols)), dtype=bool)
    internal = gaps = 0
    tails = []
    for j, symbol in enumerate(symbols):
        meta = manifest['coverage'][symbol]
        previous = -1
        for start, stop in meta['spans']:
            a, b = dates[start], dates[stop]
            if not previous < a <= b:
                raise ValueError(f'{symbol} 行情跨度交叠或逆序')
            quoted[a:b+1, j] = True
            previous = b
        ix = np.flatnonzero(quoted[:, j])
        if (not len(ix) or days[ix[0]] != meta['first'] or days[ix[-1]] != meta['last']
                or len(ix) != meta['sessions'] or ix[-1]-ix[0]+1-len(ix) != meta['missing_inside']):
            raise ValueError(f'{symbol} 行情清单的日期和跨度不一致')
        internal += int(meta['missing_inside'] > 0)
        gaps += meta['missing_inside']
        if ix[-1] < len(days)-1:
            tails.append(dict(symbol=symbol, last=meta['last'], missing_sessions=len(days)-1-int(ix[-1])))
    tails.sort(key=lambda r: (-r['missing_sessions'], r['symbol']))
    return dict(symbols=len(symbols), complete=int(quoted.all(axis=0).sum()),
                late_start=int((~quoted[0]).sum()), internal_gaps=internal, internal_missing_sessions=gaps,
                early_end=len(tails), tail_missing_sessions=sum(t['missing_sessions'] for t in tails),
                tails=tails, bars=int(quoted.sum())), quoted


def _history(path: Path | None, days: list[str], symbols: list[str], quoted: np.ndarray) -> dict:
    if path is None:
        return dict(status='missing', note='未提供历史成分和行业清单。仅可做固定池诊断，快照本身缺少公司行动信息。')
    rows = []
    members, _ = load_history(path, pd.Index(days), pd.Index(symbols), coverage=rows)
    # 分母用当日已知、有效的全部成分。有行情记录的交集可能比名单交集更小。
    ratios = (members.to_numpy() & quoted).sum(axis=1) / np.array([row['members'] for row in rows])
    return dict(status='checked', min_member_coverage=min(row['coverage'] for row in rows),
                min_quoted_coverage=float(ratios.min()), worst_day=days[ratios.argmin()],
                min_matched_sectors=min(row['sectors'] for row in rows),
                note='仅核对清单结构、日期及训练交集。资料完整性、退市原因和回收额还需另行核验。')


def _risk(report: dict, symbols: set[str], tails: dict, end: str) -> dict:
    last = report['curve'][-1]
    capital = report['config']['initial_cash']
    if (last['session'] != end or not isfinite(capital) or capital <= 0
            or not isfinite(last['equity']) or last['equity'] <= 0):
        raise ValueError('组合窗口末日或资金数据异常')
    frozen, seen = [], set()
    for h in report['holdings']:
        symbol = h['symbol']
        if symbol not in symbols or symbol in seen:
            raise ValueError('存在重复或训练池外持仓')
        seen.add(symbol)
        # 原始冻结清单会保留零成交量行，末日有记录也可能禁止交易。
        if not h['frozen'] and symbol in tails:
            raise ValueError('冻结状态与末日行情不一致')
        if h['frozen']:
            value = h['shares'] * h['price']
            if not isfinite(value) or value <= 0 or not isclose(value, h['value'], abs_tol=1e-6):
                raise ValueError('冻结持仓市值无法对账')
            span = tails.get(symbol, dict(symbol=symbol, last=end, missing_sessions=0))
            frozen.append(dict(**span, shares=h['shares'], price=h['price'], value=value))
    # 持仓明细取末日期末结算前，曲线取结算后。只扣仍被冻结的部分，避免重复收取清算费用。
    unsettled = sum(p['value'] for p in frozen)
    nav = last['equity']
    zero = (nav-unsettled)/capital - 1
    m = report['metrics']
    pairs = [(unsettled, m['unsettled']), (nav-unsettled, last['cash']),
             (zero, m['zero_recovery_return']), (nav/capital-1, m['net_return'])]
    if not all(isclose(x, y, rel_tol=1e-10, abs_tol=1e-8) for x, y in pairs):
        raise ValueError('冻结持仓、期末现金或零回收情景无法对账')
    return dict(version=report['version'], sector_mode=report['sector_mode'], frozen=frozen,
                unsettled=unsettled, frozen_weight=unsettled/nav, net_return=m['net_return'],
                zero_recovery_return=zero, return_at_risk=unsettled/capital)


def audit(window: Path, log: Journal, *, history: Path | None = None, studies: list[str] | None = None,
          cash_scenario: Path | None = None) -> dict:
    """只读取与冻结清单相符的组合研究，单股和审阅空间均不参与统计。"""
    meta, identity = _manifest(window)
    days = meta['session_dates']
    symbols = meta['symbol_split']['train']
    coverage, quotes = _coverage(meta)
    tails = {item['symbol']: item for item in coverage['tails']}
    modes = {fingerprint([*identity, None]): 'fixed'}
    if history is not None:
        modes[fingerprint([*identity, digest(history)])] = 'historical'
    check = _history(history, days, symbols, quotes)
    events = _events(cash_scenario) if cash_scenario is not None else None
    results, skipped = [], []
    names = studies or [s['id'] for s in log.list() if s['track'] == 'portfolio']
    for name in names:
        state = log.raw(name)
        mode = modes.get(state['snapshot'])
        if mode is None or state['track'] != 'portfolio':
            if studies:
                raise ValueError(f'{name} 与组合窗口快照不符，核对研究线、窗口及历史清单')
            skipped.append(name)
            continue
        for row in state['rounds']:
            report = read_round(log, name, row['version'])
            if (report['snapshot'] != state['snapshot'] or report['version'] != row['version']
                    or report['sector_mode'] != mode):
                raise ValueError(f'{name} 报告版本或快照不符')
            result = dict(study=name, **_risk(report, set(symbols), tails, days[-1]))
            if events is not None:
                result['cash_scenario'] = _cash_scenario(report, result['frozen'], days, events)
            results.append(result)
    return dict(start=days[0], end=days[-1], sessions=len(days), coverage=coverage,
                history=check, portfolios=results, skipped=skipped)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--window', type=Path, default=DEFAULT_ROOT)
    parser.add_argument('--history', type=Path, help='可选的时点历史成分 JSONL')
    parser.add_argument('--study', action='append', help='组合课题编号，可多次指定')
    parser.add_argument('--cash-scenario', type=Path, nargs='?', const=DEFAULT_EVENTS,
                        help='只读复算期末现金对价，可另传证据 JSON 路径')
    args = parser.parse_args()
    try:
        data = audit(args.window, Journal(), history=args.history, studies=args.study,
                     cash_scenario=args.cash_scenario)
    except (OSError, ValueError, KeyError, RuntimeError) as exc:
        parser.error(str(exc))
    print(json.dumps(data, ensure_ascii=False, allow_nan=False, indent=2))


if __name__ == '__main__':
    main()
