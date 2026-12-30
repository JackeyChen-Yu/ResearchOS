import json
from hashlib import sha256
from pathlib import Path

import pytest
from test_topic_registry import paper, report_for, result, task

from researchos.cli import main
from researchos.contracts import Claim, Plan, Review
from researchos.evidence.ledger import Ledger
from researchos.evidence.report import references
from researchos.providers.topic import _original_prefix
from researchos.topic_coverage import ExpectedWork, ReadingList, coverage, coverage_from_run
from researchos.topic_registry import build_registry, select_works


def study():
    book = Ledger()
    a = book.register_paper("a", paper("10.5555/a", "First", version="v1"))
    b = book.register_paper("b", paper("10.5555/b", "Second"))
    c = book.register_paper("c", paper("10.5555/c", "Third"))
    assert a and b and c
    plan = Plan(version=1, tasks=(task("a"), task("b", "original"), task("c", "counterexample")))
    results = {"a": result("a", a), "b": result("b", b), "c": result("c", b, c)}
    report = report_for(book, a)
    report = report.model_copy(
        update={
            "limitations": (
                Claim(kind="limitation", claim_id="scope", text="Unknown", evidence_ids=(c,)),
            )
        }
    )
    report = report.model_copy(update={"references": references(report, book)})
    review = Review(
        task_id="all",
        verdict="conflict",
        support_ids=(a,),
        counter_ids=(c,),
        stop_recommendation=True,
        summary="Review.",
    )
    return build_registry(report, book, (plan,), results, (review,))


def check(*ids):
    return ReadingList(
        question_sha256=sha256(b"Synthetic question").hexdigest(),
        purpose="diagnostic",
        works=tuple(
            ExpectedWork(identifier=key, tier="core", dispute=i == 1) for i, key in enumerate(ids)
        ),
    )


def test_separate_work_level_coverage_and_unchanged_selection():
    reg = study()
    data = coverage(reg, check("10.5555/A", "10.5555/c", "10.5555/missing"), 1)
    assert data["counts"]["core"] == dict(
        expected=3,
        candidate=2,
        has_abstract=2,
        full_text_evidence=0,
        shortlist=0,
        evidence_shortlist=1,
        rank_baseline=1,
        cited=2,
        fact_or_inference=1,
        limitations_only=1,
        critic_counter=1,
    )
    assert data["counts"]["disputes"]["critic_counter"] == 1
    assert data["counts"]["additional"]["expected"] == 0
    assert data["outside_list"] == ["doi:10.5555/b"]
    assert data["works"][0]["versions"] == ["v1"]
    assert data["works"][-1]["work_id"] is None
    changed = coverage(reg, check("10.5555/b"), 1)
    assert data["shortlist"] == changed["shortlist"] == ["doi:10.5555/b"]
    assert data["rank_baseline"] == changed["rank_baseline"] == ["arxiv:9912.99991"]
    assert "First" not in json.dumps(data)
    assert changed["evidence_shortlist"] == data["evidence_shortlist"]


def test_evidence_selection_obeys_pins_exclusions_and_keeps_counterevidence():
    registry = study()
    a, b, c = "arxiv:9912.99991", "doi:10.5555/b", "doi:10.5555/c"
    assert set(select_works(registry, 2, strategy="evidence")) == {a, c}
    assert registry.works[b].task_ids == ("b", "c")
    assert b == select_works(registry, 1)[0]
    assert select_works(registry, 2, strategy="evidence", pinned=(b,), excluded=(c,)) == (b, a)
    with pytest.raises(ValueError):
        select_works(registry, 2, strategy="evidence", pinned=(c,), excluded=(c,))
    with pytest.raises(ValueError):
        select_works(registry, 3, strategy="bad")


def test_single_top_hit_beats_repeated_lower_ranks_for_same_roles():
    reg = study()
    a, b, c = "arxiv:9912.99991", "doi:10.5555/b", "doi:10.5555/c"
    # Equalize roles and vary only discovery ranks in this selection test.
    works = {k: v.model_copy(update={"claim_ids": ()}) for k, v in reg.works.items()}
    tasks = {
        "a": reg.tasks["a"].model_copy(update={"work_ids": (a, b)}),
        "c": reg.tasks["c"].model_copy(update={"work_ids": (c, b)}),
    }
    tied = reg.model_copy(update={"works": works, "reviews": (), "tasks": tasks})
    works[b] = works[b].model_copy(update={"task_ids": ("a", "c")})
    assert select_works(tied, 1) == (b,)
    assert set(select_works(tied, 2, strategy="evidence")) == {a, c}


@pytest.mark.parametrize(
    "ids",
    [("10.5555/a", "9912.99991"), ("9912.99991v2",), ("10.5555/x", "doi:10.5555/X"), ("bad",)],
)
def test_reject_double_counted_or_ambiguous_works(ids):
    with pytest.raises(ValueError):
        coverage(study(), check(*ids))


def test_reference_binding_cli_and_inert_input(tmp_path, monkeypatch, capsys):
    reg = study()
    monkeypatch.setattr("researchos.topic_coverage.read_registry", lambda _: reg)
    path = tmp_path / "list.json"
    data = check("10.5555/a").model_dump(mode="json")
    path.write_text(json.dumps(data))
    assert main(["topic-coverage", "--reference", str(path), "--run-dir", str(tmp_path)]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["model_requests"] == out["external_requests"] == 0
    assert out["reference_sha256"] == sha256(path.read_bytes()).hexdigest()
    assert "Synthetic question" not in str(out)
    for raw in [
        json.dumps(data | {"question_sha256": "1" * 64}),
        json.dumps(data | {"other": "PRIVATE"}),
        json.dumps(data).replace("false", '"false"'),
        '{"works":[],"works":[]}',
        "x" * 262145,
    ]:
        path.write_text(raw)
        with pytest.raises(ValueError) as exc:
            coverage_from_run(tmp_path, path, 2)
        assert "PRIVATE" not in str(exc.value)


def test_diagnostic_list_is_post_hoc_and_work_level():
    path = Path(__file__).parents[1] / "examples/phase14/rag-diagnostic.json"
    items = ReadingList.model_validate_json(path.read_bytes())
    assert items.purpose == "diagnostic" and len(items.works) == 5
    assert sum(i.dispute for i in items.works) == 1


@pytest.mark.parametrize(
    ("suffix", "expected"),
    [("faithfulness", True), ("bert", False), ("validation bert", False), ("accuracy", True)],
)
def test_avoid_another_evaluation_query_during_original_search(suffix, expected):
    from researchos.providers.topic import TopicGap, topic_query

    terms = "method for synthesis"
    tasks = tuple(
        task(k, k).model_copy(update={"query": topic_query(terms + " " + w)})
        for k, w in [
            ("explore", "effective"),
            ("original", "design"),
            ("counterexample", "failure"),
        ]
    )
    plan = Plan(version=1, tasks=tasks)
    results = {t.id: result(t.id, "a") for t in tasks}
    gap = TopicGap(
        gap_id="g",
        evidence_type="original",
        description="Need original.",
        acceptance="Method",
        suggested_query=topic_query(terms + " " + suffix),
    )
    query = _original_prefix("寻找原作", gap, [plan], results)
    assert (query == topic_query(terms)) is expected
    assert not _original_prefix("只查原作", gap, [plan], results)
    assert not _original_prefix(
        "寻找原作", gap, [plan], results | {"counterexample": result("counterexample")}
    )


@pytest.mark.parametrize(
    "question,sort,title",
    [
        ("寻找原作", "relevance", True),
        ("只检索指定关键词，寻找原作", "relevance", False),
        ("寻找原作", "recent", False),
        ("寻找实验结果", "relevance", False),
    ],
)
@pytest.mark.parametrize("preferred", ["search_arxiv", "search_openalex"])
def test_title_lookup_is_explicit_scoped_and_reproducible(question, sort, title, preferred):
    from test_topic_plan import query, topic

    from researchos.providers.topic import TopicAdapter, TopicPlan
    from researchos.tools.papers import query_parameters

    class Chat:
        def structured(self, *args):
            return TopicPlan(
                searches=[
                    query("explore", "memory agents facts"),
                    query("original", "memory agents original method"),
                    query("counterexample", "memory failures"),
                ]
            )

    request = topic(question=question, paper_sources=["search_arxiv"], paper_sort=sort)
    adapter = TopicAdapter(Chat(), {}, (), request, preferred)
    tasks = adapter.plan(question)
    actions = [adapter.choose(t, []) for t in tasks]
    assert [a.args.title_only for a in actions] == [False, title, False]
    for row, t in zip(actions, tasks, strict=True):
        assert row.args.query == " ".join(t.query.terms)
        assert row.args.date_range == request.publication_dates
        assert ("title_only" in row.args.model_dump()) == row.args.title_only
    query_string = query_parameters(actions[1].tool, actions[1].args)["search_query"]
    if title:
        assert query_string.startswith('ti:"memory" AND ti:"agents" AND submittedDate:')
        assert actions[1].args.query == "memory agents"
        with pytest.raises(ValueError):
            query_parameters("search_openalex", actions[1].args)
    else:
        assert query_string.startswith('all:"memory"')
        assert actions[1].args.query.endswith("original method")


def test_title_search_cannot_duplicate_a_query_or_inject_provider_operators():
    from researchos.contracts import PaperSearchArgs
    from researchos.providers.topic import _title_phrase, topic_query
    from researchos.tools.papers import query_parameters

    raw = topic_query("sample query original paper")
    assert _title_phrase(raw, [topic_query("query sample")]) == raw
    query = PaperSearchArgs(query='abc OR au:"other"', title_only=True)
    value = query_parameters("search_arxiv", query)["search_query"]
    assert value == 'ti:"abc" AND ti:"OR" AND ti:"au" AND ti:"other"'
    assert "title_only" not in PaperSearchArgs.model_json_schema()["properties"]
