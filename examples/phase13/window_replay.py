"""Locate post-hoc target passages in the published v11 run and replay v12 selection only."""

import argparse
import json
from hashlib import sha256
from pathlib import Path
from typing import Any

from verify_pair import (
    SUMMARY_CASE,
    audit,
    check_operations,
    check_searches,
    event_ids,
    original_pages,
    require,
)

from researchos.contracts import Event, Task, TaskResult
from researchos.evidence.ledger import Ledger
from researchos.retrieval import RetrievalTrace
from researchos.storage import read_rows
from researchos.tools.pdf_index import (
    select_pdf_evidence,
    study_context_priorities,
    window_context_limit,
)
from researchos.topic_registry import read_materials, read_registry

# Paper position, PDF page (one based), start in the pinned extracted page.
# These retrospective locators live outside the agent, and are never passed to retrieval.
LOCATORS = {
    "method_a": (0, 1, 286),
    "method_b": (1, 1, 145),
    "header_a": (0, 6, 0),
    "row_a": (0, 6, 781),
    "caption_b": (1, 7, 0),
    "rows_b": (1, 7, 731),
    "decoding_a": (0, 6, 2233),
    "decoding_b": (1, 14, 1546),
}
EXPECTED_AUDIT = "797309559fec544927c63fa16f86c61f9cdee9d6f3588da4a69ca27ce0c14389"


def stage_summary(labels: dict[str, str], stages: dict[str, set[str]]) -> dict[str, list[str]]:
    require(len(labels) == len(set(labels.values())) == len(LOCATORS), "目标片段不完整或重复")
    require(set(labels) == set(LOCATORS), "事后定位标记与登记不符")
    for child, parent in (
        ("returned", "candidates"),
        ("critic", "returned"),
        ("writer", "returned"),
        ("cited", "writer"),
        ("replay_returned", "candidates"),
        ("round1_top8", "replay_returned"),
        ("round1_pool", "replay_returned"),
    ):
        require(stages[child] <= stages[parent], "证据阶段次序不一致")
    return {
        stage: [name for name, key in labels.items() if key in ids] for stage, ids in stages.items()
    }


def replay(run: Path, pdfs: Path) -> dict[str, Any]:
    raw = SUMMARY_CASE.read_bytes()
    case = json.loads(raw)
    published = SUMMARY_CASE.with_name("summarization-audit.json").read_bytes()
    require(sha256(published).hexdigest() == EXPECTED_AUDIT, "冻结的运行摘要已改变")
    receipt = json.loads(published)
    require(
        receipt["case_sha256"] == sha256(raw).hexdigest()
        and audit(case, "v11", run, pdfs) == receipt["runs"]["v11"],
        "不是已登记的 v11 原始运行",
    )
    report, _ = read_materials(run)
    index = original_pages(case, report, pdfs).pdf_index
    if index is None:
        raise ValueError("缺少原始 PDF 索引")
    registry = read_registry(run)
    trace = RetrievalTrace.model_validate_json((run / "retrieval.json").read_bytes())
    events = read_rows(run / "events.jsonl", Event)
    usage = receipt["runs"]["v11"]["usage"]
    starts = check_operations(events, usage, case["model"])
    queries = check_searches(registry, trace, events, starts, usage["rounds"])
    ledger = Ledger()
    rows: list[tuple[Task, TaskResult]] = []
    stages: dict[str, set[str]] = {
        "candidates": set(),
        "returned": set(),
        "critic": set(),
        "writer": set(),
        "cited": {r.evidence.evidence_id for r in report.references},
        "replay_returned": set(),
    }
    for e in events:
        if e.node in ("critic", "writer") and e.event_type == "pdf_context_selected":
            stages[e.node].update(event_ids(e.details["evidence_ids"]))
    for step in trace.searches:
        tasks = [x.task for x in registry.tasks.values() if x.plan_version == step.round]
        task = tasks[step.task - 1]
        search = index.search_ranked(
            queries[task.id],
            paper_ids=task.library_ids,
            study_goal=f"{task.objective} {task.acceptance}",
            native_targets=True,
            balanced_targets=True,
            explicit_targets=True,
        )
        rank = search.ranking
        require(
            set(rank.candidate_ids) == set(step.candidate_ids)
            and rank.limit == step.limit
            and len(rank.returned_ids) == len(step.returned_ids),
            "原始候选集合或返回上限改变",
        )
        stages["candidates"].update(step.candidate_ids)
        stages["returned"].update(step.returned_ids)
        stages["replay_returned"].update(rank.returned_ids)
        if step.round == 1:
            ids = tuple(ledger.register_pdf(task.id, h) for h in search.hits)
            require(ids == rank.returned_ids, "检索账本不一致")
            rows.append(
                (
                    task,
                    TaskResult(
                        task_id=task.id,
                        status="completed" if ids else "empty",
                        evidence_ids=ids,
                        relevance_ranks=rank.relevance_ranks,
                    ),
                )
            )
    entries = ledger.independent(tuple(ledger.evidence))
    priorities = study_context_priorities(
        entries,
        rows,
        prefer_requirements=True,
        native_targets=True,
        balanced_targets=True,
        explicit_targets=True,
    )
    limit = window_context_limit(len(case["papers"]), entries, priorities)
    for stage, n in (("round1_top8", 8), ("round1_pool", limit)):
        selected = select_pdf_evidence(entries, [r for _, r in rows], n, preferred=priorities)
        stages[stage] = {e.evidence_id for e in selected}
    labels = {
        name: p.evidence_id
        for name, (i, page, start) in LOCATORS.items()
        for p in index.passages
        if p.doc.pdf
        and p.doc.pdf.table_index is None
        and p.doc.pdf.paper_id == report.study_papers[i].library_id
        and p.doc.pdf.page == page
        and p.start == start
    }
    return {
        "scope": "post_hoc_selection_only",
        "case_sha256": receipt["case_sha256"],
        "audit_sha256": EXPECTED_AUDIT,
        "recorded_queries": len(trace.searches),
        "round1_pool_limit": limit,
        "targets": LOCATORS,
        "stage_hits": stage_summary(labels, stages),
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--v11", type=Path, required=True)
    parser.add_argument("--pdfs", type=Path, required=True)
    args = parser.parse_args()
    try:
        print(json.dumps(replay(args.v11, args.pdfs), indent=2))
    except (OSError, TypeError, KeyError, IndexError, ValueError, StopIteration):
        parser.error("原始运行、证据或回放一致性检查失败")
