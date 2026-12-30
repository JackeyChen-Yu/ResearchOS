"""Displayed paper numbers follow the saved PDFs even when citation order is reversed."""

import json

import pytest

from researchos.contracts import Claim, Report, ReportDraft, StudyPaper
from researchos.conversation import CONTEXT_BYTES, build_context, offline_reply
from researchos.evidence.display_labels import display_title, duplicated_titles, strip_bidi
from researchos.evidence.ledger import Ledger
from researchos.evidence.report import comparison_table, markdown, references
from researchos.persistence.library import page_documents

FIRST, SECOND = "a" * 32, "b" * 32
VERSIONS = {FIRST: "facefeed" + "1" * 56, SECOND: "facefeed" + "2" * 56}


def paired(titles=("Twin", "Twin"), *, compared=True, study=False):
    names = dict(zip(VERSIONS, titles, strict=True))
    ledger = Ledger()
    statements = []
    for i, (key, version) in enumerate(VERSIONS.items()):
        (doc,) = page_documents(key, names[key], version, [f"Original excerpt {i}"])
        cite = ledger.register("search", doc)
        assert ledger.verifies(cite)
        statements.append(
            Claim(claim_id=f"c{i}", kind="fact", text=f"Fact {i}", evidence_ids=(cite,))
        )
    draft = ReportDraft(
        summary_claims=tuple(reversed(statements)),
        assignments={claim.claim_id: "method" for claim in statements},
    )
    refs = references(draft, ledger)
    return Report(
        title="Report",
        question="Compare",
        status="completed",
        mode="live",
        stop_reason="evidence_sufficient",
        summary_claims=draft.summary_claims,
        references=refs,
        library_titles=titles,
        comparison=comparison_table(draft, refs, names, VERSIONS) if compared else None,
        study_papers=tuple(
            StudyPaper(
                identifier=f"2401.0000{i}",
                status="local",
                library_id=key,
                sha256=version,
                title=names[key],
            )
            for i, (key, version) in enumerate(VERSIONS.items(), 1)
        )
        if study
        else (),
    )


@pytest.mark.parametrize("compared, study", [(True, False), (True, True), (False, True)])
def test_pdf_label_never_confuses_reference_number_and_paper_index(compared, study):
    report = paired(compared=compared, study=study)
    original = report.model_dump_json()
    text = markdown(report, 1)
    one = "论文 1 · Twin · 原件 facefeed1111"
    two = "论文 2 · Twin · 原件 facefeed2222"
    assert f"**所选 PDF** {one}；{two}" in text
    assert f"### [1] {two}" in text and f"### [2] {one}" in text
    if compared:
        assert f"| 对比项 | {one} | {two} |" in text
        assert "Fact 0 [[2] 第 1 页](#ref-2)" in text
    if study:
        assert f"2401.00002 《{two}》" in text
    assert all(digest in text for digest in VERSIONS.values())
    context = build_context(report, (), "引用 [1] 的原文")
    assert {row["number"]: row["title"] for row in context.excerpts} == {
        1: "论文 2 · Twin · PDF 第 1 页",
        2: "论文 1 · Twin · PDF 第 1 页",
    }
    wire = json.dumps(context.messages, ensure_ascii=False)
    assert "facefeed" not in wire and FIRST not in wire and SECOND not in wire
    assert len(wire.encode()) <= CONTEXT_BYTES
    answer = offline_reply(context)
    assert answer.citations == (1,) and "论文 2 · Twin" in answer.answer
    assert report.model_dump_json() == original


def test_legacy_report_without_order_never_invents_paper_numbers_from_citations():
    report = paired(compared=False)
    text = markdown(report, 0)
    assert "### [1] 来源 B · Twin · 原件 facefeed2222" in text
    assert "### [2] 来源 A · Twin · 原件 facefeed1111" in text
    context = build_context(report, (), "Compare")
    assert {row["title"] for row in context.excerpts} == {
        "来源 A · Twin · PDF 第 1 页",
        "来源 B · Twin · PDF 第 1 页",
    }


@pytest.mark.parametrize(
    "titles",
    [
        ("ＡＰＩ", "api"),
        ("A\tB", " a   b "),
        ("Strasse", "STRAẞE"),
        ("ΣΟΣ", "σοσ"),
        ("A\u202eB", "AB"),
        ("\u202e", "未命名论文"),
        ("Cafe\u0301", "CAFÉ"),
    ],
)
def test_normalized_title_collisions_add_labels_without_changing_originals(titles):
    assert duplicated_titles(titles)
    report = paired(titles)
    original = report.library_titles
    text = markdown(report, 0)
    assert "### [1] 论文 2" in text and "### [2] 论文 1" in text
    assert report.library_titles == original


def test_hostile_title_cannot_reorder_display_or_create_a_markdown_column():
    controls = "\u061c\u200e\u200f" + "".join(
        map(chr, [*range(0x202A, 0x202F), *range(0x2066, 0x2070)])
    )
    title = "Twin | <em> [paper_index=1]\n# title"
    assert strip_bidi(controls + title) == title
    assert display_title(controls) == "未命名论文"
    assert display_title(controls + title) == title.replace("\n", " ")
    report = paired((title, controls + title))
    text = markdown(report, 1)
    assert all(control not in text for control in controls)
    assert r"### [1] 论文 2 · Twin \| &lt;em&gt; \[paper\_index=1\] \# title" in text
    assert report.references[0].source.title == controls + title
    context = build_context(report, (), "Compare")
    assert all(strip_bidi(row["title"]) == row["title"] for row in context.excerpts)
    assert all("\n" not in row["title"] for row in context.excerpts)


def test_unique_titles_keep_ordinary_rendering_unless_clipping_would_hide_the_difference():
    ordinary = paired(("Alpha", "Beta"))
    assert "| 对比项 | Alpha | Beta |" in markdown(ordinary, 1)
    assert not duplicated_titles(ordinary.library_titles)
    assert {e["title"] for e in build_context(ordinary, (), "Compare").excerpts} == {
        "Alpha · PDF 第 1 页",
        "Beta · PDF 第 1 页",
    }
    long = paired(("A" * 180 + " first", "A" * 180 + " second"))
    assert not duplicated_titles(long.library_titles)
    assert {e["title"][:4] for e in build_context(long, (), "Compare").excerpts} == {
        "论文 1",
        "论文 2",
    }
