"""Trace passage handoffs for one audited pair-study arm, without calling a provider."""

import argparse
import json
import re
from collections.abc import Sequence
from hashlib import sha256
from pathlib import Path
from typing import Any

from verify_pair import SUMMARY_CASE, audit, event_ids, original_pages, require
from window_replay import LOCATORS

from researchos.contracts import Event
from researchos.retrieval import RetrievalTrace
from researchos.storage import read_rows
from researchos.topic_registry import read_materials


def summarize(
    contexts: Sequence[tuple[str, tuple[str, ...]]],
    published: Sequence[str],
    targets: dict[str, str],
) -> dict[str, Any]:
    """Use context order, not a presumption that every round made a model call."""
    require(len(set(targets.values())) == len(targets), "目标片段重复")
    seen: set[str] = set()
    written: set[str] = set()
    previous: set[str] = set()
    timeline = []

    def describe(keys: set[str]) -> dict[str, Any]:
        return {
            "passages": len(keys),
            **({"targets": [k for k, v in targets.items() if v in keys]} if targets else {}),
        }

    for node, ids in contexts:
        current = set(ids)
        require(node in {"critic", "writer"} and len(current) == len(ids), "上下文重复或阶段无效")
        row: dict[str, Any] = {"node": node, **describe(current)}
        if node == "critic":
            row["removed_since_last_review"] = describe(previous - current)
            previous = current
            seen.update(current)
        else:
            row["from_earlier_reviews_only"] = describe((seen - previous) & current)
            row["never_in_review"] = describe(current - seen)
            written.update(current)
        timeline.append(row)
    require(set(published) <= written, "公开引用未见于任何一次写作输入")
    return {
        "timeline": timeline,
        "reviewed": describe(seen),
        "writer_input": describe(written),
        "reviewed_never_sent_to_writer": describe(seen - written),
        "writer_input_not_cited": describe(written - set(published)),
        "published": describe(set(published)),
    }


def read_targets(raw: bytes, case_digest: str) -> dict[str, tuple[int, int, int]]:
    """Bind user-chosen labels to the exact registration and original page offsets."""

    def unique(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        require(len(dict(pairs)) == len(pairs), "标记或键重复")
        return dict(pairs)

    data = json.loads(raw, object_pairs_hook=unique)
    require(
        isinstance(data, dict)
        and set(data) == {"case_sha256", "locations"}
        and data["case_sha256"] == case_digest
        and isinstance(data["locations"], dict)
        and 1 <= len(data["locations"]) <= 100,
        "定位清单与登记题不一致或为空",
    )
    rows = {}
    for key, value in data["locations"].items():
        require(
            re.fullmatch("[a-z][a-z0-9_]{0,47}", key)
            and isinstance(value, list)
            and len(value) == 3
            and all(type(n) is int for n in value)
            and value[0] in (0, 1)
            and value[1] >= 1
            and value[2] >= 0,
            "目标名称或论文、页码、起点无效",
        )
        rows[key] = (value[0], value[1], value[2])
    require(len(rows) == len(set(rows.values())), "重复的片段位置")
    return rows


def flow(
    case_path: Path,
    arm: str,
    run: Path,
    pdfs: Path,
    summary_targets: bool,
    target_path: Path | None = None,
) -> dict[str, Any]:
    raw = case_path.read_bytes()
    case = json.loads(raw)
    checked = audit(case, arm, run, pdfs)
    targets: dict[str, str] = {}
    locations: dict[str, tuple[int, int, int]] = {}
    require(not (target_path and summary_targets), "定位清单只能指定一份")
    if target_path:
        locations = read_targets(target_path.read_bytes(), sha256(raw).hexdigest())
    if summary_targets:
        original = json.loads(SUMMARY_CASE.read_bytes())
        require(
            case["question"] == original["question"] and case["papers"] == original["papers"],
            "预定义的八个位置仅适用于已登记的摘要题与原始版本",
        )
        locations = LOCATORS
    if locations:
        report, _ = read_materials(run)
        index = original_pages(case, report, pdfs).pdf_index
        if index is None:
            raise ValueError("缺少原始索引")
        for name, (paper, page, start) in locations.items():
            matches = [
                item.evidence_id
                for item in index.passages
                if item.doc.pdf
                and item.doc.pdf.table_index is None
                and item.doc.pdf.paper_id == report.study_papers[paper].library_id
                and item.doc.pdf.page == page
                and item.start == start
            ]
            require(len(matches) == 1, "目标原文无法唯一定位")
            targets[name] = matches[0]
    events = read_rows(run / "events.jsonl", Event)
    contexts = [
        (e.node, event_ids(e.details["evidence_ids"]))
        for e in events
        if e.node in {"critic", "writer"} and e.event_type == "pdf_context_selected"
    ]
    trace = RetrievalTrace.model_validate_json((run / "retrieval.json").read_bytes())
    candidates = {k for step in trace.searches for k in step.candidate_ids}
    returned = {k for step in trace.searches for k in step.returned_ids}
    require(returned <= candidates, "返回集合超出候选")
    return {
        "scope": "post_hoc_passage_tracking" if targets else "passage_tracking",
        "arm": arm,
        "case_sha256": sha256(raw).hexdigest(),
        "report_sha256": checked["report_sha256"],
        "trace_sha256": sha256((run / "retrieval.json").read_bytes()).hexdigest(),
        "events_sha256": sha256((run / "events.jsonl").read_bytes()).hexdigest(),
        "candidates": {
            "passages": len(candidates),
            "targets": [k for k, v in targets.items() if v in candidates],
        },
        "returned": {
            "passages": len(returned),
            "targets": [k for k, v in targets.items() if v in returned],
        },
        **summarize(contexts, trace.published_ids, targets),
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--case", type=Path, required=True)
    parser.add_argument("--arm", required=True)
    parser.add_argument("--run", type=Path, required=True)
    parser.add_argument("--pdfs", type=Path, required=True)
    selection = parser.add_mutually_exclusive_group()
    selection.add_argument("--summary-targets", action="store_true")
    selection.add_argument("--targets", type=Path, help="绑定本次登记的原页位置清单")
    args = parser.parse_args()
    try:
        print(
            json.dumps(
                flow(args.case, args.arm, args.run, args.pdfs, args.summary_targets, args.targets),
                indent=2,
            )
        )
    except (OSError, TypeError, KeyError, ValueError, IndexError, StopIteration):
        parser.error("无法核对登记、原件、运行或目标定位。请检查资料是否完整。")
