"""组合研究分派与行为归因只使用本组已完成的训练回放。"""
from collections import Counter
from copy import deepcopy
import json

import pytest

from evoquant.lab.portfolio_exploration.policy import attribute, champions, encode, schedule


def node(n, *, scores=(50, 50, 50), passed=True, unique=True, **step):
    return dict(n=n, strategy={"formula": f"close / mean(close,{n+1})"},
                evaluation={"scores": dict(zip(("balanced", "growth", "defensive"), scores)),
                            "passed": passed},
                unique=unique, behavior=f"path-{n}", credit=0.,
                **({"mode": "起点", "parents": [], "style": "balanced"} | step))


def report():
    return {
        "snapshots": [
            {"session": day, "holdings": [
                {"symbol": "A", "weight": .3}, {"symbol": "B", "weight": .2},
            ]} for day in ("d1", "d2")
        ],
        "curve": [{"session": "d1", "equity": 100., "exposure": .5},
                  {"session": "d2", "equity": 110., "exposure": 0.}],
        "fills": [{"session": "d1", "symbol": "A", "side": "buy", "price": 5., "shares": 6.},
                  {"session": "d2", "symbol": "A", "side": "sell", "price": 6.,
                   "shares": 6., "forced": True}],
    }


def test_schedules_are_reproducible_and_explore_three_styles():
    for group in "ABC":
        nodes = [node(0)]
        for n in range(1, 11):
            step = schedule(group, deepcopy(nodes))
            assert step == schedule(group, nodes)
            assert step["reason"] and all(0 <= i < n for i in step["parents"])
            assert len(set(step["parents"])) == (2 if step["mode"] == "融合" else 1)
            if group == "A":
                assert step["mode"] == "串行" and step["parents"] == [n - 1]
            nodes.append(node(n, **step))
            nodes[-1]["credit"] = float(step["mode"] == "创新")
        assert {x["style"] for x in nodes[1:]} == {"growth", "balanced", "defensive"}
        counts = Counter(x["mode"] for x in nodes[1:])
        if group == "B":
            assert counts == {"深化": 4, "创新": 3, "融合": 2, "消融": 1}
        if group == "C":
            assert len(counts) == 4 and counts["创新"] > counts["深化"]
    with pytest.raises(ValueError):
        schedule("D", [node(0)])


def test_diagnostic_champions_ignore_seed_duplicates_and_failed_scores():
    nodes = [node(0, scores=(100, 100, 100)), node(1, passed=False, scores=(99, 99, 99)),
             node(2, unique=False, scores=(98, 98, 98))]
    assert champions(nodes) == dict(balanced=None, growth=None, defensive=None)
    nodes.extend([node(3, scores=(80, 60, 50)), node(4, scores=(70, 90, 55)),
                  node(5, scores=(80, 80, 90))])
    assert champions(nodes) == dict(balanced=3, growth=4, defensive=5)
    while len(nodes) <= 13:
        step = schedule("B", nodes)
        if step["mode"] in {"深化", "融合"}:
            assert step["parents"][0] == champions(nodes)[step["style"]]
        nodes.append(node(len(nodes), **step))


def compare(other):
    return attribute(node(1, parents=[0], scores=(65, 48, 51)), [node(0)],
                     encode(other), [encode(report())])


def test_matching_is_independent_of_order_formula_and_metadata():
    other = report()
    other["snapshots"][0]["holdings"].reverse()
    other["fills"].reverse()
    other["fills"][0]["reason"] = "换一个说法"
    result = compare(other)
    assert result["nearest"] == 0 and result["similarity"] == 1
    assert not result["unique"] and not result["credit"] and not result["improved"]
    assert all(s == 1. for s in result["dimensions"].values())
    assert result["behavior"] == encode(report()).behavior
    json.dumps(result, allow_nan=False)


@pytest.mark.parametrize("dimension", ["holdings", "weights", "fills", "exposure", "equity"])
def test_changes_to_each_account_path_are_detected(dimension):
    other = report()
    if dimension == "holdings":
        other["snapshots"][0]["holdings"][0]["symbol"] = "C"
    elif dimension == "weights":
        other["snapshots"][0]["holdings"][0]["weight"] += .1
        other["snapshots"][0]["holdings"][1]["weight"] -= .1
    elif dimension == "fills":
        other["fills"][0]["shares"] += 1
    else:
        other["curve"][0][dimension] *= .8
    result = compare(other)
    assert result["unique"] and result["improved"] and 0 < result["credit"] <= 1
    assert 0 <= result["dimensions"][dimension] < 1 and 0 <= result["similarity"] < 1
    assert result["delta"] == dict(balanced=15, growth=-2, defensive=1)


def test_near_duplicate_discount_and_fusion_gain_use_distinct_references():
    other = report()
    other["fills"][0]["shares"] += .05
    near = compare(other)
    other["fills"][0]["side"] = "sell"
    far = compare(other)
    assert 0 < near["credit"] < far["credit"] and near["similarity"] > far["similarity"]
    nodes = [node(0), node(1, scores=(70, 40, 45))]
    previous = [encode(report()), encode(other)]
    # 接近第二个父版本，只超过第一个父版本不能算融合提升。
    other["curve"][0]["exposure"] = .3
    child = node(2, parents=[0, 1], mode="融合", scores=(60, 65, 70))
    result = attribute(child, nodes, encode(other), previous)
    assert result["nearest"] == 1 and result["gain"] == -10 and not result["improved"]
    assert result["delta"]["balanced"] == 10
    sibling = node(2, parents=[0], passed=False, scores=(99, 99, 99))
    assert not attribute(sibling, nodes, encode(other), previous)["improved"]
    duplicate = attribute(sibling, nodes, previous[1], previous)
    assert duplicate["nearest"] == 1 and not duplicate["unique"] and not duplicate["credit"]


def test_cash_only_account_and_mismatched_calendars():
    cash = report()
    cash["fills"] = []
    for row in cash["snapshots"]:
        row["holdings"] = []
    for row in cash["curve"]:
        row.update(exposure=0, equity=100)
    result = attribute(node(1, parents=[0]), [node(0)], encode(cash), [encode(cash)])
    assert result["similarity"] == 1 and not result["unique"]
    cash["curve"][0]["session"] = cash["snapshots"][0]["session"] = "d0"
    with pytest.raises(ValueError, match="交易日"):
        compare(cash)
