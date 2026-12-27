"""Read the pinned m9 E5 comparison. No dataset, model, or new search."""

import argparse
import csv
import json
from hashlib import sha256
from pathlib import Path
from typing import Any

from pool_report import COUNTS, MOVES, RECORD_SHA, occupied, transitions
from probe_blocks import PIN, control
from view_probe import require

type Row = dict[str, Any]
FILE = Path(__file__).with_name("m9-blocks.json")
BLOCKS_SHA = "85d900b7de562b4ea524484e59b3b1246641259155b4ef3377c6df7e0cda8a2c"
ARMS = ("joint", "blocked")


def case(old: Row, item: Row) -> Row:
    single = old["methods"]["embedding"]["original"]
    joint = old["methods"]["embedding"]["three_papers"]
    blocked = item["blocked"]
    require(item["number"] == old["number"])
    require(joint["candidates"] == blocked["candidates"] == 32)
    require(0 <= item["different_vectors"] <= old["documents"])
    require(0 <= item["candidate_swaps"] <= 32 and 0 <= item["top_swaps"] <= 5)
    require(not item["top_swaps"] or item["top_order_changed"])
    require(blocked["anchor_candidates"] == item["blocked_anchor_prefix_checked"])
    # The probe checks all projected positions. The anonymous archive lets us
    # independently verify the labelled positions within the visible prefix.
    for arm in (blocked, joint):
        length = arm["anchor_candidates"]
        require(0 < length <= single["candidates"] and len(arm["ranks"]) == old["targets"])
        if arm is blocked or not item["joint_anchor_prefix_changed"]:
            expected = [v[0] if v and v[0] <= length else None for v in single["ranks"]]
            require([v[1] if v else None for v in arm["ranks"]] == expected)
    moves = transitions(joint, blocked)
    require(moves == item["joint_to_blocked"])
    first, second = (occupied(arm, old["required"]) for arm in (joint, blocked))
    lost = sum(moves[k] for k in MOVES[1:])
    require(first["hits"] + moves["gained"] - lost == second["hits"])
    require(max(lost, moves["gained"]) <= item["top_swaps"])
    kept = sum(bool(a and b) for a, b in zip(joint["ranks"], blocked["ranks"], strict=True))
    require(max(first["in_pool"], second["in_pool"]) - kept <= item["candidate_swaps"])
    return {
        "number": old["number"],
        "targets": old["targets"],
        "required": old["required"],
        "documents": old["documents"],
        "joint": first,
        "blocked": second,
        "joint_prefix": joint["anchor_candidates"],
        "blocked_prefix": blocked["anchor_candidates"],
        "candidate_kept": kept,
        "top_kept": first["hits"] - lost,
        **moves,
        **{
            k: item[k]
            for k in (
                "different_vectors",
                "joint_anchor_prefix_changed",
                "candidate_swaps",
                "top_swaps",
                "top_order_changed",
            )
        },
    }


def analyze(raw: bytes) -> Row:
    require(sha256(raw).hexdigest() == BLOCKS_SHA)
    ref, data = control(), json.loads(raw)
    require(data["schema"] == "m9-blocks-v1" and data["protocol_sha256"] == PIN)
    require(data["reference_sha256"] == RECORD_SHA and data["mode"] == ref["mode"])
    require(data["paid_requests"] == 0 and data["local_searches"] == 60)
    require(data["inference"] == {k: v for k, v in ref["inference"].items() if k != "reranker"})
    require(
        data["profile"]
        == {
            "mode": "embedding",
            "rrf_k": None,
            **{k: ref["profile"][k] for k in ("version", "embedding", "channel_depth")},
        }
    )
    rows = [case(a, b) for a, b in zip(ref["tasks"], data["tasks"], strict=True)]
    require([r["number"] for r in rows] == list(range(1, 21)))
    encoded = data["encoded_passages"]
    occurrences = sum(r["documents"] for r in rows)
    require(encoded["joint"] == occurrences == 3 * encoded["standalone"])
    require(encoded["reused_extra"] == 0)
    totals = {arm: {k: sum(r[arm][k] for r in rows) for k in COUNTS} for arm in ARMS}

    def paired(metric: str, kept: str) -> Row:
        common = sum(r[kept] for r in rows)
        return {
            "retained": common,
            "gained": totals["blocked"][metric] - common,
            "lost": totals["joint"][metric] - common,
        }

    prefix = {}
    for arm in ARMS:
        lengths = [r[f"{arm}_prefix"] for r in rows]
        prefix[arm] = dict(
            minimum=min(lengths),
            maximum=max(lengths),
            positions=sum(lengths),
            changed_questions=sum(r["joint_anchor_prefix_changed"] for r in rows)
            if arm == "joint"
            else 0,
        )
    summary = {
        "scope": data["mode"],
        "direction": "joint_to_blocked",
        "record_sha256": BLOCKS_SHA,
        "reference_sha256": RECORD_SHA,
        "protocol_sha256": PIN,
        "local_searches": data["local_searches"],
        "paid_requests": data["paid_requests"],
        "encoded_passages": encoded,
        "passage_occurrences": occurrences,
        "different_vectors": sum(r["different_vectors"] for r in rows),
        "questions": len(rows),
        "targets": sum(r["targets"] for r in rows),
        "required": sum(r["required"] for r in rows),
        "anchor_prefix": prefix,
        "candidates": dict(
            slots=32 * len(rows),
            swaps=sum(r["candidate_swaps"] for r in rows),
            changed_questions=sum(r["candidate_swaps"] > 0 for r in rows),
        ),
        "top5": dict(
            slots=totals["joint"]["slots"],
            swaps=sum(r["top_swaps"] for r in rows),
            changed_questions=sum(r["top_swaps"] > 0 for r in rows),
            order_only_questions=sum(r["top_order_changed"] and not r["top_swaps"] for r in rows),
            identical_questions=sum(not r["top_order_changed"] for r in rows),
        ),
        **totals,
        "candidate_targets": paired("in_pool", "candidate_kept"),
        "top5_targets": {
            **paired("hits", "top_kept"),
            **{k: sum(r[k] for r in rows) for k in MOVES[1:]},
        },
        "full_pairs": {
            "both": sum(r["joint"]["full"] and r["blocked"]["full"] for r in rows),
            "neither": sum(not (r["joint"]["full"] or r["blocked"]["full"]) for r in rows),
            "gained": [r["number"] for r in rows if r["blocked"]["full"] > r["joint"]["full"]],
            "lost": [r["number"] for r in rows if r["blocked"]["full"] < r["joint"]["full"]],
        },
    }
    return {"summary": summary, "rows": rows}


def export_csv(rows: list[Row], path: Path) -> None:
    columns = ("完整覆盖", "命中目标", "候选目标", "覆盖方面", "返回段落", "外篇占位")
    with path.open("x", encoding="utf-8-sig", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(
            [
                "开发题序",
                "段落出现次数",
                "向量不同次数",
                "联合可见本篇前缀",
                "联合前缀变化",
                "逐篇复用已核对前缀",
                "候选换入数",
                "前五换入数",
                "前五有序列表变化",
                "目标段落",
                "必要方面",
                *(arm + k for arm in ("联合", "逐篇复用") for k in columns),
                "候选保留目标",
                "前五保留目标",
                "前五新增目标",
                "掉出候选",
                "本篇第五名后",
                "外篇占位挤出",
            ]
        )
        for r in rows:
            writer.writerow(
                [
                    r["number"],
                    r["documents"],
                    r["different_vectors"],
                    r["joint_prefix"],
                    int(r["joint_anchor_prefix_changed"]),
                    r["blocked_prefix"],
                    r["candidate_swaps"],
                    r["top_swaps"],
                    int(r["top_order_changed"]),
                    r["targets"],
                    r["required"],
                    *(r[arm][k] for arm in ARMS for k in COUNTS),
                    r["candidate_kept"],
                    r["top_kept"],
                    *(r[k] for k in MOVES),
                ]
            )


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--replay", type=Path, help="比对另一个进程产生的匿名记录")
    parser.add_argument("--csv", type=Path, help="新建逐题对照表")
    args = parser.parse_args(argv)
    try:
        raw = FILE.read_bytes()
        data = analyze(raw)
        if args.replay:
            require(not args.replay.samefile(FILE) and args.replay.read_bytes() == raw)
        if args.csv:
            export_csv(data["rows"], args.csv)
        print(
            json.dumps(
                {**data["summary"], "replay_matched": True if args.replay else None},
                allow_nan=False,
            )
        )
    except (OSError, ValueError, KeyError, TypeError, RecursionError):
        parser.error("固定记录或复跑文件未通过核对，或输出路径不可用。")


if __name__ == "__main__":
    main()
