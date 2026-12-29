"""Three independent, synthetic field lookups. Use via scripts.offline field_trials."""

import argparse
from pathlib import Path

from scripts import trials
from scripts.pairs import LOCAL

CASES = [
    {
        "name": "boundary",
        "topic": "展厅的维修费是多少？",
        "source": "notes",
        "notes": [
            {"title": "展厅费用", "text": "展厅维修费说明：" + "附录 " * 109 + "维修费 560 元。"}
        ],
        "checks": [["560"], ["元"]],
    },
    {
        "name": "pending",
        "topic": "松桥展馆的维修费是多少？",
        "source": "notes",
        "notes": [{"title": "展馆费用", "text": "松桥展馆维修费尚待核定，停车费为 80 元。"}],
        "stop": "材料未覆盖问题",
    },
    {
        "name": "known",
        "topic": "松桥展馆的维修费是多少？",
        "source": "notes",
        "notes": [{"title": "展馆费用", "text": "松桥展馆维修费为 56 元，停车费为 80 元。"}],
        "checks": [["56"], ["元"]],
        "forbidden": ["80"],
    },
]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--resume", action="store_true")
    args = parser.parse_args()
    result = trials.run_suite(CASES, LOCAL, True, args.output, resume=args.resume)
    print(result["passed"], "/", result["count"], "passed")
    if result["passed"] != len(CASES):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
