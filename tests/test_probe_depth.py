"""Synthetic-only checks for local depth ablation. No model files or benchmark runs."""

import json
from collections.abc import Callable, Sequence
from importlib import import_module
from pathlib import Path
from types import ModuleType

import pytest
from pydantic import HttpUrl

from researchos.evaluation.dataset import Aspect, Corpus, FrozenDataset, Label, PublicTask, freeze
from researchos.providers.strategies import fixed_query
from researchos.tools import embedding, hybrid, reranker
from researchos.tools.local import Fixture, LocalCorpus


@pytest.fixture
def probe(monkeypatch: pytest.MonkeyPatch) -> ModuleType:
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "examples/phase11"))
    return import_module("probe_depth")


class Encoder:
    def __init__(self) -> None:
        self.queries: list[str] = []

    def encode(self, texts: Sequence[str], *, query: bool) -> list[tuple[float, ...]]:
        if query:
            self.queries.extend(texts)
        return [(1.0,)] * len(texts)


class Scorer:
    def score(self, query: str, passages: Sequence[str]) -> list[float]:
        # Keep ties for the synthetic warmup, favor higher document numbers otherwise.
        return [float(p[-2:]) if p[-2:].isdigit() else 0.0 for p in passages]


def paper(size: int) -> LocalCorpus:
    return LocalCorpus(
        [
            Fixture(
                id=f"p{i:02}",
                title="PRIVATE title",
                text=f"{'term' if i >= 8 else 'noise'} PRIVATE text {i:02}",
                tags=(),
                source_type="paper",
                canonical_url=HttpUrl("https://example.org/article"),
            )
            for i in range(size)
        ]
    )


@pytest.mark.parametrize("size", [4, 40])
def test_fresh_scores_on_every_prefix_and_parity_with_production(
    probe: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, size: int
) -> None:
    base = paper(size)
    encoder, ranker = Encoder(), Scorer()
    monkeypatch.setattr(embedding, "local_encoder", lambda _: encoder)
    monkeypatch.setattr(reranker, "local_reranker", lambda _: ranker)
    observed: list[tuple[str, ...]] = []

    def record(
        model: reranker.Reranker,
        text: str,
        passages: Sequence[str],
        check: Callable[[], None] | None,
    ) -> list[float]:
        assert text == "term"
        observed.append(tuple(passages))
        return reranker.pair_scores(model, text, passages, check)

    monkeypatch.setattr(hybrid, "pair_scores", record)
    query = fixed_query("Term?").query
    obs = probe.observe(base, query, tmp_path, ranker, 3)
    assert len(obs.pool) == size and encoder.queries == ["term"]
    assert list(obs.trials) == ["32", "full", "8", "16"]
    assert len(observed) == 4
    full = observed[1]
    assert observed == [full[:32], full, full[:8], full[:16]]
    for key, trial in obs.trials.items():
        assert trial.prefix == obs.pool[: size if key == "full" else int(key)]
        assert len(trial.returned) == min(5, size)
        assert set(trial.returned) <= set(trial.prefix)
    actual = base.with_retrieval("rerank", tmp_path, tmp_path).search_ranked(query).ranking
    assert actual.rerank and actual.rerank.before_ids == obs.pool
    assert actual.returned_ids == obs.trials["full"].returned
    if size == 40:
        late = obs.trials["full"].returned[0]
        assert late not in obs.trials["8"].prefix
        doc = next(key for key, value in obs.ids.items() if value == late)
        aspect = Aspect(id="private-target", patterns=("x",), source_groups=((doc,),))
        label = Label(id="private", status="draft", aspects=(aspect,))
        row = probe.describe(3, "fact_check", label, obs)
        assert row["depths"]["8"]["prefix"]["target_hits"] == 0
        assert row["depths"]["full"]["top_k"]["covered"] == 1
        assert row["depths"]["full"]["top_k"]["target_ranks"] == [1]
        assert row["rrf"]["top_k"]["target_hits"] == 0


def cli_args(root: Path, out: Path) -> list[str]:
    return [
        "--dataset",
        str(root),
        "--model",
        str(root),
        "--reranker",
        str(root),
        "--output",
        str(out),
    ]


def test_invalid_manifest_and_existing_output_fail_before_models(
    probe: ModuleType,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(embedding, "local_encoder", lambda _: pytest.fail("model loaded"))
    root = tmp_path / "private"
    root.mkdir()
    (root / "manifest.json").write_text(
        json.dumps(
            {"version": "another-dataset", "sha256": {}, "split_counts": {"dev": 0, "frozen": 20}}
        )
    )
    out = tmp_path / "output.json"
    args = cli_args(root, out)
    with pytest.raises(SystemExit) as error:
        probe.main(args)
    assert error.value.code == 2 and not out.exists()
    assert str(root) not in capsys.readouterr().err
    out.write_bytes(b"keep")
    monkeypatch.setattr(probe, "legacy_dataset", lambda _: pytest.fail("opened"))
    with pytest.raises(SystemExit):
        probe.main(args)
    assert out.read_bytes() == b"keep"


def test_all_arms_finish_before_annotations_and_only_safe_counters_leave_probe(
    probe: ModuleType,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    tasks = tuple(
        PublicTask(
            id=f"private-{i}",
            question="Term?",
            topic_group=f"private-{i}",
            category="fact_check" if i < 12 else "synthesis",
            split="frozen",
            corpus_id="private",
        )
        for i in range(20)
    )
    aspects = (
        Aspect(id="private-1", patterns=("x",), source_groups=(("p00", "p09"),)),
        Aspect(id="private-2", patterns=("y",), source_groups=(("p01",),)),
    )
    frozen = freeze(
        tmp_path / "private-data",
        tasks,
        (Corpus(id="private", documents=paper(10).documents),),
        tuple(
            Label(id=t.id, status="draft", aspects=aspects[:1] if i < 12 else aspects)
            for i, t in enumerate(tasks)
        ),
        version="synthetic",
    )
    encoder = Encoder()
    calls: list[int] = []

    class CountingScorer(Scorer):
        def score(self, query: str, passages: Sequence[str]) -> list[float]:
            calls.append(len(passages))
            return super().score(query, passages)

    labels = frozen.labels

    def checked(_: FrozenDataset) -> dict[str, Label]:
        assert len(encoder.queries) == 20
        assert sum(calls) == 1 + 20 * (8 + 10 + 10 + 10)
        return labels()

    monkeypatch.setattr(probe, "legacy_dataset", lambda _: frozen)
    monkeypatch.setattr(FrozenDataset, "labels", checked)
    monkeypatch.setattr(embedding, "local_encoder", lambda _: encoder)
    monkeypatch.setattr(reranker, "local_reranker", lambda _: CountingScorer())
    monkeypatch.setattr(probe, "version", lambda _: "unit")
    # No published data is opened. Supply an intentionally different reference.
    reference = tmp_path / "mock.json"
    reference.write_text(
        json.dumps(
            {
                "dataset": "different",
                "tasks": [{"number": 0} for _ in tasks],
            }
        )
    )
    monkeypatch.setattr(probe, "REFERENCE", reference)
    path = tmp_path / "result.json"
    probe.main(cli_args(frozen.root, path))
    output = capsys.readouterr()
    assert not output.out and not output.err
    raw = path.read_text(encoding="utf-8")
    assert all(term not in raw.lower() for term in ("private", "term?", "ev-", "p00", "p09"))
    data = json.loads(raw)
    assert data["limit"] == 5 and data["paid_requests"] == 0
    assert data["local_searches"] == 20 and data["rerank_calls"] == 80
    assert data["warmup"]["pairs"] == 1 and data["warmup"]["excluded"]
    assert not data["reference"]["same_controls"] and not data["reference"]["same_full_top_k"]
    for offset in range(4):
        assert sum(t["order"][offset] == "full" for t in data["tasks"]) == 5
    for group, n in (("all", 20), ("fact_check", 12), ("synthesis", 8)):
        summary = data["summary"][group]
        assert summary["questions"] == n
        assert summary["rrf"]["encoded_queries"] == n
        for depth, arm in summary["depths"].items():
            assert (
                arm["pairs"]
                == arm["prefix"]["passages"]
                == n * min(10, int(depth) if depth != "full" else 10)
            )
            assert arm["top_k"]["passages"] == n * 5
            assert arm["rerank_ms"] >= 0
    full = data["summary"]["all"]["depths"]["full"]["top_k"]
    assert (full["targets"], full["target_hits"]) == (48, 20)
    assert (full["required"], full["covered"]) == (28, 20)
    assert full["complete"] == 12 and full["partial"] == 8

    # The historical comparison ignores durations but checks per-question ranks.
    historic = json.loads(raw)
    for item in historic["tasks"]:
        item["results"] = {"rrf": item["rrf"], "rerank": item["depths"]["full"]}
        item["results"]["rerank"]["rerank_ms"] += 1
    matched = probe.comparison(data, json.dumps(historic).encode())
    assert matched["same_controls"] and matched["same_rrf"] and matched["same_full_top_k"]
    historic["tasks"][0]["results"]["rerank"]["top_k"]["target_ranks"] = [2, None]
    changed = probe.comparison(data, json.dumps(historic).encode())
    assert changed["same_controls"] and changed["same_rrf"] and not changed["same_full_top_k"]
