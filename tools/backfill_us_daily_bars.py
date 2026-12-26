"""旧入口，转到双市场日线回补工具。"""
import logging

from backfill_daily_bars import main


if __name__ == '__main__':
    logging.getLogger(__name__).warning('此入口已弃用，请改用 tools/backfill_daily_bars.py --market US')
    main()
