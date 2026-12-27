"""Audit the published paired replay without loading weights or contacting a service."""

import json
import re
from hashlib import sha256
from pathlib import Path

import pytest

from researchos.tools import embedding, reranker
from researchos.tools.hybrid import profile

ROOT = Path(__file__).resolve().parents[1] / "examples" / "phase9"


def recorded(name):
    return json.loads((ROOT / name).read_bytes())


def test_rerank_pdf_replays_the_same_locators_and_records_only_spans():
    before = recorded("pdf-retrieval.json")
    result = recorded("pdf-rerank.json")
    for field in ("arxiv", "sha256", "pages", "model", "query"):
        assert result[field] == before[field]
    assert result["reranker"] == reranker.MODEL_ID
    assert result["rrf_spans"] == before["searches"]["rrf"]["verified_spans"]
    assert 0 < result["rerank_ms"] <= result["search_ms"]
    assert 5 <= result["pairs"] <= 2 * profile("rerank")["channel_depth"]
    for arm in ("rrf_spans", "rerank_spans"):
        assert len(result[arm]) == len(set(map(tuple, result[arm]))) == 5
        for page, left, right in result[arm]:
            assert 1 <= page <= result["pages"] and 0 <= left < right


def test_rerank_record_pins_inputs_models_and_real_work():
    data = recorded("qasper-06-rerank.json")
    original = recorded("qasper-06.json")
    assert data["source_sha256"] == {
        name: sha256((ROOT / name).read_bytes().replace(b"\r\n", b"\n")).hexdigest()
        for name in ("qasper-06.json", "qasper-06-retrieval.json")
    }
    assert data["dataset_sha256"] == original["dataset"]["sha256"]
    assert data["model_sha256"] == {"embedding": embedding.FILES, "reranker": reranker.FILES}
    assert data["profile"] == profile("rerank")
    assert data["mode"] == "recorded_queries_only" and data["paid_requests"] == 0
    assert data["task"] == "qasper-06" and data["limit"] == 5
    rows = data["queries"]
    assert len(rows) == data["local_searches"] == 4
    assert [(r["round"], r["task"]) for r in rows] == [
        (step["round"], step["task"]) for step in original["checks"]
    ]
    for name in ("search_ms", "rerank_ms", "encoded_passages", "encoded_queries", "pairs"):
        assert data[name] == pytest.approx(sum(row[name] for row in rows))
    assert data["encoded_queries"] == 4
    assert data["encoded_passages"] == data["document_count"]
    assert data["setup_ms"] >= 0
    for row in rows:
        assert 0 <= row["rerank_ms"] <= row["search_ms"]
        assert row["encoded_queries"] == 1
        assert not {"terms", "query", "text", "body", "answer", "passages"}.intersection(row)


def test_rerank_record_changes_only_order_and_recomputes_coverage():
    data = recorded("qasper-06-rerank.json")
    prior = recorded("qasper-06-retrieval.json")["results"]["rrf"]
    original = recorded("qasper-06.json")["diagnostic"]
    groups = data["source_groups"]
    targets = {doc for aspect in groups for group in aspect for doc in group}
    assert targets == set(original["target_ids"])
    assert len(groups) == original["required"]
    candidates = set()
    returned = {"before": set(), "after": set()}
    for row, reference in zip(data["queries"], prior["queries"], strict=True):
        scores = {}
        for channel in (row["bm25"], row["embedding"]):
            assert len(set(channel)) == len(channel) <= data["profile"]["channel_depth"]
            for rank, doc in enumerate(channel, 1):
                assert re.fullmatch(r"p\d+", doc)
                scores[doc] = scores.get(doc, 0.0) + 1 / (data["profile"]["rrf_k"] + rank)
        assert row["before"]["order"] == sorted(scores, key=lambda d: (-scores[d], d))
        assert len(scores) == row["candidates"] == row["pairs"] == reference["candidates"]
        assert row["missing_targets"] == sorted(targets - scores.keys())
        assert row["before"]["target_ranks"] == reference["target_ranks"]
        assert row["before"]["returned"] == reference["returned"]
        candidates.update(scores)
        for arm, hits in returned.items():
            order = row[arm]["order"]
            assert len(order) == len(scores) and set(order) == scores.keys()
            assert row[arm]["returned"] == order[: data["limit"]]
            assert row[arm]["target_ranks"] == {
                doc: order.index(doc) + 1 if doc in order else None for doc in targets
            }
            hits.update(row[arm]["returned"])
    assert len(candidates) == data["unique_candidates"] == prior["unique_candidates"]
    assert data["missing_targets"] == sorted(targets - candidates)
    assert data["before"]["recall"] == prior["recall"]
    for arm, hits in returned.items():
        assert data[arm]["unique_returned"] == len(hits)
        covered = sum(all(hits.intersection(g) for g in aspect) for aspect in groups)
        assert data[arm]["recall"] == {
            "targets": len(targets),
            "candidate_hits": len(targets & candidates),
            "returned_hits": len(targets & hits),
            "required": len(groups),
            "covered": covered,
            "candidate_recall": len(targets & candidates) / len(targets),
            "recall_at_k": len(targets & hits) / len(targets),
            "aspect_coverage": covered / len(groups),
        }
