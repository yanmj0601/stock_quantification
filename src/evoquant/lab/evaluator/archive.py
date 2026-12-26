"""在独立目录原子写入训练报告。报告可复算，不注册为交易课题。"""
import csv
from datetime import datetime, timezone
import json
from pathlib import Path
from tempfile import NamedTemporaryFile

from evoquant.research.inputs import fingerprint, save


def _csv(report: dict) -> list[dict]:
    rows = []
    for r in report['rows']:
        m = r['metrics']
        rows.append({'研究线': '单股', '版本': r['id'], '版本指纹': r['version'],
                     'V2名次': r['v2_rank'], 'V3候选名次': r['rank'], 'V2分数': r['v2'],
                     'V3候选分数': r['v3'], '扣费年化': m['annual'], '汇总回撤': m['max_drawdown'],
                     '单股回撤中位数': m['median_dd'], '整体上涨捕获': m['upside_capture'],
                     '卖出净损失bp': m['net_20'], '加减仓贡献bp': m['sizing_20'],
                     '同路径': r['same_as'], '限制': '、'.join(r['reasons']),
                     **{f'{k}分': v for k, v in r['components'].items()}})
    for r in report['portfolio']:
        rows.append({'研究线': '组合', '版本': r['id'], '版本指纹': r['version'], '扣费年化': r['annual'],
                     '汇总回撤': r['max_drawdown'], 'SPY年化': r['spy_annual'], '超额年化': r['excess'],
                     '双倍成本超额': r['double_excess'], '最弱分段超额': r['worst_fold_excess'],
                     '限制': '、'.join(r['reasons'])})
    return rows


def write_report(root: Path, report: dict) -> Path:
    folder = root/'evaluations'/'v3'/fingerprint(report)[:20]
    folder.mkdir(parents=True, exist_ok=True)
    rows = _csv(report)
    with NamedTemporaryFile('w', encoding='utf-8-sig', newline='', dir=folder, delete=False) as out:
        writer = csv.DictWriter(out, fieldnames=list(dict.fromkeys(k for row in rows for k in row)))
        writer.writeheader()
        writer.writerows(rows)
    Path(out.name).replace(folder/'重评明细.csv')
    path = folder/'report.json'
    try:
        save(path, report)
    except FileExistsError:
        if fingerprint(json.loads(path.read_bytes())) != fingerprint(report):
            raise ValueError('候选评价报告校验失败') from None
    return folder


def summaries(root: Path) -> list[dict]:
    files = (root/'evaluations'/'v3').glob('*/report.json')
    output = []
    for path in sorted(files, key=lambda p: p.stat().st_mtime_ns, reverse=True):
        report = json.loads(path.read_bytes())
        if (fingerprint(report)[:20] != path.parent.name
                or report.get('schema') != 'lab-evaluation-v3'):
            raise ValueError('候选评价报告校验失败')
        at = datetime.fromtimestamp(path.stat().st_mtime, timezone.utc).isoformat()
        rows = [dict(**{k: r[k] for k in ('id', 'study', 'version', 'v2', 'v3', 'rank', 'v2_rank',
                                            'same_as', 'reasons')}, **r['metrics']) for r in report['rows']]
        output.append(dict(id=path.parent.name, at=at, rows=rows,
                           **{k: report[k] for k in ('rule_id', 'driver', 'plan', 'previous', 'admitted',
                                                     'start', 'end', 'stocks', 'portfolio', 'sensitivity',
                                                     'joint_sensitivity', 'challengers')}))
    return output
