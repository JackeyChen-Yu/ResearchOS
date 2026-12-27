"""Run-local reuse, tool accounting and interruption safety. No external requests."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from threading import Event

import pytest
from test_cross_encoder import Scorer
from test_hybrid_search import Axes
from test_retrieval_ranking import paragraph

from researchos.contracts import (
    PaperAction,
    PaperSearchArgs,
    Plan,
    SearchArgs,
    Task,
    TaskResult,
)
from researchos.evaluation.dataset import Aspect, Label
from researchos.evaluation.recall import paired_recall, trace_recall
from researchos.graph.researcher import Job, Researcher
from researchos.persistence.run import RunStore
from researchos.retrieval import RetrievalTrace, capture
from researchos.storage import Trace
from researchos.tools import embedding, reranker
from researchos.tools.grouped_search import FrozenSearches
from researchos.tools.local import LocalCorpus, Ranking


def build(monkeypatch, mode="rerank"):
    axes, scorer = Axes(), Scorer(len)
    monkeypatch.setattr(embedding, "local_encoder", lambda _: axes)
    monkeypatch.setattr(reranker, "local_reranker", lambda _: scorer)
    return LocalCorpus([paragraph(i) for i in range(40)]).with_retrieval(mode), axes, scorer


def query(limit=5, text="example private", match="any"):
    return SearchArgs(terms=(text,), match=match, limit=limit)


def ok():
    pass


@pytest.mark.parametrize("mode", ["rrf", "embedding", "rerank"])
@pytest.mark.parametrize("k", [1, 5])
def test_identical_input_keeps_task_k_and_counts_only_physical_inference(monkeypatch, mode, k):
    corpus, axes, scorer = build(monkeypatch, mode)
    searches = FrozenSearches(corpus)
    first = searches.search(query(k), ok)
    second = searches.search(query(6 - k, "Example, private!"), ok)
    small, large = (first, second) if k == 1 else (second, first)
    assert len(large.hits) == 5 and small.hits == large.hits[:1]
    assert small.ranking.returned_ids == large.ranking.returned_ids[:1]
    assert first.ranking.candidate_ids == second.ranking.candidate_ids
    assert not first.ranking.reused and second.ranking.reused
    assert "reused" not in first.ranking.model_dump()
    assert first.ranking.channels.encoded_passages == len(axes.seen) == 40
    assert first.ranking.channels.encoded_queries == len(axes.queries) == 1
    assert second.ranking.channels.encoded_queries == second.ranking.channels.encoded_passages == 0
    if mode == "rerank":
        assert first.ranking.rerank.pairs == sum(len(b) for _, b in scorer.batches)
        assert second.ranking.rerank.before_ids == first.ranking.rerank.before_ids
        assert second.ranking.rerank.pairs == second.ranking.rerank.duration_ms == 0
    else:
        assert not scorer.batches
    assert large.hits == corpus.search_ranked(query()).hits
    assert len(axes.queries) == 2  # Ordinary probes are independent.


def test_order_match_and_graph_lifetime_are_isolated(monkeypatch):
    corpus, axes, _ = build(monkeypatch)
    first = FrozenSearches(corpus)
    for item in (query(), query(text="private example"), query(match="all")):
        assert not first.search(item, ok).ranking.reused
    assert first.search(query(), ok).ranking.reused
    assert not FrozenSearches(corpus).search(query(), ok).ranking.reused
    assert len(axes.queries) == 4
    assert len(axes.seen) == 40
    empty = query(text="missing", match="all")
    assert not first.search(empty, ok).hits
    assert first.search(empty, ok).ranking.reused
    assert len(axes.queries) == 4


def test_failed_rerank_and_interrupted_publish_are_retried(monkeypatch):
    corpus, axes, scorer = build(monkeypatch)
    grouped = FrozenSearches(corpus)
    with monkeypatch.context() as patch:
        patch.setattr(scorer, "score", lambda *_: pytest.fail("interrupted scorer"))
        with pytest.raises(pytest.fail.Exception, match="interrupted scorer"):
            grouped.search(query(), ok)
    cancelled = False
    original = corpus.search_ranked

    def search(*args, **kwargs):
        nonlocal cancelled
        result = original(*args, **kwargs)
        cancelled = True
        return result

    def check():
        if cancelled:
            raise InterruptedError

    monkeypatch.setattr(corpus, "search_ranked", search)
    with pytest.raises(InterruptedError):
        grouped.search(query(), check)
    assert not grouped.search(query(), ok).ranking.reused
    assert grouped.search(query(), ok).ranking.reused
    assert len(axes.queries) == 3
    with pytest.raises(InterruptedError):
        grouped.search(query(), check)


def test_waiting_worker_cancels_while_owner_succeeds(monkeypatch):
    corpus, axes, _ = build(monkeypatch)
    grouped = FrozenSearches(corpus)
    entered, release = Event(), Event()
    original = corpus.search_ranked

    def slow(*args, **kwargs):
        entered.set()
        assert release.wait(5)
        return original(*args, **kwargs)

    def cancel():
        raise InterruptedError

    monkeypatch.setattr(corpus, "search_ranked", slow)
    with ThreadPoolExecutor(max_workers=3) as pool:
        owner = pool.submit(grouped.search, query(1), ok)
        assert entered.wait(5)
        waiter = pool.submit(grouped.search, query(5), ok)
        try:
            with pytest.raises(InterruptedError):
                pool.submit(grouped.search, query(), cancel).result(2)
        finally:
            release.set()
        assert owner.result().hits == waiter.result().hits[:1]
        assert waiter.result().ranking.reused
    assert len(axes.queries) == 1


class Policy:
    def choose(self, task, dependencies):
        q, k = ("Example, private!", 2) if task.id == "a" else ("example private", 5)
        return PaperAction(tool="search_arxiv", args=PaperSearchArgs(query=q, limit=k))


def equivalent_tasks():
    return tuple(
        Task(
            id=t,
            objective=t,
            acceptance="test",
            allowed_tools=("search_arxiv",),
            query=query(text=t),
        )
        for t in ("a", "b")
    )


@pytest.mark.parametrize("failure", ["operation", "event"])
def test_peer_can_export_after_owner_write_fails_and_run_is_cancelled(
    tmp_path, monkeypatch, failure
):
    corpus, axes, _ = build(monkeypatch)
    a, b = equivalent_tasks()
    database = tmp_path / "state.sqlite3"
    writing, peer_reserved = Event(), Event()
    with closing(RunStore(database)) as store:
        trace = Trace("run", tmp_path / "events.jsonl", store)
        graph = Researcher(trace, corpus=corpus, policy=Policy()).compile()
        reserve, finish, emit = store.reserve, store.finish, trace.emit

        def reserve_peer(key, *args, **kwargs):
            reservation = reserve(key, *args, **kwargs)
            if "run-b-1:" in key:
                peer_reserved.set()
            return reservation

        def interrupt():
            writing.set()
            assert peer_reserved.wait(5)
            raise RuntimeError("write interrupted")

        def finish_owner(key, *args, **kwargs):
            if failure == "operation" and "run-a-1:" in key:
                interrupt()
            return finish(key, *args, **kwargs)

        def emit_owner(node, event_type, *args, **kwargs):
            if failure == "event" and event_type == "tool_finished" and kwargs["task_id"] == "a":
                interrupt()
            return emit(node, event_type, *args, **kwargs)

        monkeypatch.setattr(store, "reserve", reserve_peer)
        monkeypatch.setattr(store, "finish", finish_owner)
        monkeypatch.setattr(trace, "emit", emit_owner)
        with ThreadPoolExecutor(max_workers=2) as pool:
            owner = pool.submit(graph.invoke, {"job": Job(a, 1, 2)})
            assert writing.wait(5)
            peer = pool.submit(graph.invoke, {"job": Job(b, 1, 2)})
            with pytest.raises(RuntimeError, match="write interrupted"):
                owner.result(timeout=10)
            assert len(peer.result(timeout=10)["outcomes"]["b"].hits) == 5

    with closing(RunStore(database)) as recovered:
        recovered.recover_pending()
        recovered.put("cancelled", True)
        results = {
            "a": TaskResult(task_id="a", status="skipped", reason="cancelled"),
            "b": TaskResult(task_id="b", status="completed"),
        }
        trace_data = capture(recovered, [Plan(version=1, tasks=(a, b))], results, ())
        assert trace_data.complete_ranking == (failure == "operation")
        (step,) = trace_data.searches
        assert step.task == 2 and not step.reused
        assert step.rerank.pairs > 0 and len(axes.queries) == 2


def test_subgraph_distinct_tasks_reuse_physical_work_and_recover_both_records(
    tmp_path, monkeypatch
):
    corpus, axes, scorer = build(monkeypatch)
    tasks = equivalent_tasks()
    # The worker which computed the result appears second in plan order.
    plan = Plan(version=1, tasks=tasks[::-1])
    for _ in range(2):
        with closing(RunStore(tmp_path / "state.sqlite3")) as store:
            trace = Trace("run", tmp_path / "events.jsonl", store)
            graph = Researcher(trace, corpus=corpus, policy=Policy()).compile()
            results = {}
            for task in tasks:
                job = Job(task=task, max_attempts=1, budget_limit=2)
                outcome = graph.invoke({"job": job})["outcomes"][task.id]
                assert outcome.local_calls == 1 and not outcome.error
                assert len(outcome.hits) == (2 if task.id == "a" else 5)
                results[task.id] = TaskResult(task_id=task.id, status="completed")
            assert store.count("local") == 2
            trace_data = capture(store, [plan], results, ())
            assert trace_data.complete_ranking
            peer, owner = trace_data.searches
            assert peer.reused and not owner.reused
            assert peer.returned_ids[:2] == owner.returned_ids
            assert peer.rerank.pairs == 0 and owner.rerank.pairs > 0
            assert owner.rerank.pairs == sum(len(batch) for _, batch in scorer.batches)
            assert len(axes.queries) == 1
            assert "private" not in trace_data.model_dump_json()
    restored = trace_data.model_dump()
    labels = Label(
        id="q",
        status="draft",
        aspects=(Aspect(id="a", patterns=("term",), source_groups=(("doc",),)),),
    )
    target = {"doc": peer.returned_ids[-1]}
    after = trace_recall(labels, target, trace_data)
    assert after.returned_hits == 1
    assert paired_recall(labels, target, trace_data, after).pairs == owner.rerank.pairs
    for row in restored["searches"]:
        row["shared"] = True
    shared = RetrievalTrace.model_validate(restored)
    assert shared.complete_ranking
    assert paired_recall(labels, target, shared, after).pairs == 0
    restored["searches"][1]["round"] = 2
    with pytest.raises(ValueError, match="原始计算"):
        RetrievalTrace.model_validate(restored)
    restored["searches"][1]["round"] = 1
    restored["searches"][1]["shared"] = False
    with pytest.raises(ValueError, match="原始计算"):
        RetrievalTrace.model_validate(restored)


@pytest.mark.parametrize(
    "field", ["pairs", "duration_ms", "encoded_queries", "encoded_passages", "limit"]
)
def test_inconsistent_reused_work_fails_validation(field, monkeypatch):
    grouped = FrozenSearches(build(monkeypatch)[0])
    grouped.search(query(), ok)
    saved = grouped.search(query(), ok).ranking.model_dump()
    if field in ("pairs", "duration_ms"):
        saved["rerank"][field] = 1
    elif field == "limit":
        saved[field] = 1
    else:
        saved["channels"][field] = 1
    with pytest.raises(ValueError):
        Ranking.model_validate(saved)
