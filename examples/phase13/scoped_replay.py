"""只读回放冻结的 v15 查询，对照 v15、v16 预选。仅统计事后标记的原文片段。"""

import argparse
import json
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path

from evidence_flow import read_targets
from verify_pair import (
    CONTRAST_CASE,
    Row,
    audit,
    check_operations,
    check_searches,
    original_pages,
    require,
)
from window_replay import LOCATORS

from researchos.contracts import Event, Report, Task, TaskResult
from researchos.evidence.ledger import Ledger
from researchos.retrieval import RetrievalTrace
from researchos.storage import read_rows
from researchos.tools.local import Ranking
from researchos.tools.pdf_index import (
    PDFIndex,
    retain_split_tables,
    select_pdf_evidence,
    study_context_priorities,
)
from researchos.topic_registry import read_materials, read_registry

type Locations = dict[str, tuple[int, int, int]]
type Rows = list[tuple[int, Task, TaskResult]]


@dataclass(frozen=True)
class Binding:
    registration: Path
    receipt: Path
    audit_sha256: str
    inputs_sha256: str
    targets_sha256: str


# The task wording affects selection even if a changed plan produces the same ranking.
# Bind the exact inputs in addition to the public report, original pages and audit.
INPUTS = (
    "plan_versions.json",
    "task_results.json",
    "events.jsonl",
    "retrieval.json",
    "request.json",
)
BINDINGS = {
    "contrast": Binding(
        CONTRAST_CASE,
        CONTRAST_CASE.with_name("contrast-audit.json"),
        "368b9a2b5306ebf5d65c61047f05226828ca4b2d3847542a053a300938ad9ac8",
        "24ecda9fe2f2693b60abf39b9cd6a8651dc8423217939adae71535ce329802b1",
        "6a9635d774979b32e04d83bb8fbc70d88b0757cf28147dc3c2f0e129e24c577f",
    ),
    "summary": Binding(
        CONTRAST_CASE.with_name("v15-case.json"),
        CONTRAST_CASE.with_name("v15-audit.json"),
        "17c103ae9f4d33ad565ffedab691734dfe3f767cf48d21f14bc05a54fd2a774c",
        "9375f9657bff02e0ec5569dd70b59874af5eef0b12a1103f2000c9963a050f79",
        "4bb03797fd5d1b6233302236f6de4553d435509e35eb28e6ba348016ee397174",
    ),
}


def registration(name: str) -> tuple[Row, Row, Locations]:
    binding = BINDINGS[name]
    raw = binding.receipt.read_bytes()
    require(sha256(raw).hexdigest() == binding.audit_sha256, "冻结摘要已改变")
    receipt = json.loads(raw)
    case = binding.registration.read_bytes()
    digest = sha256(case).hexdigest()
    require(receipt["case_sha256"] == digest, "登记与冻结摘要不符")
    if name == "contrast":
        raw = binding.registration.with_name("contrast-targets.json").read_bytes()
        locations = read_targets(raw, digest)
    else:
        raw = json.dumps(LOCATORS, sort_keys=True).encode()
        locations = LOCATORS.copy()
    require(sha256(raw).hexdigest() == binding.targets_sha256, "事后定位清单已改变")
    return json.loads(case), receipt, locations


def verify_inputs(run: Path, binding: Binding) -> None:
    parts = (sha256((run / name).read_bytes()).digest() for name in INPUTS)
    require(sha256(b"".join(parts)).hexdigest() == binding.inputs_sha256, "归档输入不符")


def locate(index: PDFIndex, report: Report, locations: Locations) -> dict[str, str]:
    labels = {}
    for name, (owner, page, start) in locations.items():
        matches = [
            p.evidence_id
            for p in index.passages
            if p.doc.pdf
            and p.doc.pdf.table_index is None
            and p.doc.pdf.paper_id == report.study_papers[owner].library_id
            and p.doc.pdf.page == page
            and p.start == start
        ]
        require(len(matches) == 1, "无法唯一定位")
        labels[name] = matches[0]
    require(len(set(labels.values())) == len(labels), "片段重复")
    return labels


def check_pool(original: Ranking, replayed: Ranking) -> None:
    require(
        replayed.method == original.method == "pdf_bm25"
        and set(replayed.candidate_ids) == set(original.candidate_ids)
        and len(replayed.candidate_ids)
        == len(set(replayed.candidate_ids))
        == len(original.candidate_ids)
        and replayed.limit == original.limit
        and replayed.returned_ids == replayed.candidate_ids[: replayed.limit]
        and len(replayed.returned_ids) == len(original.returned_ids),
        "候选集、检索方法或返回预算不一致",
    )


def preselect(
    ledger: Ledger, rows: Rows, question: str, number: int, scoped: bool
) -> tuple[int, set[str]]:
    # Preserve within-plan task order, giving later gap searches the same precedence as the graph.
    active = [
        (task, result) for n, task, result in sorted(rows, key=lambda r: -r[0]) if n <= number
    ]
    results = [result for _, result in active]
    ids = tuple(dict.fromkeys(key for result in results for key in result.evidence_ids))
    entries = ledger.independent(ids)
    require(len(entries) == len(ids), "已返回的片段未能全部核验")
    preferred = study_context_priorities(
        entries,
        active,
        prefer_requirements=True,
        native_targets=True,
        balanced_targets=True,
        explicit_targets=True,
        combined_targets=True,
        scoped_targets=scoped,
    )
    preferred, limit = retain_split_tables(question, entries, results, preferred, 2)
    selected = select_pdf_evidence(entries, results, limit, preferred=preferred)
    keys = {entry.evidence_id for entry in selected}
    require(keys <= set(ids) and len(keys) == len(selected) <= limit, "预选越界或重复")
    return limit, keys


def compare(
    labels: dict[str, str], original: tuple[int, set[str]], scoped: tuple[int, set[str]]
) -> Row:
    limit = original[0]
    require(
        limit == scoped[0] and len(original[1]) == len(scoped[1]) <= limit,
        "两组预选容量或实际片段数不同",
    )
    require(bool(labels) and len(set(labels.values())) == len(labels), "定位标记为空或重复")
    result: Row = {"limit": limit, "passages": len(original[1])}
    for arm, (_, ids) in (("v15", original), ("v16", scoped)):
        hits = [label for label, key in labels.items() if key in ids]
        result[arm] = {"count": len(hits), "targets": hits}
        if "moco_result_table" in labels:
            # This diagnostic is separate; do not change the ten-location denominator.
            result[arm]["moco_result_either"] = bool(
                {"moco_result_text", "moco_result_table"} & set(hits)
            )
    return result


def replay(name: str, run: Path, pdfs: Path) -> Row:
    binding = BINDINGS[name]
    case, receipt, locations = registration(name)
    verify_inputs(run, binding)
    expected = receipt["runs"]["v15"]
    # audit replays every v15 BM25 ranking (including pre-promotion ranks and full
    # candidate order), checks all archive joins, and reconstructs the ledger.
    require(audit(case, "v15", run, pdfs) == expected, "原始运行与审计摘要不符")
    report, original = read_materials(run)
    index = original_pages(case, report, pdfs).pdf_index
    if index is None:
        raise ValueError("原件索引缺失")
    registry = read_registry(run)
    trace = RetrievalTrace.model_validate_json((run / "retrieval.json").read_bytes())
    events = read_rows(run / "events.jsonl", Event)
    usage = expected["usage"]
    starts = check_operations(events, usage, case["model"])
    queries = check_searches(registry, trace, events, starts, usage["rounds"])
    recorded: Rows = []
    changed: Rows = []
    replayed = Ledger()
    for step in trace.searches:
        tasks = [d for d in registry.tasks.values() if d.plan_version == step.round]
        discovery = tasks[step.task - 1]
        task = discovery.task
        recorded.append((step.round, task, discovery.result))
        search = index.search_ranked(
            queries[task.id],
            paper_ids=task.library_ids,
            study_goal=f"{task.objective} {task.acceptance}" if task.library_ids else "",
            native_targets=True,
            balanced_targets=True,
            explicit_targets=True,
            combined_targets=True,
            scoped_targets=True,
        )
        rank = search.ranking
        check_pool(step, rank)
        ids = tuple(replayed.register_pdf(task.id, hit) for hit in search.hits)
        require(ids == rank.returned_ids, "回放账本不符")
        changed.append(
            (
                step.round,
                task,
                TaskResult(
                    task_id=task.id,
                    status="completed" if ids else "empty",
                    evidence_ids=ids,
                    relevance_ranks=rank.relevance_ranks,
                ),
            )
        )
    labels = locate(index, report, locations)
    rounds = []
    for number in range(1, usage["rounds"] + 1):
        before = preselect(original, recorded, case["question"], number, False)
        after = preselect(replayed, changed, case["question"], number, True)
        rounds.append(
            {
                "round": number,
                "cumulative_queries": sum(n <= number for n, _, _ in recorded),
                **compare(labels, before, after),
            }
        )
    return {
        "scope": "post_hoc_preselection_only",
        "excludes": ["actual_model_input", "answer_quality"],
        "case": name,
        "case_sha256": receipt["case_sha256"],
        "report_sha256": expected["report_sha256"],
        "audit_sha256": binding.audit_sha256,
        "inputs_sha256": binding.inputs_sha256,
        "targets_sha256": binding.targets_sha256,
        "recorded_queries": len(trace.searches),
        "target_count": len(labels),
        "targets": list(labels),
        "rounds": rounds,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--case", choices=tuple(BINDINGS), required=True)
    parser.add_argument(
        "--v15", type=Path, required=True, help="含原始 JSON 和 JSONL 文件的 v15 运行目录"
    )
    parser.add_argument(
        "--pdfs", type=Path, required=True, help="两篇已登记论文的原始 PDF 所在目录"
    )
    args = parser.parse_args()
    try:
        print(json.dumps(replay(args.case, args.v15, args.pdfs), indent=2))
    except (OSError, TypeError, KeyError, ValueError, IndexError, StopIteration):
        parser.error("原始登记、归档、目标定位或预选回放核验失败。")
