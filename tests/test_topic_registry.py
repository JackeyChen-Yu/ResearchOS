"""Synthetic publications and graph exports only. No network or model access."""

import pytest

from researchos.contracts import (
    Claim,
    Paper,
    PaperStudy,
    Plan,
    Report,
    ReportDraft,
    Request,
    Review,
    SearchArgs,
    Section,
    StudyPaper,
    Task,
    TaskResult,
)
from researchos.evidence.ledger import Ledger
from researchos.evidence.report import references
from researchos.service import run_offline
from researchos.tools.local import Fixture, LocalCorpus, PDFPage, default_corpus
from researchos.topic_registry import (
    TopicRegistry,
    build_registry,
    read_materials,
    read_registry,
    reading_suggestions,
    select_works,
)


def task(name, intent="explore"):
    return Task(
        id=name,
        objective=name,
        acceptance="Locate evidence.",
        query=SearchArgs(terms=(name,)),
        search_intent=intent,
    )


def result(name, *hits, source_ids=()):
    return TaskResult(
        task_id=name,
        status="completed" if hits else "empty",
        evidence_ids=hits,
        source_ids=source_ids,
    )


def report_for(ledger, *citations):
    draft = ReportDraft(
        summary_claims=(Claim(claim_id="summary", kind="fact", text="A", evidence_ids=citations),),
        sections=(
            Section(
                title="Synthetic comparison",
                claims=(
                    Claim(claim_id="detail", kind="fact", text="B", evidence_ids=citations[:1]),
                ),
            ),
        ),
        limitations=(Claim(claim_id="scope", kind="limitation", text="Unknown"),),
    )
    return Report(
        **draft.model_dump(),
        title="Fixture",
        question="Synthetic question",
        references=references(draft, ledger),
        stop_reason="evidence_sufficient",
        status="completed",
        mode="papers",
        leads=ledger.leads(),
    )


def paper(doi, text, *, version=None):
    return Paper(
        title="Same display name",
        doi=doi,
        arxiv_id="9912.99991" if version else None,
        canonical_url=(
            f"https://arxiv.org/abs/9912.99991{version}" if version else f"https://doi.org/{doi}"
        ),
        provider="search_arxiv" if version else "search_openalex",
        version=version,
        abstract=text,
    )


def test_merged_aliases_retain_every_path_version_and_conflict():
    ledger = Ledger()
    index = ledger.register_paper("first", paper("10.5555/A", "Index"))
    old = ledger.register_paper("first", paper(None, "Old", version="v1"))
    assert index and old
    assert ledger.register_paper("second", paper(None, "Old", version="v1")) == old
    # The two preceding records are first linked by this publication.
    new = ledger.register_paper("second", paper("10.5555/a", "New", version="v2"))
    other = ledger.register_paper("third", paper("10.5555/b", "Opposite"))
    assert new and other
    assert ledger.register_paper("first", paper("10.5555/c", None)) is None
    lead = ledger.leads()[0].source_id
    report = report_for(ledger, new, other)
    plan = Plan(version=1, tasks=(task("first"), task("second", "original")))
    extra = Plan(version=2, gap_id="missing", tasks=(task("third", "counterexample"),))
    results = {
        "third": result("third", other),
        "second": result("second", old, new),
        "first": result(
            "first",
            index,
            old,
            source_ids=(ledger.evidence[index].source_id, ledger.evidence[old].source_id, lead),
        ),
    }
    review = Review(
        task_id="all",
        verdict="conflict",
        summary="Disagreement",
        support_ids=(index, new),
        counter_ids=(other,),
        stop_recommendation=True,
    )
    registry = build_registry(report, ledger, (plan, extra), results, (review,))
    a, b, c = "arxiv:9912.99991", "doi:10.5555/b", "doi:10.5555/c"
    assert set(registry.works) == {a, b, c}
    assert len(registry.works[a].source_ids) == 2
    assert registry.works[a].identifiers == (a, "doi:10.5555/a")
    assert registry.works[a].task_ids == ("first", "second")
    assert registry.works[a].claim_ids == ("summary", "detail")
    assert registry.works[c].task_ids == ("first",)
    assert not registry.works[c].evidence_ids
    assert not registry.works[c].claim_ids
    assert registry.evidence[old].task_ids == ("first", "second")
    assert registry.evidence[old].version == "v1"
    assert registry.evidence[old].version_url == "https://arxiv.org/abs/9912.99991v1"
    assert registry.evidence[index].version_url is None
    assert registry.evidence[old].reference_number is None
    assert registry.evidence[new].version == "v2"
    assert registry.evidence[new].version_url == "https://arxiv.org/abs/9912.99991v2"
    assert registry.evidence[new].reference_number == 1
    assert registry.evidence[new].task_ids == ("second",)
    assert registry.evidence[new].claim_ids == ("summary", "detail")
    assert registry.claims["summary"].work_ids == (a, b)
    assert registry.claims["summary"].task_ids == ("second", "third")
    assert registry.claims["detail"].section == "Synthetic comparison"
    assert not registry.claims["scope"].work_ids
    assert registry.tasks["third"].task.search_intent == "counterexample"
    assert registry.tasks["third"].gap_id == "missing"
    assert registry.reviews[0].support_work_ids == (a,)
    assert registry.reviews[0].counter_work_ids == (b,)
    assert registry.reviews[0].counter_ids == (other,)
    assert select_works(registry, 2) == (a, b)
    assert select_works(registry, pinned=(b,), excluded=(a,)) == (b, c)
    assert select_works(registry, excluded=(a, b, c)) == ()
    for options in ({"limit": 4}, {"pinned": ("unknown",)}, {"pinned": (b,), "excluded": (b,)}):
        with pytest.raises(ValueError):
            select_works(registry, **options)
    assert TopicRegistry.model_validate_json(registry.model_dump_json()) == registry
    picked, direct, lead_only = reading_suggestions(registry, pinned=(a, a))
    assert picked.pinned and picked.work_id == a and picked.material == "abstract"
    assert picked.version_status == "multiple"
    assert picked.identifiers == (a + "v1", a + "v2", "doi:10.5555/a")
    assert picked.identifier is None and not picked.can_prefill
    assert "多个版本" in picked.warning
    assert picked.conflict and direct.conflict and not lead_only.conflict
    assert "冲突" in picked.reason and "2 个检索任务" in picked.reason
    assert "Opposite" not in direct.model_dump_json() and "Disagreement" not in direct.reason
    assert direct.identifier == b and direct.can_prefill and not direct.pinned
    assert lead_only.identifier == c and lead_only.material == "metadata"
    assert "暂无可引用证据" in lead_only.warning
    assert reading_suggestions(registry, 1) == (direct,)
    pool = reading_suggestions(registry, 1, include_remaining=True)
    assert pool[0] == direct and len(pool) == 3
    assert len({item.work_id for item in pool}) == 3
    assert not lead_only.cited
    assert reading_suggestions(registry, 1, excluded=(a, c), include_remaining=True) == (direct,)
    with pytest.raises(ValueError):
        reading_suggestions(registry, 4, include_remaining=True)
    assert reading_suggestions(registry, excluded=(b, a)) == (lead_only,)
    assert not reading_suggestions(registry, excluded=(a, b, c))
    for options in (
        {"limit": True},
        {"limit": 1, "pinned": (a, b)},
        {"pinned": ("unknown",)},
        {"pinned": (a,), "excluded": (a,)},
    ):
        with pytest.raises(ValueError):
            reading_suggestions(registry, **options)


def test_pdf_versions_never_swap_evidence_or_merge_by_title():
    ledger = Ledger()
    keys = []
    for n, version in enumerate(("a", "b", "c"), 1):
        doc = Fixture(
            id=f"doc{n}",
            title="Synthetic paper",
            text=f"Row {n}",
            source_type="paper",
            tags=(),
            pdf=PDFPage(
                paper_id=("1" if n < 3 else "2") * 32,
                sha256=version * 64,
                page=n,
                total=3,
                table_index=1,
            ),
        )
        keys.append(ledger.register("read", doc))
    report = report_for(ledger, keys[1])
    plans = (Plan(version=1, tasks=(task("read"),)),)
    results = {"read": result("read", *keys)}
    registry = build_registry(report, ledger, plans, results)
    assert len(registry.works) == 2
    item = registry.evidence[keys[1]]
    assert item.version == "pdf-page-2-table-1"
    assert item.exact_span == "Row 2"
    assert registry.sources[item.source_id].content_hash == "b" * 64
    assert registry.works[item.work_id].evidence_ids == tuple(keys[:2])
    first, second = reading_suggestions(registry)
    assert first.material == second.material == "full_text"
    assert first.version_status == "multiple" and second.version_status == "unavailable"
    assert not first.can_prefill and not second.can_prefill and not second.identifiers
    assert "Row" not in first.model_dump_json()
    assert registry.evidence[keys[0]].reference_number is None
    ref = report.references[0]
    wrong = ref.model_copy(update={"source": ledger.sources[ledger.evidence[keys[0]].source_id]})
    with pytest.raises(ValueError, match="主张"):
        build_registry(report.model_copy(update={"references": (wrong,)}), ledger, plans, results)
    # An uncited, corrupted version must not be offered to a later reading task.
    saved = ledger.snapshots[ledger.evidence[keys[0]].snapshot_id]
    ledger.snapshots[saved.snapshot_id] = saved.model_copy(update={"text": "Edited"})
    with pytest.raises(ValueError, match="快照"):
        build_registry(report, ledger, plans, results)


def test_missing_links_are_never_inferred_from_a_shared_title_or_plan():
    ledger = Ledger()
    key = ledger.register_paper("one", paper("10.5555/a", "Evidence"))
    assert key
    ledger.register_paper("one", paper("10.5555/b", None))
    report = report_for(ledger, key)
    plans = (Plan(version=1, tasks=(task("one"),)),)
    valid = {"one": result("one", key)}
    registry = build_registry(report, ledger, plans, valid)
    # Older archives did not record which task found the metadata-only lead.
    assert registry.works["doi:10.5555/b"].task_ids == ()
    assert select_works(registry) == ("doi:10.5555/a",)
    archived = reading_suggestions(registry)[1]
    assert archived.can_prefill and archived.material == "metadata"
    assert "未记录发现路径" in archived.reason
    assert not registry.reviews
    for results in (
        {},
        {"one": result("other", key)},
        {"one": result("one")},
        {"one": result("one", "unknown")},
        {"one": result("one", key, key)},
        {"one": result("one", key, source_ids=(ledger.leads()[0].source_id,))},
        {"one": result("one", key, source_ids=("unknown",))},
    ):
        with pytest.raises(ValueError):
            build_registry(report, ledger, plans, results)
    review = Review(
        task_id="one",
        verdict="conflict",
        support_ids=(key,),
        counter_ids=("missing",),
        stop_recommendation=True,
        summary="Fixture",
    )
    with pytest.raises(ValueError, match="审查记录"):
        build_registry(report, ledger, plans, valid, (review,))


def test_real_graph_export_is_read_only_and_does_not_reopen_database(tmp_path, monkeypatch):
    run = run_offline(
        Request(question="甲和乙哪个更好？请检查实验条件是否一致。"),
        LocalCorpus.load(default_corpus()),
        tmp_path,
    )
    monkeypatch.setattr("sqlite3.connect", lambda *args, **kwargs: pytest.fail("Opened database"))
    report, ledger = read_materials(run.directory)
    registry = read_registry(run.directory)
    assert report == run.report
    assert registry.question == report.question
    assert registry.tasks["supplement-1"].plan_version == 2
    assert registry.evidence.keys() == ledger.evidence.keys()
    assert [item.claim_id for item in report.iter_claims()] == list(registry.claims)
    assert registry.reviews
    assert reading_suggestions(registry) == ()  # No fictional papers in the workbench.
    path = run.directory / "evidence.jsonl"
    path.write_bytes(path.read_bytes() * 2)
    with pytest.raises(ValueError, match="重复"):
        read_registry(run.directory)


@pytest.mark.parametrize("has_abstract", [False, True])
def test_prefill_only_a_seen_version_and_do_not_infer_conflicts_from_search_intent(has_abstract):
    ledger = Ledger()
    bare = Paper(
        title="Unversioned",
        canonical_url="https://arxiv.org/abs/9912.99992",
        abstract="Unpublished abstract",
        provider="search_arxiv",
    )
    key = ledger.register_paper("one", bare)
    assert key
    versioned = paper("10.5555/ABC", "Secret" if has_abstract else None, version="v4")
    hit = ledger.register_paper("one", versioned)
    hits = [key] + ([hit] if hit else [])
    registry = build_registry(
        report_for(ledger, key),
        ledger,
        (Plan(version=1, tasks=(task("one", "counterexample"),)),),
        {"one": result("one", *hits, source_ids=tuple(ledger.sources))},
    )
    before = registry.model_dump_json()
    exact, manual = reading_suggestions(registry)
    assert exact.work_id == "arxiv:9912.99991" and exact.title == "Same display name"
    assert exact.identifier == "arxiv:9912.99991v4"
    assert exact.identifiers == (exact.identifier, "doi:10.5555/abc")
    assert exact.material == ("abstract" if has_abstract else "metadata")
    assert exact.version_status == "pinned" and exact.can_prefill and not exact.pinned
    assert PaperStudy(identifiers=(exact.identifier,)).identifiers == (exact.identifier,)
    assert not exact.conflict and not manual.conflict
    assert manual.identifiers == ("arxiv:9912.99992",)
    assert manual.version_status == "unknown" and "版本号" in manual.warning
    assert not manual.can_prefill and manual.identifier is None
    assert "Unpublished abstract" not in manual.model_dump_json()
    assert "Secret" not in exact.model_dump_json()
    assert registry.model_dump_json() == before


def test_local_pdf_uses_verified_study_version_without_reopening_files():
    ledger = Ledger()
    pdf = PDFPage(paper_id="1" * 32, sha256="a" * 64, page=1, total=1)
    doc = Fixture(
        id="p1", title="Paper", source_type="paper", text="Private text", tags=(), pdf=pdf
    )
    key = ledger.register("one", doc)
    study = StudyPaper(
        identifier="arxiv:9912.99991",
        status="local",
        library_id=pdf.paper_id,
        sha256=pdf.sha256,
        version="v2",
    )
    missing = study.model_copy(update={"status": "missing", "version": "v3"})
    registry = build_registry(
        report_for(ledger, key).model_copy(update={"study_papers": (study, missing)}),
        ledger,
        (Plan(version=1, tasks=(task("one"),)),),
        {"one": result("one", key)},
    )
    (entry,) = reading_suggestions(registry)
    assert entry.identifier == "arxiv:9912.99991v2" and entry.material == "full_text"
    assert entry.warning is None
    assert all(
        value not in entry.model_dump_json()
        for value in (pdf.sha256, pdf.paper_id, "Private text", "v3")
    )


def test_handoff_hides_unsafe_metadata_and_accepts_opaque_selection_keys():
    ledger = Ledger()
    unsafe = Paper(
        title=r"C:\Users\alice\private.pdf",
        canonical_url="https://example.org/private?access_token=do-not-copy",
        abstract="private body",
        provider="search_openalex",
    )
    key = ledger.register_paper("one", unsafe)
    assert key
    ledger.register_paper(
        "one",
        Paper(
            title="A public title",
            canonical_url="https://example.org/second",
            doi="10.5555/x?password=never-copy",
            provider="search_openalex",
        ),
    )
    registry = build_registry(
        report_for(ledger, key),
        ledger,
        (Plan(version=1, tasks=(task("one"),)),),
        {"one": result("one", key, source_ids=tuple(ledger.sources))},
    )
    first, second = reading_suggestions(registry)
    for entry in (first, second):
        assert entry.work_id.startswith("source:") and entry.version_status == "unavailable"
        assert entry.identifier is None and not entry.identifiers and not entry.can_prefill
        for token in ("alice", "private", "access_token", "password", "copy", "example.org"):
            assert token not in entry.model_dump_json()
    assert first.title == "题名待核实"
    (selected,) = reading_suggestions(registry, pinned=(second.work_id,), excluded=(first.work_id,))
    assert selected.work_id == second.work_id and selected.pinned
