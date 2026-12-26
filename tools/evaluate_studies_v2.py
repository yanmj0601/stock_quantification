"""只读重评全部已完成的研究课题。校验失败时不生成部分榜单。"""
from argparse import ArgumentParser
import csv
import logging
from pathlib import Path
from tempfile import NamedTemporaryFile

from evoquant.lab.control import Journal
from evoquant.lab.data import DEFAULT_ROOT
from evoquant.lab.evaluation_v2.batch import evaluate
from evoquant.lab.evaluation_v2.rules import RULES
from evoquant.lab.runner import Engine
from evoquant.research.inputs import fingerprint, save

LOGGER = logging.getLogger(__name__)

PERCENT = {
    'annual': '扣费年化', 'max_drawdown': '汇总最大回撤', 'median_dd': '单股回撤中位数',
    'p90_dd': '单股回撤P90', 'trend_capture': '趋势上涨参与', 'alternate_capture': '备用趋势上涨参与',
    'trend_exposure': '趋势平均仓位', 'upside_capture': '整体上涨捕获', 'downside_avoidance': '整体下跌规避',
    'median_return': '单股收益中位数', 'beat_hold': '逐股胜持有比例', 'exposure': '平均仓位',
    'missed_rate': '原清仓卖飞率', 'missed_trends': '整段踏空率', 'entry_edge_20': '建仓20日净涨幅',
    'entry_mae_5': '建仓5日不利波动', 'annual_double': '双倍成本年化', 'annual_zero': '零成本年化',
    'ex_five_excess': '去掉前五贡献股的累计平均优势', 'excess': '组合年化超额', 'spy_annual': 'SPY年化',
    'zero_recovery_return': '组合期末零回收累计收益',
}
RAW = {
    'turnover': '累计换手倍数', 'stock_wins': '逐股胜出数', 'relative_wins': '胜基线段数',
    'price_missed': '原清仓卖飞次数', 'price_sample': '原清仓样本数', 'entry_delay': '平均参与滞后日',
    'net_20': '全部卖出净损失bp', 'sizing_20': '加减仓贡献bp', 'winning_folds': '胜持有或SPY段数',
    'unsettled': '组合期末未结算金额',
}


def _csv_row(r: dict) -> dict:
    m = r['metrics']

    def flag(key: str) -> str:
        return ('是' if r[key] else '否') if key in r else ''

    out = {'版本': r.get('id', 'States 87'), '编号': r.get('version', ''),
           '类型': {'timing': '单股', 'portfolio': '组合'}.get(r.get('track'), '对照'),
           '原准入': flag('old_qualified'), '原锁定': flag('selected'), '固定诊断': flag('research_only'),
           '本次通过': flag('qualified'), '单股排名': r.get('rank'), '同路径': r.get('same_as'),
           '未通过原因': '、'.join(r.get('reasons', [])), '综合分': r.get('total')}
    out.update({k: r.get('dimensions', {}).get(k) for k in RULES})
    out.update({name: f'{m[k]:.5%}' if m.get(k) is not None else '' for k, name in PERCENT.items()})
    out.update({name: m.get(k) for k, name in RAW.items()})
    down = r.get('trend', {}).get('main', {}).get('down_capture')
    out['趋势下跌参与'] = f'{down:.5%}' if down is not None else ''
    if 'id' not in r:
        out['逐股胜出数'] = out['胜基线段数'] = ''
    for h in ('5', '10', '20'):
        result = r.get('sales', {}).get(h, {}).get('trend', {})
        for k, label in (('days', '可观察股日'), ('count', '独立卖出'), ('lost_bp', '少赚bp'),
                         ('saved_bp', '避损bp'), ('net_bp', '净损失bp'), ('restored', '恢复原仓次数')):
            out[f'趋势{h}日{label}'] = result.get(k)
    alt = r.get('sales', {}).get('20', {}).get('trend_first', {})
    out['趋势20日原始卖出'] = alt.get('raw')
    out['先筛趋势20日独立卖出'] = alt.get('count')
    out['先筛趋势20日净损失bp'] = alt.get('net_bp')
    return out


def write_results(root: Path, data: dict) -> Path:
    folder = root / 'evaluations' / 'v2' / fingerprint(data)[:20]
    rows = [_csv_row(x) for x in (data['baseline'], *data['candidates'])]
    folder.mkdir(exist_ok=True, parents=True)
    with NamedTemporaryFile('w', encoding='utf-8-sig', newline='', dir=folder, delete=False) as out:
        writer = csv.DictWriter(out, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
    Path(out.name).replace(folder / '评价明细.csv')
    save(folder / 'profiles.json', data, replace=True)
    return folder


def main() -> None:
    parser = ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, default=DEFAULT_ROOT, help='冻结训练窗口')
    parser.add_argument('--lab', type=Path, help='研究目录，默认沿用 EVOQUANT_LAB_ROOT')
    args = parser.parse_args()
    log = Journal(args.lab)
    data = evaluate(Engine(args.root), log)
    folder = write_results(log.root, data)
    LOGGER.info('重评 %d 条记录，输出到 %s', len(data['candidates']), folder)


if __name__ == '__main__':
    logging.basicConfig(level=logging.INFO, format='%(asctime)s %(message)s')
    main()
