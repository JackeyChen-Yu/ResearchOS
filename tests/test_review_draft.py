"""Local editorial use of synthetic, ledger-bound reports. No model or network calls."""

import json

import pytest

from researchos import review_draft
from researchos.contracts import Claim, Gap, Report, Review, SearchArgs, Section
from researchos.evidence.ledger import Ledger
from researchos.evidence.report import references
from researchos.review_draft import refresh_review
from researchos.storage import write_json, write_jsonl
from researchos.tools.local import Fixture, PDFPage
from researchos.topic_registry import read_materials


def materials(root, *, version="a", question="研究问题", changed_id=False):
    root.mkdir()
    ledger = Ledger()

    def evidence(key, revision):
        return ledger.register(
            "worker",
            Fixture(
                id=key,
                title=f"论文 {key}",
                tags=(),
                text=f"合成证据 {key} <img>",
                source_type="paper",
                pdf=PDFPage(
                    paper_id=key * 32, sha256=revision * 64, page=3, total=4, table_index=2
                ),
            ),
        )

    first = evidence("a", version)
    second = evidence("b", "b")
    a = Claim(
        claim_id="A-new" if changed_id else "A", kind="fact", text="事实甲", evidence_ids=(first,)
    )
    b = Claim(claim_id="B", kind="inference", text="推论乙", evidence_ids=(second,))
    c = Claim(claim_id="C", kind="limitation", text="仍缺材料")
    report = Report(
        title="研究",
        question=question,
        summary_claims=(a,),
        sections=(Section(title="讨论", claims=(b,)),),
        limitations=(c,),
        stop_reason="incomplete_comparison",
        status="partial",
    )
    report = report.model_copy(update={"references": references(report, ledger)})
    write_json(root / "report.json", report.model_dump(mode="json"))
    for name in ("evidence", "sources", "snapshots"):
        write_jsonl(root / f"{name}.jsonl", getattr(ledger, name).values())
    return root


def read(path):
    return path.read_text(encoding="utf-8")


def test_reorder_chapters_and_reuse_only_bound_claim_evidence(tmp_path):
    run = materials(tmp_path / "original")
    root = tmp_path / "draft"
    result = refresh_review(run, root, outline_only=True)
    assert result["status"] == "outline" and result["model_requests"] == 0
    assert not (root / "sections").exists() and not (root / "review.md").exists()
    catalog = json.loads(read(root / "claims.json"))
    assert len(catalog["sources"]) == 2
    assert catalog["claims"][0]["evidence_ids"][0] in catalog["sources"]
    path = root / "outline.json"
    outline = json.loads(read(path))
    summary, discussion, limits = outline["sections"]
    outline["sections"] = [discussion, summary, limits]
    discussion.update(
        title="更新后的讨论",
        question="补齐条件",
        target_words=540,
        depends_on=["summary"],
        claim_ids=["B", "A"],
        pending=["是否同一设置？"],
    )
    write_json(path, outline)
    result = refresh_review(run, root)
    assert result["status"] == "ready" and result["report_status"] == "partial"
    assert json.loads(read(path)) == outline
    chapter = read(root / "sections/part-1.md")
    assert "目标篇幅** 540 字" in chapter and "是否同一设置？" in chapter
    assert "第 3 页" in chapter and "表格序号 2" in chapter and "<img>" not in chapter
    review = read(root / "review.md")
    assert review.index("更新后的讨论") < review.index("结论摘要")
    assert "推论乙 [[1]](#ref-1)" in review
    assert review.count("事实甲 [[2]](#ref-2)") == 2
    assert review.count('id="ref-2"') == 1 and "仍缺材料" in review
    assert refresh_review(run, root)["updated"] == []


def test_local_refresh_follows_dependencies_but_preserves_other_chapters(tmp_path):
    original = materials(tmp_path / "original")
    root = tmp_path / "draft"
    refresh_review(original, root, outline_only=True)
    outline = json.loads(read(root / "outline.json"))
    outline["sections"][2]["depends_on"] = ["summary"]
    write_json(root / "outline.json", outline)
    refresh_review(original, root)
    other = root / "sections/part-1.md"
    before = other.stat().st_mtime_ns
    result = refresh_review(materials(tmp_path / "new", version="c"), root)
    assert set(result["updated"]) == {
        "claims.json",
        "sections/summary.md",
        "sections/limits.md",
        "review.md",
    }
    assert before == other.stat().st_mtime_ns
    assert "c" * 64 in read(root / "review.md")
    # New claim identifiers do not silently replace the old ones.
    result = refresh_review(materials(tmp_path / "rekey", changed_id=True), root)
    assert result["missing"] == ["A"] and result["unassigned"] == ["A-new"]
    assert "当前报告中缺少主张 A" in read(root / "review.md")
    assert "事实甲" not in read(root / "review.md")


@pytest.mark.parametrize("name", ["sections/summary.md", "review.md", "claims.json"])
def test_modified_text_survives_and_requires_explicit_resolution(tmp_path, name):
    run = materials(tmp_path / "input")
    root = tmp_path / "draft"
    refresh_review(run, root)
    changed = root / name
    changed.write_text("我手动写的段落", encoding="utf-8")
    original = read(root / "review.md")
    new = materials(tmp_path / "new", version="f")
    result = refresh_review(new, root)
    assert result["status"] == "needs_review"
    diff = root / result["diffs"][name]
    assert "我手动写的段落" in read(diff) and "f" * 64 in read(diff)
    assert read(changed) == "我手动写的段落"
    assert read(root / "review.md") == original
    assert refresh_review(new, root)["diffs"] == result["diffs"]
    changed.write_bytes(diff.with_suffix(changed.suffix).read_bytes())
    assert refresh_review(new, root)["status"] == "ready"


def test_resume_after_writing_a_chapter_before_checkpoint(tmp_path, monkeypatch):
    run = materials(tmp_path / "original")
    root = tmp_path / "draft"
    write = review_draft.write_text

    def stop(path, body):
        write(path, body)
        if path.name == "summary.md":
            raise InterruptedError

    with monkeypatch.context() as local:
        local.setattr(review_draft, "write_text", stop)
        with pytest.raises(InterruptedError):
            refresh_review(run, root)
    assert not (root / "review.md").exists()
    result = refresh_review(run, root)
    assert result["status"] == "ready"
    assert "sections/summary.md" not in result["updated"]
    assert "sections/part-1.md" in result["updated"]


@pytest.mark.parametrize(
    "change",
    [
        {"id": "../outside"},
        {"id": "part-1"},
        {"depends_on": ["unknown"]},
        {"depends_on": ["summary"]},
        {"claim_ids": ["A", "A"]},
        {"candidate_ids": ["e1", "e1"]},
        {"candidate_ids": [""]},
        {"target_words": True},
        {"evidence_ids": ["invented"]},
    ],
)
def test_invalid_outline_is_rejected_before_writing_chapters(tmp_path, change):
    run = materials(tmp_path / "original")
    root = tmp_path / "draft"
    refresh_review(run, root, outline_only=True)
    outline = json.loads(read(root / "outline.json"))
    outline["sections"][0].update(change)
    write_json(root / "outline.json", outline)
    with pytest.raises(ValueError):
        refresh_review(run, root)
    assert not (root / "sections").exists()


def test_mixed_questions_and_forged_evidence_are_rejected(tmp_path):
    run = materials(tmp_path / "original")
    root = tmp_path / "draft"
    with pytest.raises(ValueError):
        refresh_review(run, run)
    refresh_review(run, root)
    before = read(root / "review.md")
    with pytest.raises(ValueError):
        refresh_review(materials(tmp_path / "other", question="另一问题"), root)
    snapshots = run / "snapshots.jsonl"
    snapshots.write_text(read(snapshots).replace("合成证据", "被篡改"), encoding="utf-8")
    with pytest.raises(ValueError):
        refresh_review(run, root)
    assert read(root / "review.md") == before


def reviewed_materials(run):
    materials(run)
    _, ledger = read_materials(run)
    a, b = ledger.evidence
    for key in ("c", "d"):
        ledger.register(
            "worker",
            Fixture(
                id=key,
                title=f"保留候选 {key}",
                tags=(),
                text=f"未引用的合成片段 {key} <img>",
                source_type="paper",
                pdf=PDFPage(paper_id=key * 32, sha256=key * 64, page=2, total=5),
            ),
        )
    _, _, c, d = ledger.evidence
    for name in ("evidence", "sources", "snapshots"):
        write_jsonl(run / f"{name}.jsonl", getattr(ledger, name).values())
    write_jsonl(
        run / "reviews.jsonl",
        [
            Review(
                task_id="worker",
                verdict="conflict",
                support_ids=(a,),
                counter_ids=(a, c),
                summary="同一证据也有适用限制",
                stop_recommendation=False,
            ),
            Review(
                task_id="worker",
                verdict="conflict",
                support_ids=(c,),
                counter_ids=(d,),
                summary="另一轮",
                stop_recommendation=False,
            ),
        ],
    )
    return a, b, c, d


def test_latest_review_gap_visible_with_fulltext_even_without_related_excerpt(tmp_path):
    run = tmp_path / "archive"
    a, *_ = reviewed_materials(run)
    out = tmp_path / "draft"
    missing = Review(
        task_id="check",
        verdict="insufficient",
        summary="未核实",
        stop_recommendation=True,
        gap=Gap(
            gap_id="gap",
            evidence_type="full_text",
            description="还需核对定义",
            acceptance="请核对原文 <table>",
            suggested_query=SearchArgs(terms=("definition",)),
        ),
    )
    supported = Review(
        task_id="check",
        verdict="supported",
        support_ids=(a,),
        summary="已核实",
        stop_recommendation=True,
    )
    write_jsonl(
        run / "reviews.jsonl", [missing, supported, missing.model_copy(update={"task_id": "other"})]
    )
    result = refresh_review(run, out)
    assert result["checks"]["latest_review_flags"] == [3]
    notes = read(out / "review-checks.md").split("## 正文与引文")[0]
    assert "审查 3" in notes and "未关联章节" in notes
    assert "补证要求" in notes and "<table>" not in notes and "审查 1" not in notes
    assert not refresh_review(run, out)["checks_updated"]
    write_jsonl(run / "reviews.jsonl", [missing, supported])
    refreshed = refresh_review(run, out)
    assert refreshed["checks"]["latest_review_flags"] == [] and not refreshed["updated"]
    assert "还需核对定义" in read(out / "review-checks.md")


def test_section_candidates_do_not_change_published_claims_or_promote_related_reviews(tmp_path):
    run = tmp_path / "archive"
    a, b, c, d = reviewed_materials(run)
    out = tmp_path / "draft"
    initial = refresh_review(run, out)
    data = json.loads(read(out / "review-checks.json"))
    first, second, limits = data["sections"]
    assert first["cited_ids"] == [a] and first["counter_ids"] == [a, c]
    assert first["review_numbers"] == [1] and second["counter_ids"] == []
    assert limits["pending"] and d not in data["excerpts"]
    assert list(initial["checks"]["unlinked_counter_ids"]) == [d]
    assert data["excerpts"][c]["original_reference"] is None
    assert data["excerpts"][c]["locator"]["page"] == 2
    assert data["excerpts"][c]["source_hash"] == "c" * 64
    assert "<img>" in data["excerpts"][c]["exact_span"] and "<img>" not in read(
        out / "review-checks.md"
    )
    catalog = json.loads(read(out / "claims.json"))
    assert set(catalog["available"]) == {a, b, c, d} and set(catalog["sources"]) == {a, b}
    original = read(out / "review.md")
    outline = json.loads(read(out / "outline.json"))
    outline["sections"][1]["candidate_ids"] = [c, "stale"]
    write_json(out / "outline.json", outline)
    result = refresh_review(run, out)
    assert result["checks"]["missing_candidate_ids"] == ["stale"]
    assert not result["updated"] and len(result["checks_updated"]) == 2
    data = json.loads(read(out / "review-checks.json"))
    first, second, _ = data["sections"]
    assert first["counter_ids"] == [a, c] and second["counter_ids"] == [a, c, d]
    assert second["candidate_ids"] == [c] and second["missing_candidate_ids"] == ["stale"]
    assert second["cited_ids"] == [b] and "stale" not in data["excerpts"]
    assert read(out / "review.md") == original and "未引用的合成片段" not in original
    assert not refresh_review(run, out)["checks_updated"]


def test_legacy_outline_without_review_history_has_explicit_gaps(tmp_path):
    run = materials(tmp_path / "run")
    out = tmp_path / "draft"
    refresh_review(run, out, outline_only=True)
    assert json.loads(read(out / "review-checks.json"))["citations"] == []
    assert "没有审查记录" in read(out / "review-checks.md")
    outline = json.loads(read(out / "outline.json"))
    for section in outline["sections"]:
        section.pop("candidate_ids")
    outline["sections"][0]["claim_ids"] = ["retired"]
    write_json(out / "outline.json", outline)
    result = refresh_review(run, out)
    assert result["missing"] == ["retired"] and result["unassigned"] == ["A"]
    assert json.loads(read(out / "outline.json")) == outline
    first = json.loads(read(out / "review-checks.json"))["sections"][0]
    assert first["candidate_ids"] == first["cited_ids"] == []
    assert any("retired" in p for p in first["pending"])


def test_unregistered_counter_is_rejected_before_writing(tmp_path):
    run = materials(tmp_path / "run")
    write_jsonl(
        run / "reviews.jsonl",
        [
            Review(
                task_id="worker",
                verdict="conflict",
                counter_ids=("forged",),
                summary="伪造引用",
                stop_recommendation=False,
            )
        ],
    )
    with pytest.raises(ValueError, match="未登记"):
        refresh_review(run, tmp_path / "draft")
    assert not (tmp_path / "draft").exists()


@pytest.mark.parametrize(
    ("first", "second", "share", "expected"),
    [
        ("在验证集上准确率为 17.5%。", "在验证集上准确率为 17.5%。", False, "duplicate"),
        ("在验证集上准确率为 17.5%。", "在验证集上准确率为 19.5%。", True, "numeric_difference"),
        ("在验证集上准确率为 17.5%。", "在验证集上准确率为 19.5%。", False, None),
        ("在验证集上准确率为 17.5%。", "在测试集上准确率为 19.5%。", True, None),
        ("模型为 FooBar。", "使用 Foobar 的局限。", False, "term_spelling"),
        ("The result", "Check the result", False, None),
        (
            "Example-24 在 Corpus-X 验证集上的单裁剪/10-crop 错误率为"
            "：top-1 17.20%/15%，top-5 6%/4.1%。",
            "Example-24 在 Corpus-X 验证集上单裁剪的 top-1/top-5 错误率为"
            " 15%/4.1%，其 10-crop 结果为 17.2%/6%。",
            True,
            "swapped_conditions",
        ),
    ],
)
def test_cross_section_checks_preserve_context_and_prose(tmp_path, first, second, share, expected):
    run = materials(tmp_path / "run")
    out = tmp_path / "draft"
    report, ledger = read_materials(run)
    a, b, _ = report.iter_claims()
    a = a.model_copy(update={"text": first})
    b = b.model_copy(
        update={"text": second, "evidence_ids": a.evidence_ids if share else b.evidence_ids}
    )
    report = report.model_copy(
        update={"summary_claims": (a,), "sections": (Section(title="实验", claims=(b,)),)}
    )
    report = report.model_copy(update={"references": references(report, ledger)})
    write_json(run / "report.json", report.model_dump(mode="json"))
    refresh_review(run, out)
    flags = json.loads(read(out / "review-checks.json"))["findings"]
    assert [f["kind"] for f in flags] == ([expected] if expected else [])
    if flags:
        assert flags[0]["claim_ids"] == ["A", "B"] and flags[0]["section_ids"] == [
            "summary",
            "part-1",
        ]
    assert a.text in read(out / "review.md") and b.text in read(out / "review.md")


def test_checks_report_actual_dangling_link_and_stale_combined_draft(tmp_path):
    out = tmp_path / "draft"
    refresh_review(materials(tmp_path / "run"), out)
    name = "sections/summary.md"
    hand = read(out / name).replace("#ref-1", "#ref-9")
    (out / name).write_text(hand, encoding="utf8")
    new = materials(tmp_path / "new", version="f")
    result = refresh_review(new, out)
    assert result["checks"]["blocked_compilation"]
    assert result["checks"]["files_to_check"] == [name, "review.md"]
    citations = json.loads(read(out / "review-checks.json"))["citations"]
    assert any("目标" in p for p in citations[0]["problems"])
    assert any("版本" in p for p in citations[-1]["problems"])
    assert read(out / name) == hand and "合稿未同步" in read(out / "review-checks.md")
    (out / name).write_bytes((out / result["diffs"][name]).with_suffix(".md").read_bytes())
    resolved = refresh_review(new, out)
    assert (
        not resolved["checks"]["files_to_check"] and not resolved["checks"]["blocked_compilation"]
    )


@pytest.mark.parametrize("filename", ["review-checks.json", "review-checks.md"])
def test_review_notes_survive_and_receive_a_separate_proposal(tmp_path, filename):
    run = materials(tmp_path / "run")
    out = tmp_path / "draft"
    refresh_review(run, out)
    (out / filename).write_text("作者备注", encoding="utf8")
    result = refresh_review(run, out)
    assert result["status"] == "needs_review" and list(result["diffs"]) == [filename]
    assert read(out / filename) == "作者备注"
    assert (out / result["diffs"][filename]).with_suffix((out / filename).suffix).exists()


def test_interruption_after_checks_json_only_resumes_the_markdown(tmp_path, monkeypatch):
    run = materials(tmp_path / "run")
    out = tmp_path / "draft"
    write = review_draft.write_text

    def stop(path, body):
        write(path, body)
        if path.name == "review-checks.json":
            raise InterruptedError

    with monkeypatch.context() as local:
        local.setattr(review_draft, "write_text", stop)
        with pytest.raises(InterruptedError):
            refresh_review(run, out)
    assert (out / "review.md").exists() and not (out / "review-checks.md").exists()
    result = refresh_review(run, out)
    assert not result["updated"] and not result["diffs"]
    assert result["checks_updated"] == ["review-checks.md"]


def test_new_version_does_not_silently_rebind_an_authors_candidate(tmp_path):
    run = materials(tmp_path / "run")
    out = tmp_path / "draft"
    refresh_review(run, out, outline_only=True)
    chosen = json.loads(read(out / "claims.json"))["claims"][0]["evidence_ids"][0]
    outline = json.loads(read(out / "outline.json"))
    outline["sections"][1]["candidate_ids"] = [chosen]
    write_json(out / "outline.json", outline)
    refresh_review(run, out)
    retained = read(out / "sections/part-1.md")
    result = refresh_review(materials(tmp_path / "v2", version="f"), out)
    checks = json.loads(read(out / "review-checks.json"))
    assert chosen not in checks["excerpts"]
    assert result["checks"]["missing_candidate_ids"] == [chosen]
    assert "part-1" in result["checks"]["pending_sections"]
    assert json.loads(read(out / "outline.json")) == outline
    assert retained == read(out / "sections/part-1.md")
