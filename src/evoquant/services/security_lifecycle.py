"""美股公司行动按日期与证券身份处理，归档不改写历史行情。"""
from __future__ import annotations

from collections import Counter
from dataclasses import asdict, dataclass
from datetime import date, timedelta
import logging
import re
from statistics import median
from typing import Any

from pydantic import BaseModel

from evoquant.domain import Market, utc_now
from evoquant.providers.base import MarketDataProvider, ProviderBar
from evoquant.providers.failover import _valid
from evoquant.providers.us_listing import Catalog, Issuer, SEC, USListingProvider
from evoquant.storage import PostgresConnectionWrapper, PostgreSQLStore, dumps, loads

LOGGER = logging.getLogger(__name__)
KINDS = {'rename', 'continuation', 'conversion', 'spinoff', 'exchange', 'cash', 'reuse', 'hold', 'delisted'}


@dataclass(frozen=True)
class Action:
    symbol: str
    kind: str
    effective_on: date
    related: tuple[str, ...]
    activated: tuple[str, ...]
    evidence: str
    note: str

    def validate(self, session: date) -> None:
        if self.kind not in KINDS or self.effective_on > session:
            raise ValueError('公司行动类型无效或尚未生效')
        if not self.evidence.startswith((SEC, 'https://www.nasdaqtrader.com/')) or not self.note.strip():
            raise ValueError('缺少公告证据或核查说明')
        if not all(re.fullmatch(r'[A-Z]{1,10}(?:-[A-Z]{1,2})?', s) for s in (self.symbol, *self.related)):
            raise ValueError('公司行动代码无效')
        if self.activated and (self.kind not in {'rename', 'continuation', 'spinoff'}
                               or not set(self.activated) <= set(self.related)):
            raise ValueError('禁止将换股对价或复用代码自动接续')
        if self.kind == 'rename' and (len(self.activated) != 1 or self.activated != self.related):
            raise ValueError('普通改码必须明确唯一接续代码')


class LifecycleReport(BaseModel):
    market: str
    session: date | None
    checked_at: str | None
    counts: dict[str, int]
    events: list[Action]
    review: dict[str, str]
    halted: list[str]
    warnings: list[str]


def eligible(conn: PostgresConnectionWrapper, market: Market, symbols: list[str],
             session: date | None = None) -> list[str]:
    if not symbols or market is not Market.US:
        return symbols
    blocked = {r['symbol'] for r in conn.execute(
        "SELECT symbol FROM security_events WHERE market='US' AND symbol=ANY(?)", (symbols,)).fetchall()}
    if session:
        row = conn.execute("SELECT result FROM listing_checks WHERE market='US' AND session=?",
                           (session.isoformat(),)).fetchone()
        if row:
            blocked.update(loads(row['result'])['halted'])
    return [s for s in symbols if s not in blocked]


def protect_archives(conn: PostgresConnectionWrapper) -> None:
    conn.execute("""UPDATE instruments i SET tradable=0
                    WHERE i.market='US' AND i.tradable=1 AND EXISTS
                    (SELECT 1 FROM security_events e WHERE e.market=i.market AND e.symbol=i.symbol)""")


def matching_series(prior: list[tuple[date, float, float]], bars: list[ProviderBar]) -> bool:
    """复权比例稳定且成交量吻合，仅用作已核实普通改码的第二重校验。"""
    prices = {b.session: b for b in bars if b.market is Market.US and b.volume > 0 and _valid(b)}
    overlap = [(price / prices[day].close, volume / prices[day].volume)
               for day, price, volume in prior if day in prices and price > 0 and volume > 0]
    if len(overlap) < 10:
        return False
    factor = median(p for p, _ in overlap)
    return (all(abs(p/factor - 1) <= .001 for p, _ in overlap)
            and sum(abs(v - 1) <= .01 for _, v in overlap) >= len(overlap)*.95)


def _event(row: Any) -> Action:
    return Action(row['symbol'], row['kind'], date.fromisoformat(row['effective_on']),
                  tuple(loads(row['related'])), tuple(loads(row['activated'])), row['evidence'], row['note'])


class Lifecycle:
    def __init__(self, store: PostgreSQLStore, provider: USListingProvider | None = None):
        self.store = store
        self.provider = provider or USListingProvider()

    def report(self) -> dict:
        with self.store.connection() as conn:
            events = [_event(r) for r in conn.execute(
                "SELECT * FROM security_events WHERE market='US' ORDER BY symbol").fetchall()]
            row = conn.execute("""SELECT session,result,checked_at FROM listing_checks WHERE market='US'
                                  ORDER BY session DESC LIMIT 1""").fetchone()
        return dict(market='US', counts=dict(Counter(e.kind for e in events)),
                    events=[asdict(e) for e in events], session=row['session'] if row else None,
                    checked_at=row['checked_at'] if row else None,
                    **(loads(row['result']) if row else dict(review={}, halted=[], warnings=[])))

    def apply(self, actions: list[Action], session: date, issuers: dict[str, Issuer] | None = None,
              *, preview: bool = False) -> list[str]:
        with self.store.connection() as conn:
            return self._apply(conn, actions, session, issuers or {}, preview)

    @staticmethod
    def _apply(conn: PostgresConnectionWrapper, actions: list[Action], session: date,
               issuers: dict[str, Issuer], preview: bool) -> list[str]:
        if not actions:
            return []
        conn.execute("SELECT pg_advisory_xact_lock(hashtext('evoquant:universe:US'))")
        now = utc_now().isoformat()
        existing = {r['symbol']: _event(r) for r in conn.execute(
            "SELECT * FROM security_events WHERE market='US'").fetchall()}
        old = {a.symbol for a in actions}
        if len(old) != len(actions):
            raise ValueError('同一原代码不能重复决策')
        added = set()
        changed = []
        for action in actions:
            action.validate(session)
            symbol = action.symbol
            if symbol in existing:
                if existing[symbol] != action:
                    raise ValueError(f'{symbol} 与已记录的公司行动冲突')
                continue
            row = conn.execute("SELECT * FROM instruments WHERE market='US' AND symbol=? FOR UPDATE",
                               (symbol,)).fetchone()
            if not row:
                raise ValueError(f'未找到原证券 {symbol}')
            for target in action.activated:
                if (target in added or target in old or target in existing or target not in issuers
                        or conn.execute("""SELECT 1 FROM instruments WHERE market='US' AND symbol=?
                            UNION ALL SELECT 1 FROM market_bars WHERE market='US' AND symbol=? LIMIT 1""",
                                        (target, target)).fetchone()):
                    raise ValueError(f'接续代码 {target} 未核实或已有独立历史')
                added.add(target)
                if preview:
                    continue
                name, exchange, _ = issuers[target]
                # 新股票不继承未经核实的指数、行业或用户持仓。下次换池按正式名单确认。
                conn.execute("""INSERT INTO instruments(symbol,market,name,name_zh,exchange,currency,
                             sector,index_membership,tradable,lot_size,updated_at)
                             VALUES (?,'US',?,'',?,'USD','','',1,1,?)""", (target, name, exchange, now))
                if action.kind == 'rename':
                    conn.execute("""INSERT INTO manual_instruments(symbol,market,active,updated_at)
                        SELECT ?,market,1,? FROM manual_instruments WHERE market='US' AND symbol=? AND active=1
                        ON CONFLICT (symbol,market) DO UPDATE SET active=1,updated_at=excluded.updated_at""",
                                 (target, now, symbol))
            changed.append(symbol)
            if not preview:
                conn.execute("""INSERT INTO security_events(market,symbol,kind,effective_on,related,
                    activated,evidence,note,recorded_at) VALUES ('US',?,?,?,?,?,?,?,?)""",
                             (symbol, action.kind, action.effective_on.isoformat(), dumps(action.related),
                              dumps(action.activated), action.evidence, action.note, now))
        if not preview:
            protect_archives(conn)
        return changed

    def check_daily(self, session: date) -> None:
        """由定时器触发。目录失败保留旧状态，间隔至少 30 分钟再查。"""
        from evoquant.providers.yahoo import YahooFinanceProvider
        key = session.isoformat()
        with self.store.connection() as conn:
            # 持久化领取时间，避免调度轮询或进程重启重复拉取目录。
            now = utc_now()
            claimed = conn.execute("""INSERT INTO listing_checks(market,session,checked_at,identities,result)
                VALUES ('US',?,?,?,?) ON CONFLICT(market,session) DO UPDATE SET checked_at=excluded.checked_at
                WHERE listing_checks.identities='{}' AND listing_checks.checked_at<? RETURNING session""",
                (key, now.isoformat(), '{}', dumps(dict(review={}, halted=[], warnings=['目录核查中'])),
                 (now-timedelta(minutes=30)).isoformat())).fetchone()
        if not claimed:
            return
        try:
            self.review(session, self.provider.catalog(session), YahooFinanceProvider())
        except Exception as exc:
            LOGGER.warning('目录核查失败，沿用已确认状态 market=US session=%s error=%s', session, type(exc).__name__)
            with self.store.connection() as conn:
                conn.execute("""UPDATE listing_checks SET result=? WHERE market='US' AND session=?
                             AND identities='{}'""",
                             (dumps(dict(review={}, halted=[], warnings=['目录核查失败，保留已确认状态'])), key))

    def review(self, day: date, catalog: Catalog, quotes: MarketDataProvider) -> None:
        key = day.isoformat()
        with self.store.connection() as conn:
            tracked = {r['symbol'] for r in conn.execute(
                "SELECT symbol FROM instruments WHERE market='US' AND tradable=1").fetchall()}
            last = conn.execute("""SELECT identities FROM listing_checks WHERE market='US'
                AND session<? AND identities<>'{}' ORDER BY session DESC LIMIT 1""", (key,)).fetchone()
        prior = loads(last['identities']) if last else {}
        identities = {s: v[2] for s, v in catalog.issuers.items() if s in tracked}
        review = {}
        actions = []
        lookups = 0
        for symbol in sorted(tracked):
            cik = prior.get(symbol)
            current = identities.get(symbol)
            if cik and current and current != cik:
                actions.append(Action(symbol, 'hold', day, (), (), SEC+'files/company_tickers_exchange.json',
                                      f'SEC 主体编号由 {cik} 变为 {current}，隔离待核查'))
                continue
            if symbol in catalog.listed:
                if cik and not current:
                    identities[symbol] = cik
                continue
            review[symbol] = '交易所目录未匹配，保留历史并继续核查'
            cik = cik or current
            if not cik:
                continue
            identities[symbol] = cik
            if lookups >= 8:
                continue
            lookups += 1
            try:
                found = self.provider.filing(symbol, cik, catalog, day)
                if not found:
                    continue
                kind, related, url, effective = found
                activated = ()
                if kind == 'rename':
                    target, = related
                    if (prior.get(symbol) != cik or target in tracked or target not in catalog.listed
                            or not self._match(symbol, target, day, quotes)):
                        review[symbol] = '改码候选未通过证券身份或历史一致性核验'
                        continue
                    activated = related
                    identities[target] = cik
                actions.append(Action(symbol, kind, effective, related, activated, url, '按申报交割日或首次核实日停用旧代码'))
                review.pop(symbol)
            except Exception as exc:
                LOGGER.warning('公司行动待核 market=US symbol=%s error=%s', symbol, type(exc).__name__)
        with self.store.connection() as conn:
            for action in actions:
                # 单个候选冲突不能撤销其他证券的隔离。
                conn.execute('SAVEPOINT security_action')
                try:
                    self._apply(conn, [action], day, catalog.issuers, False)
                    identities.pop(action.symbol, None)
                except ValueError as exc:
                    conn.execute('ROLLBACK TO SAVEPOINT security_action')
                    review[action.symbol] = str(exc)
                conn.execute('RELEASE SAVEPOINT security_action')
            result = dict(review=review, halted=sorted(catalog.halted & tracked), warnings=list(catalog.warnings))
            conn.execute("""INSERT INTO listing_checks(market,session,checked_at,identities,result)
                VALUES ('US',?,?,?,?) ON CONFLICT(market,session) DO UPDATE SET
                checked_at=excluded.checked_at,identities=excluded.identities,result=excluded.result""",
                         (key, utc_now().isoformat(), dumps(identities), dumps(result)))
        LOGGER.info('美股目录核查 session=%s 事件=%d 待核=%d 全日停牌=%d',
                    key, len(actions), len(review), len(result['halted']))

    def _match(self, symbol: str, target: str, day: date, quotes: MarketDataProvider) -> bool:
        with self.store.connection() as conn:
            prior = [(date.fromisoformat(r['session']), r['close'], r['volume']) for r in conn.execute(
                """SELECT session,close,volume FROM market_bars WHERE market='US' AND symbol=?
                   AND session<? ORDER BY session DESC LIMIT 60""", (symbol, day.isoformat())).fetchall()]
        if not prior:
            return False
        bars = quotes.sync_bars([target], Market.US, prior[-1][0], day)
        return (any(b.session == day and _valid(b) for b in bars)
                and all(b.symbol == target for b in bars) and matching_series(prior, bars))
