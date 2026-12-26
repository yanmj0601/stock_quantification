"""训练、复盘与发布只接收当前执行和评分协议的完整冻结批次。"""
import json
from pathlib import Path

from evoquant.research.inputs import fingerprint
from evoquant.research.registry import Config, benchmark_inputs, read_version
from evoquant.research.training import protocol

ENGINE_VERSION = 'independent-timing-v5'
BASELINE = 'baseline-v5'


def read_frozen(folder: Path, manifest: dict) -> tuple[dict, Config, dict]:
    """历史文件保留给只读报告服务，实验入口不尝试升级或回退。"""
    path = folder/'result-report.json'
    if not path.is_file():
        raise ValueError(f'缺少冻结报告 {folder.name}，请先完成该批次')
    report = json.loads(path.read_bytes())
    research = report.get('research') or {}
    if report.get('engine_version') != ENGINE_VERSION or research.get('protocol') != protocol():
        raise ValueError(f'{folder.name} 的执行或评分协议不匹配，仅供归档查看')
    if research.get('research_only'):
        raise ValueError('该批次仅供离线查看，不可作为父版本或发布')
    meta, cfg = read_version(folder)
    if (report['strategy_sha256'] != meta['version']
            or any(research.get(key) != value for key, value in meta.items())
            or meta['manifest'] != fingerprint(manifest)
            or any(report[key] != manifest[key] for key in (
                'data_sha256', 'symbol_split', 'market', 'fee_rate', 'borrow_rate', 'initial_cash'))
            or research['benchmarks'] != fingerprint(benchmark_inputs(folder.parent, manifest))
            or research['benchmarks'] != fingerprint(report['etf_closes'])):
        raise ValueError('报告、策略版本与冻结输入不一致')
    metrics = json.loads((folder/'metrics.json').read_bytes())
    if any(metrics[phase] != report['summary'][phase]['evaluation'] for phase in ('train', 'validation')):
        raise ValueError('指标与冻结报告不一致')
    if meta['parent']:
        _check_selection(folder, report)
    return meta, cfg, report


def _check_selection(folder: Path, report: dict) -> None:
    """逐轮记录和报告都要匹配选优时冻结的摘要，避免拼接不同批次的分数。"""
    selection = json.loads((folder/'selection.json').read_bytes())
    progress = json.loads((folder/'progress.json').read_bytes())
    research = report['research']
    train = report['summary']['train']
    rows = progress['rounds']
    index = selection['selected']
    if (selection['version'] != report['strategy_sha256'] or index != research['selected']
            or selection['identity'] != progress['identity']
            or any(selection['identity'][key] != research[key] for key in ('protocol', 'manifest', 'benchmarks'))
            or selection['checksum'] != progress['checksum'] or selection['checksum'] != fingerprint(rows)
            or not isinstance(index, int) or not 0 < index < len(rows)):
        raise ValueError('选优记录与训练进度不一致')
    winner = rows[index]
    if (not winner['eligible'] or winner['parameters'] != research['parameters']
            or any(winner.get(k) != v for k, v in train['evaluation'].items())
            or train['relative_rounds'] != [
                dict(row, selected=row['round'] == index) for row in rows[1:]]):
        raise ValueError('选优记录与冻结报告不一致')
