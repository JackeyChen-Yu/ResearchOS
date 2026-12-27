"""Unit checks for the post-run scorer. No model output or benchmark runs are generated."""

import pytest

from researchos.contracts import Report
from researchos.evaluation.dataset import Aspect, Label
from researchos.evaluation.diagnostics import Diagnostic, diagnose
from researchos.evaluation.quality import Result, aggregate
from researchos.evaluation.recall import measure, paired_recall, recall_summary, trace_recall
from researchos.evaluation.scoring import CitationAudit, Judgment
from researchos.evidence.ledger import Ledger, digest
from researchos.retrieval import RetrievalTrace, SearchStep
from researchos.storage import write_json
from researchos.tools.local import Fixture

IDS = {doc: f"ev-{doc * 16}" for doc in "abcd"}
LABEL = Label(
    id="test",
    status="draft",
    aspects=(
        Aspect(id="one", patterns=("x",), source_groups=(("a", "b"),)),
        Aspect(id="two", patterns=("y",), source_groups=(("b",), ("c",))),
    ),
)


def search(candidates, limit=1, shared=False, duration=2.0, ids=IDS):
    ranked = tuple(ids[c] for c in candidates)
    return SearchStep(
        method="lexical",
        candidate_ids=ranked,
        returned_ids=ranked[:limit],
        limit=limit,
        round=1,
        task=1,
        supplement=False,
        shared=shared,
        duration_ms=duration,
        merged_ids=ranked[:limit],
    )


def test_unique_evidence_and_alternative_groups_have_different_denominators():
    # The same passage can support two aspects. D is not a target.
    measured = measure(LABEL, IDS, (IDS[k] for k in "dbbc"), (IDS[k] for k in "bbc"))
    assert (measured.targets, measured.candidate_hits, measured.returned_hits) == (3, 2, 2)
    assert (measured.required, measured.covered) == (2, 2)
    assert measured.candidate_recall == measured.recall_at_k == 2 / 3
    assert measured.aspect_coverage == 1
    assert measure(LABEL, IDS, IDS.values(), [IDS["b"]]).covered == 1


def test_no_evidence_annotation_is_not_vacuously_covered():
    label = Label(id="test", status="draft", aspects=(Aspect(id="a", patterns=("x",)),))
    measured = measure(label, IDS, [], [])
    assert measured.required == measured.targets == 0
    assert measured.aspect_coverage is measured.candidate_recall is measured.recall_at_k is None


def test_trace_uses_each_effective_limit_and_unions_actual_returns():
    trace = RetrievalTrace(searches=(search("bad"), search("bdc", limit=2)), complete_ranking=True)
    recall = trace_recall(LABEL, IDS, trace)
    assert recall.candidate_hits == 3
    assert recall.returned_hits == 1
    assert recall.covered == 1
    assert trace_recall(LABEL, {"b": IDS["b"]}, trace) is None
    assert trace_recall(LABEL, IDS, trace.model_copy(update={"complete_ranking": False})) is None
    assert trace_recall(LABEL, IDS, None) is None
    # A candidate observed elsewhere cannot validate a broken per-search record.
    broken = search("a").model_copy(update={"returned_ids": (IDS["b"],)})
    invalid = RetrievalTrace(searches=(broken, search("b")), complete_ranking=True)
    assert trace_recall(LABEL, IDS, invalid) is None


def result(strategy, repeat, steps):
    trace = RetrievalTrace(searches=steps, complete_ranking=True)
    recall = trace_recall(LABEL, IDS, trace)
    shared = sum(step.shared for step in steps)
    usage = {
        "local_tool_calls": len(steps) - shared,
        "shared_local_tool_calls": shared,
        "model_calls": 2,
        "shared_model_calls": 4 if shared else 0,
    }
    common = dict(
        task_id=LABEL.id,
        strategy=strategy,
        repeat=repeat,
        required=2,
        elapsed_seconds=3,
        usage=usage,
    )
    diagnostic = Diagnostic(
        **common,
        stop_reason=None,
        trace=trace,
        corpus_matches=True,
        target_ids=IDS,
        ranks={},
        outcomes={},
        counts={},
        initial_retrieved=None,
        retrieved=None,
        added_evidence=None,
        added_target_ids=None,
        gained_aspects=None,
        recall=recall,
        rerank=paired_recall(LABEL, IDS, trace, recall),
    )
    assert Diagnostic.model_validate_json(diagnostic.model_dump_json()) == diagnostic
    return Result(
        **common,
        diagnostic=diagnostic,
        category="test",
        label_status="draft",
        success=False,
        abstention_expected=False,
    )


def test_micro_averages_keep_unknowns_out_of_recall_but_include_measured_usage():
    run = result("F", 1, (search("bac"), search("c", duration=None)))
    no_search = result("F", 2, ())
    unknown = run.model_copy(update={"repeat": 3, "diagnostic": None})
    metrics = aggregate("F", [run, no_search, unknown])
    indexed = {m.name: m for m in metrics}
    assert indexed["Measurable Retrieval Attempts"].value == 2 / 3
    assert indexed["No Search Attempts"].value == 1 / 2
    assert indexed["Candidate Recall"].value == 3 / 6
    assert indexed["Recall@K"].value == 2 / 6
    assert indexed["Returned Aspect Coverage"].value == 2 / 4
    assert indexed["Search P50 ms"].samples == 1
    assert indexed["Model Requests"].value == 6
    assert indexed["Supported Aspect Coverage"].value == 0
    assert "| F | 2/3 | 3/6 | 2/6 | 2/4 |" in recall_summary(["F"], metrics)[-1]


def test_shared_retrieval_counts_for_recall_but_not_new_latency_or_usage():
    row = result("A1", 1, (search("bc", shared=True),))
    metrics = aggregate("A1", [row])
    indexed = {m.name: m for m in metrics}
    assert indexed["Recall@K"].value == 1 / 3
    assert indexed["Search P50 ms"].value is None
    assert indexed["Search P50 ms"].samples == 0
    assert "| N/A | 3.000 | 0 / 1 | 2 / 4 |" in recall_summary(["A1"], metrics)[-1]
    missing = row.model_copy(update={"usage": {}, "diagnostic": None})
    unknown = recall_summary(["A1"], aggregate("A1", [row, missing]))[-1]
    assert "N/A / N/A" in unknown


def test_invalid_mapping_cannot_silently_reduce_the_target_count():
    with pytest.raises(ValueError):
        measure(LABEL, {}, [], [])
    with pytest.raises(ValueError):
        measure(LABEL, IDS, [], [IDS["a"]])


def reranked(before, after, limit=1, shared=False, ids=IDS):
    step = search(after, limit=limit, shared=shared, ids=ids)
    return SearchStep.model_validate(
        {
            **step.model_dump(),
            "method": "rerank",
            "channels": {
                "bm25": step.candidate_ids,
                "embedding": step.candidate_ids,
                "depth": 32,
                "rrf_k": 60,
                "encoded_passages": 0,
                "encoded_queries": 1,
            },
            "rerank": {
                "before_ids": [ids[x] for x in before],
                "pairs": len(before),
                "duration_ms": 1.125,
            },
        }
    )


def test_rerank_uses_each_k_and_distinguishes_unique_recall_from_work():
    first = reranked("db", "bd")
    row = result("F", 1, (first, reranked("dbc", "bcd", limit=2)))
    pair = row.diagnostic.rerank
    assert pair.before.returned_hits == 1 and pair.before.covered == 1
    assert pair.after.returned_hits == 2 and pair.after.covered == 2
    assert pair.after == row.diagnostic.recall
    assert pair.outside_pool == 1
    assert pair.pairs == 5 and pair.duration_ms == 2.25
    # A missing attempt cannot be attributed to the reranker.
    missing = row.model_copy(update={"repeat": 2, "diagnostic": None})
    metrics = aggregate("F", (row, missing))
    values = {m.name: m.value for m in metrics}
    assert values["Paired Rerank Attempts"] == 1 / 2
    assert values["Before Rerank Recall@K"] == 1 / 3
    assert values["After Rerank Recall@K"] == 2 / 3
    assert values["Outside Pool Targets"] == 1
    assert values["Rerank Pairs"] == 5 and values["Rerank ms"] == 2.25
    assert recall_summary(["F"], metrics)[-1] == "| F | 1/2 | 1/3 | 2/3 | 1/3 | 5 | 2.250 |"


def test_shared_rerank_and_missing_ranks_do_not_invent_computation():
    step = reranked("bd", "db", shared=True)
    row = result("A1", 1, (step,))
    pair = row.diagnostic.rerank
    assert pair.before.returned_hits == 1 and pair.after.returned_hits == 0
    assert pair.pairs == pair.duration_ms == 0
    values = {m.name: m.value for m in aggregate("A1", (row,))}
    assert values["Rerank Pairs"] == values["Rerank ms"] == 0
    assert result("A1", 1, (step, search("ac"))).diagnostic.rerank is None
    incomplete = row.diagnostic.trace.model_copy(update={"complete_ranking": False})
    assert paired_recall(LABEL, IDS, incomplete, pair.after) is None
    assert paired_recall(LABEL, IDS, row.diagnostic.trace, None) is None
    assert result("F", 1, ()).diagnostic.rerank is None


def test_diagnose_only_exports_comparison_for_matching_corpus(tmp_path):
    docs = {
        doc: Fixture(
            id=doc,
            title="Private title",
            text=f"Test text {doc}",
            tags=(),
            source_type="paper",
            canonical_url="https://example.org/test",
        )
        for doc in IDS
    }
    audit = CitationAudit(Ledger(), docs)
    ids = {k: audit.ledger.register("test", doc) for k, doc in docs.items()}
    trace = RetrievalTrace(searches=(reranked("db", "bd", ids=ids),), complete_ranking=True)
    write_json(tmp_path / "retrieval.json", trace.model_dump(mode="json"))
    report = Report(
        title="Test",
        question="Private question",
        mode="live",
        status="partial",
        stop_reason="model_budget",
    )
    args = (tmp_path, LABEL, "F", 1, 1.0, {}, report, audit, Judgment(required=2), set())
    write_json(tmp_path / "manifest.json", {"dataset_hash": "wrong"})
    assert diagnose(*args).rerank is None
    checksum = digest("\n".join(doc.model_dump_json() for doc in docs.values()))
    write_json(tmp_path / "manifest.json", {"dataset_hash": checksum})
    row = diagnose(*args)
    assert row.rerank.before.returned_hits == 0 and row.rerank.after.returned_hits == 1
    assert "Private" not in row.model_dump_json() and "Test text" not in row.model_dump_json()
