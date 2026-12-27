"""Render the two matching historical development trials. No model or dataset required."""

import argparse
import csv
import json
from hashlib import sha256
from pathlib import Path
from typing import Any

from probe_pool import HERE, METHODS, PROTOCOL_SHA, controls
from probe_regression import K
from view_probe import require

type Row = dict[str, Any]
RECORD_SHA = "ab9b25bad905ecb71c7040db56841241089b1bcadfa6153ad15d4588b5b17d1d"
FILE = HERE / "m9-pool.json"
SLOT = "__POOL_RECORD__"
ARMS = ("original", "three_papers")
COUNTS = ("full", "hits", "in_pool", "covered", "slots", "other")
MOVES = ("gained", "outside", "lower", "crowded")


def occupied(row: Row, required: int) -> Row:
    ranks = row["ranks"]
    other = row["other_top"]
    count = row["candidates"]
    local = row["anchor_candidates"]
    slots = min(K, count)
    require(0 <= local <= count and 0 <= row["covered"] <= required)
    require(other == sorted(set(other)) and set(other) <= set(range(1, slots + 1)))
    require(len(other) <= count - local and slots - len(other) <= local)
    observed = sorted(pair for pair in ranks if pair is not None)
    last_global = last_local = 0
    for position, inner in observed:
        require(last_global < position <= count and last_local < inner <= local)
        require(
            position not in other and last_global - last_local <= position - inner <= count - local
        )
        if position <= slots:
            require(position - inner == sum(o < position for o in other))
        else:
            require(len(other) <= position - inner <= len(other) + position - slots - 1)
        last_global, last_local = position, inner
    hits = sum(pos <= K for pos, _ in observed)
    require(bool(hits) == bool(row["covered"]))
    return dict(
        full=int(row["covered"] == required),
        hits=hits,
        in_pool=len(observed),
        covered=row["covered"],
        slots=slots,
        other=len(other),
    )


def transitions(left: Row, right: Row) -> Row:
    """A local rank is only a projection of the observed order, never a new search."""
    counts = dict.fromkeys(MOVES, 0)
    for before, after in zip(left["ranks"], right["ranks"], strict=True):
        was = before is not None and before[0] <= K
        now = after is not None and after[0] <= K
        if not was and now:
            counts["gained"] += 1
        if was and not now:
            counts["outside" if after is None else "lower" if after[1] > K else "crowded"] += 1
    return counts


def case(task: Row, method: str) -> Row:
    arms = task["methods"][method]
    measures = {name: occupied(arms[name], task["required"]) for name in ARMS}
    left, right = measures["original"], measures["three_papers"]
    moved = transitions(arms["original"], arms["three_papers"])
    require(left["other"] == 0 and all(len(arms[a]["ranks"]) == task["targets"] for a in ARMS))
    require(left["hits"] + moved["gained"] - sum(moved[k] for k in MOVES[1:]) == right["hits"])
    return dict(
        number=task["number"],
        members=task["members"],
        required=task["required"],
        targets=task["targets"],
        change=right["full"] - left["full"],
        **measures,
        **moved,
        ranked=arms,
    )


def summary(rows: list[Row]) -> Row:
    metrics = {arm: {k: sum(row[arm][k] for row in rows) for k in COUNTS} for arm in ARMS}
    return {
        **metrics,
        **{k: sum(row[k] for row in rows) for k in MOVES},
        "wins": [row["number"] for row in rows if row["change"] > 0],
        "losses": [row["number"] for row in rows if row["change"] < 0],
    }


def analyze(raw: bytes) -> Row:
    require(sha256(raw).hexdigest() == RECORD_SHA)
    reference = controls()
    record = json.loads(raw)
    require(record["schema"] == "m9-pool-v1" and record["protocol_sha256"] == PROTOCOL_SHA)
    require(record["paid_requests"] == 0 and record["local_searches"] == 40)
    for k in ("dataset", "dataset_sha256", "inference", "profile", "model_sha256", "mode"):
        require(record[k] == reference[k])
    cases = {m: [] for m in METHODS}  # type: dict[str,list[Row]]
    for n, (r, prior) in enumerate(zip(record["tasks"], reference["tasks"], strict=True), 1):
        group = {n, n % 20 + 1, (n + 1) % 20 + 1}
        require(set(r["members"]) == group and len(r["members"]) == 3)
        require(r["documents"] == sum(reference["tasks"][j - 1]["documents"] for j in group))
        require(all(r[k] == prior[k] for k in ("number", "required", "targets")))
        for m in METHODS:
            cases[m].append(case(r, m))
        for arm in ARMS:
            bm, e5, rrf, ce = [cases[m][-1]["ranked"][arm] for m in METHODS]
            require(
                bm["candidates"] <= 32
                and e5["candidates"]
                == min(32, r["documents"] if arm == "three_papers" else prior["documents"])
            )
            require(rrf["candidates"] == ce["candidates"] <= bm["candidates"] + e5["candidates"])
            require(rrf["anchor_candidates"] == ce["anchor_candidates"])
            for s, d, f, c in zip(bm["ranks"], e5["ranks"], rrf["ranks"], ce["ranks"], strict=True):
                require(bool(s or d) == bool(f) == bool(c))
    return dict(
        methods={m: dict(summary=summary(rows), rows=rows) for m, rows in cases.items()},
        record=RECORD_SHA,
        protocol=PROTOCOL_SHA,
    )


def export_csv(data: Row, dest: Path) -> None:
    with dest.open("x", encoding="utf-8-sig", newline="") as stream:
        w = csv.writer(stream)
        w.writerow(
            [
                "方法",
                "开发题序",
                "目标段落",
                "必要方面",
                *(
                    f"{label}{item}"
                    for label in ("单篇", "三篇")
                    for item in (
                        "完整",
                        "命中段落",
                        "候选命中段落",
                        "覆盖方面",
                        "实际返回",
                        "外篇位置数",
                    )
                ),
                "新增目标",
                "移出候选",
                "篇内也落后",
                "外篇占位",
            ]
        )
        for m, v in data["methods"].items():
            for row in v["rows"]:
                w.writerow(
                    [
                        m,
                        row["number"],
                        row["targets"],
                        row["required"],
                        *(row[a][k] for a in ARMS for k in COUNTS),
                        *(row[k] for k in MOVES),
                    ]
                )


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--replay", type=Path, help="可选，核对另一进程的同协议实测文件")
    parser.add_argument("--output", type=Path)
    parser.add_argument("--csv", type=Path)
    args = parser.parse_args(argv)
    try:
        dests = [p for p in (args.output, args.csv) if p]
        if len({p.resolve() for p in dests}) != len(dests) or any(
            p.exists() or p.is_symlink() or not p.parent.is_dir() for p in dests
        ):
            parser.error("请给出不同且不存在的输出路径。")
        raw = FILE.read_bytes()
        data = analyze(raw)
        if args.replay:
            require(not args.replay.samefile(FILE) and args.replay.read_bytes() == raw)
        if args.output:
            template = (HERE / "pool_view.html").read_text(encoding="utf8")
            require(template.count(SLOT) == 1)
            encoded = json.dumps(data, allow_nan=False, separators=(",", ":"))
            with args.output.open("x", encoding="utf8", newline="\n") as f:
                f.write(template.replace(SLOT, encoded.replace("<", r"\u003c")))
        if args.csv:
            export_csv(data, args.csv)
        print(
            json.dumps({m: item["summary"] for m, item in data["methods"].items()}, allow_nan=False)
        )
    except (OSError, ValueError, KeyError, TypeError, RecursionError):
        parser.error("对照或复跑文件与固定记录不一致，或输出不可用。")


if __name__ == "__main__":
    main()
