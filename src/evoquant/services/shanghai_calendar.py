"""只补充上交所已公告且本地交易日历尚未收录的完整年份。"""
from datetime import date
import logging

import pandas as pd
from exchange_calendars.exchange_calendar_xshg import XSHGExchangeCalendar

LOGGER = logging.getLogger(__name__)

# 上证函〔2026〕4229号。交易所周末不补市，周六、周日由基类过滤。
# https://www.sse.com.cn/disclosure/announcement/general/c/c_20261223_10841920.shtml
_CLOSED_2027 = pd.to_datetime([
    '2027-01-01',
    '2027-02-05', '2027-02-08', '2027-02-09', '2027-02-10', '2027-02-11', '2027-02-12',
    '2027-04-05', '2027-05-03', '2027-05-04', '2027-05-05',
    '2027-06-09', '2027-09-15',
    '2027-10-01', '2027-10-04', '2027-10-05', '2027-10-06', '2027-10-07',
])


class ShanghaiCalendar(XSHGExchangeCalendar):
    @classmethod
    def precomputed_holidays(cls) -> pd.DatetimeIndex:
        holidays = pd.DatetimeIndex(super().precomputed_holidays())
        if holidays.max().year == 2026:
            return holidays.union(_CLOSED_2027)
        return holidays


def shanghai_schedule(start: date, end: date) -> pd.DataFrame:
    limit = ShanghaiCalendar.bound_max().date()
    if end > limit:
        raise ValueError(f'上交所日历仅覆盖至 {limit}，请更新交易日历')
    if (limit - end).days <= 45:
        LOGGER.warning('上交所交易日历即将到期，需核验下一年度休市安排，当前截止日=%s', limit)
    return ShanghaiCalendar(start=start, end=end).schedule
