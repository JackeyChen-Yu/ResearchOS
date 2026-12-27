"""Read-only reconstruction of one public ReAct/Reflexion run. Never invokes a model."""

import argparse
import json
import sqlite3
import sys
from contextlib import closing
from hashlib import sha256
from pathlib import Path

from researchos.contracts import (
    ComparisonTable,
    Plan,
    Report,
    ReportDraft,
    Request,
    SearchArgs,
    TaskResult,
)
from researchos.evidence.ledger import Ledger
from researchos.evidence.report import comparison_table, invalid_claims, references
from researchos.persistence.library import page_documents
from researchos.providers.papers import SemanticReview
from researchos.retrieval import RetrievalTrace
from researchos.tools.local import LocalCorpus
from researchos.tools.pdf_index import CONTEXT_POLICY, select_pdf_evidence

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1] / "benchmarks"))
from check_pdf_annotations import load_pages  # noqa: E402
from pdf_run_integrity import events_for  # noqa: E402
from review_pdf_run import audit_run  # noqa: E402
from run_pdf_comparison import Case  # noqa: E402

REPORT = "c74c75fb88f74862723a3f6c187aada6791c2dc096e0a3383173a527e1b48809"
WRITERS = (
    "a3e46a8c7aae0e2b440d859c4f6bec253ac8a96009d839ecf9e54ad376424174",
    "da010880a07616b6b8fe0f36f2ccd84f9adebad6c072d63220113e750db13106",
)
ROLES = ("planner", "critic", "writer", "verify", "writer", "verify")


def require(ok, field):
    if not ok:
        raise ValueError(f"与指定公开回归档案不一致：{field}")


def operations(run):
    uri = (run / "run.sqlite3").resolve().as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True)) as con:
        con.execute("PRAGMA query_only = ON")
        records = con.execute(
            "SELECT key,status,input_tokens,output_tokens,payload FROM operations "
            "WHERE category='model' ORDER BY rowid"
        ).fetchall()
    events, status = events_for(run)
    require(status == "verified", "events")
    calls = [e for e in events if e.event_type == "model_finished"]
    checked = [e for e in events if e.event_type == "citations_checked"]
    require(
        len(checked) == 2
        and all(not e.details["invalid"] and e.details.get("comparison_issue") for e in checked),
        "comparison_issue",
    )
    output, costs = [], []
    for role, event, record in zip(ROLES, calls, records, strict=True):
        key, state, sent, received, payload = record
        require(
            state == "done"
            and key.split(":")[2] == event.node == role
            and event.usage["input_tokens"] == sent
            and event.usage["output_tokens"] == received,
            "model operation",
        )
        costs.append(
            dict(
                role=role, input_tokens=sent, output_tokens=received, duration_ms=event.duration_ms
            )
        )
        output.append(json.loads(json.loads(payload)["message"]["content"]))
    return output, costs


def project(draft, ledger, index):
    require(not invalid_claims(draft, ledger), "claim citations")
    refs = references(draft, ledger)
    owners = ComparisonTable.owners(refs, index.versions)
    facts = {
        claim.claim_id
        for claim in draft.iter_claims()
        if claim.kind == "fact" and len({owners[k] for k in claim.evidence_ids}) == 1
    }
    table = comparison_table(draft, refs, index.titles, index.versions)
    first = {c.claim_id for p in table.papers for c in p.cells.values() if c.kind == "fact"}
    grouped = {
        c.claim_id
        for p in table.papers
        for field in p.cells
        for c in p.claims_for(field)
        if c.kind == "fact"
    }
    require(facts == grouped, "grouped facts")
    return table, {
        "single_paper_facts": len(facts),
        "first_claim_only": len(first),
        "grouped": len(grouped),
        "recovered_claim_ids": sorted(grouped - first),
        "has_conditions": bool(table.conditions),
    }


def projections(run, output, report, ledger, index, trace):
    reviews = (run / "semantic_reviews.jsonl").read_bytes().splitlines()
    results = []
    for i, (raw, digest, step) in enumerate(zip(reviews, WRITERS, trace.drafts, strict=True)):
        content = output[2 + i * 2]
        fingerprint = sha256(json.dumps(content, sort_keys=True, ensure_ascii=False).encode())
        require(fingerprint.hexdigest() == digest, "writer digest")
        draft = ReportDraft.model_validate(content)
        review = SemanticReview.model_validate_json(raw)
        require(review == SemanticReview.model_validate(output[3 + i * 2]), "review")
        require(
            [c.claim_id for c in draft.iter_claims()] == [v.claim_id for v in review.items]
            and all(v.verdict == "supported" for v in review.items),
            "verdicts",
        )
        cited = {k for c in draft.iter_claims() for k in c.evidence_ids}
        require(cited == set(step.cited_ids) <= set(step.selected_ids), "writer input")
        table, row = project(draft, ledger, index)
        if i == 1:
            published = [c for c in report.iter_claims() if c.claim_id != "pdf-comparison-gap"]
            require(published == list(draft.iter_claims()), "published claims")
            require(
                all(
                    old.cells == new.cells
                    for old, new in zip(report.comparison.papers, table.papers, strict=True)
                )
                and report.comparison.conditions == table.conditions,
                "published cells",
            )
        results.append(
            {
                "attempt": step.attempt,
                "cited": len(cited),
                "model_supported": len(review.items),
                **row,
            }
        )
    return results


def rebuild(corpus, trace, plan):
    ledger, queues, searches = Ledger(), [], []
    for task, step in zip(plan.tasks, trace.searches, strict=True):
        result = corpus.search_ranked(task.query)
        rank = result.ranking
        ids = tuple(ledger.register_pdf(task.id, hit) for hit in result.hits)
        require(
            step.method == rank.method == "pdf_bm25"
            and rank.candidate_ids == step.candidate_ids
            and rank.returned_ids == step.returned_ids == step.merged_ids == ids
            and step.limit == rank.limit == 5
            and not step.relevance_ranks,
            "search order",
        )
        queues.append(
            TaskResult(
                task_id=task.id,
                status="completed",
                evidence_ids=ids,
                relevance_ranks=rank.relevance_ranks,
            )
        )
        searches.append(
            {
                "task": step.task,
                "candidates": len(rank.candidate_ids),
                "ranks_before_promotion": list(rank.relevance_ranks),
            }
        )
    entries = ledger.independent(tuple(ledger.evidence))
    legacy = [q.model_copy(update={"relevance_ranks": ()}) for q in queues]
    before = tuple(e.evidence_id for e in select_pdf_evidence(entries, legacy, 8))
    after = tuple(e.evidence_id for e in select_pdf_evidence(entries, queues, 8))
    require(
        len(trace.drafts) == 2 and all(d.selected_ids == before for d in trace.drafts),
        "original selection",
    )
    return ledger, searches, before, after


def inspect_run(run, paths):
    case = Case.model_validate_json((HERE / "feedback.json").read_bytes())
    require(sha256((run / "report.json").read_bytes()).hexdigest() == REPORT, "report digest")
    audit = audit_run(case, paths, run)
    require(
        audit["audit_complete"]
        and audit["citation_valid"] == audit["citation_total"]
        and audit["report_sha256"] == REPORT
        and audit["status"] == "partial"
        and audit["model_calls"] == len(ROLES),
        "integrity",
    )
    report = Report.model_validate_json((run / "report.json").read_bytes())
    request = Request.model_validate_json((run / "request.json").read_bytes())
    pages = load_pages(case, paths)
    pairs = dict(zip(request.library_ids, case.papers, strict=True))
    corpus = LocalCorpus(
        [
            page
            for key, p in pairs.items()
            for page in page_documents(key, p.title, p.sha256, pages[p.arxiv])
        ]
    )
    manifest = json.loads((run / "manifest.json").read_bytes())
    require(
        manifest["dataset_hash"] == corpus.fingerprint()
        and manifest["prompt_version"] == "phase7-roles-v1"
        and manifest["model"] == "deepseek-flash",
        "manifest",
    )
    trace = RetrievalTrace.model_validate_json((run / "retrieval.json").read_bytes())
    (plan,) = [
        Plan.model_validate(p) for p in json.loads((run / "plan_versions.json").read_bytes())
    ]
    queries = json.loads((HERE / "context-queries.json").read_bytes())
    require(
        [SearchArgs.model_validate(q) for q in queries] == [t.query for t in plan.tasks],
        "public planner queries",
    )
    ledger, searches, before, after = rebuild(corpus, trace, plan)
    output, calls = operations(run)
    rows = projections(run, output, report, ledger, corpus.pdf_index, trace)

    def span(key):
        evidence = ledger.evidence[key]
        loc = evidence.locator
        paper = pairs[ledger.sources[evidence.source_id].library_id]
        return [paper.arxiv, loc.page, loc.start, loc.end]

    return {
        "case": case.id,
        "live": {
            **audit,
            "model": manifest["model"],
            "prompt_version": manifest["prompt_version"],
            "calls": calls,
            "citation_spans": [span(k) for k in trace.published_ids],
        },
        "local_check": {
            "new_model_requests": 0,
            "generation_repeated": False,
            "context_policy": CONTEXT_POLICY,
            "candidate_order_reproduced": True,
            "searches": searches,
            "original_writer_spans": [span(k) for k in before],
            "reselected_spans": [span(k) for k in after],
            "same_draft_projections": rows,
        },
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run", type=Path, required=True)
    parser.add_argument("--pdf", type=Path, action="append", required=True)
    parser.add_argument("--output", type=Path, help="只允许新建文件")
    args = parser.parse_args()
    result = inspect_run(args.run, args.pdf)
    data = json.dumps(result, indent=2, ensure_ascii=False)
    if args.output:
        with args.output.open("x", encoding="utf-8", newline="\n") as out:
            print(data, file=out)
    else:
        require(
            result == json.loads((HERE / "feedback-regression.json").read_bytes()), "public record"
        )
        print("已核对原报告、请求预算、检索次序、引文区间及两版草稿。新增模型请求 0 次。")


if __name__ == "__main__":
    main()
