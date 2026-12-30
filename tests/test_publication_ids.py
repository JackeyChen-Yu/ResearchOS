"""Publication-only notices must not replace, revive or impersonate reviewed claims."""

import json

import httpx
import pytest
import test_dimension_review as review_fixture
from test_adaptive_study import fixed_draft, query, read_request, review, setup, supported
from test_comparison_workflow import comparison
from test_paper_study import ALPHA, BETA, study
from test_pdf_research import model_contract, pdf
from test_phase2_live import output, settings

from researchos.api.claim_receipts import check_claim_receipts
from researchos.api.views import checked_materials, citation_export
from researchos.contracts import Claim, ReportDraft, Section
from researchos.evidence.report import TABLE_NOTE, cited_claims_digest, discard_invalid
from researchos.persistence.library import Library, LibraryPaper
from researchos.providers.claim_revision import Correction, Corrections, Revision
from researchos.service import execute


def exported(tmp_path, report):
    (path,) = tmp_path.glob("*/report.json")
    assert checked_materials(path.parent)[0] == report
    raw, checked, interactive = citation_export(path.parent, "json", attachment=False)
    assert checked and interactive
    assert json.loads(raw) == report.model_dump(mode="json")
    text, checked, _ = citation_export(path.parent, "md", attachment=True)
    assert checked
    return text.decode()


@pytest.mark.parametrize(
    ("key", "repair"),
    [
        ("pdf-comparison-gap", None),
        ("citation-degradation", "verify_failure"),
        ("study-repair-unavailable", "timeout"),
    ],
)
def test_notices_avoid_all_claim_ids_including_existing_suffixes(
    tmp_path, monkeypatch, key, repair
):
    def writer(ids):
        data = comparison(ids)
        for suffix in ("", "-"):
            data["summary_claims"].append(
                {
                    "claim_id": key + suffix,
                    "kind": "limitation",
                    "text": "Existing" + suffix,
                }
            )
        return data

    monkeypatch.setattr(review_fixture, "comparison", writer)
    report, _, _ = review_fixture._run(tmp_path, repair=repair)
    ids = [c.claim_id for c in report.iter_claims()]
    assert len(ids) == len(set(ids))
    assert {key, key + "-", key + "--"} <= set(ids)
    assert "Existing-" in exported(tmp_path, report)


@pytest.mark.parametrize("repair", ["verify_failure", "negative"])
def test_cited_limitation_survives_and_heading_cannot_repeat_withdrawn_claim(
    tmp_path, monkeypatch, repair
):
    def writer(ids):
        data = comparison(ids)
        data["limitations"][0]["claim_id"] = "citation-degradation"
        data["assignments"]["citation-degradation"] = data["assignments"].pop("small")
        data["sections"][0]["title"] = "Beta uses Accuracy"
        return data

    monkeypatch.setattr(review_fixture, "comparison", writer)
    report, _, events = review_fixture._run(tmp_path, repair=repair)
    assert report.status == "partial"
    assert report.sections[0].title == "研究发现 1"
    assert [claim.claim_id for claim in report.sections[0].claims] == ["Alpha"]
    assert "Beta uses Accuracy" not in report.model_dump_json()
    original = report.comparison.papers[0].cells["limitation"]
    assert original.claim_id == "citation-degradation" and original.text == "Small sample"
    assert original.evidence_ids and original in report.limitations
    assert any(c.claim_id == "citation-degradation-" for c in report.limitations)
    if repair == "verify_failure":
        first = next(e for e in events if e["event_type"] == "citations_checked")
        assert first["details"]["cited_claims_sha256"] == cited_claims_digest(report)
    text = exported(tmp_path, report)
    assert "Beta uses Accuracy" not in text and "## 研究发现 1" in text


def test_filter_changes_only_affected_headings_and_keeps_original_section_order():
    claims = [
        Claim(claim_id=str(i), kind="fact", text=f"Claim {i}", evidence_ids=("ev",))
        for i in range(4)
    ]
    draft = ReportDraft(
        sections=(
            Section(title="Unaffected", claims=(claims[0],)),
            Section(title="Withdrawn", claims=(claims[1],)),
            Section(title="Also withdrawn", claims=(claims[2], claims[3])),
        )
    )
    invalid = {"1": "partial", "2": "未送审"}
    result = discard_invalid(draft, invalid)
    assert [s.title for s in result.sections] == ["Unaffected", "研究发现 2", "研究发现 3"]
    assert not result.sections[1].claims and result.sections[2].claims == (claims[3],)
    assert cited_claims_digest(result) == cited_claims_digest(draft, invalid)
    assert discard_invalid(result, invalid) == result
    assert draft.sections[1].title == "Withdrawn"


def test_targeted_correction_removes_old_heading_and_preserves_other_sections():
    item = Claim(claim_id="x", kind="fact", text="Earlier estimate", evidence_ids=("ev1",))
    kept = Claim(claim_id="y", kind="fact", text="Retained", evidence_ids=("ev2",))
    draft = ReportDraft(
        sections=(
            Section(title="Method", claims=(kept,)),
            Section(title=item.text, claims=(item,)),
        )
    )
    changes = Corrections(edits=(Correction(claim_id="x", text="Supported estimate"),))
    result = Revision(draft, {"x": "Revise estimate"}).apply(changes)
    assert result.sections[0] == draft.sections[0]
    assert result.sections[1].title == "研究发现 2"
    assert result.sections[1].claims == (item.model_copy(update={"text": "Supported estimate"}),)
    assert item.text not in result.model_dump_json() and draft.sections[1].title == item.text


def test_table_notice_uses_exact_available_id_text_and_page_after_collision(tmp_path):
    config, request = setup(tmp_path, model_calls=4)

    def respond(http):
        role, body = read_request(http)
        if role == "planner":
            return output({"queries": [query(["feedback"]), query(["training"], [2])]})
        if role == "critic":
            row = next(r for r in body["evidence"] if "Table 2" in r["text"])
            return output(
                review(
                    body,
                    {
                        "kind": "inspect_page",
                        "reason": "Check table.",
                        "evidence_ids": [row["evidence_id"]],
                    },
                )
            )
        if role == "writer":
            data = fixed_draft(body, incomplete=True)
            data["summary_claims"][0]["claim_id"] = "study-table-check"
            data["assignments"]["study-table-check"] = data["assignments"].pop("alpha")
            data["assignments"]["study-table-check-"] = "limitation"
            return output(data)
        return output(supported(body))

    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        run = execute(request, tmp_path / "runs", settings=config, client=client)
    report = run.report
    note = next(c for c in report.limitations if c.text == TABLE_NOTE)
    assert note.claim_id == "study-table-check-" and note.evidence_ids
    assert all("limitation" not in p.cells for p in report.comparison.papers)
    assert checked_materials(run.directory)[0] == report
    log = (run.directory / "events.jsonl").read_bytes()
    for changed in (
        {"claim_id": "study-table-check--"},
        {"text": TABLE_NOTE + " Additional claim."},
        {"evidence_ids": report.summary_claims[0].evidence_ids},
    ):
        forged = report.model_copy(
            update={
                "limitations": tuple(
                    c.model_copy(update=changed) if c == note else c for c in report.limitations
                )
            }
        )
        with pytest.raises(ValueError, match="核验记录不一致"):
            check_claim_receipts(run.directory, forged, log, require_receipt=True)


@pytest.mark.parametrize(
    ("reason", "expected"),
    [
        ("missing", "缺少通过核验的引用"),
        ("individual", "缺少单篇证据支持的事实"),
        ("dimension", "有已核验事实未归入对比表"),
    ],
)
def test_comparison_feedback_and_report_identify_the_correct_duplicate_title(
    tmp_path, reason, expected
):
    config = settings().model_copy(update={"researchos_data_dir": tmp_path / "data"})
    library = Library(config.researchos_data_dir)
    titles = ("Same", "\u202eSame")
    for title, name, identifier in zip(titles, ("Alpha", "Beta"), (ALPHA, BETA), strict=True):
        paper = library.add(LibraryPaper(title=title, arxiv_id=identifier + "v1"))
        library.put_pdf(pdf(name + " feedback report"), paper_id=paper.id)
    roles = []
    ordinary = model_contract(roles)
    feedback = []

    def respond(http):
        role, body = read_request(http)
        assert "\u202e" not in json.dumps(body, ensure_ascii=False)
        if role != "writer":
            return ordinary(http)
        roles.append(role)
        feedback.extend(body["validation_feedback"])
        ids = {
            ("Alpha", "Beta")[row["paper_index"] - 1]: row["evidence_id"]
            for row in body["evidence"]
        }
        data = comparison(ids)
        del data["assignments"]["Beta"]
        if reason != "dimension":
            section = data["sections"][0]
            section["claims"] = [c for c in section["claims"] if c["claim_id"] != "Beta"]
            if reason == "missing":
                data["summary_claims"] = []
                del data["assignments"]["scope"]
        return output(data)

    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        run = execute(
            study(ALPHA, BETA, procedure_focus=True, max_model_calls=6),
            tmp_path,
            settings=config,
            client=client,
        )
    report = run.report
    assert report.status == "partial" and report.library_titles == titles
    note = next(c for c in report.limitations if c.claim_id == "pdf-comparison-gap")
    label = "论文 2 · 《Same》"
    assert label in note.text and expected in note.text
    text = exported(tmp_path, report)
    assert label in text and "\u202e" not in text and "assignments" not in text
    if reason == "dimension":
        assert not feedback and roles.count("writer") == 1
    else:
        assert feedback and all(label in message for message in feedback)
