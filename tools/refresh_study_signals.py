"""预览、选用锁定的单股模拟版本，或收盘后只跟踪当前选用的版本。"""
import argparse
import logging

from evoquant.domain import Market, utc_now
from evoquant.research.inputs import save
from evoquant.services.daily_timing import activate, generate, refresh
from evoquant.services.kline_completeness import latest_completed_session
from evoquant.services.timing_publication import publication_path


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--daily', action='store_true', help='只续算已选用的锁定版本')
    parser.add_argument('--study')
    parser.add_argument('--version')
    parser.add_argument('--activate', metavar='预览标识')
    args = parser.parse_args()
    if args.daily and (args.study or args.version or args.activate):
        parser.error('日更不可另选版本')
    if not args.daily and not (args.study and args.version):
        parser.error('请指定课题和锁定版本')
    logging.basicConfig(level=logging.INFO)
    day = latest_completed_session(Market.US, utc_now())
    if not day:
        parser.error('最近交易日不可用')
    preview = publication_path().with_suffix('.preview.json')
    if args.daily:
        refresh(day)
    elif args.activate:
        activate(preview, args.study, args.version, args.activate, day)
    else:
        result = generate(args.study, args.version, day)
        save(preview, result, replace=True)
        logging.info('模拟预览 study=%s version=%s session=%s id=%s',
                     args.study, args.version, day, result['publication_id'])


if __name__ == '__main__':
    main()
