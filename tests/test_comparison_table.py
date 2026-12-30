"""Check table projection, archive validation and the explicitly budgeted PDF runner."""

import json
import runpy
from hashlib import sha256
from pathlib import Path

import pytest
from pydantic import ValidationError
from test_pdf_research import pdf
from test_phase2_live import settings

from researchos.contracts import Claim, Report, ReportDraft
from researchos.evidence.ledger import Ledger
from researchos.evidence.report import comparison_table, markdown, references
from researchos.tools.local import Fixture, PDFPage

ROOT = Path(__file__).resolve().parents[1]


def test_public_feedback_locations_survive_rechunking_and_preview_reuse():
    root = ROOT / "examples/phase10"
    measured = json.loads((root / "feedback-locations.json").read_bytes())
    timing = json.loads((root / "preview.json").read_bytes())
    assert measured["paid_requests"] == timing["paid_requests"] == 0
    assert len(measured["historical_citations"]) == 7
    assert all(c["excerpt_verified"] for c in measured["historical_citations"])
    assert not all(c["same_window_today"] for c in measured["historical_citations"])
    for record in measured["searches"]:
        spans = record["verified_spans"]
        assert len(spans) == 5 and {s[0] for s in spans[:2]} == set(measured["pages"])
        for key, page, start, end in spans:
            assert 1 <= page <= measured["pages"][key] and 0 <= start < end
    before, after = (timing["runs"][key] for key in ("before", "after"))
    assert len(before) == len(after) == 4
    for i, (a, b) in enumerate(zip(before, after, strict=True)):
        assert a["mode"] == b["mode"] and a["spans"] == b["spans"]
        assert a["encoded"] == measured["windows"]
        assert b["encoded"] == (0 if i else measured["windows"])
        assert a["queries"] == b["queries"] == 1
        assert min(a["api_ms"], b["api_ms"]) > 0


def projected():
    ledger = Ledger()
    first, other = "a" * 32, "b" * 32
    titles = {first: "Same | title", other: "Same | title"}
    versions = {first: "1" * 64, other: "2" * 64}
    ids = [
        ledger.register(
            "test",
            Fixture(
                id=paper,
                title=titles[paper],
                source_type="paper",
                tags=(),
                text=f"Test page {index}",
                pdf=PDFPage(paper_id=paper, sha256=versions[paper], page=index, total=2),
            ),
        )
        for index, paper in enumerate(titles, 1)
    ]
    rows = [
        Claim(claim_id="a", text="Test | A\n<one>", kind="fact", evidence_ids=(ids[0],)),
        Claim(claim_id="b", text="Test B", kind="fact", evidence_ids=(ids[1],)),
        Claim(claim_id="mix", text="Both", kind="fact", evidence_ids=tuple(ids)),
        Claim(claim_id="proposal", text="Try", kind="proposal", evidence_ids=(ids[0],)),
        Claim(claim_id="unknown", text="Unknown", kind="limitation"),
        Claim(claim_id="compare", text="Different", kind="inference", evidence_ids=tuple(ids)),
    ]
    draft = ReportDraft(
        summary_claims=tuple(rows),
        assignments={
            "a": "method",
            "b": "method",
            "mix": "result",
            "proposal": "dataset",
            "unknown": "limitation",
            "compare": "conditions",
            "ghost": "budget",
        },
    )
    refs = references(draft, ledger)
    return Report(
        title="Test",
        question="Question",
        mode="live",
        stop_reason="evidence_sufficient",
        summary_claims=draft.summary_claims,
        status="completed",
        library_titles=tuple(titles.values()),
        references=refs,
        comparison=comparison_table(draft, refs, titles, versions),
    )


def test_same_title_columns_follow_verified_source_ids_and_escape_markdown():
    report = projected()
    first, other = report.comparison.papers
    assert first.cells == {"method": report.summary_claims[0]}
    assert other.cells == {"method": report.summary_claims[1]}
    assert report.comparison.conditions == report.summary_claims[-1]
    text = markdown(report, 1)
    assert text.count("未单列") == 10
    assert text.count("空缺项仅表示") == 1
    assert r"Test \| A &lt;one&gt; [[1] 第 1 页](#ref-1)" in text
    assert (
        r"| 对比项 | 论文 1 · Same \| title · 原件 11111111 | "
        r"论文 2 · Same \| title · 原件 22222222 |" in text
    )
    assert "assignments" not in report.model_dump()


@pytest.mark.parametrize(
    "change", ["orphan", "foreign", "duplicate", "proposal", "empty", "edited"]
)
def test_other_claims_in_same_cell_have_identical_integrity_requirements(change):
    value = projected().model_dump(mode="json")
    first, second = value["comparison"]["papers"]
    first["additional_claims"] = {"method": [dict(first["cells"]["method"])]}
    if change == "orphan":
        first["cells"].clear()
    if change == "foreign":
        first["additional_claims"]["method"] = [second["cells"].pop("method")]
    if change == "proposal":
        first["additional_claims"]["method"] = [value["summary_claims"][3]]
    if change == "empty":
        first["additional_claims"]["method"].clear()
    if change == "edited":
        first["additional_claims"]["method"][0]["text"] = "Edited"
    with pytest.raises(ValidationError):
        Report.model_validate(value)


def test_published_table_alone_does_not_make_a_successful_comparison():
    structure = runpy.run_path(str(ROOT / "benchmarks/run_pdf_comparison.py"))["structure"]
    report = projected()
    assert structure(report)["structure_complete"]
    assert not structure(None)["structure_complete"]
    assert not structure(report.model_copy(update={"status": "partial"}))["structure_complete"]
    report.comparison.papers[0].cells.clear()
    summary = structure(report)
    assert summary["comparison"] and not summary["structure_complete"]
    assert summary["grounded_cells_per_paper"] == [0, 1] and summary["has_conditions"]
    report.comparison.papers[0].cells["limitation"] = Claim(
        claim_id="l",
        kind="limitation",
        text="Only a limitation",
        evidence_ids=report.summary_claims[0].evidence_ids,
    )
    summary = structure(report)
    assert summary["grounded_cells_per_paper"] == [1, 1]
    assert summary["grounded_facts_per_paper"] == [0, 1]
    assert not summary["structure_complete"]


def test_writer_context_reserves_each_paper_across_six_overlapping_queries(tmp_path):
    from researchos.contracts import Plan, Request, SearchArgs, Task, TaskResult
    from researchos.graph.workflow import Workflow
    from researchos.providers.offline import RuleAdapter
    from researchos.storage import Trace
    from researchos.tools.local import LocalCorpus

    ledger = Ledger()
    papers = tuple(name * 32 for name in "abc")
    docs, evidence, results, tasks = [], [], {}, []
    for i in range(6):
        tid = f"q{i}"
        tasks.append(
            Task(
                id=tid,
                objective=tid,
                acceptance=tid,
                allowed_tools=("search_local",),
                query=SearchArgs(terms=(tid,)),
            )
        )
        queue = []
        for paper in papers:
            doc = Fixture(
                id=f"{tid}-{paper}",
                title=paper,
                source_type="paper",
                tags=(),
                text=f"Evidence {i} from {paper}",
                pdf=PDFPage(paper_id=paper, sha256=paper * 2, page=i + 1, total=6),
            )
            docs.append(doc)
            queue.append(ledger.register(tid, doc))
        evidence.extend(queue)
        results[tid] = TaskResult(task_id=tid, status="completed", evidence_ids=tuple(queue))
    flow = Workflow(
        LocalCorpus(docs), RuleAdapter(), ledger, Trace("context", tmp_path / "events.jsonl")
    )
    chosen = flow.evidence(
        {
            "request": Request(mode="live", library_ids=papers, question="all"),
            "plans": (
                Plan(version=1, tasks=tuple(tasks[:4])),
                Plan(version=2, tasks=tuple(tasks[4:])),
            ),
            "results": results,
            "evidence_ids": tuple(evidence),
        }
    )
    assert len({item.evidence_id for item in chosen}) == 12
    assert {ledger.sources[item.source_id].library_id for item in chosen} == set(papers)
    assert all(key in {item.evidence_id for item in chosen} for key in results["q4"].evidence_ids)


@pytest.mark.parametrize(
    "change",
    [
        "edited",
        "swapped",
        "version",
        "missing",
        "duplicate",
        "reuse",
        "proposal",
        "ref",
        "number",
        "title",
        "inference",
        "range",
    ],
)
def test_archive_cannot_bind_unverified_table_content(change):
    value = projected().model_dump(mode="json")
    first, other = value["comparison"]["papers"]
    if change == "edited":
        first["cells"]["method"]["text"] = "Different"
    if change == "swapped":
        first["cells"], other["cells"] = other["cells"], first["cells"]
    if change == "version":
        first["sha256"] = "0" * 64
    if change == "missing":
        value["references"].pop()
    if change == "duplicate":
        first["library_id"] = other["library_id"]
    if change == "reuse":
        first["cells"]["budget"] = first["cells"]["method"]
    if change == "proposal":
        first["cells"]["dataset"] = value["summary_claims"][3]
    if change == "inference":
        value["comparison"]["conditions"] = value["summary_claims"][2]
    if change == "ref":
        value["references"].append(value["references"][0])
    if change == "number":
        value["references"][1]["number"] = 1
    if change == "title":
        value["references"][0]["source"]["title"] = "Changed"
    if change == "range":
        value["references"][0]["evidence"]["locator"]["end"] += 1
    with pytest.raises(ValidationError):
        Report.model_validate(value)


def test_pdf_budget_checks_exact_files_before_any_model_request(tmp_path, monkeypatch):
    runner = runpy.run_path(str(ROOT / "benchmarks/run_pdf_comparison.py"))
    case_data = json.loads((ROOT / "examples/phase10/feedback.json").read_bytes())
    paths = [tmp_path / "a.pdf", tmp_path / "b.pdf"]
    for index, (path, entry) in enumerate(zip(paths, case_data["papers"], strict=True)):
        path.write_bytes(pdf(f"Testing {index}"))
        entry["sha256"] = sha256(path.read_bytes()).hexdigest()
    case = runner["Case"].model_validate(case_data)
    folder = tmp_path / "runs"

    def unexpected(*args, **kwargs):
        pytest.fail("A budget preview or digest mismatch cannot issue an HTTP request")

    monkeypatch.setattr("httpx.Client.send", unexpected)
    preview = runner["run_case"](case, paths, settings(), folder, paid=False)
    assert preview["prompt_version"] == "pdf-comparison-v2"
    assert preview["context_policy"] == "pdf-rank-then-coverage-v2"
    assert preview["max_model_requests"] == 6 and preview["max_local_searches"] == 4
    assert preview["max_estimated_tokens"] == 120_000 and preview["max_rounds"] == 1
    assert preview["max_external_retrieval_requests"] == preview["max_judge_requests"] == 0
    assert "mock-deepseek" not in json.dumps(preview)
    for method in ("bm25", "embedding", "rrf", "rerank"):
        other = runner["run_case"](case, paths, settings(), folder, paid=False, retrieval=method)
        assert other["retriever"]["mode"] == other["retrieval"] == method
        assert other["max_model_requests"] == preview["max_model_requests"]
    with pytest.raises(ValueError, match="摘要"):
        runner["run_case"](case, paths[::-1], settings(), folder, paid=True)
    assert not folder.exists()
    case_data["papers"][1]["arxiv"] = case_data["papers"][0]["arxiv"] + "v1"
    with pytest.raises(ValidationError):
        runner["Case"].model_validate(case_data)
