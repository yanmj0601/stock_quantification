"""使用冻结输入逐日验证策略。只读模拟账本，差异定位到首个异常交易日。"""
from collections.abc import Callable, Iterable, Iterator
from datetime import date
from math import isfinite

from evoquant.services.kline_completeness import session_closes
from evoquant.services.paper_execution import advance_day, check_jump, execution_version, fingerprint
from evoquant.services.paper_inputs import SIGNAL_FIELDS
from evoquant.services.paper_runtime import definition, run_strategy
from evoquant.storage import PostgreSQLStore, dumps, loads
from evoquant.strategies import ARCHIVED, CATALOG, Strategy


BAR_FIELDS = set(SIGNAL_FIELDS) | {'split', 'dividend'}


def _calendar(spec: Strategy, sessions: list[str]) -> None:
    if not sessions:
        raise ValueError('没有可核对的交易日')
    first, last = date.fromisoformat(sessions[0]), date.fromisoformat(sessions[-1])
    if sessions != [d.isoformat() for d in session_closes(spec.market, first, last)]:
        raise ValueError('交易日重复、乱序、缺失或包含休市日')


def _validate(spec: Strategy, session: str, history: dict, bars: dict, lots: dict) -> None:
    required = set(spec.symbols) | {spec.benchmark}
    if any(set(item) != required for item in (history, bars, lots)):
        raise ValueError(f'{session} 标的、基准或交易单位不齐')
    for symbol in required:
        if set(bars[symbol]) != BAR_FIELDS or any(set(b) != set(SIGNAL_FIELDS) for b in history[symbol]):
            raise ValueError(f'{session} {symbol} 行情字段不符')
        days = [b['session'] for b in history[symbol]]
        if (not days or days[-1] != session or len(days) != spec.lookback
                or days != sorted(set(days)) or bars[symbol]['session'] != session):
            raise ValueError(f'{session} {symbol} 行情越界或回看窗口错误')
        if type(lots[symbol]) is not int or lots[symbol] < 1:
            raise ValueError('交易单位无效')
        for bar in [*history[symbol], bars[symbol]]:
            if not all(isfinite(bar[k]) and bar[k] > 0 for k in ('open', 'high', 'low', 'close')):
                raise ValueError(f'{session} {symbol} 价格无效')
            if not (bar['low'] <= min(bar['open'], bar['close'])
                    and max(bar['open'], bar['close']) <= bar['high']):
                raise ValueError(f'{session} {symbol} 价格区间无效')
            if not isfinite(bar['volume']) or bar['volume'] < 0:
                raise ValueError('成交量无效')
        if not all(isfinite(bars[symbol][k]) and bars[symbol][k] >= 0 for k in ('split', 'dividend')):
            raise ValueError('公司行动字段无效')


def replay(spec: Strategy, rows: Iterable[dict],
           run: Callable[[Strategy, dict], list] = run_strategy) -> Iterator[dict]:
    """前 lookback - 1 个交易日只预热，每日决策只能访问当日及之前的窗口。"""
    rows = list(rows)
    _calendar(spec, [row['session'] for row in rows])
    if len(rows) < spec.lookback:
        raise ValueError('预热期不足')
    history = {s: [] for s in sorted(set(spec.symbols) | {spec.benchmark})}
    previous = None
    for index, row in enumerate(rows):
        session, bars, lots = row['session'], row['bars'], row['lots']
        if row.get('us_security_ids', {}) != dict(spec.us_security_ids):
            raise ValueError(f'{session} 冻结资料与策略绑定的证券编号不一致')
        signal = row.get('signal_bars', bars)
        if any(set(item) != set(history) for item in [bars, signal, lots]):
            raise ValueError(f'{session} 标的范围不符')
        for symbol, values in history.items():
            bar = signal[symbol]
            if bar['session'] != session or bars[symbol]['session'] != session:
                raise ValueError(f'{session} {symbol} 行情越界')
            if set(bars[symbol]) != BAR_FIELDS or set(bar) not in (BAR_FIELDS, set(SIGNAL_FIELDS)):
                raise ValueError(f'{session} {symbol} 存在多余或缺失的行情字段')
            history[symbol] = (values + [{k: bar[k] for k in SIGNAL_FIELDS}])[-spec.lookback:]
        if index + 1 < spec.lookback:
            continue
        _validate(spec, session, history, bars, lots)
        check_jump(previous, bars)
        previous = advance_day(spec, session, previous, history, bars, lots,
                               previous is not None, True, run)
        yield previous


def verify_account(store: PostgreSQLStore, key: str) -> dict:
    spec = CATALOG.get(key) or ARCHIVED.get(key)
    if not spec:
        raise KeyError('策略代码不在当前版本')
    with store.connection() as conn:
        account = conn.execute('SELECT * FROM paper_accounts WHERE strategy_key=?', (key,)).fetchone()
        if not account or not account['last_session']:
            raise ValueError('尚无模拟快照')
        if account['definition'] != dumps(definition(spec)):
            raise ValueError('策略定义或代码已变更，不能判为一致')
        sessions = [row[0] for row in conn.execute(
            'SELECT session FROM paper_days WHERE account_id=? AND session<=? ORDER BY session',
            (account['id'], account['last_session'])).fetchall()]
    _calendar(spec, sessions)
    if sessions[-1] != account['last_session']:
        raise ValueError('检查点与最后一个快照不符')
    previous = None
    for index, session in enumerate(sessions):
        # 逐日读取独立的输入记录，避免核验长时间运行的账户时一次载入全部历史窗口。
        with store.connection() as conn:
            row = conn.execute("""SELECT d.*,i.payload FROM paper_days d
                                  LEFT JOIN paper_day_inputs i USING(account_id,session)
                                  WHERE d.account_id=? AND d.session=?""",
                               (account['id'], session)).fetchone()
        if not row or not row['payload']:
            raise ValueError(f'{session} 缺少原始输入，无法复核')
        actual, evidence = loads(row['snapshot']), loads(row['payload'])
        if evidence['execution'] != execution_version() or evidence['first'] != (index == 0):
            raise ValueError(f'{session} 执行版本不同或缺少首次记录，无法复核')
        if fingerprint(session, actual['bars'], evidence) != row['input_hash']:
            raise ValueError(f'{session} 模拟输入摘要已改变')
        _validate(spec, session, evidence['history'], actual['bars'], evidence['lots'])
        check_jump(previous, actual['bars'])
        expected = advance_day(spec, session, previous, evidence['history'], actual['bars'],
                               evidence['lots'], evidence['allow_fills'], evidence['decide'], run_strategy)
        diff = [k for k in expected if actual.get(k) != expected[k]]
        diff.extend('summary.' + k for k in ('equity', 'daily_return', 'benchmark') if row[k] != expected[k])
        if diff:
            return dict(status='mismatch', strategy=key, verified=index, session=session, fields=diff)
        previous = expected
    return dict(status='matched', strategy=key, verified=len(sessions), through=account['last_session'])
