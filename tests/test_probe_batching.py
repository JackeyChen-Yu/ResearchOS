"""Synthetic-only CE batching checks. Never open a model or a real question set."""

import json
from collections.abc import Sequence
from importlib import import_module
from math import ceil
from pathlib import Path
from types import ModuleType

import pytest
from test_probe_depth import Encoder, Scorer, cli_args, paper

from researchos.evaluation.dataset import Aspect, Corpus, FrozenDataset, Label, PublicTask, freeze
from researchos.providers.strategies import fixed_query
from researchos.tools import embedding, hybrid, reranker


@pytest.fixture
def probe(monkeypatch: pytest.MonkeyPatch) -> ModuleType:
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "examples/phase11"))
    return import_module("probe_batching")


def annotation(key: str = "private") -> Label:
    return Label(
        id=key,
        status="draft",
        aspects=(
            Aspect(id="x", patterns=("x",), source_groups=(("p00",), ("p09",))),
            Aspect(id="y", patterns=("y",), source_groups=(("p00", "p05"),)),
            Aspect(id="z", patterns=("z",), source_groups=(("p09",),)),
        ),
    )


class Recording(Scorer):
    def __init__(self) -> None:
        self.calls: list[tuple[str, tuple[str, ...]]] = []

    def score(self, query: str, passages: Sequence[str]) -> list[float]:
        self.calls.append((query, tuple(passages)))
        return super().score(query, passages)


@pytest.mark.parametrize("number", [1, 2])
@pytest.mark.parametrize("size", [4, 8, 9, 40])
def test_same_query_passages_length_buckets_and_production_order(
    probe: ModuleType, number: int, size: int
) -> None:
    base = paper(size)
    encoder, scorer = Encoder(), Recording()
    text = probe.PREFIX + "Term? Term! 2026"
    obs = probe.observe(base, text, encoder, scorer, number)
    assert encoder.queries == ["term"] and all(q == "term" for q, _ in scorer.calls)
    arms = ("batch", "single") if number == 1 else ("single", "batch")
    assert tuple(obs.trials) == arms
    n = len(obs.pool)
    assert n == size
    assert obs.trials["batch"].score_calls == ceil(n / 8)
    assert obs.trials["single"].score_calls == n
    first = obs.trials[arms[0]].score_calls
    a, b = (
        [texts for _, texts in scorer.calls[:first]],
        [texts for _, texts in scorer.calls[first:]],
    )
    multi, singles = (a, b) if number == 1 else (b, a)
    assert [len(batch) for batch in multi] == [min(8, n - i) for i in range(0, n, 8)]
    assert [(text,) for batch in multi for text in batch] == singles
    direct = hybrid.HybridIndex(base.documents, None, "rerank", Encoder(), Scorer())
    actual = direct.search(fixed_query(text).query).ranking
    assert actual.rerank and actual.rerank.before_ids == obs.pool
    assert actual.candidate_ids == obs.trials["batch"].order == obs.trials["single"].order
    assert reranker.BATCH == 8
    if size < 5:
        label = Label(
            id="private",
            status="draft",
            aspects=(annotation().aspects[0].model_copy(update={"source_groups": (("p00",),)}),),
        )
        row = probe.describe(number, "fact_check", label, obs)
        assert row["top5_overlap"] == probe.summarize([row])["top5_slots"] == 4
        assert probe.summarize([row])["questions_with_top5_change"] == 0


@pytest.mark.parametrize(
    ("doc", "extra", "moved", "inversions", "top_positions", "overlap"),
    [
        ("00", 0.0, 0, 0, 0, 5),
        ("00", 1e-14, 0, 0, 0, 5),
        ("08", 1.5, 2, 1, 2, 5),
        ("00", 10.0, 10, 9, 5, 4),
    ],
)
def test_count_logits_by_identity_separately_from_ranks_and_top_set(
    probe: ModuleType,
    doc: str,
    extra: float,
    moved: int,
    inversions: int,
    top_positions: int,
    overlap: int,
) -> None:
    class Change(Scorer):
        def score(self, query: str, passages: Sequence[str]) -> list[float]:
            scores = super().score(query, passages)
            if len(passages) == 1 and passages[0].endswith(doc):
                scores[0] += extra
            return scores

    obs = probe.observe(paper(10), probe.PREFIX + "Term?", Encoder(), Change(), 1)
    row = probe.describe(1, "synthesis", annotation(), obs)
    assert row["targets"] == row["required"] == row["pool_covered"] == 3
    assert row["changed_scores"] == int(extra != 0) and row["max_abs_change"] == extra
    assert row["order_pairs"] == 45 and row["inversions"] == inversions
    assert row["changed_ranks"] == moved and row["changed_top5_positions"] == top_positions
    assert row["top5_overlap"] == overlap
    summary = probe.summarize([row])
    assert summary["questions_with_rank_change"] == int(moved > 0)
    assert summary["questions_with_top5_change"] == int(overlap < 5)
    assert summary["questions_with_top5_position_change"] == int(top_positions > 0)
    assert summary["questions_with_score_change"] == int(extra != 0)
    if overlap < 5:
        batch, single = (row["arms"][a] for a in ("batch", "single"))
        assert batch["ranks"] == [1, 5, 10] and single["ranks"] == [1, 2, 6]
        assert batch["hits"] == single["hits"] == 2 and row["shared_targets_at_k"] == 1
        assert batch["covered"] == 2 and single["covered"] == 3
        assert summary["arms"]["batch"]["coverage"] == 2 / 3
        assert summary["arms"]["single"]["coverage"] == 1


def test_singleton_ties_use_the_initial_rrf_order(probe: ModuleType) -> None:
    class Tied(Scorer):
        def score(self, query: str, passages: Sequence[str]) -> list[float]:
            return [0.0] if len(passages) == 1 else super().score(query, passages)

    obs = probe.observe(paper(10), probe.PREFIX + "Term?", Encoder(), Tied(), 1)
    assert obs.trials["single"].order == obs.pool != obs.trials["batch"].order


@pytest.mark.parametrize("bad", [[], [0.0, 0.5], [float("nan")], [float("inf")]])
def test_invalid_single_predictions_fail_closed(probe: ModuleType, bad: list[float]) -> None:
    class Invalid(Scorer):
        def score(self, query: str, passages: Sequence[str]) -> list[float]:
            return bad if len(passages) == 1 else super().score(query, passages)

    with pytest.raises(ValueError):
        probe.observe(paper(10), probe.PREFIX + "Term?", Encoder(), Invalid(), 1)


def test_all_arms_finish_before_labels_safe_export_and_exact_work(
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
        (Corpus(id="private", documents=paper(10).documents),),
        tuple(annotation(t.id) for t in tasks),
        version="synthetic",
    )
    encoder, scorer = Encoder(), Recording()
    labels = frozen.labels

    def checked(_: FrozenDataset) -> dict[str, Label]:
        assert encoder.queries == ["term"] * 20
        assert len(scorer.calls) == 1 + 20 * (2 + 10)
        assert sum(len(texts) for _, texts in scorer.calls) == 401
        return labels()

    monkeypatch.setattr(probe, "legacy_dataset", lambda _: frozen)
    monkeypatch.setattr(FrozenDataset, "labels", checked)
    monkeypatch.setattr(embedding, "local_encoder", lambda _: encoder)
    monkeypatch.setattr(reranker, "local_reranker", lambda _: scorer)
    monkeypatch.setattr(probe, "version", lambda _: "unit")
    path = tmp_path / "result.json"
    probe.main(cli_args(frozen.root, path))
    raw = path.read_text(encoding="utf-8")
    logs = capsys.readouterr()
    for term in ("private", "ev-", "term?", "p00", "p09", str(tmp_path).lower()):
        assert term not in (raw + logs.out + logs.err).lower()
    result = json.loads(raw)
    assert result["rrf_calls"] == 20 and result["ce_calls"] == 40
    assert result["paid_requests"] == 0 and result["passages_encoded"] == 200
    assert result["limit"] == 5 and result["batch_size"] == 8 and result["pairs"] == 400
    assert result["warmup"]["excluded"] and result["warmup"]["pairs"] == 1
    assert len(result["tasks"]) == 20
    for index, row in enumerate(result["tasks"]):
        assert row["order"] == (["single", "batch"] if index % 2 else ["batch", "single"])
        assert row["arms"]["batch"]["pairs"] == row["arms"]["single"]["pairs"] == 10
    for group, n in (("all", 20), ("fact_check", 12), ("synthesis", 8)):
        totals = result["summary"][group]
        assert totals["questions"] == n and totals["order_pairs"] == 45 * n
        assert totals["pool"] == 10 * n and totals["top5_slots"] == totals["top5_overlap"] == 5 * n
        assert totals["changed_scores"] == totals["changed_ranks"] == totals["inversions"] == 0
        assert totals["targets"] == totals["required"] == 3 * n
        assert totals["shared_targets_at_k"] == 2 * n
        for key, calls in (("batch", 2), ("single", 10)):
            arm = totals["arms"][key]
            assert arm["pairs"] == n * 10 and arm["score_calls"] == n * calls
            assert arm["recall"] == arm["coverage"] == 2 / 3
            assert arm["hits"] == arm["covered"] == 2 * n and arm["ms"] >= 0


def test_invalid_batch_prefix_corpus_and_existing_output_do_not_load_models(
    probe: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with pytest.raises(ValueError):
        probe.observe(paper(4), "Term?", Encoder(), Scorer(), 1)
    monkeypatch.setattr(embedding, "local_encoder", lambda _: pytest.fail("model opened"))
    output = tmp_path / "out.json"
    args = cli_args(tmp_path, output)
    (tmp_path / "manifest.json").write_text(
        json.dumps({"version": "other", "sha256": {}, "split_counts": {"frozen": 20}})
    )
    with pytest.raises(SystemExit):
        probe.main(args)
    assert not output.exists()
    output.write_bytes(b"keep")
    monkeypatch.setattr(probe, "legacy_dataset", lambda _: pytest.fail("dataset opened"))
    with pytest.raises(SystemExit):
        probe.main(args)
    assert output.read_bytes() == b"keep"
    monkeypatch.setattr(reranker, "BATCH", 4)
    with pytest.raises(ValueError):
        probe.observe(paper(4), probe.PREFIX + "Term?", Encoder(), Scorer(), 1)
