import json
from pathlib import Path

from researchos.evaluation.diagnostics import Diagnostic, outcome
from researchos.retrieval import DraftStep, RetrievalTrace, SearchStep


def test_unknown_ranking_and_no_search_are_not_retrieval_misses():
    key = "ev-" + "1" * 16
    assert outcome(key, RetrievalTrace(searches=(), complete_ranking=False)) == "unknown"
    assert outcome(key, RetrievalTrace(searches=(), complete_ranking=True)) == "not_searched"


def test_returned_merged_and_sent_are_distinct_stages():
    key = "ev-" + "2" * 16
    step = SearchStep(
        method="pdf_bm25",
        candidate_ids=(key,),
        returned_ids=(key,),
        limit=1,
        round=1,
        task=1,
        supplement=False,
        duration_ms=0,
        merged_ids=(),
    )
    draft = DraftStep(attempt=1, selected_ids=(), cited_ids=(), rejected_ids=())
    trace = RetrievalTrace(searches=(step,), complete_ranking=True, drafts=(draft,))
    assert outcome(key, trace) == "not_merged"
    merged = step.model_copy(update={"merged_ids": (key,)})
    assert outcome(key, trace.model_copy(update={"searches": (merged,)})) == "not_selected"


def test_public_live_record_has_consistent_evidence_ranks_and_request_totals():
    source = Path(__file__).resolve().parents[1] / "examples/phase9/qasper-06.json"
    saved = json.loads(source.read_bytes())
    row = Diagnostic.model_validate(saved["diagnostic"])
    assert row.trace.complete_ranking and row.corpus_matches
    assert row.rerank is None
    for field in ("model_calls", "input_tokens", "output_tokens"):
        assert row.usage[field] == sum(request["usage"][field] for request in saved["requests"])
    for doc, key in row.target_ids.items():
        assert outcome(key, row.trace) == row.outcomes[doc]
        for rank, search in zip(row.ranks[doc], row.trace.searches, strict=True):
            if rank is None:
                assert key not in search.candidate_ids
            else:
                assert search.candidate_ids[rank - 1] == key
                assert (key in search.returned_ids) == (rank <= search.limit)
