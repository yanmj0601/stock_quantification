"""独立入口先复现研究版本。只在提供新的、完全未见的时段时登记结论。"""
import argparse
from datetime import date
import logging
from pathlib import Path

from evoquant.lab.artifacts import read_round
from evoquant.lab.control import Journal, Proposal, lock
from evoquant.lab.data import DEFAULT_ROOT
from evoquant.lab.review import Review, check_window
from evoquant.lab.runner import Engine, qualify
from evoquant.lab.evaluation_v2.study import V2Engine, protocol_for
from evoquant.research.inputs import fingerprint
from evoquant.research.registry import read_manifest

LOGGER = logging.getLogger(__name__)


def inspect(log: Journal, name: str, root: Path, history: Path | None, future: Path | None,
            future_history: Path | None, *, with_codex: bool = False) -> str:
    review = Review(log)
    with lock(review.folder / 'execution.lock', block=False):
        item = review.read(name)
        if item['status'] != 'pending':
            raise RuntimeError('该版本已完成独立检验')
        s = log.raw(name)
        saved = next(r for r in s['rounds'] if r['version'] == s['selected'])
        expected = read_round(log, name, s['selected'])
        if s['protocol'] != protocol_for(s) or not saved['qualified']:
            raise RuntimeError('协议变化或训练未入选')
        engine_type = V2Engine if s.get('evaluation') == 'v2' else Engine
        engine = engine_type(root, history)
        if s['snapshot'] != engine.identity:
            raise RuntimeError('训练快照不符')
        proposal = Proposal.model_validate({k: v for k, v in saved['strategy'].items() if k != 'version'})
        actual, base, _ = engine.evaluate(s, proposal)
        actual.update(snapshot=engine.identity, version=s['selected'], engine=s['protocol'], baseline=base)
        if fingerprint(expected) != fingerprint(actual):
            raise RuntimeError('锁定版本无法复现')
        if future is None:
            return '已复现，缺少独立样本，仍待评审'
        del engine, actual, expected, _
        dates = read_manifest(future)['session_dates']
        start, end = dates[0], dates[-1]
        check_window(log, start, end)
        locked_at = next(event['at'][:10] for event in s['events'] if event['kind'] == 'locked')
        if date.fromisoformat(start) <= date.fromisoformat(locked_at) or len(dates) < 252:
            raise ValueError('须提供锁定日后至少 252 个交易日的完整新窗口')
        if s['track'] == 'portfolio' and future_history is None:
            raise ValueError('组合评审缺少历史行业清单')
        if any(not (end < r['start'] or start > r['end']) for r in review.data().values()):
            raise RuntimeError('独立样本已消耗')
        if read_manifest(future)['symbol_split'] != read_manifest(root)['symbol_split']:
            raise ValueError('独立窗口不得更换训练和验证股票分组')
        evaluation = engine_type(future, future_history)
        report, base, _ = evaluation.evaluate(s, proposal)
        metric = report['metrics']
        if s.get('evaluation') == 'v2':
            issues = report['evaluation_v2']['reasons']
        else:
            issues = qualify(s['track'], metric, base, report.get('eligible', True),
                             limit=s['max_drawdown'], improvement=s['min_improvement'])
        summary = (f"锁定版本复现一致。独立窗口 {start} 至 {end} · 快照 {evaluation.identity} · "
                   f"年化 {metric['annual']:.2%} · 回撤 {metric['max_drawdown']:.2%} · "
                   + ('、'.join(issues) if issues else '通过预登记检验，待人工决定'))
        if with_codex:
            from evoquant.lab.agents import independent_comment
            try:
                summary += ' · 评审意见 ' + independent_comment(summary)
            except RuntimeError:
                # 独立样本已经使用。人工仍可见程序结论，禁止为获取文字意见重复检验。
                summary += ' · 未取得 Codex 独立评审意见'
        review.record(name, s['selected'], s['snapshot'], not issues, summary, start, end)
        return '已登记独立评审，结论仅在管理员审阅区展示'


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--id', required=True)
    parser.add_argument('--root', type=Path, default=DEFAULT_ROOT)
    parser.add_argument('--history', type=Path)
    parser.add_argument('--future', type=Path)
    parser.add_argument('--future-history', type=Path)
    parser.add_argument('--codex', action='store_true', help='仅在独立样本核验后请求评审摘要')
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO)
    LOGGER.info('%s', inspect(Journal(), args.id, args.root, args.history, args.future, args.future_history,
                             with_codex=args.codex))


if __name__ == '__main__':
    main()
