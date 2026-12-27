"""Check two archived m9 query-form trials and render a stand-alone report. Python 3.12."""

import argparse
import csv
import json
import re
from base64 import b64encode
from hashlib import sha256
from itertools import combinations
from pathlib import Path
from typing import Any

from batch_report import checked
from query_effects import ARMS, effects
from view_probe import RESAMPLES, SEED, SOURCE, count, number, payload, read_trial, require

PROTOCOL = SOURCE.with_name("query_protocol.json")
TRIALS = (SOURCE.with_name("m9-query.json"), SOURCE.with_name("m9-query-replay.json"))
TEMPLATE = SOURCE.with_name("query_view.html")
SLOT = "__QUERY_DATA__"
PLAN_SHA = "64287e5e340925a41eeda7d06bcc6ed7bb40028c8cbc41d93f118a7277f23729"
type Row = dict[str, Any]


def _keys(row: Row, fields: str) -> None:
    require(isinstance(row, dict) and set(row) == set(fields.split()))


def _pool(key: str) -> str:
    return "r" + key[1]


def _check_task(row: Row, old: Row) -> None:
    _keys(
        row,
        "number category documents terms_truncated targets required order arms "
        "shared_pool shared_targets_in_pool shared_targets_at_k",
    )
    n = count(row["number"], 1)
    size = count(row["documents"], 1)
    require(n == old["number"] and size == old["documents"] and row["category"] == old["category"])
    require(type(row["terms_truncated"]) is bool)
    ref = old["results"]["rrf"]["top_k"]
    targets = count(row["targets"], 1)
    required = count(row["required"], 1)
    require(targets == ref["targets"] and required == ref["required"])
    ce = list(ARMS[2:])
    offset = (n - 1) % len(ce)
    require(row["order"] == (["r0", "r1"] if n % 2 else ["r1", "r0"]) + ce[offset:] + ce[:offset])
    arms = row["arms"]
    sparse = old["results"]["bm25"]["candidates"]
    _keys(arms, " ".join(ARMS))
    for key in ARMS:
        arm = arms[key]
        _keys(arm, "pool ranks pool_covered hits covered ms")
        pool = count(arm["pool"], 1)
        hits = count(arm["hits"])
        covered = count(arm["covered"])
        ranks = arm["ranks"]
        require(isinstance(ranks, list) and len(ranks) <= targets)
        require(all(count(r, 1) <= pool for r in ranks) and ranks == sorted(set(ranks)))
        require(hits == sum(r <= 5 for r in ranks))
        require(covered <= count(arm["pool_covered"]) <= required)
        require(bool(covered) == bool(hits) and bool(ranks) == bool(arm["pool_covered"]))
        require(min(32, size) <= pool <= min(32 + sparse["passages"], size))
        require(arm["pool_covered"] >= sparse["covered"])
        if hits == len(ranks):
            require(covered == arm["pool_covered"])
        if len(ranks) == targets:
            require(arm["pool_covered"] == required)
        require(number(arm["ms"]) > 0)
        before = arms[_pool(key)]
        require(pool == before["pool"] and len(ranks) == len(before["ranks"]))
        require(arm["pool_covered"] == before["pool_covered"])
        if key in ("r0", "s00"):
            prior = old["results"]["rrf" if key == "r0" else "rerank"]
            orig = prior["candidates"]
            require(ranks == [r for r in orig["target_ranks"] if r is not None])
            require(pool == orig["passages"] and arm["pool_covered"] == orig["covered"])
            require(covered == prior["top_k"]["covered"])
    a, b = arms["r0"], arms["r1"]
    shared = count(row["shared_pool"])
    common = count(row["shared_targets_in_pool"])
    require(common >= sparse["target_hits"])
    require(shared - common >= sparse["passages"] - sparse["target_hits"])
    require(a["pool"] + b["pool"] - size <= shared <= min(a["pool"], b["pool"]))
    x, y = len(a["ranks"]), len(b["ranks"])
    require(x + y - targets <= common <= min(x, y, shared))
    if common == x:
        require(a["pool_covered"] <= b["pool_covered"])
    if common == y:
        require(b["pool_covered"] <= a["pool_covered"])
    require(shared - common <= min(a["pool"] - x, b["pool"] - y))
    require(a["pool"] + b["pool"] - shared - (x + y - common) <= size - targets)
    overlap = row["shared_targets_at_k"]
    _keys(overlap, " ".join(f"{left}_{right}" for left, right in combinations(ARMS, 2)))
    for left, right in combinations(ARMS, 2):
        both = count(overlap[f"{left}_{right}"])
        lhits, rhits = arms[left]["hits"], arms[right]["hits"]
        same_pool = _pool(left) == _pool(right)
        available = len(arms[left]["ranks"]) if same_pool else x + y - common
        require(lhits + rhits - available <= both <= min(lhits, rhits))
        require(same_pool or both <= common)
        if both == lhits:
            require(arms[left]["covered"] <= arms[right]["covered"])
        if both == rhits:
            require(arms[right]["covered"] <= arms[left]["covered"])
    # If A and B both share hits with C, the union inside C cannot exceed |C|.
    for left, middle, right in combinations(ARMS, 3):
        lm = overlap[f"{left}_{middle}"]
        lr = overlap[f"{left}_{right}"]
        mr = overlap[f"{middle}_{right}"]
        require(lm + lr - mr <= arms[left]["hits"])
        require(lm + mr - lr <= arms[middle]["hits"])
        require(mr + lr - lm <= arms[right]["hits"])
    # Bonferroni lower bound for the union of any subset of the six arms.
    for length in range(3, len(ARMS) + 1):
        for subset in combinations(ARMS, length):
            capacity = sum(len(arms[p]["ranks"]) for p in {_pool(k) for k in subset})
            if len({_pool(k) for k in subset}) == 2:
                capacity -= common
            pairs = sum(overlap[f"{a}_{b}"] for a, b in combinations(subset, 2))
            require(sum(arms[k]["hits"] for k in subset) - pairs <= capacity)


def _without_times(data: Row, plan: Row, reference: Row, baseline: Row) -> tuple[list[Row], Row]:
    _keys(
        data,
        "schema protocol_sha256 dataset_sha256 profiles model_sha256 runtime "
        "batch_size model_load_ms warmup_ms retrieval_ms paid_requests passages_encoded "
        "rrf_calls ce_calls pairs tasks",
    )
    require(data["schema"] == plan["schema"] and data["protocol_sha256"] == PLAN_SHA)
    for name in ("dataset_sha256", "model_sha256"):
        require(data[name] == reference[name])
    expected = {k: reference["profiles"][k] for k in ("rrf", "rerank")}
    require(json.dumps(data["profiles"], sort_keys=True) == json.dumps(expected, sort_keys=True))
    require(count(data["batch_size"]) == 8 and count(data["paid_requests"]) == 0)
    require(count(data["rrf_calls"]) == 40 and count(data["ce_calls"]) == 80)
    rows = data["tasks"]
    require(isinstance(rows, list) and len(rows) == 20)
    for task, old in zip(rows, baseline["tasks"], strict=True):
        _check_task(task, old)
    require(count(data["passages_encoded"]) == sum(t["documents"] for t in rows))
    require(count(data["pairs"]) == sum(t["arms"][k]["pool"] for t in rows for k in ARMS[2:]))
    times = {k: number(data[k]) for k in ("model_load_ms", "warmup_ms", "retrieval_ms")}
    require(all(t > 0 for t in times.values()))
    elapsed = {k: sum(t["arms"][k].pop("ms") for t in rows) for k in ARMS}
    require(sum(elapsed.values()) <= times["retrieval_ms"] + 0.1)
    return rows, {**times, "arm_ms": elapsed}


def compare(first: bytes, second: bytes) -> Row:
    raw = PROTOCOL.read_bytes()
    require(sha256(raw).hexdigest() == PLAN_SHA and first != second)
    plan = read_trial(raw)
    require((SEED, RESAMPLES) == (plan["seed"], plan["bootstrap_resamples"]))
    original = SOURCE.read_bytes()
    old, baseline = read_trial(original), payload(original)
    reports = [read_trial(data) for data in (first, second)]
    a, b = reports
    require(a["runtime"] == b["runtime"])
    _keys(a["runtime"], "onnxruntime tokenizers numpy")
    for version in a["runtime"].values():
        require(
            isinstance(version, str) and bool(re.fullmatch(r"[0-9]+(?:\.[0-9]+){2,3}", version))
        )
    rows, one = _without_times(a, plan, old, baseline)
    repeated, two = _without_times(b, plan, old, baseline)
    require(rows == repeated and one["arm_ms"] != two["arm_ms"])
    return {
        "tasks": rows,
        "controls": {
            "dataset": plan["dataset"],
            **{name: a[name] for name in ("profiles", "model_sha256", "dataset_sha256", "runtime")},
        },
        "summary": effects(rows),
        "trials": [one, two],
        "source_sha256": [sha256(r).hexdigest() for r in (first, second)],
        "protocol_sha256": PLAN_SHA,
        "pairs": a["pairs"],
        "passages_encoded": a["passages_encoded"],
    }


def render(data: Row) -> str:
    template = TEMPLATE.read_text(encoding="utf-8")
    require(template.count(SLOT) == 1)
    safe = json.dumps(data, allow_nan=False, separators=(",", ":")).encode()
    return template.replace(SLOT, b64encode(safe).decode("ascii"))


def export_csv(data: Row, path: Path) -> None:
    with path.open("x", encoding="utf-8-sig", newline="") as output:
        writer = csv.writer(output)
        writer.writerow(
            (
                "开发题号 题型 E5输入 重排输入 候选数 目标总数 候选命中 前五命中 "
                "必答点总数 候选覆盖 前五覆盖 与短词项两阶段共有的前五目标"
            ).split()
        )
        for row in data["tasks"]:
            for arm in ARMS:
                values = row["arms"][arm]
                label = ["短词项", "原问句"]
                shared = row["shared_targets_at_k"]
                overlap = (
                    values["hits"]
                    if arm == "s00"
                    else shared.get(arm + "_s00", shared.get("s00_" + arm))
                )
                writer.writerow(
                    [
                        row["number"],
                        row["category"],
                        label[int(arm[1])],
                        label[int(arm[2])] if arm.startswith("s") else "不重排",
                        values["pool"],
                        row["targets"],
                        len(values["ranks"]),
                        values["hits"],
                        row["required"],
                        values["pool_covered"],
                        values["covered"],
                        overlap,
                    ]
                )


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--trials", type=Path, nargs=2, default=TRIALS)
    parser.add_argument("--batch-trials", type=Path, nargs=2)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--csv", type=Path)
    args = parser.parse_args(argv)
    paths = [p for p in (args.output, args.csv) if p]
    if len({p.resolve() for p in paths}) != len(paths) or any(
        p.exists() or not p.parent.is_dir() for p in paths
    ):
        parser.error("请在已有目录下指定不同的新文件。")
    try:
        out = compare(*(p.read_bytes() for p in args.trials))
        if args.batch_trials:
            out["batch"] = checked(
                args.batch_trials[0].read_bytes(), args.batch_trials[1].read_bytes(), out
            )
            print(json.dumps(out["batch"]["trials"][0]["all"], allow_nan=False))
        if args.output:
            page = render(out)
            with args.output.open("x", encoding="utf-8", newline="\n") as stream:
                stream.write(page)
        if args.csv:
            export_csv(out, args.csv)
        print(json.dumps(out["summary"]["all"]["contrasts"]["s11_minus_s00"], allow_nan=False))
    except (OSError, KeyError, ValueError, TypeError, OverflowError, RecursionError):
        parser.error("记录不完整、对照条件或复跑结果不一致。请分别核对原记录。")


if __name__ == "__main__":
    main()
