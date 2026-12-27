"""美股收盘快照与盘前复核。与手工关注、指数和交易权限独立。"""
from collections import Counter, defaultdict
from dataclasses import asdict, dataclass
from datetime import date, datetime, time, timedelta
from decimal import Decimal, InvalidOperation
from hashlib import sha256
from zoneinfo import ZoneInfo

from evoquant.domain import Market, new_id, utc_now
from evoquant.providers.longbridge import LongbridgeProvider
from evoquant.providers.us_directory import Candidate, fetch_directory, secondary_caps
from evoquant.services.kline_completeness import session_close, session_closes
from evoquant.services.scheduler import pool_maintenance_enabled
from evoquant.storage import PostgreSQLStore, dumps, loads

EASTERN = ZoneInfo('America/New_York')
CAP = Decimal('1000000000')
PRICE = Decimal('2')
RULE = 'us-common-adr-reit-usd2-cap1b-v1'


def _number(value: object) -> Decimal | None:
    try:
        n = Decimal(str(value).replace(',', '').replace('$', ''))
    except InvalidOperation:
        return None
    return n if n.is_finite() and n > 0 else None


@dataclass(frozen=True)
class Decision:
    item: Candidate
    price: Decimal | None
    cap: Decimal | None
    reason: str
    observation: dict

    @property
    def qualifies(self) -> bool:
        return bool(not self.reason and self.price and self.price >= PRICE and self.cap and self.cap >= CAP)


def decide(item: Candidate, day: date, pair: tuple[dict, dict], other: str | None = None) -> Decision:
    quote, metrics = pair
    price = _number(quote.get('last_done'))
    cap = _number(metrics.get('total_market_value'))
    secondary = _number(other)
    try:
        observed = datetime.fromtimestamp(int(quote['timestamp']), EASTERN)
    except (TypeError, ValueError, OverflowError, OSError, KeyError):
        observed = None
    reason = item.problem
    if not reason:
        if not observed or observed.date() != day or observed.time() < time(9, 30) or observed.time() > time(16, 15):
            reason = '报价日期或时段异常'
        elif quote.get('trade_status') != 0:
            reason = '交易状态异常'
        elif not price or price != _number(metrics.get('last_done')):
            reason = '报价缺失或不一致'
        elif not cap:
            reason = '市值缺失'
        elif price >= PRICE and secondary and (secondary >= CAP) != (cap >= CAP):
            reason = '两来源市值跨门槛'
    observation = {'candidate': asdict(item), 'secondary': other, 'metrics': {
        k: metrics.get(k) for k in ('last_done', 'total_market_value')},
        'quote': {k: quote.get(k) for k in (
            'last_done', 'timestamp', 'trade_status', 'volume', 'open', 'high', 'low')}}
    return Decision(item, price, cap, reason, observation)


def effective_date(day: date, known_at: datetime) -> date:
    """只允许在真实可知之后的下一次开盘生效。"""
    now = known_at.astimezone(EASTERN)
    start = max(day + timedelta(days=1), now.date() + timedelta(days=int(now.time() >= time(9, 30))))
    return min(session_closes(Market.US, start, start + timedelta(days=15)))


def publish(store: PostgreSQLStore, day: date, phase: str, decisions: list[Decision], known_at: datetime) -> dict:
    close = session_close(Market.US, day)
    if phase not in ('close', 'final') or not close or close > known_at or not decisions:
        raise ValueError('无有效交易日或候选为空')
    by_symbol = {d.item.symbol: d for d in decisions}
    if len(by_symbol) != len(decisions):
        raise ValueError('重复代码')
    groups = defaultdict(set)
    identities = Counter(d.item.security_id for d in decisions if d.item.security_id)
    for d in decisions:
        if d.item.cik and d.cap and not d.item.problem:
            groups[d.item.cik].add(d.cap >= CAP)
    with store.connection() as conn:
        conn.execute("SELECT pg_advisory_xact_lock(hashtext('evoquant:universe:US'))")
        existing = conn.execute("SELECT summary FROM us_pool_snapshots WHERE session=? AND phase=?",
                                (str(day), phase)).fetchone()
        if existing:
            return loads(existing['summary'])
        latest = conn.execute("SELECT * FROM us_pool_snapshots ORDER BY session DESC,phase DESC LIMIT 1").fetchone()
        if latest and (latest['session'], latest['phase']) >= (str(day), phase):
            raise ValueError('禁止用旧快照覆盖新名单')
        prior = {r['symbol']: r for r in conn.execute(
            "SELECT * FROM us_pool_entries WHERE snapshot_id=?", (latest['id'],)).fetchall()} if latest else {}
        baseline = {r[0] for r in conn.execute("""SELECT symbol FROM us_pool_entries
            WHERE member AND snapshot_id=(SELECT id FROM us_pool_snapshots WHERE session<?
                ORDER BY session DESC,phase DESC LIMIT 1)""", (str(day),)).fetchall()}
        if latest and len(decisions) < .95 * loads(latest['summary'])['scanned']:
            raise ValueError('目录异常缩小，保留上版')
        blocked = {r[0] for r in conn.execute("SELECT symbol FROM security_events WHERE market='US'").fetchall()}
        check = conn.execute("SELECT result FROM listing_checks WHERE market='US' AND session=?", (str(day),)).fetchone()
        halted = set(loads(check[0])['halted']) if check else set()
        for symbol, row in prior.items():
            if symbol not in by_symbol and row['member']:
                item = Candidate(symbol, row['name'], row['cik'], row['security_id'], row['listed_on'])
                by_symbol[symbol] = Decision(item, None, None, '目录消失或类型变化', {'missing': True})
        snapshot_id = new_id('pool')
        output = []
        reasons = Counter()
        changes = Counter()
        issuers = set()
        for symbol, d in sorted(by_symbol.items()):
            item = d.item
            old = prior.get(symbol)
            previous = bool(old and old['member'])
            reason = d.reason
            if symbol in blocked:
                reason = '原代码已归档'
            elif symbol in halted:
                reason = '全日停牌'
            elif old and old['security_id'] and (old['security_id'] != item.security_id or
                                                  old['cik'] and old['cik'] != item.cik):
                reason = '证券身份变化'
            elif item.security_id and identities[item.security_id] > 1:
                reason = '证券编号重复'
            elif len(groups[item.cik]) > 1:
                reason = '同主体股类市值跨门槛'
            if reason:
                reasons[reason] += 1
                if old and old['security_id']:
                    item = Candidate(symbol, old['name'], old['cik'], old['security_id'], old['listed_on'])
            member = previous if reason else d.qualifies
            change = 'hold' if reason else 'same'
            if not reason and member != (symbol in baseline):
                change = 'join' if member else 'exit'
            changes[change] += 1
            if member:
                issuers.add(item.cik)
            output.append((snapshot_id, symbol, item.security_id, item.cik, item.name,
                           item.listed_on, d.price, d.cap, member, reason, change, dumps(d.observation)))
        members = sum(row[8] for row in output)
        if len(decisions) >= 1000 and (changes['hold'] > len(decisions) * .1 or members < 1000 or
                                      changes['exit'] > .1 * len(baseline)):
            raise ValueError('待核或进出规模异常，保留上版')
        summary = dict(scanned=len(decisions), members=members, companies=len(issuers),
                       joins=changes['join'], exits=changes['exit'], pending=changes['hold'],
                       reasons=dict(reasons), secondary=sum(bool(d.observation.get('secondary')) for d in decisions))
        digest = sha256(dumps([(r[1], r[2], *r[8:]) for r in output]).encode()).hexdigest()
        conn.execute("INSERT INTO us_pool_snapshots VALUES (?,?,?,?,?,?,?,?)", (
            snapshot_id, str(day), phase, known_at.isoformat(), str(effective_date(day, known_at)),
            RULE, digest, dumps(summary)))
        conn.cursor().insert_values("INSERT INTO us_pool_entries VALUES ?", output)
        return summary


def scan(store: PostgreSQLStore, provider: LongbridgeProvider, day: date, phase: str) -> dict:
    """盘前只复核收盘时的目录，防止次日目录改变已知的证券身份。"""
    if not pool_maintenance_enabled():
        raise RuntimeError('全市场扫描仅在 NAS 维护进程中运行')
    with store.connection() as conn:
        existing = conn.execute("SELECT phase,summary,id FROM us_pool_snapshots WHERE session=? ORDER BY phase DESC",
                                (str(day),)).fetchone()
        if existing and existing['phase'] >= phase:
            return loads(existing['summary'])
        saved = [loads(r[0]) for r in conn.execute(
            "SELECT observation FROM us_pool_entries WHERE snapshot_id=?", (existing['id'],)).fetchall()] if existing else []
    items = ([Candidate(**r['candidate']) for r in saved if 'candidate' in r] if saved else fetch_directory(day))
    caps = secondary_caps()
    decisions = []
    for offset in range(0, len(items), 450):
        batch = items[offset:offset + 450]
        quotes = provider.snapshots([item.symbol for item in batch])
        if sum(bool(q and m) for q, m in quotes.values()) < len(batch) * .95:
            raise ValueError(f'报价或市值批次覆盖不足，起始位置 {offset}')
        decisions.extend(decide(item, day, quotes[item.symbol], caps.get(item.symbol)) for item in batch)
    return publish(store, day, phase, decisions, utc_now())


def members_on(store: PostgreSQLStore, session: date) -> list[tuple[str, str]]:
    """返回开盘时已生效且无资格争议的证券。日线覆盖和历史可知日需独立检查。"""
    with store.connection() as conn:
        rows = conn.execute("""SELECT security_id,symbol FROM us_pool_entries
            WHERE member AND reason='' AND snapshot_id=(SELECT id FROM us_pool_snapshots
                WHERE effective_on<=? ORDER BY session DESC,phase DESC LIMIT 1) ORDER BY symbol""",
            (str(session),)).fetchall()
    return [(r['security_id'], r['symbol']) for r in rows]
