import json
from importlib import import_module
from pathlib import Path
from types import SimpleNamespace

import pytest
from test_probe_depth import Encoder, Scorer, cli_args, paper

from researchos.evaluation.dataset import Aspect, Label
from researchos.providers.strategies import fixed_query
from researchos.tools import hybrid


@pytest.fixture
def probe(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "examples/phase11"))
    return import_module("probe_queries")


def annotation():
    return Label(
        id="PRIVATE",
        status="draft",
        aspects=(
            Aspect(id="X", patterns=("x",), source_groups=(("p09",), ("p08", "p03"))),
            Aspect(id="Y", patterns=("y",), source_groups=(("p03",),)),
        ),
    )


@pytest.mark.parametrize("i", range(1, 5))
def test_order_and_pair_integrity_for_every_rotation(probe, i, monkeypatch):
    base = paper(10)
    encoder, ranker = Encoder(), Scorer()
    recorded = []
    score = hybrid.HybridIndex.rerank_candidates

    def observe(index, positions, text, model, check=None):
        recorded.append((tuple(positions), text))
        return score(index, positions, text, model, check)

    monkeypatch.setattr(hybrid.HybridIndex, "rerank_candidates", observe)
    raw = "Term? Term! 2026"
    obs = probe.observe(base, probe.PREFIX + raw, encoder, ranker, i)
    assert encoder.queries == (["term", raw] if i % 2 else [raw, "term"])
    assert obs.encoded == 10 and not obs.truncated
    assert len(recorded) == 4 and len({order for order, _ in recorded}) == 1
    expected = probe.CE[i - 1 :] + probe.CE[: i - 1]
    assert tuple(obs.ranked) == expected
    assert [text for _, text in recorded] == [
        raw if key.endswith("1") else "term" for key in expected
    ]
    direct = hybrid.HybridIndex(base.documents, None, "rerank", Encoder(), ranker)
    rank = direct.search(fixed_query(raw).query).ranking
    assert rank.rerank.before_ids == obs.pool["r0"].order
    assert rank.candidate_ids == obs.ranked["s00"].order
    row = probe.describe(i, "synthesis", annotation(), obs)
    assert row["targets"] == 3 and row["required"] == 2
    assert row["arms"]["s00"]["covered"] == 1
    assert row["shared_targets_at_k"]["s00_s11"] == 2
    assert "PRIVATE" not in json.dumps(row)


def test_only_dense_queries_change_with_truncation_and_controlled_membership(probe):
    class Switch(Encoder):
        def encode(self, texts, *, query):
            if query:
                return [(1.0, 0.0)] if "?" not in texts[0] else [(0.0, 1.0)]
            return [(1.0, 0.0) if int(text[-2:]) < 20 else (0.0, 1.0) for text in texts]

    text = "one two three four five six seven eight nine ten eleven twelve thirteen?"
    obs = probe.observe(paper(40), probe.PREFIX + text, Switch(), Scorer(), 1)
    assert obs.truncated
    assert len(set(obs.pool["r0"].order) ^ set(obs.pool["r1"].order)) == 16
    for arm in probe.CE:
        assert set(obs.ranked[arm].order) == set(obs.pool["r" + arm[1]].order)


def test_no_labels_until_all_questions_finish(probe, monkeypatch, tmp_path):
    encoder = Encoder()
    log = []

    class Record(Scorer):
        def score(self, query, passages):
            log.extend(passages)
            return super().score(query, passages)

    tasks = [
        SimpleNamespace(id=str(i), question=probe.PREFIX + "Term?", category="synthesis")
        for i in range(2)
    ]

    def labels():
        assert len(log) == 1 + 2 * 4 * 10
        return {t.id: annotation() for t in tasks}

    fake = SimpleNamespace(
        tasks=tasks,
        labels=labels,
        corpus_for=lambda _: paper(10),
        manifest=SimpleNamespace(sha256={}),
    )
    monkeypatch.setattr(probe, "legacy_dataset", lambda _: fake)
    monkeypatch.setattr(probe.embedding, "local_encoder", lambda _: encoder)
    monkeypatch.setattr(probe.reranker, "local_reranker", lambda _: Record())
    monkeypatch.setattr(probe, "version", lambda _: "testing")
    result = probe.probe(tmp_path, tmp_path, tmp_path)
    assert result["pairs"] == 80 and result["rrf_calls"] == 4 and result["ce_calls"] == 8
    assert result["paid_requests"] == 0 and "PRIVATE" not in json.dumps(result)


def test_guard_corpus_and_output_before_loading_weights(probe, tmp_path, monkeypatch):
    with pytest.raises(ValueError):
        probe.observe(paper(8), "not a pinned question", Encoder(), Scorer(), 1)
    monkeypatch.setattr(probe.embedding, "local_encoder", lambda _: pytest.fail("opened model"))
    out = tmp_path / "results.json"
    args = cli_args(tmp_path, out)
    with pytest.raises(SystemExit):
        probe.main(args)
    assert not out.exists()
    out.write_text("keep")
    with pytest.raises(SystemExit):
        probe.main(args)
    assert out.read_text() == "keep"
