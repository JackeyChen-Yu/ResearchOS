"""Synthetic-only E5-pool replay checks. No production weights or archives."""

import json
from collections.abc import Sequence
from hashlib import sha256
from importlib import import_module
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest
from test_probe_batching import Recording, annotation
from test_probe_depth import Encoder, cli_args, paper

from researchos.evaluation.batch import digest_json
from researchos.evaluation.dataset import Aspect, Corpus, FrozenDataset, Label, PublicTask, freeze
from researchos.tools import embedding, inference, reranker


@pytest.fixture
def probe(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> ModuleType:
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "examples/phase11"))
    monkeypatch.setattr(inference, "version", lambda _: "1.2.3")
    module = import_module("probe_dense_rerank")
    monkeypatch.setattr(module, "SOURCE", tmp_path / "synthetic-lineage.json")
    return module


def replay(
    probe: ModuleType,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    scorer: reranker.Reranker,
    size: int,
) -> Any:
    encoder = Encoder()
    monkeypatch.setattr(embedding, "local_encoder", lambda _: encoder)
    monkeypatch.setattr(reranker, "local_reranker", lambda _: scorer)
    base, question = paper(size), probe.PREFIX + "Term?"
    obs = probe.lineage.observe(base, question, tmp_path, tmp_path)
    expected = digest_json([obs.sparse, obs.dense, obs.before, obs.after])
    encoder.queries.clear()
    if isinstance(scorer, Recording):
        scorer.calls.clear()
    trial = probe.observe(base, question, tmp_path, scorer, expected)
    assert trial.original == obs and encoder.queries == ["term"]
    assert trial.full_pairs == size and trial.dense_pairs == min(32, size)
    return trial


def test_filter_does_not_reuse_full_scores_or_change_pointwise_order(
    probe: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    scorer = Recording()
    trial = replay(probe, tmp_path, monkeypatch, scorer, 40)
    assert [len(batch) for _, batch in scorer.calls] == [8] * 9
    assert all(q == "term" for q, _ in scorer.calls)
    assert trial.filtered == trial.retied == trial.dense_ce and trial.changed_scores == 0
    obs = trial.original
    assert obs.after[:5] == tuple(obs.ids[f"p{i}"] for i in range(39, 34, -1))
    assert trial.filtered[:5] == tuple(obs.ids[f"p{i}"] for i in range(31, 26, -1))
    label = Label(
        id="private",
        status="draft",
        aspects=(
            Aspect(id="joint", patterns=("x",), source_groups=(("p31",), ("p27",))),
            Aspect(id="either", patterns=("x",), source_groups=(("p01", "p30"),)),
            Aspect(id="incomplete", patterns=("x",), source_groups=(("p31",), ("p26",))),
        ),
    )
    reference = probe.lineage.describe(1, "synthesis", label, obs)
    row = probe.describe(1, "synthesis", label, trial, reference)
    assert row["retied"] == []
    assert row["filtered_covered"] == row["dense_covered"] == row["retied_covered"] == 2
    assert [obs.before[i - 1] for i in row["dense_ce"]] == list(trial.dense_ce)
    reference["pool"][0][-1] = not reference["pool"][0][-1]
    with pytest.raises(ValueError, match="Source task"):
        probe.describe(1, "synthesis", label, trial, reference)


def test_ties_preserve_input_order_without_logit_changes(
    probe: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    class Tied:
        def score(self, query: str, passages: Sequence[str]) -> list[float]:
            return [1.0] * len(passages)

    trial = replay(probe, tmp_path, monkeypatch, Tied(), 40)
    obs = trial.original
    assert trial.filtered != trial.retied == trial.dense_ce == obs.dense
    assert trial.filtered == tuple(key for key in obs.before if key in obs.dense)
    assert trial.changed_scores == 0
    label = Label(
        id="private",
        status="draft",
        aspects=(Aspect(id="first", patterns=("x",), source_groups=(("p00",),)),),
    )
    reference = probe.lineage.describe(1, "fact_check", label, obs)
    row = probe.describe(1, "fact_check", label, trial, reference)
    assert row["retied"] == row["dense_ce"] and len(row["retied"]) == 32
    assert row["filtered_covered"] == 0 and row["retied_covered"] == row["dense_covered"] == 1


def test_fresh_scores_can_change_order_without_ties(
    probe: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    class BatchAware:
        def score(self, query: str, passages: Sequence[str]) -> list[float]:
            bonus = 100 if len(passages) < 8 else 0
            return [float(p[-2:]) + bonus for p in passages]

    # The five longest passages in the final partial batch are all E5 members.
    trial = replay(probe, tmp_path, monkeypatch, BatchAware(), 37)
    assert trial.changed_scores == 5
    assert trial.filtered == trial.retied and trial.retied[:5] != trial.dense_ce[:5]


def test_bad_order_stops_before_dense_scoring(
    probe: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(embedding, "local_encoder", lambda _: Encoder())
    scorer = Recording()
    with pytest.raises(ValueError, match="order differs"):
        probe.observe(paper(40), probe.PREFIX + "Term?", tmp_path, scorer, "0" * 64)
    assert [len(batch) for _, batch in scorer.calls] == [8] * 5


def test_all_searches_before_labels_and_source_bound_anonymous_export(
    probe: ModuleType,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    tasks = tuple(
        PublicTask(
            id=f"private-{i}",
            question=probe.PREFIX + "Term?",
            topic_group=f"private-{i}",
            category="fact_check" if i < 12 else "synthesis",
            split="frozen",
            corpus_id="private",
        )
        for i in range(20)
    )
    frozen = freeze(
        tmp_path / "private-data",
        tasks,
        (Corpus(id="private", documents=paper(40).documents),),
        tuple(annotation(task.id) for task in tasks),
        version="synthetic",
    )
    encoder, scorer = Encoder(), Recording()
    monkeypatch.setattr(embedding, "local_encoder", lambda _: encoder)
    monkeypatch.setattr(reranker, "local_reranker", lambda _: scorer)
    monkeypatch.setattr(probe, "legacy_dataset", lambda _: frozen)
    monkeypatch.setattr(probe.lineage, "legacy_dataset", lambda _: frozen)
    source = probe.lineage.probe(frozen.root, tmp_path, tmp_path)
    probe.SOURCE.write_text(json.dumps(source), encoding="utf-8")
    encoder.queries.clear()
    scorer.calls.clear()
    original = frozen.labels

    def delayed(_: FrozenDataset) -> dict[str, Label]:
        assert encoder.queries == ["term"] * 20
        assert [len(batch) for _, batch in scorer.calls] == [8] * 9 * 20
        return original()

    monkeypatch.setattr(FrozenDataset, "labels", delayed)
    out = tmp_path / "result.json"
    probe.main(cli_args(frozen.root, out))
    logs = capsys.readouterr()
    text = out.read_text(encoding="utf-8")
    for term in ("private", "ev-", "term?", "p00", "p09", str(tmp_path).lower()):
        assert term not in (text + logs.out + logs.err).lower()
    result = json.loads(text)
    assert result["schema"] == "m9-dense-rerank-v1" and result["k"] == 5
    assert result["lineage_sha256"] == sha256(probe.SOURCE.read_bytes()).hexdigest()
    assert result["local_searches"] == len(result["tasks"]) == 20 and result["paid_requests"] == 0
    assert result["full_pairs"] == 20 * 40 and result["dense_pairs"] == 20 * 32
    assert [t["number"] for t in result["tasks"]] == list(range(1, 21))
    assert all(t["changed_scores"] == 0 and len(t["dense_ce"]) == 32 for t in result["tasks"])
    source["model_sha256"] = {}
    probe.SOURCE.write_text(json.dumps(source), encoding="utf-8")
    with pytest.raises(ValueError, match="inference controls"):
        probe.probe(frozen.root, tmp_path, tmp_path)
    monkeypatch.setattr(reranker, "local_reranker", lambda _: pytest.fail("model"))
    monkeypatch.setattr(reranker, "BATCH", 4)
    with pytest.raises(ValueError, match="development controls"):
        probe.probe(frozen.root, tmp_path, tmp_path)


def test_unknown_dataset_and_existing_output_rejected_before_loading_models(
    probe: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(reranker, "local_reranker", lambda _: pytest.fail("model"))
    out = tmp_path / "result.json"
    args = cli_args(tmp_path, out)
    (tmp_path / "manifest.json").write_text(
        json.dumps({"version": "other", "sha256": {}, "split_counts": {"frozen": 20}})
    )
    with pytest.raises(SystemExit):
        probe.main(args)
    assert not out.exists()
    monkeypatch.setattr(probe, "legacy_dataset", lambda _: pytest.fail("dataset"))
    out.write_bytes(b"keep")
    with pytest.raises(SystemExit):
        probe.main(args)
    assert out.read_bytes() == b"keep"
