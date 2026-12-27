"""仅核验历史资料的离线报告，不改变冻结输入、模拟账户或正式准入。"""
from bisect import bisect_left
from collections import Counter, defaultdict
from datetime import date
import json
from pathlib import Path
from typing import Literal

import numpy as np
import pandas as pd
from pydantic import BaseModel, ConfigDict, Field, HttpUrl, TypeAdapter, field_validator

from evoquant.warehouse.inputs import digest, fingerprint
from .universe import UNKNOWN, Text, Ticker, history_grid


class IndexChange(BaseModel):
    """单股增删公告是待核线索，无法替代完整名单。"""
    model_config = ConfigDict(strict=True, extra='forbid')
    symbol: Ticker
    index_membership: Literal['SP500', 'SP400', 'SP600']
    change: Literal['added', 'removed']
    effective_on: date
    known_on: date | None
    source: HttpUrl
    sector: Text | None = None

    @field_validator('sector')
    @classmethod
    def reject_placeholder(cls, value: str | None) -> str | None:
        if value and value.casefold() in UNKNOWN:
            raise ValueError('无行业证据请填 null')
        return value


class QuoteCheck(BaseModel):
    """只记录后续同代码有正量报价的旁证，不能由此推断证券身份连续。"""
    model_config = ConfigDict(strict=True, extra='forbid')
    symbol: Ticker
    issuer: Text
    session: date
    checked_on: date
    positive_volume: Literal[True]
    source: HttpUrl


class Receipt(BaseModel):
    """到账证明与事件公告分开核对。仅支持美元现金与固定换股比的普通股。"""
    model_config = ConfigDict(strict=True, extra='forbid', allow_inf_nan=False)
    symbol: Ticker
    kind: Literal['cash', 'stock', 'mixed']
    last_quote_on: date
    effective_on: date
    settled_on: date
    known_on: date
    source: HttpUrl
    cash_per_share: float | None = Field(default=None, gt=0)
    successor_symbol: Ticker | None = None
    exchange_ratio: float | None = Field(default=None, gt=0)


def _coverage(path: Path | None, manifest: dict, issues: list[dict]) -> dict:
    days = manifest['session_dates']
    symbols = manifest['symbol_split']['train']
    if path:
        covered, totals, labels = history_grid(path, pd.Index(days), pd.Index(symbols))
        matches = labels != ''
    else:
        covered = np.zeros(len(days), dtype=bool)
        totals = np.zeros(len(days), dtype=int)
        matches = np.zeros((len(days), len(symbols)), dtype=bool)
    matched = matches.sum(axis=1)
    # 严格加载遇到缺口即停止，这里列完整区间，便于按资料来源分期补齐。
    gaps = []
    for i, day in enumerate(days):
        if matched[i]:
            continue
        reason = ('no_snapshot' if not covered[i] else
                  'no_active_member' if not totals[i] else 'no_training_match')
        if gaps and i and gaps[-1]['end'] == days[i - 1] and gaps[-1]['reason'] == reason:
            gaps[-1].update(end=day, sessions=gaps[-1]['sessions'] + 1)
        else:
            gaps.append(dict(start=day, end=day, sessions=1, reason=reason))

    # 名单相交并不保证当日有正成交量，剔除修复队列中的无记录或零成交量区间。
    dates = {day: i for i, day in enumerate(days)}
    columns = {symbol: j for j, symbol in enumerate(symbols)}
    untradable = []
    for issue in issues:
        if issue['kind'] not in ('internal_gap', 'early_end', 'late_start', 'zero_volume'):
            continue
        n = int(matches[dates[issue['start']]:dates[issue['end']] + 1, columns[issue['symbol']]].sum())
        if n:
            untradable.append(dict(symbol=issue['symbol'], start=issue['start'], end=issue['end'],
                                   kind=issue['kind'], affected_sessions=n))
    return dict(snapshot_sessions=int(covered.sum()), matched_sessions=int((matched > 0).sum()),
                matched_member_days=int(matched.sum()), unmatched_member_days=int((totals - matched).sum()),
                tradable_member_days=int(matched.sum()) - sum(row['affected_sessions'] for row in untradable),
                gaps=gaps, untradable=untradable)


def _changes(path: Path | None, train: set[str], days: list[str]) -> dict:
    rows, seen = [], set()
    outside = 0
    items = TypeAdapter(list[IndexChange]).validate_json(path.read_bytes()) if path else []
    for item in items:
        key = (item.symbol, item.index_membership, item.effective_on)
        if key in seen:
            raise ValueError('同一生效日的指数变动重复或冲突')
        seen.add(key)
        if item.symbol not in train:
            outside += 1
            continue
        visible = None
        if not item.known_on:
            status = 'missing_known_on'
        elif not (days[0] <= item.effective_on.isoformat() <= days[-1] and item.known_on.isoformat() <= days[-1]):
            status = 'outside_window'
        else:
            status = 'in_window'
            visible = days[bisect_left(days, max(item.effective_on, item.known_on).isoformat())]
        rows.append(dict(status=status, visible_on=visible, **item.model_dump(mode='json')))
    usable = [r for r in rows if r['visible_on']]
    return dict(outside_training=outside, in_window=len(usable),
                with_sector=sum(r['sector'] is not None for r in usable), rows=rows)


def _receipt_status(event: dict, evidence: dict, receipt: Receipt | None, end: str) -> str:
    if evidence['review'] != 'ready_for_review':
        return 'event_blocked'
    kind = event['kind']
    if kind not in ('cash', 'mixed', 'stock'):
        return 'check_identity'
    cash = event.get('cash_per_share')
    ratio = event.get('exchange_ratio')
    if ((kind == 'cash' and (ratio is not None or event.get('successor_symbol') is not None))
            or (kind == 'stock' and cash is not None)):
        return 'terms_mismatch'
    if kind in ('cash', 'mixed') and (type(cash) not in (int, float) or not 0 < cash < float('inf')):
        return 'missing_terms'
    if kind in ('stock', 'mixed') and (not event.get('successor_symbol') or
                                       type(ratio) not in (int, float) or not 0 < ratio < float('inf')):
        return 'missing_terms'
    if not receipt:
        return 'missing'
    if (receipt.kind != kind or receipt.last_quote_on.isoformat() != event['last_quote_on']
            or receipt.effective_on.isoformat() != event['effective_on']):
        return 'event_mismatch'
    if receipt.settled_on < receipt.effective_on or receipt.known_on < receipt.settled_on:
        return 'date_conflict'
    if receipt.known_on.isoformat() > end:
        return 'outside_window'
    if (receipt.cash_per_share != cash or receipt.exchange_ratio != ratio
            or receipt.successor_symbol != event.get('successor_symbol')):
        return 'terms_mismatch'
    return 'ready_for_review'


def audit_history(manifest: dict, queue: dict, *, history: Path | None = None, events: Path | None = None,
                  settlements: Path | None = None, index_changes: Path | None = None,
                  quote_checks: Path | None = None) -> dict:
    """将训练行情缺口与本地有来源的证据对照。结果不生成时点名单或资金流水。"""
    paths = dict(history=history, events=events, settlements=settlements, index_changes=index_changes,
                 quote_checks=quote_checks)
    hashes = {k: digest(p) if p else None for k, p in paths.items()}
    if queue['manifest'] != fingerprint(manifest) or queue['events'] != hashes['events']:
        raise ValueError('冻结清单或事件文件与修复队列不符')
    end = queue['window'][-1]
    tails = {r['symbol']: r for r in queue['queue'] if r['kind'] == 'early_end'}
    announcements = {e['symbol']: e for e in json.loads(events.read_bytes())} if events else {}
    checks = {}
    if quote_checks:
        for item in TypeAdapter(list[QuoteCheck]).validate_json(quote_checks.read_bytes()):
            tail = tails.get(item.symbol)
            day = item.session.isoformat()
            if (not tail or item.symbol in checks or day not in manifest['session_dates']
                    or not tail['start'] <= day <= tail['end'] or item.checked_on < item.session):
                raise ValueError('行情旁证重复、日期冲突或未匹配训练股末日缺口')
            checks[item.symbol] = item.model_dump(mode='json')
    backup_days = defaultdict(set)
    for candidate in queue['candidates']:
        if candidate['kind'] == 'early_end':
            backup_days[candidate['symbol']].add(candidate['session'])
    receipts = {}
    payments = TypeAdapter(list[Receipt]).validate_json(settlements.read_bytes()) if settlements else []
    for item in payments:
        if item.symbol not in tails or item.symbol in receipts:
            raise ValueError('到账记录未匹配末日缺口或重复')
        receipts[item.symbol] = item
    terminals = []
    for symbol, row in tails.items():
        evidence, receipt = row['evidence'], receipts.get(symbol)
        status = _receipt_status(announcements.get(symbol, {}), evidence, receipt, end)
        # 可能存在改码或代码复用。即使后续同代码每天都有报价，也不自动续接。
        if evidence.get('status') == 'confirmed':
            follow_up = 'isolate_event'
        elif symbol in checks and evidence['review'] == 'unverified':
            follow_up = ('check_identity_and_adjustment' if len(backup_days[symbol]) == row['sessions']
                         else 'locate_missing_bars')
        else:
            follow_up = 'investigate_event'
        terminals.append(dict(symbol=symbol, last_quote_on=row['last_quote_on'], last_trade_on=row['last_trade_on'],
                              quote_check=checks.get(symbol), backup_sessions=len(backup_days[symbol]),
                              backup_checks=[c for c in queue.get('backup_checks', []) if c['symbol'] == symbol],
                              missing_sessions=row['sessions'], follow_up=follow_up,
                              event_review=evidence['review'], event=evidence, settlement_review=status,
                              receipt=receipt.model_dump(mode='json') if receipt else None))

    coverage = _coverage(history, manifest, queue['queue'])
    changes = _changes(index_changes, set(manifest['symbol_split']['train']), manifest['session_dates'])
    if any(digest(p) != hashes[k] for k, p in paths.items() if p):
        raise ValueError('核验期间输入资料发生改变')
    return dict(audit_only=True, window=queue['window'], manifest=queue['manifest'], inputs=hashes,
                prices=queue['summary']['issues'], history=coverage, index_changes=changes,
                backup_candidates=fingerprint(queue['candidates']),
                follow_up_counts=Counter(item['follow_up'] for item in terminals),
                event_counts=Counter(item['event_review'] for item in terminals),
                settlement_counts=Counter(item['settlement_review'] for item in terminals), terminals=terminals)
