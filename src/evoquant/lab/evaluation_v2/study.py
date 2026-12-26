"""单股 V2 课题。复用因果回放和课题锁，训练结束后才允许评分。"""
import json
from pathlib import Path
from typing import Literal

from evoquant.research.inputs import digest, fingerprint
from ..artifacts import archive
from ..control import Journal, Proposal, Ticket, event
from ..data import snapshot
from ..runner import Engine, protocol
from ..protocol_versions import model_protocol
from ..timing import Replay
from .measures import Market
from .profile import _profile, reference_account
from .rules import RULES, judge


class V2Ticket(Ticket):
    evaluation: Literal['v2']
    track: Literal['timing']
    slot: Literal['model', 'exit'] = 'model'


def protocol_for(state: dict) -> str:
    """历史课题沿用原执行协议，新课题额外绑定评分代码与任务限制。"""
    if state.get('evaluation') is None:
        return protocol(state)
    if state['evaluation'] != 'v2' or state['track'] != 'timing':
        raise ValueError('仅单股课题支持 V2')
    # 离线批量汇总、组合归因和归档浏览不参与交易或 V2 评分。
    folder = Path(__file__).parent
    code = {name: digest(folder / name) for name in ('study.py', 'profile.py', 'measures.py', 'rules.py')}
    current = fingerprint([protocol(state), 'v2', code, state['max_drawdown'], state['min_improvement']])
    return model_protocol(current) if state.get('slot') == 'model' else current


def context_for(state: dict) -> str:
    """只提供当前课题的训练证据，兼顾最近几轮和较早的最佳合格方案。"""
    if state.get('evaluation') != 'v2':
        return state['context']
    context = json.loads(state['context'])
    context['evaluation'] = 'V2 先过全部门槛，再按六项综合分、风险控制分依次择优。50 分等同对照。'
    context['weights'] = {k: v['weight'] for k, v in RULES.items()}
    context['constraints'] = (
        '相对 States 87，扣费年化至少增加0.2个百分点，汇总回撤和单股回撤中位数均不得升高，'
        '趋势上涨参与最多降低1个百分点，20日趋势卖出净损失不得上升，换手至多1.5倍，'
        '至少两段胜出，严格跑赢同股基线的比例过半。更严的任务限制优先。'
        '平均仓位至少20%，建仓、清仓、主动成交日分别至少30。五日卖飞标签仅供诊断。'
        '门槛余量为负表示未达标，净损失单位为基点/股日。只用因果公式，最多180个AST节点。')
    good = [r for r in state['rounds'] if r['qualified']]
    best = max(good, key=lambda r: r['rank'], default=None)
    context['best_version'] = best['version'] if best else None
    recent = state['rounds'][-3:]
    if best and best not in recent:
        recent = [best, *recent]
    context['training'] = [{k: row[k] for k in ('version', 'hypothesis', 'changes', 'qualified',
                                                'reasons', 'v2')} for row in recent]
    return json.dumps(context, ensure_ascii=False)


def _summary(profile: dict) -> tuple[dict, str]:
    m = profile['metrics']
    sales = profile['sales']['20']['trend']
    keys = ('annual', 'annual_double', 'max_drawdown', 'median_dd', 'p90_dd', 'trend_capture',
            'upside_capture', 'turnover', 'trend_net_20', 'missed_trends', 'sizing_20',
            'stock_wins', 'stocks', 'relative_wins', 'beat_hold')
    brief = dict(total=profile['total'], dimensions=profile['dimensions'],
                 metrics={k: m.get(k) for k in keys}, trend_sales=sales,
                 margins={k: v['margin'] for k, v in profile['checks'].items()})
    if profile['total'] is None:
        return brief, 'V2 评分样本不足'
    points = '、'.join(f'{k} {v:.1f}' for k, v in profile['dimensions'].items())
    text = (f"V2 综合 {profile['total']:.2f} 分，{points}。扣费年化 {m['annual']:.2%}，"
            f"汇总回撤 {m['max_drawdown']:.2%}，单股回撤中位数 {m['median_dd']:.2%}，"
            f"趋势上涨参与 {m['trend_capture']:.2%}，整体上涨捕获 {m['upside_capture']:.2%}，"
            f"换手 {m['turnover']:.2f} 倍，趋势卖出净损失 {m['trend_net_20']:.5f} 基点/股日"
            f"（{sales['count']} 个独立窗口）。")
    return brief, text


def complete(log: Journal, name: str, version: str, doc: dict, artifact: str) -> None:
    """与状态写入、早停和锁定共用一次文件锁，防止先按旧指标选中再改写。"""
    with log.edit(name) as state:
        run = state['inflight']
        if not run or version != run['version'] or state.get('evaluation') != 'v2':
            raise RuntimeError('V2 轮次不匹配')
        state['inflight'] = None
        if state['status'] == 'cancelled':
            return
        profile = doc['evaluation_v2']
        brief, text = _summary(profile)
        reasons = profile['reasons']
        qualified = profile['qualified']
        rank = [profile['total'], profile['dimensions']['风险控制']] if qualified else []
        best = max((r['rank'] for r in state['rounds'] if r['qualified']), default=[])
        state['stale'] = 0 if qualified and rank > best else state['stale'] + 1
        state['rounds'].append(dict(version=version, hypothesis=run['hypothesis'], changes=run['formula'],
                                    strategy=run, metrics=doc['metrics'], baseline=doc['baseline'],
                                    v2=brief, qualified=qualified, reasons=reasons, rank=rank, artifact=artifact))
        text += '通过训练门槛' if qualified else '未通过 ' + '、'.join(reasons)
        event(state, 'analyst', 'result', text, version)
        state['memory'].append(run['hypothesis'] + ' → ' + text)


class V2Engine(Engine):
    """复用原账户与成本压力测试，冻结完整能力档案和同一窗口对照。"""

    def register(self, log: Journal, ticket: V2Ticket) -> None:
        ticket = V2Ticket.model_validate(ticket.model_dump())
        log.create(ticket, self.identity)
        with log.edit(ticket.id) as s:
            s['training_end'] = self.panel.close.index[-1]
            s['protocol'] = protocol_for(s)
            event(s, 'market', 'summary', f'训练窗口 {self.panel.close.index[0]} 至 '
                  f'{s["training_end"]}，{len(self.panel.close.columns)} 只股票。VIX 滞后一日')
            event(s, 'lead', 'summary', 'V2 单股评价。先过硬门槛，再按综合分、风险控制分择优。仅供人工审阅。')

    def evaluate(self, s: dict, proposal: Proposal) -> tuple[dict, dict, Replay]:
        if s.get('evaluation') != 'v2' or s['track'] != 'timing':
            raise ValueError('需要 V2 单股课题')
        if 'timing' not in self.baselines:
            self.market = Market(self.panel)
            self.ref, self.baselines['timing'], self.base_profile = reference_account(self, self.market)
        report, base, replay = super().evaluate(s, proposal)
        profile = _profile(self.market, replay, self.ref, self.baselines['timing'], report['stress'])
        profile.update(judge(profile['metrics'], self.base_profile['metrics'],
                             max_drawdown=s['max_drawdown'], min_improvement=s['min_improvement']))
        report.update(evaluation_v2=profile, reference_v2=self.base_profile)
        return report, base, replay

    def execute(self, log: Journal, name: str, proposal: Proposal) -> str:
        s = log.raw(name)
        if (s.get('evaluation') != 'v2' or s['snapshot'] != self.identity
                or s['protocol'] != protocol_for(s)):
            raise RuntimeError('V2 数据或协议已变化，请另建课题')
        version = log.start(name, proposal)
        try:
            doc, base, result = self.evaluate(s, proposal)
            if snapshot(self.root, self.history) != self.identity or s['protocol'] != protocol_for(s):
                raise RuntimeError('执行期间输入或 V2 规则已变化')
            doc.update(snapshot=self.identity, version=version, engine=s['protocol'], baseline=base)
            artifact = archive(log.folder(name) / version, doc, self.panel, result)
            complete(log, name, version, doc, artifact)
        except (ValueError, RuntimeError, OSError, ArithmeticError, TypeError, KeyError) as exc:
            log.recover(name, f'V2 本轮中止 · {type(exc).__name__}')
            raise
        return version
