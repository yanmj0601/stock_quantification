from __future__ import annotations

from contextlib import redirect_stdout
from dataclasses import asdict
from datetime import date, timedelta
import json
import subprocess
import sys
import pandas as pd
from evoquant.domain import Market
from evoquant.providers.base import ProviderBar, ProviderInstrument

# 猴子补丁：兼容老旧 Baostock 库在 Pandas 2.x 中调用已废弃的 DataFrame.append 方法
if not hasattr(pd.DataFrame, "append"):
    def _patch_append(self, other, ignore_index=False):
        return pd.concat([self, other], ignore_index=ignore_index)
    pd.DataFrame.append = _patch_append


def _is_cn_stock(exchange: str, symbol: str) -> bool:
    if len(symbol) != 6:
        return False
    if exchange == "SH":
        # 60xxxx (主板), 688xxx (科创板)；排除外币计价的 B 股。
        return symbol.startswith(("60", "688"))
    elif exchange == "SZ":
        # 000–003 (主板/中小板), 300/301 (创业板)；排除 B 股。
        return symbol.startswith(("000", "001", "002", "003", "300", "301"))
    return False


class BaostockProvider:
    name = "baostock"

    def listing_dates(self, symbols: list[str]) -> dict[str, date]:
        if not hasattr(self, '_isolated_listing_dates'):
            self._isolated_listing_dates = _run_worker('listings', [])
        return {symbol: date.fromisoformat(self._isolated_listing_dates[symbol])
                for symbol in symbols if symbol in self._isolated_listing_dates}

    def _listing_dates_direct(self, symbols: list[str]) -> dict[str, date]:
        """证券基础资料一次获取，在本次提供方实例内复用。"""
        import baostock as bs
        if not hasattr(self, '_listing_dates'):
            login = bs.login()
            if login.error_code != '0':
                raise RuntimeError('BaoStock上市日期连接失败')
            try:
                result = bs.query_stock_basic()
                if result.error_code != '0':
                    raise RuntimeError('BaoStock上市日期查询失败')
                dates = {}
                for row in result.get_data().to_dict('records'):
                    try:
                        listed = date.fromisoformat(row.get('ipoDate', ''))
                    except (TypeError, ValueError):
                        continue
                    if date(1800, 1, 1) <= listed <= date.today():
                        dates[row['code'].split('.')[-1]] = listed
                self._listing_dates = dates
            finally:
                bs.logout()
        return {symbol: self._listing_dates[symbol] for symbol in symbols if symbol in self._listing_dates} if symbols else self._listing_dates

    def sync_instruments(self, index_id: str) -> list[ProviderInstrument]:
        if index_id == 'CSI1800':
            from evoquant.providers.index_universe import IndexUniverseProvider
            return IndexUniverseProvider().fetch(Market.CN)
        if index_id not in ("CSI300", "ALL"):
            raise ValueError("BaostockProvider only supports CSI300 or ALL instruments")
        import baostock as bs

        lg = bs.login()
        if lg.error_code != "0":
            raise RuntimeError(f"Baostock login failed: {lg.error_msg}")
        try:
            instruments: list[ProviderInstrument] = []
            if index_id == "CSI300":
                rs = bs.query_hs300_stocks()
                if rs.error_code != "0":
                    raise RuntimeError(f"Baostock query_hs300_stocks failed: {rs.error_msg}")
                rows = rs.get_data().to_dict("records")
            else:
                # 动态向前回溯寻找最近有数据的有效交易日（最深回溯7天）
                target_day = date.today()
                rows = []
                for _ in range(7):
                    rs = bs.query_all_stock(day=target_day.strftime("%Y-%m-%d"))
                    if rs.error_code == "0":
                        df = rs.get_data()
                        if not df.empty:
                            rows = df.to_dict("records")
                            break
                    target_day -= timedelta(days=1)
                if not rows:
                    raise RuntimeError("Failed to query all stocks from Baostock (empty dataset)")

            for row in rows:
                code = row["code"]
                name = row.get("code_name", "") or row.get("code", "")
                code_parts = code.split(".")
                symbol = code_parts[1]
                exchange = code_parts[0].upper()

                # 如果是全量同步模式，则需利用规则筛选出个股，过滤指数和债券
                if index_id == "ALL" and not _is_cn_stock(exchange, symbol):
                    continue

                instruments.append(
                    ProviderInstrument(
                        symbol=symbol,
                        market=Market.CN,
                        name=name,
                        name_zh=name,
                        exchange=exchange,
                        currency="CNY",
                        sector="",
                        index_membership=index_id,
                        tradable=True,
                        lot_size=100,
                    )
                )
            return instruments
        finally:
            bs.logout()

    def sync_bars(self, symbols: list[str], market: Market, start: date, end: date,
                  timeframe: str = "1d") -> list[ProviderBar]:
        if market is not Market.CN or timeframe != "1d":
            raise ValueError("BaoStock 仅支持 A 股日线")
        if not symbols:
            return []
        rows = _run_worker('bars', [start.isoformat(), end.isoformat(), *symbols])
        return [ProviderBar(**{**row, 'market': Market(row['market']),
                               'session': date.fromisoformat(row['session'])}) for row in rows]

    def _sync_bars_direct(
        self,
        symbols: list[str],
        market: Market,
        start: date,
        end: date,
        timeframe: str = "1d",
    ) -> list[ProviderBar]:
        if market is not Market.CN:
            raise ValueError("BaostockProvider only supports CN market bars")
        if timeframe != "1d":
            raise ValueError("BaostockProvider only supports daily bars")

        import baostock as bs

        lg = bs.login()
        if lg.error_code != "0":
            raise RuntimeError(f"Baostock login failed: {lg.error_msg}")

        bars: list[ProviderBar] = []
        start_date = start.strftime("%Y-%m-%d")
        end_date = end.strftime("%Y-%m-%d")
        try:
            for symbol in symbols:
                if symbol == "000300.SH":
                    bs_code = "sh.000300"
                elif symbol.startswith("6") or symbol.startswith("9"):
                    bs_code = f"sh.{symbol}"
                else:
                    bs_code = f"sz.{symbol}"

                rs = bs.query_history_k_data_plus(
                    code=bs_code,
                    fields="date,open,high,low,close,volume,amount",
                    start_date=start_date,
                    end_date=end_date,
                    frequency="d",
                    adjustflag="2",
                )
                if rs.error_code != "0":
                    continue

                for row in rs.get_data().to_dict("records"):
                    if not row.get("close"):
                        continue
                    session = date.fromisoformat(row["date"])
                    close = float(row["close"])
                    volume = float(row.get("volume") or 0)
                    amount = float(row.get("amount") or (close * volume))
                    bars.append(
                        ProviderBar(
                            symbol=symbol,
                            market=Market.CN,
                            session=session,
                            open=float(row["open"]),
                            high=float(row["high"]),
                            low=float(row["low"]),
                            close=close,
                            volume=volume,
                            amount=amount,
                            adjusted=True,
                            suspended=False,
                            limit_up=False,
                            limit_down=False,
                            source=self.name,
                        )
                    )
            return bars
        finally:
            bs.logout()



def _run_worker(operation: str, arguments: list[str]):
    # BaoStock 的套接字可能在服务器断开时无限读取，限制整个子进程的运行时间。
    try:
        result = subprocess.run([sys.executable, '-m', __name__, operation, *arguments],
                                capture_output=True, text=True, timeout=90, check=True)
    except (subprocess.TimeoutExpired, subprocess.CalledProcessError) as exc:
        raise RuntimeError(f'BaoStock {operation} 请求超时或失败') from exc
    return json.loads(result.stdout)


if __name__ == '__main__':
    operation, *arguments = sys.argv[1:]
    provider = BaostockProvider()
    with redirect_stdout(sys.stderr):
        if operation == 'listings':
            result = provider._listing_dates_direct(arguments)
        else:
            start, end, *symbols = arguments
            result = [asdict(row) for row in provider._sync_bars_direct(
                symbols, Market.CN, date.fromisoformat(start), date.fromisoformat(end))]
    print(json.dumps(result, default=str))
