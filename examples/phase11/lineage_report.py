"""Reconcile anonymized E5, RRF and reranker rankings on the twenty legacy questions."""

import argparse
import csv
import json
from itertools import combinations
from pathlib import Path
from typing import Any

from lineage_validation import PATHS, K, validate
from view_probe import read_trial, require

SOURCE = Path(__file__).with_name("m9-lineage.json")
TEMPLATE = SOURCE.with_name("lineage_view.html")
SLOT = "__LINEAGE_DATA__"
METRICS = ("targets", "aspects")
PAIRS = {"dense_fusion": (0, 1), "fusion_rerank": (1, 2), "dense_rerank": (0, 2)}
type Row = dict[str, Any]
type Order = dict[int, int]


def path_of(ranks: list[int | None]) -> str:
    return "".join("1" if r is not None and r <= K else "0" for r in ranks)


def concordance(first: Order, second: Order) -> dict[str, int]:
    """Compare only pairs present on both sides. Pool order has no invented ties."""
    common = first.keys() & second.keys()
    top = sum(first[i] <= K and second[i] <= K for i in common)
    flipped = sum(
        (first[a] < first[b]) != (second[a] < second[b]) for a, b in combinations(common, 2)
    )
    return {
        "shared_top": top,
        "common": len(common),
        "inverted": flipped,
        "comparable": len(common) * (len(common) - 1) // 2,
    }


def metrics(paths: dict[str, int], outside: int) -> Row:
    hits = [sum(n for p, n in paths.items() if p[i] == "1") for i in range(3)]
    require(0 <= outside <= paths["000"])
    return {
        "paths": paths,
        "hits": hits,
        "total": sum(paths.values()),
        "outside": outside,
        "never_in_top": paths["000"] - outside,
    }


def task(row: Row) -> Row:
    # The RRF slot identifies the same window in all three orders, even for
    # passages with identical text. Do not align independently sorted labels.
    orders: tuple[Order, Order, Order] = ({}, {}, {})
    targets = []
    paths = dict.fromkeys(PATHS, 0)
    lexical_only = unique_targets = 0
    for slot, (bm, e5, ce, target) in enumerate(row["pool"], 1):
        if e5 is not None:
            orders[0][slot] = e5
        else:
            lexical_only += 1
            unique_targets += target
        orders[1][slot] = slot
        orders[2][slot] = ce
        if target:
            key = path_of([e5, slot, ce])
            paths[key] += 1
            targets.append({"ranks": [bm, e5, slot, ce], "path": key})
    outside = row["targets"] - len(targets)
    paths["000"] += outside
    return {
        "number": row["number"],
        "category": row["category"],
        "pool": len(row["pool"]),
        "lexical_only": lexical_only,
        "lexical_only_targets": unique_targets,
        "ranks": targets,
        "targets": metrics(paths, outside),
        "aspects": metrics(row["aspect_paths"], row["outside_aspects"]),
        "orders": {key: concordance(orders[i], orders[j]) for key, (i, j) in PAIRS.items()},
    }


def summary(rows: list[Row]) -> Row:
    totals: Row = {
        "questions": len(rows),
        **{k: sum(r[k] for r in rows) for k in ("pool", "lexical_only", "lexical_only_targets")},
        "orders": {
            pair: {
                field: sum(r["orders"][pair][field] for r in rows)
                for field in ("shared_top", "common", "inverted", "comparable")
            }
            for pair in PAIRS
        },
    }
    for key in METRICS:
        paths = {p: sum(r[key]["paths"][p] for r in rows) for p in PATHS}
        totals[key] = metrics(paths, sum(r[key]["outside"] for r in rows))
    return totals


def analyze(source: bytes, replay: bytes | None = None) -> Row:
    data = read_trial(source)
    validate(data)
    if replay is not None:
        other = read_trial(replay)
        validate(other)
        require(data == other)
    rows = [task(row) for row in data["tasks"]]
    return {
        "tasks": rows,
        "groups": {
            group: summary([r for r in rows if group == "all" or r["category"] == group])
            for group in ("all", "fact_check", "synthesis")
        },
        "k": K,
    }


def dense_trial(row: Row, actual: Row, measured: Row) -> Row:
    """Separate filtering, changing the stable tie break, and rescoring E5 candidates."""
    pool = row["pool"]
    complete = sorted(range(1, len(pool) + 1), key=lambda i: pool[i - 1][2])
    filtered = [i for i in complete if pool[i - 1][1] is not None]
    arms = (complete, filtered, actual["retied"] or filtered, actual["dense_ce"])
    covered = (
        measured["aspects"]["hits"][2],
        actual["filtered_covered"],
        actual["retied_covered"],
        actual["dense_covered"],
    )
    steps = []
    for i, (order, n) in enumerate(zip(arms, covered, strict=True)):
        previous = arms[max(0, i - 1)][:K]
        top = order[:K]
        steps.append(
            {
                "pool": len(order),
                "hits": sum(pool[slot - 1][3] for slot in top),
                "covered": n,
                "changed_sets": int(set(previous) != set(top)),
                "changed_lists": int(previous != top),
                "changed_slots": sum(a != b for a, b in zip(previous, top, strict=True)),
            }
        )
    return {"scores": actual["changed_scores"], "steps": steps}


def attach_dense(data: Row, raw: bytes, dense: bytes, replay: bytes | None = None) -> None:
    from dense_validation import validate_dense

    trial = read_trial(dense)
    validate_dense(trial, raw)
    if replay is not None:
        other = read_trial(replay)
        validate_dense(other, raw)
        require(trial == other)
    original = read_trial(raw)
    for source, arm, row in zip(original["tasks"], trial["tasks"], data["tasks"], strict=True):
        row["dense"] = dense_trial(source, arm, row)
    data["dense"] = {}
    for group in data["groups"]:
        items = [r["dense"] for r in data["tasks"] if group == "all" or r["category"] == group]
        steps = []
        for columns in zip(*(item["steps"] for item in items), strict=True):
            steps.append({field: sum(r[field] for r in columns) for field in columns[0]})
        data["dense"][group] = {"scores": sum(item["scores"] for item in items), "steps": steps}


def export_csv(data: Row, path: Path) -> None:
    with path.open("x", encoding="utf-8-sig", newline="") as f:
        writer = csv.writer(f)
        headline = ["开发题序", "类型", "融合池", "仅关键词候选", "仅关键词目标"]
        for title in ("段落", "必答点"):
            headline.extend(title + key for key in ("总数", "E5", "RRF", "重排", "池外", *PATHS))
        for name in ("向量与融合", "融合与重排", "向量与重排"):
            headline.extend(name + key for key in ("前五交集", "共有候选", "逆序对", "可比较对"))
        if "dense" in data:
            headline.append("重算后分值变化对数")
            for title in ("融合池重排", "删除独有候选", "调整同分序", "向量池重算"):
                headline.extend(
                    title + key
                    for key in ("候选", "命中", "覆盖", "集合变化", "顺序或集合变化", "位置变化")
                )
        writer.writerow(headline)
        for row in data["tasks"]:
            cells = [
                row[k]
                for k in ("number", "category", "pool", "lexical_only", "lexical_only_targets")
            ]
            for key in METRICS:
                values = row[key]
                cells.extend([values["total"], *values["hits"], values["outside"]])
                cells.extend(values["paths"][p] for p in PATHS)
            for pair in PAIRS:
                cells.extend(row["orders"][pair].values())
            if "dense" in row:
                cells.append(row["dense"]["scores"])
                for step in row["dense"]["steps"]:
                    cells.extend(step.values())
            writer.writerow(cells)


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--source", type=Path, default=SOURCE)
    parser.add_argument("--replay", type=Path)
    parser.add_argument("--dense", type=Path, default=SOURCE.with_name("m9-dense-rerank.json"))
    parser.add_argument("--dense-replay", type=Path)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--csv", type=Path)
    args = parser.parse_args(argv)
    try:
        outputs = [p for p in (args.output, args.csv) if p]
        if len({p.resolve() for p in outputs}) != len(outputs) or any(
            p.exists() or p.is_symlink() or not p.parent.is_dir() for p in outputs
        ):
            parser.error("请在已有目录下指定不同的新文件。")
        if args.replay:
            require(not args.source.samefile(args.replay))
        raw = args.source.read_bytes()
        data = analyze(raw, args.replay.read_bytes() if args.replay else None)
        if args.dense_replay:
            require(not args.dense.samefile(args.dense_replay))
        attach_dense(
            data,
            raw,
            args.dense.read_bytes(),
            args.dense_replay.read_bytes() if args.dense_replay else None,
        )
        if args.output:
            template = TEMPLATE.read_text(encoding="utf-8")
            require(template.count(SLOT) == 1)
            encoded = json.dumps(data, allow_nan=False, separators=(",", ":"))
            with args.output.open("x", encoding="utf-8", newline="\n") as out:
                out.write(template.replace(SLOT, encoded.replace("<", r"\u003c")))
        if args.csv:
            export_csv(data, args.csv)
        print(json.dumps({**data["groups"]["all"], "dense": data["dense"]["all"]}, allow_nan=False))
    except (OSError, TypeError, ValueError, KeyError, OverflowError, RecursionError):
        parser.error("无法核对开发检索记录、运行配置或复跑结果。")


if __name__ == "__main__":
    main()
