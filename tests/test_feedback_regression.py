"""Public diagnostic record, never a quality benchmark or an input to the agents."""

import json
import runpy
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1] / "examples/phase10"


def test_regression_accounting_and_scope():
    record = json.loads((ROOT / "feedback-regression.json").read_bytes())
    live, check = record["live"], record["local_check"]
    assert record["case"] == "feedback-regression"
    assert live["audit_complete"] and live["budget_ok"] and not live["budget_issues"]
    assert live["purpose"] == "regression" and live["human_success"] is live["coverage"] is None
    assert live["status"] == "partial" and live["stop_reason"] == "incomplete_comparison"
    assert live["grounded_facts_per_paper"] == [3, 2] and not live["structure_complete"]
    assert live["input_tokens"] + live["output_tokens"] == live["token_budget_accounted"] == 25849
    assert live["model_calls"] == len(live["calls"]) == 6
    for key in ("input_tokens", "output_tokens"):
        assert sum(row[key] for row in live["calls"]) == live[key]
    assert live["local_tool_calls"] == len(check["searches"]) == 4
    assert live["external_tool_calls"] == check["new_model_requests"] == 0
    assert not check["generation_repeated"] and check["candidate_order_reproduced"]
    assert live["candidate_windows"] == 218 and live["returned_windows"] == 19
    assert live["selected_windows"] == 8 and live["context_status"] == "verified"
    assert live["citation_valid"] == live["citation_total"] == len(live["citation_spans"]) == 7
    old, new = [set(map(tuple, check[k])) for k in ("original_writer_spans", "reselected_spans")]
    assert len(old) == len(new) == 8 and len(new - old) == 4
    assert set(map(tuple, live["citation_spans"])) <= old
    assert {k[0] for k in old} == {k[0] for k in new} == {"2210.03629", "2303.11366"}
    assert [s["ranks_before_promotion"][1] for s in check["searches"]] == [18, 32, 14, 12]
    first, last = check["same_draft_projections"]
    assert (first["single_paper_facts"], last["single_paper_facts"]) == (8, 10)
    for d in (first, last):
        assert d["first_claim_only"] == 5 and d["grouped"] == d["single_paper_facts"]
        assert d["grouped"] == d["first_claim_only"] + len(set(d["recovered_claim_ids"]))
    assert not first["has_conditions"] and last["has_conditions"]
    assert "ev-" not in str(record) and "run.sqlite3" not in str(record)


def test_check_refuses_unrelated_archive_before_opening_database(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT.parents[1] / "benchmarks"))
    module = runpy.run_path(str(ROOT / "check_regression.py"))
    (tmp_path / "report.json").write_text("{}", encoding="utf-8")
    with pytest.raises(ValueError, match="report digest"):
        module["inspect_run"](tmp_path, [])
    assert not (tmp_path / "run.sqlite3").exists()


def test_context_record_keeps_post_hoc_spans_separate_from_live_results():
    module = runpy.run_path(str(ROOT / "context_probe.py"))
    data = json.loads((ROOT / "context-probe.json").read_bytes())
    check = json.loads((ROOT / "feedback-regression.json").read_bytes())["local_check"]
    assert data["post_hoc_spans"] == module["PROBES"]
    assert data["paid_requests"] == 0 and not data["generation_repeated"]
    assert data["context_policy"] == check["context_policy"]
    runs = data["runs"]
    assert set(runs) == {"bm25", "embedding", "rrf", "rerank"}
    assert runs["bm25"]["legacy_context"] == check["original_writer_spans"]
    assert runs["bm25"]["ranked_context"] == check["reselected_spans"]
    for mode, row in runs.items():
        assert row["retriever"]["mode"] == mode and len(row["searches"]) == 4
        assert sum(s["encoded_passages"] for s in row["searches"]) == (0 if mode == "bm25" else 254)
        for k in ("legacy_context", "ranked_context"):
            assert len(set(map(tuple, row[k]))) == row["unique_windows"][k] == 8
            assert {s[0] for s in row[k]} == {"2210.03629", "2303.11366"}
            contained = {
                key for key, span in module["PROBES"].items() if module["contains"](row[k], span)
            }
            assert set(row["contained"][k]) == contained
            assert (
                contained <= set(row["contained"]["returned"]) <= set(row["contained"]["candidate"])
            )
    assert (
        runs["rrf"]["unique_windows"]["candidate"] == runs["rerank"]["unique_windows"]["candidate"]
    )
    for rrf, ce in zip(runs["rrf"]["searches"], runs["rerank"]["searches"], strict=True):
        assert ce["reranked_pairs"] == ce["candidates"] == rrf["candidates"]
    contains = module["contains"]
    assert not contains([["a", 1, 10, 15], ["a", 1, 15, 20]], ["a", 1, 10, 20])
    assert not contains([["a", 2, 10, 20]], ["a", 1, 10, 20])
    assert contains([["a", 1, 10, 20]], ["a", 1, 10, 20])
