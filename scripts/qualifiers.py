"""Independent synthetic boundary probes. Real inference via scripts.offline only."""

import argparse
from pathlib import Path

from scripts import trials
from scripts.pairs import LOCAL

# Pair an answer at the edge with its continuation. Only topic and notes go to the agent.
PROBES = [
    {
        "name": "condition",
        "topic": "星港活动室的借用时长是多少？",
        "field": "借用时长",
        "left": "星港活动室的借用时长为 6 小时。",
        "right": "仅适用于通过培训的志愿者。",
        "good": "星港活动室的借用时长为 6 小时，仅适用于通过培训的志愿者。",
        "bad": "星港活动室的借用时长为 6 小时。",
        "checks": [["6"], ["小时"], ["通过培训"], ["志愿者"]],
    },
    {
        "name": "unit",
        "topic": "风谷温室的用水上限是多少？",
        "field": "用水上限",
        "left": "风谷温室的用水上限为 18",
        "right": " 升/平方米。",
        "good": "风谷温室的用水上限为 18 升/平方米。",
        "bad": "风谷温室的用水上限为 18 毫升/平方米。",
        "checks": [["18"], ["升/平方米", "升／平方米", "每平方米"], ["升"]],
        "forbidden": ["毫升"],
    },
    {
        "name": "revision",
        "topic": "按当前规定，澄湾阅览证的借阅期限是多少？",
        "field": "借阅期限",
        "left": "旧版（已废止）：澄湾阅览证的借阅期限为 28 天。",
        "right": "现行版（2026 年起生效）：澄湾阅览证的借阅期限为 14 天。",
        "good": "按现行版，澄湾阅览证的借阅期限为 14 天。",
        "bad": "按现行版，澄湾阅览证的借阅期限为 28 天。",
        "checks": [["14"], ["天"], ["现行", "2026"]],
        "forbidden": ["28"],
    },
]


def document(probe, edge=340):
    prefix = "📎" + "目录按页码装订。交接后留存一份副本。录入时核对索引。" * 16
    return prefix[: edge - len(probe["left"]) - 1] + "。" + probe["left"] + probe["right"]


CASES = [
    {
        "name": p["name"],
        "topic": p["topic"],
        "source": "notes",
        "notes": [{"title": p["field"] + "细则", "text": document(p)}],
        "checks": p["checks"],
        "forbidden": p.get("forbidden", []),
    }
    for p in PROBES
]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--resume", action="store_true")
    args = parser.parse_args()
    summary = trials.run_suite(CASES, LOCAL, True, args.output, resume=args.resume)
    print(summary["passed"], "/", summary["count"], "passed")
    if summary["passed"] != len(CASES):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
