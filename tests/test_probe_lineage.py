"""Temporary synthetic corpora and scorer contracts. No real weights or evaluation data."""

import json
from collections.abc import Sequence
from hashlib import sha256
from importlib import import_module
from pathlib import Path
from types import ModuleType

import pytest
from test_probe_batching import Recording, annotation
from test_probe_depth import Encoder, cli_args, paper

from researchos.contracts import SearchArgs
from researchos.evaluation.dataset import Aspect, Corpus, FrozenDataset, Label, PublicTask, freeze
from researchos.tools import embedding, inference, reranker
from researchos.tools.hybrid import profile
from researchos.tools.local import LocalCorpus, RankedSearch


@pytest.fixture
def probe(monkeypatch: pytest.MonkeyPatch) -> ModuleType:
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "examples/phase11"))
    monkeypatch.setattr(inference, "version", lambda _: "1.2.3")
    return import_module("probe_lineage")


def test_one_search_preserves_order_and_channel_absences(
    probe: ModuleType, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    encoder, scorer = Encoder(), Recording()
    monkeypatch.setattr(embedding, "local_encoder", lambda _: encoder)
    monkeypatch.setattr(reranker, "local_reranker", lambda _: scorer)
    obs = probe.observe(paper(40), probe.PREFIX + "Term?", tmp_path, tmp_path)
    assert encoder.queries == ["term"] and [len(p) for _, p in scorer.calls] == [8] * 5
    assert len(obs.before) == len(obs.after) == 40
    row = probe.describe(1, "synthesis", annotation(), obs)
    pool = dict(zip(obs.before, row["pool"], strict=True))
    assert pool[obs.ids["p00"]] == [None, 1, 40, True]
    assert pool[obs.ids["p39"]] == [32, None, 1, False]
    assert pool[obs.ids["p08"]] == [1, 9, 32, False]
    assert pool[obs.ids["p09"]] == [2, 10, 31, True]
    assert all(type(v[3]) is bool for v in row["pool"])
    orders = [obs.sparse, obs.dense, obs.before, obs.after]
    assert (
        row["order_sha256"]
        == sha256(json.dumps(orders, separators=(",", ":")).encode()).hexdigest()
    )


def test_track_all_eight_paths_and_joint_source_requirements(probe: ModuleType) -> None:
    codes = [f"{i:03b}" for i in range(8)]
    docs = [*codes, "filler"]
    ids = {key: "private-" + key for key in (*docs, "outside")}

    def order(index: int) -> tuple[str, ...]:
        # Exactly four targets and one unannotated filler in each top five.
        top = [code for code in codes if code[index] == "1"] + ["filler"]
        return tuple(ids[key] for key in [*top, *(k for k in docs if k not in top)])

    obs = probe.Observation(ids, (), order(0), order(1), order(2))
    label = Label(
        id="private",
        status="draft",
        aspects=(
            *(Aspect(id=c, patterns=("x",), source_groups=((c,),)) for c in codes),
            Aspect(id="missing", patterns=("x",), source_groups=(("111",), ("outside",))),
            Aspect(
                id="alternatives", patterns=("x",), source_groups=(("100", "010", "001"), ("111",))
            ),
            Aspect(id="no-evidence", patterns=("x",)),
        ),
    )
    row = probe.describe(1, "synthesis", label, obs)
    assert row["targets"] == 9 and row["required"] == 10
    assert row["aspect_paths"] == {code: 2 if code in ("000", "111") else 1 for code in codes}
    assert row["outside_aspects"] == 1
    assert sum(cell[3] for cell in row["pool"]) == 8
    assert not any(k in json.dumps(row) for k in ("private", "missing", "alternatives", "filler"))
    with pytest.raises(ValueError):
        probe.describe(1, "synthesis", label.model_copy(update={"aspects": label.aspects * 2}), obs)
    with pytest.raises(ValueError):
        probe.describe(1, "synthesis", annotation(), obs)


@pytest.mark.parametrize("corruption", ["tie", "channel", "encoded", "pairs", "after", "hits"])
def test_reject_inconsistent_production_observation(
    probe: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, corruption: str
) -> None:
    class Reverse:
        def encode(self, texts: Sequence[str], *, query: bool) -> list[tuple[float, ...]]:
            if query:
                return [(1.0, 0.0)]
            return [(1.0, float(9 - int(text[-2:]))) for text in texts]

    monkeypatch.setattr(embedding, "local_encoder", lambda _: Reverse())
    monkeypatch.setattr(reranker, "local_reranker", lambda _: Recording())
    base = LocalCorpus(list(reversed(paper(10).documents)))
    question = probe.PREFIX + "Term?"
    valid = probe.observe(base, question, tmp_path, tmp_path)
    # Reciprocal ranks 1+2 and 2+1 tie. Corpus input order differs from index order.
    assert valid.before[:2] == (valid.ids["p08"], valid.ids["p09"])
    original = LocalCorpus.search_ranked

    def broken(corpus: LocalCorpus, query: SearchArgs) -> RankedSearch:
        result = original(corpus, query)
        rank = result.ranking
        ch, stage = rank.channels, rank.rerank
        assert ch and stage
        if corruption == "hits":
            return result.model_copy(update={"hits": result.hits[::-1]})
        if corruption == "tie":
            swapped = (*stage.before_ids[:2][::-1], *stage.before_ids[2:])
            stage = stage.model_copy(update={"before_ids": swapped})
        elif corruption == "channel":
            ch = ch.model_copy(update={"bm25": ch.bm25 * 2})
        elif corruption == "encoded":
            ch = ch.model_copy(update={"encoded_queries": 2})
        elif corruption == "pairs":
            stage = stage.model_copy(update={"pairs": stage.pairs + 1})
        else:
            rank = rank.model_copy(
                update={"candidate_ids": (*rank.candidate_ids[:-1], "ev-" + "a" * 16)}
            )
        return result.model_copy(
            update={"ranking": rank.model_copy(update={"channels": ch, "rerank": stage})}
        )

    monkeypatch.setattr(LocalCorpus, "search_ranked", broken)
    with pytest.raises(ValueError):
        probe.observe(base, question, tmp_path, tmp_path)


def test_full_retrieval_precedes_labels_and_export_is_anonymous(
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
        tuple(annotation(task.id) for task in tasks),
        version="synthetic",
    )
    encoder, scorer = Encoder(), Recording()
    original = frozen.labels

    def delayed(_: FrozenDataset) -> dict[str, Label]:
        assert encoder.queries == ["term"] * 20
        assert [len(batch) for _, batch in scorer.calls] == [8, 2] * 20
        return original()

    monkeypatch.setattr(probe, "legacy_dataset", lambda _: frozen)
    monkeypatch.setattr(FrozenDataset, "labels", delayed)
    monkeypatch.setattr(embedding, "local_encoder", lambda _: encoder)
    monkeypatch.setattr(reranker, "local_reranker", lambda _: scorer)
    out = tmp_path / "result.json"
    probe.main(cli_args(frozen.root, out))
    logs = capsys.readouterr()
    text = out.read_text(encoding="utf-8")
    for term in ("private", "ev-", "term?", "p00", "p09", str(tmp_path).lower()):
        assert term not in (text + logs.out + logs.err).lower()
    result = json.loads(text)
    assert result["schema"] == "m9-lineage-v1" and result["k"] == 5
    assert result["profile"] == profile("rerank")
    assert result["inference"] == inference.inference_fields("rerank")["inference"]
    assert result["model_sha256"] == {"embedding": embedding.FILES, "reranker": reranker.FILES}
    assert result["dataset_sha256"] == frozen.manifest.sha256
    assert result["local_searches"] == len(result["tasks"]) == 20 and result["paid_requests"] == 0
    assert [t["number"] for t in result["tasks"]] == list(range(1, 21))
    assert len({t["order_sha256"] for t in result["tasks"]}) == 1
    monkeypatch.setattr(embedding, "local_encoder", lambda _: pytest.fail("model"))
    monkeypatch.setattr(reranker, "BATCH", 4)
    with pytest.raises(ValueError):
        probe.probe(frozen.root, tmp_path, tmp_path)


def test_unknown_input_or_existing_destination_never_loads_models(
    probe: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(embedding, "local_encoder", lambda _: pytest.fail("model"))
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
