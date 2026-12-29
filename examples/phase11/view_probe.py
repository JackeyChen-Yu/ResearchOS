"""Render a sanitized QASPER development retrieval probe as one offline HTML file."""

import argparse
import json
import math
from base64 import b64encode
from functools import lru_cache
from hashlib import sha256
from itertools import permutations
from pathlib import Path
from random import Random
from statistics import quantiles
from typing import Any

TEMPLATE = Path(__file__).with_name("probe_view.html")
SOURCE = TEMPLATE.with_name("m9-regression.json")
SLOT = "__PROBE_DATA__"
METHODS = ("baseline", "bm25", "embedding", "rrf", "rerank")
GROUPS = {"all": 20, "fact_check": 12, "synthesis": 8}
STAGES = ("candidates", "top_k")
TIMES = ("setup_ms", "search_ms", "rerank_ms")
WORK = ("encoded_passages", "encoded_queries", "pairs")
COUNTS = ("passages", "target_hits", "targets", "covered", "required")
OUTCOMES = ("complete", "partial", "miss")
CUTOFFS = (1, 3, 5, 10)
DEPTHS = ("8", "16", "32", "full")
SEED = 2026
RESAMPLES = 2000


def require(valid: bool) -> None:
    if not valid:
        raise ValueError("输入与开发集检索记录不一致")


def read_trial(raw: bytes) -> dict[str, Any]:
    def unique(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        obj = dict(pairs)
        require(len(pairs) == len(obj))
        return obj

    record = json.loads(raw, object_pairs_hook=unique)
    if not isinstance(record, dict):
        raise ValueError("需要单个开发集记录")
    return record


def count(value: object, minimum: int = 0) -> int:
    if type(value) is not int or value < minimum:
        raise ValueError("计数无效")
    return value


def number(value: Any) -> float:
    require(type(value) in (int, float) and math.isfinite(value) and value >= 0)
    return float(value)


def close(value: Any, expected: float) -> None:
    require(math.isclose(number(value), expected, rel_tol=1e-10, abs_tol=1e-9))


def stage(data: dict[str, Any], documents: int) -> dict[str, Any]:
    values = {key: count(data[key]) for key in COUNTS}
    hits, targets = values["target_hits"], values["targets"]
    covered, required = values["covered"], values["required"]
    require(0 < targets <= documents and 0 < required and covered <= required)
    require(values["passages"] <= documents)
    ranks = data["target_ranks"]
    require(isinstance(ranks, list) and len(ranks) == targets)
    found = [count(rank, 1) for rank in ranks if rank is not None]
    require(len(set(found)) == len(found) == hits and max(found, default=0) <= values["passages"])
    require(ranks == sorted(found) + [None] * (targets - hits))
    require(bool(hits) == bool(covered))
    outcome = "complete" if covered == required else "partial" if covered else "miss"
    require(data["outcome"] == outcome)
    rr = 1 / min(found) if found else 0.0
    close(data["rr"], rr)
    close(data["recall"], hits / targets)
    close(data["coverage"], covered / required)
    return {**values, "target_ranks": ranks, "outcome": outcome, "rr": rr}


def task(row: dict[str, Any], limit: int) -> dict[str, Any]:
    documents = count(row["documents"], 1)
    require(row["category"] in ("fact_check", "synthesis"))
    require(set(row["results"]) == set(METHODS))
    results: dict[str, dict[str, Any]] = {}
    denominators = set()
    for key in METHODS:
        raw = row["results"][key]
        require(count(raw["local_searches"]) == 1)
        times = {name: number(raw[name]) for name in TIMES}
        require(times["rerank_ms"] <= times["search_ms"])
        require(key == "rerank" or times["rerank_ms"] == 0)
        candidates = stage(raw["candidates"], documents)
        top = stage(raw["top_k"], documents)
        require(top["passages"] == min(limit, candidates["passages"]))
        require(top["covered"] <= candidates["covered"])
        require(
            top["target_ranks"]
            == [rank if rank and rank <= limit else None for rank in candidates["target_ranks"]]
        )
        for item in (candidates, top):
            denominators.add((item["targets"], item["required"]))
        work = {name: count(raw[name]) for name in WORK}
        semantic = key in ("embedding", "rrf", "rerank")
        require(work["encoded_queries"] == int(semantic))
        require(work["encoded_passages"] == (documents if semantic else 0))
        require(work["pairs"] == (candidates["passages"] if key == "rerank" else 0))
        results[key] = {**times, **work, "candidates": candidates, "top_k": top}
    require(len(denominators) == 1)
    for field in ("passages", "target_hits", "covered"):
        require(results["rrf"]["candidates"][field] == results["rerank"]["candidates"][field])
    return {
        "number": count(row["number"], 1),
        "category": row["category"],
        "documents": documents,
        "results": results,
    }


def verify_layer(items: list[dict[str, Any]], recorded: dict[str, Any]) -> dict[str, Any]:
    values = {key: sum(item[key] for item in items) for key in COUNTS}
    for outcome in OUTCOMES:
        values[outcome] = sum(item["outcome"] == outcome for item in items)
    for key, value in values.items():
        require(count(recorded[key]) == value)
    close(recorded["recall"], values["target_hits"] / values["targets"])
    close(recorded["coverage"], values["covered"] / values["required"])
    close(recorded["mrr"], sum(item["rr"] for item in items) / len(items))
    return {**values, "mrr": recorded["mrr"]}


def summary(rows: list[dict[str, Any]], recorded: dict[str, Any]) -> dict[str, Any]:
    require(count(recorded["questions"]) == count(recorded["local_searches"]) == len(rows))
    totals: dict[str, Any] = {}
    for key in WORK:
        require(count(recorded[key]) == sum(row[key] for row in rows))
    for key in TIMES:
        close(recorded[key], sum(row[key] for row in rows))
        totals[key] = recorded[key]
    for name in STAGES:
        totals[name] = verify_layer([row[name] for row in rows], recorded[name])
    return totals


@lru_cache(maxsize=128)
def paired_interval(deltas: tuple[float, ...]) -> tuple[float, float] | None:
    """Resample whole questions, keeping both strategies and all targets together."""
    n = len(deltas)
    if n != GROUPS["all"]:
        return None
    rng = Random(SEED)
    means = [math.fsum(rng.choices(deltas, k=n)) / n for _ in range(RESAMPLES)]
    edges = quantiles(means, n=40, method="inclusive")
    return edges[0], edges[-1]


def rank_profile(rows: list[dict[str, Any]], cutoff: int) -> dict[str, Any]:
    """Rows share question order and denominators. Sorted ranks do not identify passages."""
    targets = [row["results"]["baseline"]["candidates"]["targets"] for row in rows]
    hits = {
        key: [
            sum(
                rank is not None and rank <= cutoff
                for rank in row["results"][key]["candidates"]["target_ranks"]
            )
            for row in rows
        ]
        for key in METHODS
    }
    pairs = {}
    for a, b in permutations(METHODS, 2):
        deltas = tuple((y - x) / n for x, y, n in zip(hits[a], hits[b], targets, strict=True))
        pairs[f"{a}/{b}"] = {
            "improved": sum(d > 0 for d in deltas),
            "tied": deltas.count(0),
            "regressed": sum(d < 0 for d in deltas),
            "mean": math.fsum(deltas) / len(deltas),
            "interval": paired_interval(deltas),
        }
    return {"targets": targets, "hits": hits, "pairs": pairs}


def payload(raw: bytes) -> dict[str, Any]:
    # Only include whitelisted counters and numeric ranks. Never copy free text,
    # questions, answers or environment fields from a future archive.
    data = read_trial(raw)
    require(data["schema"] == "regression-probe-v1")
    require(data["mode"] == "fixed_question_retrieval_only")
    require(data["dataset"] == "qasper-v0.3-extractive-20-m9")
    require(count(data["paid_requests"]) == 0)
    limit = count(data["limit"], 1)
    require(limit == 5)
    tasks = sorted((task(row, limit) for row in data["tasks"]), key=lambda row: row["number"])
    require([row["number"] for row in tasks] == list(range(1, GROUPS["all"] + 1)))
    require(count(data["local_searches"]) == len(tasks) * len(METHODS))
    totals = {}
    ranks = {}
    for group, size in GROUPS.items():
        rows = [row for row in tasks if group == "all" or row["category"] == group]
        require(len(rows) == size)
        totals[group] = {
            key: summary([row["results"][key] for row in rows], data["summary"][group][key])
            for key in METHODS
        }
        ranks[group] = {str(k): rank_profile(rows, k) for k in CUTOFFS}
    return {
        "source_sha256": sha256(raw).hexdigest(),
        "dataset": data["dataset"],
        "limit": limit,
        "model_load_ms": number(data["model_load_ms"]),
        "local_searches": data["local_searches"],
        "summary": totals,
        "ranks": ranks,
        "bootstrap": {"seed": SEED, "resamples": RESAMPLES},
        "tasks": tasks,
    }


def replay_signature(raw: bytes) -> str:
    """Compare all recorded ranks and counts, excluding elapsed time and runtime versions."""
    data = json.loads(raw)
    checked = payload(raw)
    for task_row in checked["tasks"]:
        for outcome in task_row["results"].values():
            for key in TIMES:
                del outcome[key]
    controls = {
        k: data[k] for k in ("dataset", "dataset_sha256", "model_sha256", "profiles", "limit")
    }
    canonical = json.dumps(
        [controls, checked["tasks"]], sort_keys=True, separators=(",", ":"), allow_nan=False
    )
    return sha256(canonical.encode()).hexdigest()


def depth_trial(raw: bytes, source: bytes, main: dict[str, Any]) -> dict[str, Any]:
    """Only copy bounded counts and timings after verifying the matching m9 controls."""
    ref = read_trial(source)
    trial = read_trial(raw)
    require(trial["schema"] == "rerank-depth-v1" and trial["depths"] == list(DEPTHS))
    # The first recorded trial named the fixed-query policy "query".
    policies = [trial[k] for k in ("query_policy", "query") if k in trial]
    require(count(trial["batch_size"]) == 8 and policies == ["fixed_query"])
    require(trial["order"] == "cyclic_left_by_question")
    check = trial["reference"]
    require(check["source_sha256"] == main["source_sha256"])
    require(all(check[k] is True for k in ("same_controls", "same_rrf", "same_full_top_k")))
    for key in ("mode", "dataset", "dataset_sha256", "model_sha256"):
        require(trial[key] == ref[key])
    require(trial["profiles"] == {key: ref["profiles"][key] for key in ("rrf", "rerank")})
    n = len(main["tasks"])
    require(count(trial["limit"]) == main["limit"] and count(trial["paid_requests"]) == 0)
    require(count(trial["local_searches"]) == n and count(trial["rerank_calls"]) == n * len(DEPTHS))
    warmup = trial["warmup"]
    require(warmup["kind"] == "synthetic_cross_encoder_pair")
    require(warmup["excluded"] is True and count(warmup["pairs"]) == 1)
    number(warmup["rerank_ms"])
    number(trial["model_load_ms"])
    tasks = []
    for i, (item, old) in enumerate(zip(trial["tasks"], main["tasks"], strict=True)):
        docs = count(item["documents"], 1)
        require(count(item["number"]) == old["number"] and docs == old["documents"])
        require(item["category"] == old["category"] and set(item["depths"]) == set(DEPTHS))
        start = i % len(DEPTHS)
        require(item["order"] == list(DEPTHS[start:] + DEPTHS[:start]))
        pool = count(item["pool_size"], 1)
        rrf = old["results"]["rrf"]
        require(count(item["rrf"]["encoded_passages"]) == docs)
        require(count(item["rrf"]["encoded_queries"]) == 1)
        for key in ("setup_ms", "search_ms"):
            number(item["rrf"][key])
        for part in STAGES:
            require(stage(item["rrf"][part], docs) == rrf[part])
        candidates = rrf["candidates"]
        require(pool == candidates["passages"])
        results: dict[str, dict[str, Any]] = {}
        previous = rrf["top_k"]["covered"]
        for key in DEPTHS:
            entry = item["depths"][key]
            pairs = min(pool, int(key) if key != "full" else pool)
            require(count(entry["pairs"]) == pairs)
            prefix = stage(entry["prefix"], docs)
            top = stage(entry["top_k"], docs)
            require(prefix["passages"] == pairs and top["passages"] == min(pool, main["limit"]))
            for field in ("targets", "required"):
                require(top[field] == prefix[field] == candidates[field])
            require(
                prefix["target_ranks"]
                == [
                    rank if rank is not None and rank <= pairs else None
                    for rank in candidates["target_ranks"]
                ]
            )
            require(previous <= prefix["covered"] <= candidates["covered"])
            require(
                top["target_hits"] <= prefix["target_hits"] and top["covered"] <= prefix["covered"]
            )
            previous = prefix["covered"]
            if pairs == pool:
                require(prefix == candidates and top == old["results"]["rerank"]["top_k"])
            results[key] = {
                "pairs": pairs,
                "ms": number(entry["rerank_ms"]),
                "prefix": prefix,
                "top": top,
            }
        tasks.append(results)
    # Recompute values from rows, including the groups, rather than trusting the aggregate.
    for category in GROUPS:
        recorded = trial["summary"][category]
        group_rows = [
            r
            for r, t in zip(tasks, main["tasks"], strict=True)
            if category == "all" or category == t["category"]
        ]
        origins = [
            entry["rrf"]
            for entry in trial["tasks"]
            if category == "all" or category == entry["category"]
        ]
        for key in ("setup_ms", "search_ms", "encoded_passages", "encoded_queries"):
            close(recorded["rrf"][key], math.fsum(r[key] for r in origins))
        for name in STAGES:
            layers = [stage(r[name], r["encoded_passages"]) for r in origins]
            verify_layer(layers, recorded["rrf"][name])
        require(count(recorded["questions"]) == len(group_rows))
        for key in DEPTHS:
            agg = recorded["depths"][key]
            require(count(agg["pairs"]) == sum(r[key]["pairs"] for r in group_rows))
            close(agg["rerank_ms"], math.fsum(r[key]["ms"] for r in group_rows))
            for part, name in (("prefix", "prefix"), ("top", "top_k")):
                layers = [r[key][part] for r in group_rows]
                verify_layer(layers, agg[name])
    return {"sha256": sha256(raw).hexdigest(), "rows": tasks}


def depth_comparison(
    first: bytes, second: bytes, source: bytes, main: dict[str, Any]
) -> dict[str, Any]:
    # A differently formatted copy, or extra untrusted notes, do not establish a second trial.
    require(first != second)
    trials = [depth_trial(raw, source, main) for raw in (first, second)]
    require(json.loads(first)["runtime"] == json.loads(second)["runtime"])
    require(trials[0]["rows"] != trials[1]["rows"])
    rows = []
    for one, two in zip(trials[0]["rows"], trials[1]["rows"], strict=True):
        results = {}
        for key in DEPTHS:
            a, b = one[key], two[key]
            require(a["top"] == b["top"] and a["prefix"] == b["prefix"])
            results[key] = {**a, "ms": [a["ms"], b["ms"]]}
        rows.append(results)
    return {"hashes": [item["sha256"] for item in trials], "rows": rows}


def write_report(template: Path, slot: str, data: object, output: Path) -> None:
    html = template.read_text(encoding="utf-8")
    require(html.count(slot) == 1)
    payload = json.dumps(data, allow_nan=False, separators=(",", ":")).replace("<", r"\u003c")
    with output.open("x", encoding="utf-8", newline="\n") as stream:
        stream.write(html.replace(slot, payload))


def render(data: dict[str, Any]) -> str:
    template = TEMPLATE.read_text(encoding="utf-8")
    script = template.split("<script>")[1].split("</script>")[0]
    digest = b64encode(sha256(script.encode()).digest()).decode()
    before, marker, after = template.replace("__SCRIPT_HASH__", digest).partition(SLOT)
    require(bool(marker) and SLOT not in after)
    require(before.endswith('<script type="application/json" id="payload">'))
    require(after.startswith("</script>"))
    body = json.dumps(data, allow_nan=False, separators=(",", ":")).translate(
        str.maketrans({"<": r"\u003c", ">": r"\u003e", "&": r"\u0026"})
    )
    return before + body + after


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, default=SOURCE, help="脱敏的 m9 检索记录")
    parser.add_argument(
        "--depth", nargs=2, type=Path, metavar=("FIRST", "REPLAY"), help="附上两轮重排深度实验"
    )
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("--output", type=Path, help="新建单文件 .html 报告")
    action.add_argument(
        "--compare", type=Path, help="核对第二次检索的输入摘要、策略、计数与目标排名"
    )
    args = parser.parse_args(argv)
    if args.depth and not args.output:
        parser.error("两轮深度实验只用于生成对照报告")
    if args.output and args.output.suffix.lower() != ".html":
        parser.error("输出文件应使用 .html 扩展名")
    try:
        if args.compare:
            reference = args.input.read_bytes()
            replay = args.compare.read_bytes()
            same = replay_signature(reference) == replay_signature(replay)
            print(
                json.dumps(
                    {
                        "same_controls_counts_and_target_ranks": same,
                        "same_runtime_versions": json.loads(reference)["runtime"]
                        == json.loads(replay)["runtime"],
                        "same_input_bytes": reference == replay,
                        "reference_sha256": sha256(reference).hexdigest(),
                        "replay_sha256": sha256(replay).hexdigest(),
                        "local_searches_per_record": GROUPS["all"] * len(METHODS),
                    }
                )
            )
            return 0 if same else 1
        raw = args.input.read_bytes()
        data = payload(raw)
        if args.depth:
            data["depth"] = depth_comparison(
                args.depth[0].read_bytes(), args.depth[1].read_bytes(), raw, data
            )
        html = render(data)
        args.output.parent.mkdir(parents=True, exist_ok=True)
        with args.output.open("x", encoding="utf-8", newline="\n") as stream:
            stream.write(html)
    except FileExistsError:
        parser.error("文件已存在，请选择新文件")
    except (OSError, ValueError, TypeError, KeyError, IndexError, OverflowError, RecursionError):
        parser.error("请核对开发集检索记录、模板和输出路径")
    print(json.dumps({"questions": len(data["tasks"]), "source_sha256": data["source_sha256"]}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
