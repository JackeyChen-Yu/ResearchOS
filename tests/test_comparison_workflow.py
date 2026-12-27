"""Exercise the PDF graph and its saved reports. Only the chat transport is a test double."""

import json

import httpx
import pytest
from test_pdf_research import model_contract, pdf
from test_phase2_live import output, settings

from researchos.contracts import DIMENSION_LABELS, Report, Request
from researchos.evidence.report import markdown
from researchos.persistence.library import Library
from researchos.service import execute

METRICS = {"Alpha": "F1", "Beta": "Accuracy", "Gamma": "Recall"}
CONDITIONS = "各论文使用的指标不同，不能直接比较结果。"


def claim(key, text, ids, kind="fact"):
    return {"claim_id": key, "kind": kind, "text": text, "evidence_ids": ids}


def comparison(ids):
    # Deliberately reverse the order of papers. Columns must follow the PDF evidence.
    facts = [
        claim(name, f"{name} uses {METRICS[name]}", [key]) for name, key in reversed(ids.items())
    ]
    return {
        "summary_claims": [claim("scope", CONDITIONS, list(ids.values()), "inference")],
        "sections": [{"title": "指标", "claims": facts}],
        "limitations": [claim("small", "Small sample", [ids["Alpha"]], "limitation")],
        "assignments": {
            **dict.fromkeys(ids, "metric"),
            "small": "limitation",
            "scope": "conditions",
        },
    }


def run_pdf(tmp_path, names, writer=None, *, reject=()):
    library = Library(tmp_path / "data")
    papers = []
    for index, name in enumerate(names):
        text = f"{name} feedback uses {METRICS[name]}."
        if name == "Alpha":
            text += " Small sample."
        papers.append(library.put_pdf(pdf(*([""] * index), text), title=name))
    selected = tuple(item.id for item in papers)
    roles = []
    default = model_contract(roles)

    def respond(request):
        system, user = json.loads(request.content)["messages"]
        role = system["content"].split("的 ")[1].split("。")[0]
        if role == "writer":
            assert ('"assignments"' in system["content"]) == (len(names) > 1)
        if role in ("planner", "critic") or writer is None:
            return default(request)
        roles.append(role)
        data = json.loads(user["content"])
        if role == "writer":
            found = {row["title"]: row["evidence_id"] for row in data["evidence"]}
            return output(writer({name: found[name] for name in names}))
        assert role == "verify"
        keys = [item["claim_id"] for item in data["claims"]]
        assert "forged" not in keys and set(reject) <= set(keys)
        return output(
            {
                "items": [
                    {
                        "claim_id": key,
                        "verdict": "contradicted" if key in reject else "supported",
                        "reason": "contract test",
                    }
                    for key in keys
                ]
            }
        )

    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        run = execute(
            Request(
                mode="live", question="Compare metrics", library_ids=selected, max_model_calls=4
            ),
            tmp_path / "runs",
            settings=settings(),
            client=client,
            corpus=library.corpus(selected),
        )
    assert roles == ["planner", "critic", "writer", "verify"]
    report = Report.model_validate_json((run.directory / "report.json").read_bytes())
    assert report == run.report
    manifest = json.loads((run.directory / "manifest.json").read_bytes())
    trace = json.loads((run.directory / "retrieval.json").read_bytes())
    if len(names) > 1:
        assert manifest["context_policy"] == "pdf-rank-then-coverage-v2"
        assert trace["searches"][0]["relevance_ranks"]
    else:
        assert "context_policy" not in manifest
        assert "relevance_ranks" not in trace["searches"][0]
    assert manifest["prompt_version"] == (
        "pdf-comparison-v2" if len(names) > 1 else "phase7-roles-v1"
    )
    return papers, report, (run.directory / "report.md").read_text(encoding="utf-8")


@pytest.mark.parametrize("names", [("Alpha", "Beta"), ("Gamma", "Beta", "Alpha")])
def test_pdf_comparison_keeps_source_version_and_citation_in_each_cell(tmp_path, names):
    papers, report, md = run_pdf(tmp_path, names, comparison)
    table = report.comparison
    assert report.status == "completed" and table is not None
    assert table.conditions == report.summary_claims[0]
    assert table.conditions.text == CONDITIONS and CONDITIONS in md
    refs = {ref.evidence.evidence_id: ref for ref in report.references}
    assert len(refs) == len(papers) and set(table.conditions.evidence_ids) == refs.keys()
    rows = {}
    for line in md.splitlines():
        if line.startswith("|"):
            label, *values = line.strip("|").strip().split(" | ")
            rows[label] = values
    assert rows["对比项"] == list(names)
    conditions = md.split("### 实验条件与可比性", 1)[1].split("\n## ", 1)[0]
    assert CONDITIONS in conditions
    for page, (source, column) in enumerate(zip(papers, table.papers, strict=True), 1):
        assert (column.library_id, column.title, column.sha256) == (
            source.id,
            source.title,
            source.pdf_sha256,
        )
        assert set(column.cells) == (
            {"metric", "limitation"} if source.title == "Alpha" else {"metric"}
        )
        assert column.cells["metric"].text == f"{source.title} uses {METRICS[source.title]}"
        for field, label in DIMENSION_LABELS.items():
            value = rows[label][page - 1]
            if field not in column.cells:
                assert value == "未找到依据"
                continue
            cell = column.cells[field]
            (key,) = cell.evidence_ids
            ref = refs[key]
            assert ref.source.library_id == source.id and ref.source.content_hash == column.sha256
            assert (
                ref.evidence.locator.page == page
                and METRICS[source.title] in ref.evidence.exact_span
            )
            link = f"[[{ref.number}] 第 {page} 页](#ref-{ref.number})"
            assert value == f"{cell.text} {link}" and link in conditions
            assert f'<a id="ref-{ref.number}"></a>' in md and column.sha256 in md


def test_invalid_assignments_do_not_survive_citation_and_semantic_checks(tmp_path):
    def writer(ids):
        draft = comparison(ids)
        draft["sections"][0]["claims"].extend(
            [
                claim("forged", "Invented dataset", ["ev-unknown"]),
                claim("bad", "Unsubstantiated budget", [ids["Beta"]]),
            ]
        )
        draft["assignments"].update(forged="dataset", bad="budget")
        return draft

    _, report, md = run_pdf(tmp_path, ("Alpha", "Beta"), writer, reject=("bad",))
    assert report.status == "partial" and report.dropped_claims == 2
    assert report.comparison.conditions.text == CONDITIONS
    alpha, beta = report.comparison.papers
    assert set(alpha.cells) == {"metric", "limitation"} and set(beta.cells) == {"metric"}
    assert len(report.references) == 2
    for value in ("Invented dataset", "Unsubstantiated budget", "ev-unknown"):
        assert value not in md and value not in report.model_dump_json()


def test_two_paper_inference_cannot_establish_three_paper_conditions(tmp_path):
    def writer(ids):
        draft = comparison(ids)
        draft["summary_claims"][0]["evidence_ids"] = [ids["Alpha"], ids["Beta"]]
        return draft

    _, report, md = run_pdf(tmp_path, ("Alpha", "Beta", "Gamma"), writer)
    assert all("metric" in paper.cells for paper in report.comparison.papers)
    assert report.comparison.conditions is None
    assert "### 实验条件与可比性\n\n未找到依据" in md


def test_single_pdf_keeps_the_original_writer_contract(tmp_path):
    _, report, md = run_pdf(tmp_path, ("Alpha",))
    assert report.status == "completed" and report.comparison is None
    assert "未找到依据" not in md


def test_pre_table_multi_pdf_reports_remain_readable(tmp_path):
    _, report, _ = run_pdf(tmp_path, ("Alpha", "Beta"), comparison)
    old = report.model_dump(exclude={"comparison", "assignments"})
    restored = Report.model_validate(old)
    assert restored.comparison is None
    md = markdown(restored, 1)
    assert "未找到依据" not in md and CONDITIONS in md and "PDF 第 2 页" in md


def test_missing_dimensions_are_not_silently_passed_off_as_complete(tmp_path):
    def writer(ids):
        draft = comparison(ids)
        del draft["assignments"]["Beta"]
        return draft

    _, report, md = run_pdf(tmp_path, ("Alpha", "Beta"), writer)
    assert report.status == "partial"
    assert "《Beta》有已核验事实未归入对比表" in md
    assert "Beta uses Accuracy" in md
    assert report.comparison.papers[1].cells == {}


@pytest.mark.parametrize("tag", [None, "metric", "limitation"])
def test_every_fact_needs_a_dimension_but_can_share_a_cell(tmp_path, tag):
    def writer(ids):
        draft = comparison(ids)
        draft["sections"][0]["claims"].append(
            claim("extra", "Another finding", [ids["Alpha"], ids["Alpha"]])
        )
        if tag:
            draft["assignments"]["extra"] = tag
        return draft

    _, report, md = run_pdf(tmp_path, ("Alpha", "Beta"), writer)
    assert report.status == ("completed" if tag else "partial")
    assert ("《Alpha》有已核验事实未归入对比表" in md) == (tag is None)
    extra = report.sections[0].claims[-1]
    assert len(extra.evidence_ids) == 1 and extra.text in md
    assert report.comparison.papers[0].cells["metric"].claim_id == "Alpha"
    column = report.comparison.papers[0]
    if tag:
        group = column.claims_for(tag)
        # Main sections precede the final limitations, irrespective of tag order.
        expected = ("Alpha", "extra") if tag == "metric" else ("extra", "small")
        assert tuple(item.claim_id for item in group) == expected
        assert column.additional_claims == {tag: group[1:]}
        row = next(
            line for line in md.splitlines() if line.startswith(f"| {DIMENSION_LABELS[tag]} |")
        )
        assert row.count("第 1 页") == 2 and f"<br>{group[1].text}" in row
    else:
        assert "additional_claims" not in column.model_dump()


def test_grouped_facts_keep_separate_verdicts_and_original_order(tmp_path):
    def writer(ids):
        draft = comparison(ids)
        for key in ("one", "excluded", "two"):
            draft["sections"][0]["claims"].append(claim(key, f"{key} | <value>", [ids["Beta"]]))
            draft["assignments"][key] = "metric"
        return draft

    _, report, md = run_pdf(tmp_path, ("Alpha", "Beta", "Gamma"), writer, reject=("excluded",))
    group = report.comparison.papers[1].claims_for("metric")
    assert report.status == "partial" and report.dropped_claims == 1
    assert [item.claim_id for item in group] == ["Beta", "one", "two"]
    assert "excluded" not in md and "&lt;value&gt;" in md
    assert md.count("<br>") == 2
    assert "additional_claims" not in report.comparison.papers[0].model_dump()


def test_joint_inference_and_limitation_cannot_replace_per_paper_fact(tmp_path):
    def no_alpha(ids):
        data = comparison(ids)
        data["sections"][0]["claims"].pop()
        del data["assignments"]["Alpha"]
        return data

    _, report, md = run_pdf(tmp_path, ("Alpha", "Beta"), no_alpha)
    assert report.status == "partial" and report.stop_reason == "model_budget"
    assert "《Alpha》缺少单篇证据支持的事实" in md
    assert set(report.comparison.papers[0].cells) == {"limitation"}
