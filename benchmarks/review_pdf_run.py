"""Check human PDF anchors against one recorded live run. No queries or model calls."""

import argparse
import json
import re
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path

from audit_pdf_launches import audit_launch
from check_pdf_annotations import Annotations, Pages, check, load_pages
from pdf_run_integrity import (
    check_budget,
    check_publication,
    check_searches,
    claim_binding,
    events_for,
    optional,
    recorded_drafts,
)
from pydantic import StrictBool
from run_pdf_comparison import PLAN_SCHEMA, Case, plan_inputs, structure, verify_plan

from researchos.contracts import (
    UNCONFIRMED_BEFORE_WRITING,
    Contract,
    Event,
    Evidence,
    Report,
    Request,
    Snapshot,
    Source,
    TaskResult,
)
from researchos.evaluation.batch import digest_json, read_record
from researchos.evidence.ledger import Ledger
from researchos.persistence.library import page_documents
from researchos.persistence.redact import Redactor
from researchos.retrieval import RetrievalTrace
from researchos.tools.inference import inference_status, recorded_inference
from researchos.tools.local import Fixture, LocalCorpus
from researchos.tools.pdf_index import (
    CONTEXT_POLICY,
    EXTRACTION_VERSION,
    pdf_context_limit,
    select_pdf_ids,
)


@dataclass(frozen=True)
class Span:
    paper: str
    page: int
    start: int
    end: int

    def covered_by(self, pool: set["Span"] | None) -> bool | None:
        if pool is None:
            return None
        # One piece of evidence must include the entire anchor, on the same page.
        return any(
            (self.paper, self.page) == (piece.paper, piece.page)
            and piece.start <= self.start < self.end <= piece.end
            for piece in pool
        )


class Decision(Contract):
    """Separate post-run human decision. A pre-run anchor cannot certify an answer."""

    annotations_sha256: str
    report_sha256: str
    reviewer_id: str
    success: StrictBool


def versions_match(budget: dict[str, object], manifest: dict[str, object]) -> bool:
    keys = ("prompt_version", "context_policy")
    if not any(key in budget for key in keys):
        # Legacy runs recorded only the general live prompt in the manifest.
        return "context_policy" not in manifest and (
            "prompt_version" not in manifest or manifest["prompt_version"] == "phase7-roles-v1"
        )
    # Compare the two archived identities, independent of the installed versions.
    for key in keys:
        value = budget.get(key)
        if not isinstance(value, str) or not value.strip() or manifest.get(key) != value:
            return False
    return True


def audit_plan(
    case: Case,
    request: Request,
    documents: list[Fixture],
    receipt: dict[str, object] | None,
    budget: dict[str, object],
    external: Path | None,
) -> dict[str, object]:
    """Keep internal consistency separate from a comparison with a saved preview."""
    result: dict[str, object] = {
        "plan_status": "legacy",
        "plan_sha256": None,
        "plan_verified_at_run": None,
        "external_plan_matches": None if external is None else False,
    }
    markers = {
        "plan_schema",
        "plan_sha256",
        "plan_verified",
        "pages_sha256",
        "controls_sha256",
        "receipt_sha256",
        "endpoint_sha256",
        "model_sha256",
        "inference",
    }
    if not markers.intersection(budget):
        return result
    result["plan_status"] = "conflict"
    model, endpoint = budget.get("model"), budget.get("endpoint_sha256")
    retriever = budget.get("retriever")
    if (
        not isinstance(model, str)
        or not isinstance(endpoint, str)
        or not re.fullmatch("[0-9a-f]{64}", endpoint)
        or not isinstance(retriever, dict)
        or retriever.get("mode") != request.retrieval
        or type(budget.get("plan_verified")) is not bool
    ):
        return result
    expected = plan_inputs(case, request, documents, Redactor(), model, receipt)
    if budget.get("plan_schema") == "pdf-comparison-plan-v1":
        expected["plan_schema"] = "pdf-comparison-plan-v1"
    # Bind historical versions to their archived values, not today's installation.
    recorded = (
        "prompt_version",
        "temperature",
        "context_policy",
        "context_limit",
        "window",
        "overlap",
        "endpoint_sha256",
        "retriever",
    )
    try:
        expected.update({key: budget[key] for key in recorded})
        if config := recorded_inference(request.retrieval, budget):
            expected["inference"] = config
        expected["plan_sha256"] = digest_json(expected)
        if digest_json({key: budget[key] for key in expected}) != digest_json(expected):
            return result
    except (KeyError, ValueError, RecursionError):
        return result
    result.update(
        plan_status="verified",
        plan_sha256=expected["plan_sha256"],
        plan_verified_at_run=budget["plan_verified"],
    )
    if external is not None:
        try:
            verify_plan(external, expected)
        except ValueError:
            return result
        result["external_plan_matches"] = True
    return result


def indexed[T: Contract](path: Path, cls: type[T], field: str) -> dict[str, T]:
    items: dict[str, T] = {}
    with path.open("rb") as stream:
        for line in stream:
            item = cls.model_validate_json(line)
            key = getattr(item, field)
            if key in items:
                raise ValueError("账本有重复 ID")
            items[key] = item
    return items


def checked_ledger(run: Path) -> Ledger:
    ledger = Ledger()
    ledger.sources = indexed(run / "sources.jsonl", Source, "source_id")
    ledger.snapshots = indexed(run / "snapshots.jsonl", Snapshot, "snapshot_id")
    ledger.evidence = indexed(run / "evidence.jsonl", Evidence, "evidence_id")
    return ledger


def citation_spans(
    report: Report, ledger: Ledger, case: Case, pages: Pages, ids: tuple[str, ...]
) -> set[Span]:
    papers = dict(zip(ids, case.papers, strict=True))
    spans = set()
    for ref in report.references:
        ev, src = ref.evidence, ref.source
        paper = papers.get(src.library_id or "")
        loc = ev.locator
        if (
            not paper
            or src.content_hash != paper.sha256
            or src != ledger.sources.get(ev.source_id)
            or ev != ledger.evidence.get(ev.evidence_id)
            or not ledger.verifies(ev.evidence_id)
            or not loc.page
            or not 1 <= loc.page <= len(pages[paper.arxiv])
            or ledger.snapshots[ev.snapshot_id].text != pages[paper.arxiv][loc.page - 1]
        ):
            continue
        spans.add(Span(paper.arxiv, loc.page, loc.start, loc.end))
    return spans


@dataclass(frozen=True)
class Pools:
    candidates: set[Span]
    returned: dict[str, Span]


def pools(
    trace: RetrievalTrace | None,
    corpus: LocalCorpus,
    names: dict[str, str],
    calls: int | None,
    method: str,
) -> Pools | None:
    if not trace or not corpus.pdf_index:
        return None
    if not trace.complete_ranking or not trace.searches or calls != len(trace.searches):
        return None
    lookup = {}
    for piece in corpus.pdf_index.passages:
        pdf = piece.doc.pdf
        assert pdf is not None
        lookup[piece.evidence_id] = Span(names[pdf.paper_id], pdf.page, piece.start, piece.end)
    candidates: set[Span] = set()
    returned: dict[str, Span] = {}
    for step in trace.searches:
        if (
            step.method != method
            or step.shared
            or len(step.candidate_ids) != len(set(step.candidate_ids))
            or set(step.candidate_ids) - lookup.keys()
            or step.returned_ids != step.candidate_ids[: step.limit]
        ):
            return None
        candidates.update(lookup[key] for key in step.candidate_ids)
        returned.update((key, lookup[key]) for key in step.returned_ids)
    return Pools(candidates, returned)


def writer_spans(
    pool: Pools,
    trace: RetrievalTrace,
    events: tuple[Event, ...],
    papers: int,
    policy: object,
) -> tuple[set[Span] | None, str]:
    """Only the one-round comparison runner is accepted by check_searches."""
    drafts, status = optional(lambda: recorded_drafts(events))
    if drafts is None:
        return None, status
    if not drafts or not trace.drafts:
        return None, "incomplete"
    if drafts != trace.drafts:
        return None, "conflict"
    if drafts[-1].writer_error:
        return None, "writer_failed"
    limit = pdf_context_limit(papers)
    ids = drafts[-1].selected_ids
    if (
        len(set(ids)) != len(ids)
        or not set(ids) <= pool.returned.keys()
        or any(s.attempt != n or s.selected_ids != ids for n, s in enumerate(drafts, 1))
    ):
        return None, "conflict"
    # Future versions can still be checked against their recorded events, without
    # imposing the installed version's rank or context-length policy.
    if policy is None or policy == CONTEXT_POLICY:
        queues = [
            TaskResult(
                task_id=str(s.task),
                status="completed" if s.returned_ids else "empty",
                evidence_ids=s.returned_ids,
                relevance_ranks=s.relevance_ranks,
            )
            for s in trace.searches
        ]
        owners = {key: span.paper for key, span in pool.returned.items()}
        if policy == CONTEXT_POLICY and any(
            q.evidence_ids and not q.relevance_ranks for q in queues
        ):
            return None, "incomplete"
        if ids != select_pdf_ids(owners, queues, limit):
            return None, "conflict"
    return {pool.returned[key] for key in ids}, "verified"


def review(
    case: Case,
    paths: list[Path],
    raw: bytes,
    run: Path,
    decision: Decision | None = None,
    *,
    plan: Path | None = None,
) -> dict[str, object]:
    return _review(case, paths, raw, run, decision, plan)


def audit_run(
    case: Case, paths: list[Path], run: Path, *, plan: Path | None = None
) -> dict[str, object]:
    """Inspect an unlabelled regression archive without making a new request or decision."""
    if case.purpose != "regression":
        raise ValueError("仅回归题允许无标注审计")
    return _review(case, paths, None, run, None, plan)


def _review(
    case: Case,
    paths: list[Path],
    raw: bytes | None,
    run: Path,
    decision: Decision | None,
    plan: Path | None,
) -> dict[str, object]:
    pages = load_pages(case, paths)
    receipt = check(case, pages, raw) if raw is not None else None
    digest = receipt["annotations_sha256"] if receipt else None
    doc = Annotations.model_validate_json(raw) if raw is not None else None
    budget = read_record(run.parent / "budget.json")
    request = Request.model_validate_json((run / "request.json").read_bytes())
    inference = recorded_inference(request.retrieval, budget)
    if inference and "frozen_search" in inference:
        raise ValueError("PDF 预算不能包含冻结段落研究的查询策略")
    ids = request.library_ids
    if (
        not ids
        or len(ids) != len(case.papers)
        or request.mode != "live"
        or request.question != case.question
        or request.retrieval != budget.get("retrieval")
        or sha256(request.model_dump_json().encode()).hexdigest() != budget.get("request_sha256")
        or budget.get("case_sha256") != case.fingerprint()
        or budget.get("requires_annotations") is not (case.purpose == "holdout")
        or budget.get("annotations_sha256") != digest
        or budget.get("extraction_version") != EXTRACTION_VERSION
    ):
        raise ValueError("运行、预算、题目或运行前核验的标注不一致")

    usage, usage_status = optional(lambda: read_record(run / "usage.json"))
    events, events_status = events_for(run)
    counts = check_budget(request, budget, usage or {}, events)
    manifest = optional(lambda: read_record(run / "manifest.json"))[0] or {}
    data, report_status = optional((run / "report.json").read_bytes)
    report = None
    if data is not None:
        report, report_status = optional(lambda: Report.model_validate_json(data))
    if report and (
        report.mode != request.mode
        or report.question != case.question
        or (
            report.comparison
            and [(p.library_id, p.sha256) for p in report.comparison.papers]
            != list(zip(ids, (p.sha256 for p in case.papers), strict=True))
        )
    ):
        raise ValueError("报告与指定题目或 PDF 版本不一致")
    if not manifest.get("finished_at"):
        report = None
        report_status = "incomplete"
    if report and (
        manifest.get("mode") != "live"
        or manifest.get("run_id") != run.name
        or manifest.get("retrieval") != "library_pdf"
        or manifest.get("status") != report.status
        or manifest.get("stop_reason") != report.stop_reason
        or manifest.get("model") != budget.get("model")
        or not versions_match(budget, manifest)
        or not budget.get("retriever")
        or manifest.get("retriever") != budget["retriever"]
        or recorded_inference(request.retrieval, manifest) != inference
    ):
        raise ValueError("清单与运行结果不一致")
    report_hash = sha256(data).hexdigest() if report and data else None
    if decision and (
        not report_hash
        or not decision.reviewer_id.strip()
        or decision.report_sha256 != report_hash
        or decision.annotations_sha256 != digest
    ):
        raise ValueError("人工复核必须绑定本次报告和标注")

    pairs = list(zip(ids, case.papers, strict=True))
    documents = [
        page
        for key, paper in pairs
        for page in page_documents(key, paper.title, paper.sha256, pages[paper.arxiv])
    ]
    binding = audit_plan(case, request, documents, receipt, budget, plan)
    launch = audit_launch(run.parent, budget, plan if binding["external_plan_matches"] else None)
    pinned = "pdf_budget_sha256" in manifest
    file_matches = (
        manifest["pdf_budget_sha256"]
        == sha256((run.parent / "budget.json").read_bytes()).hexdigest()
        if pinned
        else None
    )
    issues = counts["budget_issues"]
    assert isinstance(issues, list)
    if binding["plan_status"] == "conflict" or binding["external_plan_matches"] is False:
        counts["budget_ok"] = False
        issues.append(
            "conflict:plan_sha256"
            if binding["plan_status"] == "conflict"
            else "conflict:external_plan"
        )
    if file_matches is False or (not pinned and "launch_sha256" in budget):
        counts["budget_ok"] = False
        issues.append("conflict:pdf_budget_sha256")
    if launch["launch_status"] == "conflict" or (
        pinned and launch["launch_status"] not in ("verified", "unplanned")
    ):
        counts["budget_ok"] = False
        issues.append("conflict:launch")
    elif (
        launch["launch_status"] == "legacy_unknown"
        and budget.get("plan_schema") == PLAN_SCHEMA
        and budget.get("plan_verified") is True
    ):
        if counts["budget_ok"] is True:
            counts["budget_ok"] = None
        issues.append("unknown:launch")
    pool = None
    selected = None
    context_status = "incomplete"
    citations = None
    aligned = None
    writer_failed = None
    citation_total = None
    retrieval_status = ledger_status = publication_status = "incomplete"
    binding_status = "unavailable"
    if report:
        trace, retrieval_status = optional(
            lambda: RetrievalTrace.model_validate_json((run / "retrieval.json").read_bytes())
        )
        if trace:
            retrieval_status = (
                check_searches(run, trace, events, request) if events else events_status
            )
        writer_failed, publication_status = check_publication(report, trace, events)
        if publication_status in UNCONFIRMED_BEFORE_WRITING:
            context_status = publication_status
        elif not writer_failed:
            binding_status = claim_binding(
                report, events, required=budget.get("plan_schema") == PLAN_SCHEMA
            )
            if publication_status == "verified" and binding_status not in ("legacy", "verified"):
                publication_status = binding_status
        ledger_status = publication_status
        if publication_status in ("verified", "events_unavailable"):
            # An independent trace can still establish the physical references
            # when the whole log is lost, but not their semantic verification.
            citation_total = len(report.references)
            if publication_status == "events_unavailable":
                publication_status = events_status
        corpus = LocalCorpus(documents)
        aligned = (
            budget.get("pages_changed_by_redaction") == 0
            and manifest.get("dataset_hash") == corpus.fingerprint()
        )
        if not aligned:
            retrieval_status = ledger_status = "corpus_mismatch"
        elif retrieval_status == "verified":
            names = {key: p.arxiv for key, p in pairs}
            method = "pdf_bm25" if request.retrieval in ("baseline", "bm25") else request.retrieval
            calls = counts["local_tool_calls"]
            if type(calls) is int:
                pool = pools(trace, corpus, names, calls, method)
                if pool is None:
                    retrieval_status = "conflict"
                elif trace and events and publication_status not in UNCONFIRMED_BEFORE_WRITING:
                    selected, context_status = writer_spans(
                        pool, trace, events, len(ids), manifest.get("context_policy")
                    )
            else:
                retrieval_status = "incomplete"
        if aligned and citation_total is not None:
            ledger, ledger_status = optional(lambda: checked_ledger(run))
            if ledger and any(
                ref.evidence.evidence_id not in ledger.evidence
                or ref.evidence.source_id not in ledger.sources
                or ref.evidence.snapshot_id not in ledger.snapshots
                for ref in report.references
            ):
                ledger_status = "incomplete"
            elif ledger:
                citations = citation_spans(report, ledger, case, pages, ids)
                if len(citations) != citation_total:
                    ledger_status = "conflict"

    targets = {
        Span(a.arxiv, a.page, a.start, a.end)
        for item in ((*doc.facts, *doc.conditions) if doc else ())
        for a in item.evidence
    }

    def coverage(anchors: set[Span]) -> dict[str, int | None]:
        def hits(group: set[Span] | None) -> int | None:
            if group is None:
                return None
            return sum(bool(a.covered_by(group)) for a in anchors)

        return {
            "unique_anchors": len(anchors),
            "candidate_hits": hits(pool.candidates if pool else None),
            "returned_hits": hits(set(pool.returned.values()) if pool else None),
            "selected_hits": hits(selected),
            "cited_hits": hits(citations),
        }

    return {
        "purpose": case.purpose,
        "retrieval": request.retrieval,
        "inference_status": inference_status(request.retrieval, inference),
        "inference": inference,
        "writer_failed": writer_failed,
        "case_sha256": case.fingerprint(),
        "annotations_sha256": digest,
        "report_sha256": report_hash,
        **binding,
        **launch,
        "budget_file_matches": file_matches,
        **structure(report),
        "corpus_matches": aligned,
        "audit_complete": (
            counts["budget_ok"] is True
            and publication_status == "verified"
            and retrieval_status == ledger_status == context_status == "verified"
        ),
        "report_status": report_status,
        "events_status": events_status,
        "usage_status": usage_status,
        "retrieval_status": retrieval_status,
        "context_status": context_status,
        "publication_status": publication_status,
        "claim_binding_status": binding_status,
        "ledger_status": ledger_status,
        "candidate_windows": len(pool.candidates) if pool else None,
        "returned_windows": len(pool.returned) if pool else None,
        "selected_windows": len(selected) if selected is not None else None,
        "coverage": coverage(targets) if doc else None,
        "by_paper": {
            p.arxiv: coverage({a for a in targets if a.paper == p.arxiv}) for p in case.papers
        }
        if doc
        else None,
        "citation_valid": len(citations) if citations is not None else None,
        "citation_total": citation_total,
        "human_success": decision.success if decision else None,
        **counts,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--case", required=True, type=Path)
    parser.add_argument("--pdf", required=True, type=Path, action="append")
    inputs = parser.add_mutually_exclusive_group(required=True)
    inputs.add_argument("--annotations", type=Path)
    inputs.add_argument("--audit-only", action="store_true", help="只读核对无标注的公开回归")
    parser.add_argument("--run", required=True, type=Path)
    parser.add_argument("--plan", type=Path, help="额外核对独立保存的预算计划")
    parser.add_argument("--decision", type=Path)
    args = parser.parse_args(argv)
    if args.audit_only and args.decision:
        parser.error("无标注审计不能记录人工结论")
    try:
        case = Case.model_validate_json(args.case.read_bytes())
        if args.audit_only:
            result = audit_run(case, args.pdf, args.run, plan=args.plan)
        else:
            result = review(
                case,
                args.pdf,
                args.annotations.read_bytes(),
                args.run,
                Decision.model_validate_json(args.decision.read_bytes()) if args.decision else None,
                plan=args.plan,
            )
    except (OSError, ValueError):
        parser.error("无法校验原件、人工标注或本次真实运行记录，请检查版本与文件完整性")
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return int(not result["audit_complete"])


if __name__ == "__main__":
    raise SystemExit(main())
