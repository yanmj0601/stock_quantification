"""组合组内调度与模拟账户路径相似度。诊断反馈不产生正式准入或锁定。"""
from dataclasses import dataclass
from hashlib import sha256
import math

import numpy as np

STYLES = ("balanced", "growth", "defensive")
MODES = ("深化", "创新", "融合", "消融")
FIXED = ("深化", "创新", "融合", "深化", "创新", "消融", "深化", "融合", "创新", "深化")
TRACKS = {"A": "串行迭代", "B": "固定多分支", "C": "自适应多分支"}


def _score(node: dict, style: str) -> float:
    return node["evaluation"]["scores"][style]


def champions(nodes: list[dict]) -> dict[str, int | None]:
    """仅保留本组每个风格中最早达到最高分的独立、合格诊断样本。"""
    valid = [r for r in nodes if r["n"] and r["unique"] and r["evaluation"]["passed"]]
    return {style: max(valid, key=lambda x: (_score(x, style), -x["n"]))["n"] if valid else None
            for style in STYLES}


def _adaptive(history: list[dict]) -> tuple[str, str]:
    # 每种动作至少一次，随后用置信上界平衡已有改善和未充分尝试的动作。
    estimates = {}
    for mode in MODES:
        rewards = [r["credit"] for r in history if r["mode"] == mode]
        if not rewards:
            return mode, "本组首次尝试该动作"
        estimates[mode] = (sum(rewards) / len(rewards)
                           + math.sqrt(2 * math.log(len(history)) / len(rewards)))
    return max(estimates, key=estimates.get), "平均反馈加探索项 " + "、".join(
        f"{k} {v:.3f}" for k, v in estimates.items())


def schedule(group: str, nodes: list[dict]) -> dict:
    """三组轮换相同的风格目标，仅从各自已完成的节点中选择研究素材。"""
    if group not in TRACKS or not nodes or nodes[0]["n"] != 0:
        raise ValueError("未知组合探索组或缺少共同起点")
    i = len(nodes) - 1
    style = STYLES[i % len(STYLES)]
    if group == "A":
        return dict(mode="串行", parents=[nodes[-1]["n"]], style=style, reason="沿上一轮单线迭代")
    if group == "B":
        mode, reason = FIXED[i % len(FIXED)], "固定配额，深化、创新、融合、消融按 4/3/2/1 分配"
    else:
        mode, reason = _adaptive(nodes[1:])

    # 没有诊断合格解时仍允许研究未过线的公式，不能据此产生风格首位。
    best = champions(nodes)[style]
    index = {r["n"]: r for r in nodes}
    if best is None:
        pool = [r for r in nodes if r["n"] == 0 or r["unique"]]
        best = max(pool, key=lambda r: (_score(r, style), -r["n"]))["n"]
    parents = [0] if mode == "创新" else [best]
    if mode == "融合":
        others = [r for r in nodes if r["n"] != best]

        def complement(r: dict) -> tuple:
            # 优先采用行为不同且在另一风格上有相对优势的版本。
            edge = max(_score(r, s) - _score(index[best], s) for s in STYLES if s != style)
            return (r["behavior"] != index[best]["behavior"], r.get("unique", True),
                    r["evaluation"]["passed"], edge, -r["n"])

        parents.append(max(others, key=complement)["n"])
    return dict(mode=mode, parents=parents, style=style, reason=reason)


@dataclass(frozen=True)
class _Path:
    days: tuple[str, ...]
    holdings: np.ndarray
    weights: np.ndarray
    fills: np.ndarray
    amounts: np.ndarray
    exposure: np.ndarray
    equity: np.ndarray
    behavior: str


def _sparse(rows: list[tuple[str, float]]) -> tuple[np.ndarray, np.ndarray]:
    """只存有实际头寸或成交的截面，避免每一轮保留整个日历乘股票池的矩阵。"""
    rows.sort()
    keys = np.array([key.encode() for key, _ in rows], dtype="S")
    values = np.array([v for _, v in rows], dtype="<f8")
    return keys, values


def encode(report: dict) -> _Path:
    """从已完成的组合回放提取实际持仓、成交金额和账户路径，不读取计划或策略文本。"""
    curve = report["curve"]
    days = tuple(row["session"] for row in curve)
    dates = {day: i for i, day in enumerate(days)}
    if not days or len(dates) != len(days) or days != tuple(s["session"] for s in report["snapshots"]):
        raise ValueError("组合持仓和资金曲线的交易日不一致")
    holdings, weights = _sparse([
        (f"{i:06d}|{item['symbol']}", item["weight"])
        for i, snap in enumerate(report["snapshots"]) for item in snap["holdings"]
    ])
    # 同一标的末日开盘的主动卖出与收盘的强制结算分别核对。
    fills, amounts = _sparse([
        (f"{dates[f['session']]:06d}|{f['side']}|{int(f.get('forced', False))}|{f['symbol']}",
         f["shares"] * f["price"]) for f in report["fills"]
    ])
    exposure = np.array([r["exposure"] for r in curve], dtype="<f8")
    equity = np.array([r["equity"] for r in curve], dtype="<f8")
    fingerprint = sha256("|".join(days).encode())
    for a in (holdings, weights, fills, amounts, exposure, equity):
        if a.dtype.kind == "f" and (not np.isfinite(a).all() or np.any(a < 0)):
            raise ValueError("组合回放存在异常权重、成交金额或净值")
        fingerprint.update(f"{a.size}:{a.dtype.str}:".encode())
        fingerprint.update(a)
    return _Path(days, holdings, weights, fills, amounts, exposure, equity, fingerprint.hexdigest())


def _overlap(a: np.ndarray, b: np.ndarray, common: float) -> float:
    union = float(a.sum() + b.sum()) - common
    return min(1., common / union) if union > 0 else 1.


def _match(a: np.ndarray, b: np.ndarray, x: np.ndarray, y: np.ndarray) -> tuple[float, float]:
    """按交易日和证券等键对齐，分别计算集合交并比和金额加权交并比。"""
    if not len(a) or not len(b):
        return (0., 0.) if len(a) or len(b) else (1., 1.)
    positions = np.minimum(np.searchsorted(b, a), len(b) - 1)
    mask = b[positions] == a
    count = int(mask.sum())
    common = float(np.minimum(x[mask], y[positions[mask]]).sum())
    return count / (len(a) + len(b) - count), _overlap(x, y, common)


def _similarity(a: _Path, b: _Path) -> tuple[float, dict]:
    if a.days != b.days:
        raise ValueError("不能比较不同交易日的组合路径")
    if a.behavior == b.behavior:
        return 1., dict(holdings=1., weights=1., fills=1., exposure=1., equity=1.)
    holdings, weights = _match(a.holdings, b.holdings, a.weights, b.weights)
    _, fills = _match(a.fills, b.fills, a.amounts, b.amounts)
    exposure = _overlap(a.exposure, b.exposure, float(np.minimum(a.exposure, b.exposure).sum()))
    equity = _overlap(a.equity, b.equity, float(np.minimum(a.equity, b.equity).sum()))
    similarity = .25 * holdings + .30 * weights + .20 * fills + .10 * exposure + .15 * equity
    return similarity, dict(holdings=holdings, weights=weights, fills=fills,
                            exposure=exposure, equity=equity)


def _delta(current: dict, parent: dict) -> dict:
    return {k: v - parent[k] for k, v in current.items()
            if type(v) in (float, int) and type(parent.get(k)) in (float, int)}


def attribute(node: dict, nodes: list[dict], current: _Path, previous: list[_Path]) -> dict:
    """同组全历史去重。近似重复降低全部奖励，融合须超过两个父版本才计作改善。"""
    if not nodes or len(nodes) != len(previous):
        raise ValueError("组合节点与行为路径数量不匹配")
    index = {r["n"]: r for r in nodes}
    evaluation = node["evaluation"]
    parents = [index[n] for n in node["parents"]]
    base = parents[0]
    changes = [dict(n=p["n"], delta=_delta(evaluation["scores"], p["evaluation"]["scores"]))
               for p in parents]
    gain = min(d["delta"][node["style"]] for d in changes)
    matches = [_similarity(current, other) for other in previous]
    # 路径相差极小时，相似度可能因浮点舍入为 1，优先标出完全相同的版本。
    nearest = max(range(len(matches)),
                  key=lambda i: (current.behavior == previous[i].behavior, matches[i][0]))
    similarity, dimensions = matches[nearest]
    unique = current.behavior != previous[nearest].behavior
    improved = unique and evaluation["passed"] and gain > 0
    novelty = min(1., max(0., (1. - similarity) / .10))
    reward = .10 + .30 * evaluation["passed"] + (.60 * min(1., gain / 5.) if improved else 0.)
    return dict(credit=round(novelty * reward, 8) if unique else 0., unique=unique,
                behavior=current.behavior, similarity=similarity, nearest=nodes[nearest]["n"],
                dimensions=dimensions, gain=gain, improved=improved, delta=changes[0]["delta"],
                parent_deltas=changes,
                dimension_delta=_delta(evaluation.get("dimensions", {}),
                                       base["evaluation"].get("dimensions", {})),
                metric_delta=_delta(node.get("metrics", {}), base.get("metrics", {})))
