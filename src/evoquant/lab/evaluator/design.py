"""规则提案只接受指标权重和说明。程序固定量纲、比较方向、隔离和准入。"""
import json
from typing import Literal

from pydantic import Field, model_validator

from ..agents import _invoke
from ..control import Strict

# 相对 States 87 变化一个尺度加 25 分。年化、回撤等为小数，成交归因为基点/股日。
GROUPS = {
    '投资结果': dict(annual=.02, max_drawdown=-.05, median_dd=-.05),
    '交易能力': dict(upside_capture=.05, downside_avoidance=.05, entry_edge_20=.01,
                  net_20=-1., sizing_20=1.),
    '稳健性': dict(paired_margin=.25, p90_dd=-.05, weakest_period=.10, fee_drag=-.01,
                 concentration=-.10),
}
SCALES = {k: scale for fields in GROUPS.values() for k, scale in fields.items()}


class Plan(Strict):
    version: Literal['v3']
    rationale: str = Field(min_length=10, max_length=600)
    weights: dict[str, int]

    @model_validator(mode='after')
    def check_weights(self) -> 'Plan':
        w = self.weights
        if w.keys() != SCALES.keys() or sum(w.values()) != 100 or not all(1 <= v <= 25 for v in w.values()):
            raise ValueError('必须为所有白名单指标分配 1 至 25 的整数权重，合计 100')
        if min(w['annual'], w['upside_capture']) < 10 or w['median_dd']+w['max_drawdown'] < 15:
            raise ValueError('扣费年化、上涨捕获或回撤权重不足')
        return self


def propose(evidence: dict, *, desktop: bool) -> Plan:
    prompt = ('你是独立的第九位评价体系研究员。审计单股 V2 并提出一个 V3 候选方案。'
              '只使用提供的匿名训练汇总，不访问工具，不提出交易策略，不选择赢家。'
              '目标是跨股票提升整体上涨捕获和扣费年化，守住两类回撤，减少卖飞并衡量加减仓。'
              '解释发现、权衡与局限。保留 V2 准入，趋势仍由门槛保护。'
              '仅返回单行 JSON，version 为 v3，rationale 为 10 至 600 字中文，weights 是所有指标的平铺字典。'
              '每项权重整数 1 至 25，总和 100，annual 和 upside_capture 各至少 10，'
              'max_drawdown 与 median_dd 合计至少 15。建议三组 40/35/25，可自主调整。'
              '每项以对照为 50，相差一个有符号尺度加 25，截断到 0 至 100。'
              'weakest_period 为分段相对收益差最小值，fee_drag 为双倍成本年化损耗，'
              'concentration 为剔除前五贡献股后减少的累计优势，paired_margin 为逐股净胜比例。'
              'net_20 是全部卖出净损失，sizing_20 是加减仓贡献。probes 是模拟条件下 V2 是否放行。'
              '不虚构实验，不将训练结果表述为样本外表现。')
    context = json.dumps(dict(audit=evidence, scales=GROUPS), ensure_ascii=False, allow_nan=False)
    if desktop:
        print(json.dumps(dict(role='evaluator', prompt=prompt, context=json.loads(context)),
                         ensure_ascii=False), flush=True)
        reply = input()
    else:
        reply = _invoke(prompt, context)
    return Plan.model_validate_json(reply)
