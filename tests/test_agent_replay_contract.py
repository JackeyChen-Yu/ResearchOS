"""Synthetic archive contracts only. The tests have no model or dataset dependency."""

import sys
from dataclasses import replace
from datetime import UTC, datetime
from importlib import import_module
from pathlib import Path
from types import SimpleNamespace

import pytest

from researchos.contracts import Event
from researchos.evaluation.dataset import (
    Aspect,
    Corpus,
    DatasetManifest,
    FrozenDataset,
    Label,
    PublicTask,
)
from researchos.evaluation.quality import Result
from researchos.evidence.ledger import passage_evidence_id
from researchos.tools.local import Channels, Fixture, LocalCorpus, Ranking, RerankStep


def forbidden(*args, **kwargs):
    pytest.fail("Unexpected model, label or dataset access")


@pytest.fixture
def replay(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "benchmarks"))
    monkeypatch.setattr(LocalCorpus, "with_retrieval", forbidden)
    monkeypatch.setattr(FrozenDataset, "labels", forbidden)
    with monkeypatch.context() as guard:
        guard.setattr(Path, "read_bytes", forbidden)
        return import_module("agent_replay")


@pytest.fixture
def dataset(replay, monkeypatch, tmp_path):
    manifest = DatasetManifest(
        version="qasper-v0.3-extractive-20-m9",
        sha256={name: "a" * 64 for name in ("public.jsonl", "corpora.jsonl", "grader_only.jsonl")},
        split_counts={"dev": 0, "frozen": 1},
    )
    monkeypatch.setattr(import_module("agent_archive"), "LEGACY_SHA256", dict(manifest.sha256))
    task = PublicTask(
        id="synthetic",
        topic_group="sample",
        split="frozen",
        category="fact_check",
        question="alpha",
        corpus_id="sample",
    )
    docs = tuple(
        Fixture(
            id=key,
            title="Sample",
            text=word,
            tags=(),
            source_type="paper",
            canonical_url="https://example.invalid/synthetic",
        )
        for key, word in (("p", "alpha"), ("q", "beta"))
    )
    corpus = Corpus(id=task.corpus_id, documents=docs)
    return FrozenDataset(tmp_path, manifest, (task,), {corpus.id: corpus})


def trial(dataset, strategy="F", *, query="alpha", limit=5, hits=("p",), key="a"):
    task = dataset.tasks[0]
    usage = {"local_tool_calls": 1}
    entry = Result(
        task_id=task.id,
        category=task.category,
        strategy=strategy,
        repeat=1,
        label_status="draft",
        success=False,
        required=1,
        abstention_expected=False,
        elapsed_seconds=0,
        usage=usage,
    )
    args = {"query": query, "limit": limit}
    if strategy == "B0":
        args = {"terms": [query], "match": "any", "limit": limit}
    events = tuple(
        Event(
            event_id=i,
            run_id="synthetic",
            node="researcher",
            task_id=key,
            event_type=kind,
            timestamp=datetime(2026, 1, 1, tzinfo=UTC),
            duration_ms=0,
            public_summary="",
            details={"call_id": key, **details},
        )
        for i, (kind, details) in enumerate(
            (
                ("tool_started", {"validated_args": args}),
                ("tool_finished", {"hits": [{"fixture_id": doc} for doc in hits]}),
            ),
            1,
        )
    )
    return import_module("agent_archive").Trial("main", task, entry, dataset.root, events, usage)


def test_import_does_not_read_pins(replay, monkeypatch):
    monkeypatch.delitem(sys.modules, "agent_archive")
    monkeypatch.setattr(Path, "read_bytes", forbidden)
    import_module("agent_archive")


@pytest.mark.parametrize("wrong", ["version", "sha256", "schedule"])
def test_manifest_scope_is_checked_before_dataset_loading(dataset, monkeypatch, wrong):
    archive = import_module("agent_archive")
    monkeypatch.setattr(FrozenDataset, "load", forbidden)
    root = dataset.root
    first = root / "qasper-frozen-m9"
    first.mkdir()
    manifest = dataset.manifest
    if wrong == "schedule":
        other = root / "qasper-schedule"
        other.mkdir()
        (other / "manifest.json").write_text(manifest.model_dump_json(), encoding="utf-8")
    else:
        manifest = manifest.model_copy(update={wrong: "other" if wrong == "version" else {}})
    (first / "manifest.json").write_text(manifest.model_dump_json(), encoding="utf-8")
    with pytest.raises(ValueError, match="历史开发集"):
        archive.load_archive(root)


def test_single_replay_rejects_other_scopes_and_wrong_task(replay, dataset):
    valid = trial(dataset)
    for other in (trial(dataset, "B1"), replace(valid, group="schedule")):
        with pytest.raises(ValueError, match="主组 F 和 B0"):
            replay.replay(other, dataset, dataset.root)
    changed = valid.task.model_copy(update={"question": "different"})
    with pytest.raises(ValueError, match="原始任务"):
        replay.replay(replace(valid, task=changed), dataset, dataset.root)
    other = dataset.manifest.model_copy(update={"sha256": {}})
    with pytest.raises(ValueError, match="历史开发集"):
        replay.replay(valid, replace(dataset, manifest=other), dataset.root)


def test_whole_batch_precedes_model_loading(replay, dataset):
    first, fixed = trial(dataset), trial(dataset, "B0")
    for trials, error in (
        ([first], "恰有一份"),
        ([first, fixed, first], "恰有一份"),
        ([first, trial(dataset, "B0", query="beta", hits=("q",))], "固定检索"),
        ([first, trial(dataset, "B0", hits=("p", "p"))], "返回顺序"),
        ([fixed, trial(dataset, limit=4)], "K=5"),
        ([fixed, trial(dataset, hits=("q",))], "返回顺序"),
    ):
        with pytest.raises(ValueError, match=error):
            replay.experiment(dataset, trials, dataset.root)


def test_duplicate_missing_or_mismatched_call_ids_are_rejected(replay, dataset):
    first = trial(dataset)
    start, end = first.events
    for events in (
        (start,),
        (end, start),
        (start, start, end),
        (start, end, end),
        (start, end.model_copy(update={"task_id": "other"})),
    ):
        with pytest.raises(ValueError, match="检索"):
            replay.replay(replace(first, events=events), dataset, dataset.root)


def test_fixed_query_cannot_be_dispatched_twice(replay, dataset):
    fixed = trial(dataset, "B0")
    second = trial(dataset, "B0", key="b")
    doubled = replace(
        fixed,
        events=fixed.events + second.events,
        usage={"local_tool_calls": 2},
    )
    with pytest.raises(ValueError, match="配对"):
        replay.replay(doubled, dataset, dataset.root)


def test_parallel_dispatch_order_and_deferred_scoring(replay, dataset, monkeypatch):
    first = trial(dataset)
    second = trial(dataset, query="beta", hits=("q",), key="b")
    combined = replace(
        first,
        events=(first.events[0], second.events[0], second.events[1], first.events[1]),
        usage={"local_tool_calls": 2},
    )
    p, q = (passage_evidence_id(doc) for doc in dataset.corpora["sample"].documents)
    observed = []

    def search(query):
        observed.append(query.terms)
        return SimpleNamespace(
            ranking=Ranking(
                method="rerank",
                limit=5,
                candidate_ids=(q, p),
                returned_ids=(q, p),
                channels=Channels(
                    bm25=(p,),
                    embedding=(q,),
                    depth=32,
                    rrf_k=60,
                    encoded_passages=2,
                    encoded_queries=1,
                ),
                rerank=RerankStep(before_ids=(p, q), duration_ms=0, pairs=2),
            )
        )

    def labels(_):
        assert observed == [("alpha",), ("beta",), ("alpha",)]
        return {"synthetic": label()}

    monkeypatch.setattr(
        LocalCorpus, "with_retrieval", lambda *_: SimpleNamespace(search_ranked=search)
    )
    monkeypatch.setattr(FrozenDataset, "labels", labels)
    controls = [replace(first, group="schedule"), trial(dataset, "A1"), trial(dataset, "B1")]
    trials = [combined, *controls, trial(dataset, "B0")]
    rows = replay.experiment(dataset, trials, dataset.root)
    assert len(rows) == len(replay.MODES) * 2
    ranks = {r["mode"]: r["ranks"] for r in rows if r["strategy"] == "F"}
    assert ranks == {
        "baseline": [[1], []],
        "bm25": [[1], [1]],
        "embedding": [[], []],
        "rrf": [[1], [1]],
        "rerank": [[2], [2]],
    }


def label():
    return Label(
        id="synthetic",
        status="draft",
        aspects=(Aspect(id="a", patterns=("alpha",), source_groups=(("p",),)),),
    )


@pytest.mark.parametrize("ranks", [(0,), (6,), (True,), (1.0,), (1, 1)])
def test_discounted_gain_requires_distinct_integer_ranks_at_five(replay, ranks):
    with pytest.raises(ValueError, match="名次"):
        replay.discounted_gain(ranks)


def test_rank_validation_is_per_query_and_allows_empty_results(replay):
    ids = {"p": "target"}
    for order in (("target", "target"), ("x", "x"), tuple("abcdef")):
        with pytest.raises(ValueError, match="排名上限"):
            replay.metrics(label(), ids, [order])
    order = ("a", "b", "c", "d", "target")
    row = replay.metrics(label(), ids, [order, (), order])
    assert row["ranks"] == [[5], [], [5]]
    assert row["hits"] == row["covered"] == row["required"] == 1
    assert row["mrr"] == pytest.approx(2 / 15)
    assert row["ndcg"] == pytest.approx(2 * replay.discounted_gain([5]) / 3)
