"""Synthetic retrieval invariants. No benchmark data, model weights or runs are opened."""

import json
from pathlib import Path

import pytest

from researchos.evaluation.dataset import FILES, Aspect, Label
from researchos.providers.strategies import fixed_query
from researchos.tools.local import Channels, Fixture, LocalCorpus, Ranking, RerankStep


@pytest.fixture
def probe(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "examples/phase11"))
    import probe_regression

    return probe_regression


def manifest(root, version, hashes):
    data = {"version": version, "sha256": hashes, "split_counts": {"dev": 0, "frozen": 20}}
    (root / "manifest.json").write_text(json.dumps(data), encoding="utf-8")


@pytest.mark.parametrize("wrong", ["version", *FILES])
def test_reject_other_manifests_before_reading_any_records_or_loading_models(
    probe, tmp_path, wrong
):
    hashes = probe.PINS["files"].copy()
    version = probe.VERSION
    if wrong == "version":
        version = "another-batch"
    else:
        hashes[wrong] = "0" * 64
    manifest(tmp_path, version, hashes)
    with pytest.raises(ValueError, match="仅支持原版"):
        probe.probe(tmp_path, tmp_path, tmp_path)


@pytest.mark.parametrize("name", FILES)
def test_manifest_alone_does_not_authorize_unpinned_bytes(probe, tmp_path, name):
    pins = probe.PINS["files"]
    manifest(tmp_path, probe.VERSION, {name: pins[name], **pins})
    (tmp_path / name).write_bytes(b"incorrect data")
    with pytest.raises(ValueError, match="冻结数据校验失败"):
        probe.legacy_dataset(tmp_path)


def test_fixed_query_baseline_and_bm25_keep_identical_cutoffs(probe, tmp_path):
    base = LocalCorpus(
        [
            Fixture(
                id=f"d{i}",
                title="Example",
                source_type="paper",
                tags=(),
                text=f"keyword {i}",
                canonical_url="https://example.org/paper",
            )
            for i in range(7)
        ]
    )
    query = fixed_query("Answer in English with citations to the supplied passages. Keyword?").query
    assert query.terms == ("keyword",)
    for mode in ("baseline", "bm25"):
        result = probe.search(base, query, mode, tmp_path, tmp_path)
        assert len(result.ranking.candidate_ids) == 7
        assert result.ranking.limit == len(result.ranking.returned_ids) == 5


def test_coverage_requires_all_groups_and_allows_alternatives_without_leaking_labels(probe):
    ids = {name: f"ev-{n:016x}" for n, name in enumerate("abcdefgh")}
    first = Aspect(id="hidden", patterns=("PRIVATE",), source_groups=(("a", "b"),))
    second = Aspect(id="opaque", patterns=("PRIVATE",), source_groups=(("a", "b"), ("c",)))
    label = Label(id="private-id", status="draft", aspects=(first, second))

    def row(keys, record=label):
        order = tuple(ids[key] for key in keys)
        ranking = Ranking(method="lexical", candidate_ids=order, returned_ids=order[:5], limit=5)
        return probe.describe(record, ids, probe.Search(ranking, 0.0, 0.0))

    partial = row("daefgc")
    full = row("a", label.model_copy(update={"aspects": (first,)}))
    miss = row("")
    assert partial["candidates"]["target_ranks"] == [2, 6, None]
    assert partial["candidates"]["outcome"] == "complete"
    assert partial["candidates"]["recall"] == 2 / 3
    assert partial["top_k"]["target_ranks"] == [2, None, None]
    assert partial["top_k"]["outcome"] == "partial"
    assert partial["top_k"]["coverage"] == 1 / 2
    assert miss["top_k"]["rr"] == 0 and miss["top_k"]["outcome"] == "miss"
    summary = probe.summarize([partial, full, miss])
    k = summary["top_k"]
    assert (k["target_hits"], k["targets"], k["recall"]) == (2, 8, 2 / 8)
    assert (k["covered"], k["required"], k["coverage"]) == (2, 5, 2 / 5)
    assert (k["complete"], k["partial"], k["miss"]) == (1, 1, 1)
    assert summary["questions"] == 3 and k["mrr"] == 0.5
    assert summary["candidates"]["target_hits"] == 3
    assert all(key not in json.dumps(partial) for key in ("PRIVATE", "private-id", "hidden", "ev-"))
    with pytest.raises(ValueError, match="标签缺少证据组"):
        probe.describe(
            label,
            {},
            probe.Search(
                Ranking(method="lexical", candidate_ids=(), returned_ids=(), limit=5), 0.0, 0.0
            ),
        )


def test_rerank_accounting_uses_observed_pairs_and_truncates_reciprocal_rank(probe):
    pool = tuple(f"ev-{n:016x}" for n in range(6))
    ranking = Ranking(
        method="rerank",
        limit=5,
        candidate_ids=pool,
        returned_ids=pool[:5],
        channels=Channels(
            bm25=pool[:4],
            embedding=pool[2:],
            depth=32,
            rrf_k=60,
            encoded_passages=8,
            encoded_queries=1,
        ),
        rerank=RerankStep(before_ids=pool[::-1], pairs=6, duration_ms=1.5),
    )
    aspect = Aspect(id="item", patterns=("test",), source_groups=(("target",),))
    label = Label(id="test", status="draft", aspects=(aspect,))
    row = probe.describe(label, {"target": pool[-1]}, probe.Search(ranking, 1.0, 2.0))
    assert row["candidates"]["rr"] == 1 / 6 and row["top_k"]["rr"] == 0
    totals = probe.summarize([row, row])
    assert totals["pairs"] == 12 and totals["rerank_ms"] == 3.0
    assert totals["encoded_passages"] == 16 and totals["encoded_queries"] == 2
    assert totals["local_searches"] == 2 and totals["search_ms"] == 4.0
