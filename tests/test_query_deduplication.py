"""Search scheduling compares actual retrieval inputs without changing saved requests."""

from types import SimpleNamespace

import pytest
from test_cross_encoder import Scorer
from test_hybrid_search import Axes
from test_retrieval_ranking import paragraph

from researchos.contracts import Gap, Plan, Request, Review, SearchArgs, Task, TaskResult
from researchos.evidence.ledger import Ledger
from researchos.graph.workflow import Workflow
from researchos.providers.papers import AgentDecision, LiveAdapter
from researchos.storage import Trace
from researchos.tools import embedding, reranker
from researchos.tools.hybrid import query_signature
from researchos.tools.local import Fixture, LocalCorpus, PDFPage

FIRST = SearchArgs(terms=("A", "versus", "B"), match="any")
JOINED = SearchArgs(terms=("A versus B",), match="any")
REVERSED = SearchArgs(terms=("B", "versus", "A"), match="any")


def page():
    return Fixture(
        id="page",
        title="Test",
        text="A versus B",
        tags=(),
        source_type="paper",
        pdf=PDFPage(paper_id="a" * 32, sha256="b" * 64, page=1, total=1),
    )


@pytest.mark.parametrize("mode", ["embedding", "rrf", "rerank"])
def test_pdf_schedule_respects_query_order_and_groups_identical_encoder_inputs(
    tmp_path, monkeypatch, mode
):
    encoder, scorer = Axes(), Scorer(len)
    monkeypatch.setattr(embedding, "local_encoder", lambda _: encoder)
    monkeypatch.setattr(reranker, "local_reranker", lambda _: scorer)
    corpus = LocalCorpus([page()]).with_retrieval(mode)
    request = Request(question="test", mode="live", library_ids=("a" * 32,), retrieval=mode)
    workflow = Workflow(corpus, None, Ledger(), Trace("test", tmp_path / "events.jsonl"))
    tasks = tuple(
        Task(id=str(i), objective="test", acceptance="test", query=q)
        for i, q in enumerate((FIRST, JOINED, REVERSED))
    )
    state = {"request": request, "plans": (Plan(version=1, tasks=tasks),)}
    result = workflow.schedule(state)
    assert result["results"]["1"].reason == "equivalent_query"
    assert result["queries"] == (FIRST, REVERSED)
    rows = [corpus.search_ranked(job.task.query) for job in result["jobs"]]
    assert encoder.queries == ["A versus B", "B versus A"]
    if mode != "embedding":
        assert rows[0].ranking.channels.bm25 == rows[1].ranking.channels.bm25
    if mode == "rerank":
        assert [q for q, _ in scorer.batches] == encoder.queries
    # The next wave can restore only serialized SearchArgs, with no derived keys.
    state["queries"] = (SearchArgs.model_validate_json(FIRST.model_dump_json()),)
    assert workflow.schedule(state)["queries"] == (FIRST, REVERSED)
    assert query_signature(request, FIRST) != query_signature(
        request, SearchArgs(terms=FIRST.terms)
    )


@pytest.mark.parametrize("mode", ["baseline", "bm25"])
def test_pdf_schedule_uses_normalized_words_after_the_actual_cutoff(tmp_path, mode):
    document = page().model_copy(update={"text": "needle"})
    corpus = LocalCorpus([document]).with_retrieval(mode)
    request = Request(question="test", mode="live", library_ids=("a" * 32,), retrieval=mode)
    words = " ".join(f"term{i}" for i in range(48))
    first = SearchArgs(terms=(words, "needle"), match="any")
    same = SearchArgs(terms=("ＴＥＲＭ０,", words, "discarded"), match="any")
    useful = SearchArgs(terms=("needle", words), match="any")
    tasks = tuple(
        Task(id=str(i), objective="test", acceptance="test", query=q)
        for i, q in enumerate((first, same, useful))
    )
    workflow = Workflow(corpus, None, Ledger(), Trace("test", tmp_path / "events.jsonl"))
    state = {"request": request, "plans": (Plan(version=1, tasks=tasks),)}
    result = workflow.schedule(state)
    assert result["results"]["1"].reason == "equivalent_query"
    assert result["queries"] == (first, useful)
    assert [len(corpus.search(j.task.query)) for j in result["jobs"]] == [0, 1]
    # Legacy checkpoints contain SearchArgs, not derived signatures.
    state["queries"] = (SearchArgs.model_validate_json(first.model_dump_json()),)
    assert [j.task.query for j in workflow.schedule(state)["jobs"]] == [useful]
    state["request"] = request.model_copy(update={"max_tools": 1})
    exhausted = workflow.schedule(state)
    assert not exhausted["jobs"] and exhausted["results"]["2"].reason == "tool_budget"
    assert query_signature(request, first) != query_signature(
        request, SearchArgs(terms=first.terms)
    )


def test_bm25_term_order_can_change_the_first_pdf_hit():
    # Equal lengths and mirrored frequencies. The order of the unrounded additions
    # breaks the tie before the displayed integer scores are computed.
    docs = [
        Fixture(
            id=f"page{i}",
            title="Test",
            text=text,
            source_type="paper",
            tags=(),
            pdf=PDFPage(paper_id="a" * 32, sha256="b" * 64, page=i, total=2),
        )
        for i, text in enumerate(
            ("a a b b b b b c c c d d d d d", "a a a a a b b b c c c c c d d"), 1
        )
    ]
    corpus = LocalCorpus(docs)
    forward, backward = (
        corpus.search(SearchArgs(terms=tuple(order), match="any", limit=1))[0]
        for order in ("abcd", "dcba")
    )
    assert forward.score == backward.score
    assert (forward.document, backward.document) == (docs[1], docs[0])


@pytest.mark.parametrize("mode", ["baseline", "bm25"])
def test_non_pdf_keywords_keep_existing_task_equivalence(mode):
    request = Request(question="test", mode="live", retrieval=mode)
    assert query_signature(request, FIRST) == REVERSED.signature
    assert query_signature(request, FIRST) != query_signature(request, JOINED)


@pytest.mark.parametrize(
    ("mode", "suggestion", "stop"),
    [
        ("baseline", REVERSED, False),
        ("bm25", REVERSED, False),
        ("baseline", JOINED, True),
        ("bm25", JOINED, True),
        ("rrf", REVERSED, False),
        ("rerank", JOINED, True),
    ],
)
def test_critic_uses_the_same_equivalence_as_the_scheduler(tmp_path, mode, suggestion, stop):
    document = page()
    ledger = Ledger()
    key = ledger.register("task", document)
    review = Review(
        task_id="task",
        verdict="insufficient",
        summary="test",
        stop_recommendation=False,
        gap=Gap(
            gap_id="gap",
            evidence_type="test",
            description="test",
            acceptance="test",
            suggested_query=suggestion,
        ),
    )
    workflow = Workflow(
        LocalCorpus([document]),
        SimpleNamespace(review=lambda *_: review),
        ledger,
        Trace("test", tmp_path / "events.jsonl"),
    )
    task = Task(id="task", objective="test", acceptance="test", query=FIRST)
    request = Request(question="test", mode="live", library_ids=("a" * 32,), retrieval=mode)
    state = {
        "request": request,
        "plans": (Plan(version=1, tasks=(task,)),),
        "queries": (FIRST,),
        "evidence_ids": (key,),
        "results": {"task": TaskResult(task_id="task", status="completed", evidence_ids=(key,))},
    }
    assert workflow.critic(state).get("stop_reason") == ("no_new_strategy" if stop else None)
    state["request"] = request.model_copy(update={"max_tools": 1})
    assert workflow.critic(state)["stop_reason"] == "tool_budget"


def test_frozen_vector_signature_matches_the_twelve_token_encoder_input(monkeypatch):
    encoder = Axes()
    monkeypatch.setattr(embedding, "local_encoder", lambda _: encoder)
    corpus = LocalCorpus([paragraph(1)]).with_retrieval("rrf")
    request = Request(question="test", mode="live", retrieval="rrf")
    text = " ".join(f"term{i}" for i in range(12))
    queries = [SearchArgs(terms=t, match="any") for t in [(text,), ("TERM0,", text, "ignored")]]
    for q in queries:
        corpus.search_ranked(q)
    assert encoder.queries == [text, text]
    assert query_signature(request, queries[0]) == query_signature(request, queries[1])
    assert query_signature(request, FIRST) != query_signature(request, REVERSED)
    legacy = Request.model_validate_json('{"question":"test"}')
    assert query_signature(legacy, FIRST) == REVERSED.signature


def test_b1_can_schedule_a_reordered_frozen_vector_query(tmp_path, monkeypatch):
    request = Request(question="test", mode="live", retrieval="rrf", strategy="B1")
    adapter = LiveAdapter(SimpleNamespace(remaining_calls=lambda: 4), {}, frozen=True)
    monkeypatch.setattr(adapter, "agent_step", lambda *_: AgentDecision(query=REVERSED))
    flow = Workflow(
        LocalCorpus([paragraph(1)]), adapter, Ledger(), Trace("test", tmp_path / "events.jsonl")
    )
    state = {"request": request, "queries": (FIRST,)}
    update = flow.agent(state)
    assert flow.schedule({**state, **update})["queries"] == (FIRST, REVERSED)
