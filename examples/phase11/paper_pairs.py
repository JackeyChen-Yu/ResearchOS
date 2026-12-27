"""Compare complete Top-5 evidence coverage, using two pinned development records."""

import argparse
import csv
import json
from hashlib import sha256
from itertools import combinations
from pathlib import Path
from typing import Any

from probe_regression import legacy_dataset
from view_probe import GROUPS, METHODS, SEED, SOURCE, payload, replay_signature, require

from researchos.evaluation.pairing import DRAWS, MIN_GROUPS, paired_success, paper_groups

TEMPLATE = SOURCE.with_name("pairs_view.html")
SLOT = "__COVERAGE_PAIRS__"
# The anonymous group vector was checked against the original local m9 dataset.
# These pins bind it to these two exports, not to another 20-question sample.
PINS = (
    "95f518a3e17a3945cb589743f5166560ec19a130301e1b9b7bc1a4c037fd8685",
    "e69dd2837734fa839c8eedf8f3ce031194408ae2fb09fb7410722c1023eeb309",
)
LABELS = {"all": "全部", "fact_check": "单段", "synthesis": "多段"}
type Row = dict[str, Any]


def dataset_check(root: Path, cases: list[Row]) -> None:
    dataset = legacy_dataset(root)
    require(paper_groups(dataset, dataset.tasks) == [case["group"] for case in cases])
    for task, case in zip(dataset.tasks, cases, strict=True):
        require(task.category == case["category"])
        require(len(dataset.corpora[task.corpus_id].documents) == case["documents"])


def estimate(rows: list[Row], a: str, b: str) -> Row:
    def flags(method: str) -> dict[tuple[str, int], bool]:
        return {(str(r["number"]), 1): r["covered"][method] == r["required"] for r in rows}

    groups = {str(r["number"]): r["group"] for r in rows}
    left, right = flags(a), flags(b)
    result = paired_success(left, right, SEED, groups)
    return {
        "before": sum(left.values()),
        "after": sum(right.values()),
        "groups": result.paired_groups,
        "n": result.paired_tasks,
        "gained": result.improved_tasks,
        "lost": result.regressed_tasks,
        "tied": result.tied_tasks,
        "delta": result.success_delta_pp,
        "interval": result.bootstrap_95_pp,
        "sensitivity": result.leave_one_group_out_pp,
    }


def analyze(first: bytes, second: bytes, root: Path | None = None) -> Row:
    require(tuple(sha256(raw).hexdigest() for raw in (first, second)) == PINS)
    require(replay_signature(first) == replay_signature(second))
    cases = []
    for row in payload(first)["tasks"]:
        result = row["results"]
        cases.append(
            {
                "number": row["number"],
                "group": row["number"],
                "documents": row["documents"],
                "category": row["category"],
                "required": result["baseline"]["top_k"]["required"],
                "covered": {k: result[k]["top_k"]["covered"] for k in METHODS},
            }
        )
    if root is not None:
        dataset_check(root, cases)
    slices = {}
    for key, n in GROUPS.items():
        subset = [case for case in cases if key == "all" or case["category"] == key]
        require(len(subset) == n)
        slices[key] = {f"{a}/{b}": estimate(subset, a, b) for a, b in combinations(METHODS, 2)}
    return dict(
        cases=cases,
        slices=slices,
        seed=SEED,
        resamples=DRAWS,
        minimum=MIN_GROUPS,
        pins=PINS,
        mode="m9_top5_complete_evidence_only",
        new_requests=0,
    )


def export_csv(data: Row, path: Path) -> None:
    with path.open("x", encoding="utf-8-sig", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(
            "开发题分组,方案A,方案B,题数,论文组数,A完整题数,B完整题数,新增,移出,完整状态未变,"
            "B减A百分点,逐组剔除最小值,逐组剔除最大值,配对区间下界,配对区间上界".split(",")
        )
        for key, comparisons in data["slices"].items():
            for pair, row in comparisons.items():
                writer.writerow(
                    [
                        LABELS[key],
                        *pair.split("/"),
                        *(
                            row[k]
                            for k in ("n", "groups", "before", "after", "gained", "lost", "tied")
                        ),
                        row["delta"],
                        *(row["sensitivity"] or ["N/A"] * 2),
                        *(row["interval"] or ["N/A"] * 2),
                    ]
                )


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--dataset", type=Path, help="可选，仅接受原 m9 数据目录以重验论文组")
    parser.add_argument("--output", type=Path)
    parser.add_argument("--csv", type=Path)
    args = parser.parse_args(argv)
    try:
        paths = [p for p in (args.output, args.csv) if p]
        if len({p.resolve() for p in paths}) != len(paths) or any(
            p.exists() or p.is_symlink() or not p.parent.is_dir() for p in paths
        ):
            parser.error("请使用不同且尚不存在的输出文件")
        data = analyze(
            SOURCE.read_bytes(), SOURCE.with_name("m9-replay.json").read_bytes(), args.dataset
        )
        if args.output:
            template = TEMPLATE.read_text(encoding="utf-8")
            require(template.count(SLOT) == 1)
            encoded = json.dumps(data, allow_nan=False, separators=(",", ":"))
            with args.output.open("x", encoding="utf-8", newline="\n") as out:
                out.write(template.replace(SLOT, encoded.replace("<", r"\u003c")))
        if args.csv:
            export_csv(data, args.csv)
        print(
            json.dumps(
                dict(
                    dataset_checked=args.dataset is not None,
                    new_model_requests=0,
                    rrf_to_rerank=data["slices"]["all"]["rrf/rerank"],
                ),
                allow_nan=False,
            )
        )
    except (OSError, ValueError, TypeError, KeyError, RecursionError, OverflowError):
        parser.error("原 m9 记录或论文分组无法核对，或输出文件不可用")


if __name__ == "__main__":
    main()
