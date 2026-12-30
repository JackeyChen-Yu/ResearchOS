"""Unit and selector contracts for direct method evidence. No network or generation."""

import json

import pytest
from pydantic import ValidationError
from test_evidence_focus import A, corpus, study

from researchos.contracts import (
    Evidence,
    Gap,
    Locator,
    Plan,
    Request,
    Review,
    SearchArgs,
    Task,
    TaskResult,
)
from researchos.evidence.ledger import Ledger
from researchos.graph.researcher import Job, Researcher
from researchos.graph.workflow import Workflow
from researchos.persistence.library import page_documents
from researchos.providers.library import LibraryAdapter, PDFPlan, PDFQuery
from researchos.storage import Trace
from researchos.tools.local import LocalCorpus
from researchos.tools.method_context import retain_gap_evidence
from researchos.tools.pdf_index import (
    _procedure_lead,
    focus_procedures,
    procedure_context,
)
from researchos.tools.procedure import METHOD_HITS, procedure_matches, procedure_terms

GOAL = "如何计算该指标，如何训练分类器？"
QUERY = SearchArgs(terms=("signal power", "power ratio", "error score"), match="any", limit=4)
OP = "The signal power is then computed as the squared norm of all sampled signals."
SECOND = "Error score is calculated by averaging absolute deviations."
NOISE = "signal power power ratio error score"


def test_request_stays_stable_until_explicitly_enabled():
    assert "procedure_focus" not in study().model_dump()
    assert "procedure_focus" not in study(procedure_focus=False).model_dump_json()
    assert study(procedure_focus=True).model_dump()["procedure_focus"] is True
    for invalid in ("true", 1, None):
        with pytest.raises(ValidationError):
            study(procedure_focus=invalid)


@pytest.mark.parametrize(
    ("text", "term"),
    [
        ("During analysis, the signal pow-\ner is calculated using all samples.", "signal power"),
        ("The RMSE is estimated from the following expression.", "RMSE"),
        ("As inputs, CLASSIFIER requires two sets of measurements.", "CLASSIFIER"),
        ("对数误差定义为误差与标准值的比例。", "对数误差"),
    ],
)
def test_direct_relationships_are_normalized_only_for_matching(text, term):
    terms = procedure_terms(
        GOAL,
        ("signal power", "root mean squared error", "CLASSIFIER", "对数误差"),
        passages=("We calculate root mean squared error (RMSE).",),
    )
    assert procedure_matches(text, terms) == (term,)


@pytest.mark.parametrize(
    "text",
    [
        "We estimate the signal power.",
        "Signal power. The precision is defined as a fraction.",
        "A biosignal power is calculated by averaging.",
        "The signal power " + "background " * 10 + "is calculated by averaging.",
        "signal power is not calculated using this expression.",
        "signal power | precision is calculated by dividing hits by all.",
        "Unlike signal power, the noise ratio is defined as the residual.",
        "signal power: precision is calculated by dividing hits by all.",
        "The rmse is measured using an implicit approximation.",
    ],
)
def test_no_relation_across_sentences_unknown_acronyms_or_unrelated_goal(text):
    assert not procedure_matches(
        text, procedure_terms(GOAL, ("signal power", "root mean squared error"))
    )
    assert not procedure_terms("Return the best result on a benchmark", QUERY.terms)


def test_only_promotes_same_paper_and_keeps_true_scores_ranks_and_exact_text():
    index = corpus([f"{NOISE} {i}" for i in range(4)] + [OP, SECOND], [OP])
    full = index.search_ranked(QUERY.model_copy(update={"limit": 10}), paper_ids=(A,))
    plain = index.search_ranked(QUERY, paper_ids=(A,))
    changed = index.search_ranked(QUERY, paper_ids=(A,), procedure_goal=GOAL)
    assert plain.hits[:2] == changed.hits[:2]
    assert {h.document.text for h in changed.hits[2:]} == {OP, SECOND}
    assert changed.ranking.returned_ids == changed.ranking.candidate_ids[:4]
    assert sorted(changed.ranking.candidate_ids) == sorted(plain.ranking.candidate_ids)
    assert all(h in full.hits and h.document.pdf.paper_id == A for h in changed.hits)
    book = Ledger()
    assert all(book.verifies(book.register_pdf("q", h)) for h in changed.hits)
    assert index.search_ranked(QUERY, procedure_goal=GOAL) == index.search_ranked(QUERY)


def test_limited_depth_owner_and_duplicate_guards():
    index = corpus([NOISE] * 32 + [OP], [OP])
    order = list(range(33))
    assert focus_procedures(order, index.passages, GOAL, QUERY) == order
    foreign = [0, 1, 2, 3, 33]
    assert focus_procedures(foreign, index.passages, GOAL, QUERY) == foreign
    small = QUERY.model_copy(update={"limit": 2})
    assert focus_procedures([0, 1, 32], index.passages, GOAL, small) == [0, 1, 32]
    same = corpus([NOISE] * 4 + [OP, OP, SECOND])
    assert focus_procedures(list(range(7)), same.passages, GOAL, QUERY) == [0, 1, 6, 4, 3, 5, 2]


def test_spare_context_keeps_existing_evidence_and_obeys_requested_limits():
    index = corpus([f"{NOISE} {i}" for i in range(8)] + [OP, SECOND])
    book = Ledger()
    query = QUERY.model_copy(update={"limit": 10})
    results = index.search_ranked(query, paper_ids=(A,))
    ids = tuple(book.register_pdf("q", h) for h in results.hits)
    assert len(ids) == 10
    task = Task(id="q", objective=GOAL, acceptance="Explain", library_ids=(A,), query=query)
    state = {
        "plans": (Plan(version=1, tasks=(task,)),),
        "evidence_ids": ids,
        "results": {"q": TaskResult(task_id="q", status="completed", evidence_ids=ids)},
    }
    workflow = Workflow.__new__(Workflow)
    workflow.ledger = book

    def select(tokens, limit=None):
        state["request"] = Request(
            mode="live",
            question="Review",
            library_ids=(A,),
            paper_study=study(procedure_focus=True, max_context_tokens=tokens),
        )
        return tuple(item.evidence_id for item in workflow.evidence(state, limit))

    assert select(24_000) == ids[:8]
    assert select(32_000) == ids
    assert select(64_000, 2) == ids[:2]
    assert select(32_000, 0) == ()


@pytest.mark.parametrize(
    ("enabled", "tokens", "size"),
    [
        (True, 32_000, 8),
        (True, 24_000, 5),
        (False, 64_000, 5),
    ],
)
def test_method_slots_are_declared_before_search(enabled, tokens, size):
    class LocalPlan:
        max_context_tokens = tokens

        def structured(self, role, instruction, context, schema):
            assert role == "planner" and schema is PDFPlan
            return PDFPlan(
                queries=(
                    PDFQuery(objective=GOAL, terms=QUERY.terms),
                    PDFQuery(objective="Compare tasks", terms=QUERY.terms),
                    PDFQuery(objective=GOAL, terms=("results",)),
                )
            )

    request = Request(
        mode="live",
        question="Review",
        library_ids=(A,),
        paper_study=study(procedure_focus=enabled, max_context_tokens=tokens),
    )
    tasks = LibraryAdapter(LocalPlan(), {}, request, {A: "First"}).plan("Review")
    assert [t.query.limit for t in tasks] == [size, 5, 5]
    assert all(t.library_ids == (A,) for t in tasks)


def test_expanded_query_keeps_first_five_and_never_looks_beyond_sixty_four():
    pages = [f"{NOISE} {i}" for i in range(63)] + [OP, SECOND]
    idx = corpus(pages)
    query = QUERY.model_copy(update={"limit": METHOD_HITS})
    order = list(range(len(pages)))
    changed = focus_procedures(order, idx.passages, GOAL, query)
    assert changed[:5] == order[:5]
    assert 63 in changed[:8] and 64 not in changed[:8]
    assert sorted(changed) == order


def piece(key, start, span, **updates):
    return Evidence(
        evidence_id=key,
        source_id="source",
        snapshot_id="same",
        exact_span=span,
        task_id="q",
        locator=Locator(start=start, end=start + len(span), page=3),
    ).model_copy(update=updates)


def test_same_page_mentions_have_to_precede_the_overlap():
    direct = piece("direct", 30, OP)
    previous = piece("previous", 0, "signal power has two inputs.   " + OP[:20])
    terms = ("signal power",)
    assert _procedure_lead(direct, ["k"], {"k": previous}, terms) == "k"
    for invalid in (
        previous.model_copy(update={"source_id": "another"}),
        previous.model_copy(update={"snapshot_id": "another"}),
        previous.model_copy(update={"locator": Locator(start=0, end=48, page=2)}),
        previous.model_copy(update={"locator": Locator(start=0, end=48, page=3, table_index=1)}),
        piece("overlap", 0, "x" * 30 + OP),
        piece("gap", 0, "signal power"),
        piece("later", 40, "signal power"),
    ):
        assert _procedure_lead(direct, ["k"], {"k": invalid}, terms) is None


def test_expanded_slots_cannot_displace_another_query_or_inflate_when_unrelated():
    q = QUERY.model_copy(update={"limit": METHOD_HITS})
    task = Task(id="q", objective=GOAL, acceptance="review", library_ids=(A,), query=q)
    other = task.model_copy(update={"id": "s", "query": QUERY})
    entries = [piece(str(i), 0, NOISE, snapshot_id=f"other-{i}") for i in range(11)]
    results = [
        (
            task,
            TaskResult(
                task_id="q",
                status="completed",
                evidence_ids=tuple(map(str, range(8))),
                relevance_ranks=tuple(range(1, 9)),
            ),
        ),
        (
            other,
            TaskResult(
                task_id="s",
                status="completed",
                evidence_ids=("8", "9", "10"),
                relevance_ranks=(30, 31, 32),
            ),
        ),
    ]
    expected = ("0", "1", "2", "3", "4", "8", "9", "10")
    assert procedure_context(entries, results, (), 8, extra=2) == (expected, 8)
    entries[6] = piece("6", 0, "signal power uses two variables.")
    entries[7] = piece("7", entries[6].locator.end, OP)
    assert procedure_context(entries, results, (), 8, extra=2) == ((*expected, "7", "6"), 10)
    assert procedure_context(entries, results, (), 8, extra=1) == ((*expected, "7"), 9)


@pytest.mark.parametrize(
    ("enabled", "scoped", "goal", "requested", "tokens", "actual"),
    [
        (True, True, GOAL, 8, 32_000, 8),
        (True, True, GOAL, 8, 31_999, 5),
        (True, True, GOAL, 8, None, 5),
        (False, True, GOAL, 8, 32_000, 5),
        (True, False, GOAL, 8, 32_000, 5),
        (True, True, "Compare two results", 8, 32_000, 5),
        (True, True, GOAL, 10, 32_000, 5),
    ],
)
def test_graph_honors_only_reserved_pdf_slots(
    tmp_path, enabled, scoped, goal, requested, tokens, actual
):
    index = LocalCorpus(
        tuple(page_documents(A, "First", "a" * 64, [f"{NOISE} {i}" for i in range(12)] + [OP]))
    )
    task = Task(
        id="q",
        objective=goal,
        acceptance="review",
        library_ids=(A,) if scoped else None,
        query=QUERY.model_copy(update={"limit": requested}),
    )
    events = tmp_path / "events.jsonl"
    worker = Researcher(
        Trace("test", events),
        corpus=index,
        procedure_focus=enabled,
        procedure_context_tokens=tokens,
    )
    state = worker.compile().invoke({"job": Job(task, max_attempts=1, budget_limit=1)})
    result = state["outcomes"]["q"]
    rows = [json.loads(line) for line in events.read_text("utf8").splitlines()]
    (start,) = (e for e in rows if e["event_type"] == "tool_started")
    assert start["details"]["validated_args"]["limit"] == actual
    assert result.local_calls == 1 and len(result.hits) == actual
    if actual == 8:
        assert any(h.document.text == OP for h in result.hits)
        assert all(h.score > 0 and h.document.pdf.paper_id == A for h in result.hits)


@pytest.mark.parametrize("verb", ["computed", "defined", "estimated", "calculated"])
def test_inflections_and_stop_words(verb):
    assert procedure_terms(f"How is signal power {verb}?", ("The", "Our", "signal power")) == (
        "signal power",
    )
    assert procedure_terms("检查训练过程", ("teacher model",))


def test_initials_require_a_local_expansion_and_share_one_slot():
    term = "input data format"
    assert "IDF" not in procedure_terms(GOAL, (term,), passages=("IDF is computed as a ratio.",))
    query = SearchArgs(terms=("root mean squared error", "RMSE", "signal power"), limit=8)
    index = corpus(
        [NOISE] * 8
        + [
            "Root mean squared error (RMSE) is estimated from data.",
            "RMSE is calculated by taking the square root.",
            OP,
        ]
    )
    chosen = focus_procedures(list(range(11)), index.passages, GOAL, query)
    assert set(chosen[:8]) == {*range(6), 8, 10}


def test_paper_local_terms_and_coverage():
    query = SearchArgs(terms=("signal power",), limit=8)
    index = corpus([OP, NOISE, NOISE, NOISE], [NOISE, NOISE, NOISE, NOISE, OP])
    order = list(range(9))
    selected = focus_procedures(order, index.passages, GOAL, query)
    assert selected[:5] == order[:5] and selected[7:] == [8, 7]
    another = corpus(
        ["Root mean squared error (RMSE)."] + [NOISE] * 4,
        [NOISE] * 3 + ["RMSE is estimated from test data."],
    )
    q = query.model_copy(update={"terms": ("root mean squared error",)})
    assert focus_procedures(order, another.passages, GOAL, q) == order


def gap_review(*support, counter=()):
    return Review(
        task_id="critic",
        verdict="insufficient",
        support_ids=support,
        counter_ids=counter,
        stop_recommendation=False,
        summary="A definition is missing.",
        gap=Gap(
            gap_id="missing",
            evidence_type="definition",
            description=GOAL,
            suggested_query=QUERY,
            acceptance="Find the definition",
        ),
    )


def test_gap_reserve_never_trusts_unreturned_or_foreign_ids():
    method = Task(
        id="q",
        objective=GOAL,
        acceptance="Check",
        library_ids=(A,),
        query=QUERY.model_copy(update={"limit": METHOD_HITS}),
    )
    gap = method.model_copy(update={"id": "g", "query": QUERY, "library_ids": None})
    earlier = ("kept", "a", "b", "contact", "c", "d")
    entries = [piece(k, 0, OP) for k in ("foreign", "new", *earlier) if k != "contact"]
    entries.append(piece("contact", 0, "contact@example.org"))
    support = gap_review("unknown", "foreign", "new", "d", "d", "kept", counter=("b",))
    tasks = [
        (
            gap,
            TaskResult(task_id="g", status="completed", evidence_ids=("contact", "a", "c", "new")),
        ),
        (method, TaskResult(task_id="q", status="completed", evidence_ids=earlier)),
    ]

    def retained(count):
        return retain_gap_evidence(entries, tasks, ("kept",), {"g"}, support, extra=count)

    assert retained(0) == ("kept",)
    assert retained(1) == ("kept", "b")
    assert retained(4) == ("kept", "b", "a", "d")
    tasks[1] = (method.model_copy(update={"query": QUERY}), tasks[1][1])
    assert retained(4) == ("kept",)


def test_gap_context_uses_only_the_triggering_review_and_respects_caps():
    index = corpus([f"{NOISE} {i}" for i in range(10)])
    book = Ledger()
    hits = index.search_ranked(QUERY.model_copy(update={"limit": 10}), paper_ids=(A,)).hits
    ids = tuple(book.register_pdf("q", h) for h in hits)
    method = Task(
        id="q",
        objective=GOAL,
        acceptance="Check",
        library_ids=(A,),
        query=QUERY.model_copy(update={"limit": METHOD_HITS}),
    )
    follow = Task(id="g", objective=GOAL, acceptance="Check", query=QUERY)
    second = method.model_copy(update={"id": "b", "query": QUERY})
    plans = (
        Plan(version=1, tasks=(method, second)),
        Plan(version=2, tasks=(follow,), gap_id="missing"),
    )
    state = {
        "plans": plans,
        "evidence_ids": ids,
        "results": {
            "q": TaskResult(
                task_id="q",
                status="completed",
                evidence_ids=ids[:8],
                relevance_ranks=tuple(range(1, 9)),
            ),
            "b": TaskResult(
                task_id="b", status="completed", evidence_ids=(ids[6],), relevance_ranks=(1,)
            ),
            "g": TaskResult(
                task_id="g",
                status="completed",
                evidence_ids=(ids[8], ids[9], ids[5]),
                relevance_ranks=(1, 2, 19),
            ),
        },
    }
    workflow = Workflow.__new__(Workflow)
    workflow.ledger = book

    def choose(*reviews, limit=None, tokens=32_000):
        state["request"] = Request(
            mode="live",
            question="Review",
            library_ids=(A,),
            paper_study=study(procedure_focus=True, max_context_tokens=tokens),
        )
        state["reviews"] = reviews
        return tuple(e.evidence_id for e in workflow.evidence(state, limit))

    review = gap_review(ids[7], "unknown")
    base = choose()
    assert len(base) == 8
    assert choose(review) == (*base, ids[5], ids[7])
    assert choose(review, gap_review(ids[6])) == choose(review)
    assert choose(review, limit=8) == choose(limit=8)
    assert choose(review, tokens=24_000) == choose(tokens=24_000)
    state["plans"] = (plans[0], plans[1].model_copy(update={"gap_id": "another"}))
    assert choose(review) == base
