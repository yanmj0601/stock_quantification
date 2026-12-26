"""离线训练或续跑一个命名批次，训练过程没有发布权限。"""
import argparse
import json
import logging
from pathlib import Path

from evoquant.research.experiments import run
from evoquant.research.frozen import BASELINE


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, default=Path('var/research/windows/us-10y-available'))
    parser.add_argument('--batch', required=True)
    parser.add_argument('--parent')
    parser.add_argument('--plan', type=Path, help='相对于父版本的参数变更列表')
    parser.add_argument('--through', type=int, help='运行至指定轮次，可按原计划续跑')
    parser.add_argument('--freeze-only', action='store_true', help='选优后暂停，暂不验证')
    parser.add_argument('--protection', action='store_true', help='使用市场宽度与利润保护实验，仅离线研究')
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO)
    if args.batch != BASELINE and not args.plan:
        parser.error(f'请用 --batch {BASELINE} 建基线，其他批次需要 --plan')
    plan = json.loads(args.plan.read_bytes()) if args.plan else None
    if args.protection:
        from evoquant.research.protection_study import run_protection
        if args.parent or not plan:
            parser.error('保护实验固定与 V5 基线比较，必须指定计划且不能指定其他父版')
        result = run_protection(args.root, args.batch, plan, args.through, args.freeze_only)
    else:
        result = run(args.root, args.batch, plan, args.parent, args.through, args.freeze_only)
    if result:
        logging.info('报告已冻结：%s，验证净收益 %.4f，最大回撤 %.4f', args.batch,
                     result['validation']['mean_strategy_return'], result['validation']['max_drawdown'])


if __name__ == '__main__':
    main()
