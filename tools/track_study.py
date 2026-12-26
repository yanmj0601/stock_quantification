"""记录最新美股收盘的模拟目标，或指定版本生成隔离的历史回放。"""
import argparse
import json

from evoquant.lab.control import Journal
from evoquant.lab.tracking import track


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--study", required=True, help="课题编号")
    parser.add_argument("--version", help="指定已完成的研究版本。仅写入历史回放")
    parser.add_argument("--correct", default="", help="同一策略同一交易日的更正原因")
    args = parser.parse_args()
    try:
        result = track(Journal(), args.study, version=args.version, correction=args.correct)
    except (ValueError, KeyError, RuntimeError) as exc:
        parser.error(str(exc))
    out = {k: v for k, v in result.items() if k != "targets"}
    out["symbols"] = len(result["targets"])
    out["missing"] = sum(x is None for x in result["targets"].values())
    print(json.dumps(out, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
