"""Coverage inversion on temporary synthetic PDF pages. No real model or live generation."""

import json
from collections.abc import Sequence
from hashlib import sha256
from importlib import import_module
from pathlib import Path
from types import ModuleType

import pytest

from researchos.contracts import SearchArgs
from researchos.persistence.library import page_documents
from researchos.tools import embedding, reranker
from researchos.tools.local import LocalCorpus, RankedSearch, Ranking
from researchos.tools.pdf_index import Passage, cover_papers


@pytest.fixture
def probe(monkeypatch: pytest.MonkeyPatch) -> ModuleType:
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "examples/phase11"))
    return import_module("probe_pdf_coverage")


def papers(n: int = 6) -> LocalCorpus:
    return LocalCorpus(
        [
            page
            for i, size in ((1, n), (2, 2))
            for page in page_documents(
                str(i) * 32, "PRIVATE", str(i) * 64, ["", *(["PRIVATE method"] * size)]
            )
        ]
    )


def rank(passages: Sequence[Passage], order: list[int], k: int = 5) -> Ranking:
    display = cover_papers(order, passages)
    ids = tuple(passages[i].evidence_id for i in display)
    return Ranking(
        method="pdf_bm25",
        candidate_ids=ids,
        returned_ids=ids[:k],
        relevance_ranks=tuple(order.index(i) + 1 for i in display[:k]),
        limit=k,
    )


@pytest.mark.parametrize(
    ("order", "change", "moved", "promoted"),
    [
        ([6, 0, 1, 2, 3, 4, 5, 7], "unchanged", 0, []),
        ([0, 1, 2, 6, 3, 4, 5, 7], "reorder_only", 3, []),
        ([0, 1, 2, 3, 6, 4, 5, 7], "reorder_only", 4, []),
        ([0, 1, 2, 3, 4, 5, 6, 7], "replacement", 4, [7]),
        ([0, 1, 2, 3, 4, 5], "unchanged", 0, []),
    ],
)
def test_replay_and_boundary_cases(
    probe: ModuleType, order: list[int], change: str, moved: int, promoted: list[int]
) -> None:
    index = papers().pdf_index
    assert index
    pool = index.passages
    result = rank(pool, order)
    assert probe.relevance_order(result, pool) == tuple(pool[i].evidence_id for i in order)
    row = probe.describe(1, result, pool, [probe.Span(1, 6, 0, 3)])
    assert row["change"] == change and row["changed_positions"] == moved
    assert row["promoted_ranks"] == promoted
    assert row["removed_ranks"] == ([5] if promoted else [])
    assert row["overlap"] == 5 - len(promoted)
    assert [w["rank"] for w in row["relevance"]["windows"]] == [1, 2, 3, 4, 5]
    assert [w["rank"] for w in row["display"]["windows"]] == list(result.relevance_ranks)
    if promoted:
        assert row["relevance"]["contained"] == 1 and row["display"]["contained"] == 0
        assert row["relevance"]["paper_counts"] == [5, 0]
        assert row["display"]["paper_counts"] == [4, 1]


def test_reject_missing_promotions_or_inconsistent_tail(probe: ModuleType) -> None:
    index = papers().pdf_index
    assert index
    pool = index.passages
    order = list(range(8))
    good = rank(pool, order)
    ids = good.candidate_ids
    for bad in (
        rank(pool, order, k=1),
        good.model_copy(update={"relevance_ranks": ()}),
        good.model_copy(update={"relevance_ranks": (1, 7, 3, 2, 4)}),
        good.model_copy(update={"relevance_ranks": (2, 7, 1, 3, 4)}),
        good.model_copy(update={"candidate_ids": (*ids[:-1], ids[0])}),
        good.model_copy(update={"candidate_ids": (*ids[:-1], "ev-" + "a" * 16)}),
        good.model_copy(update={"returned_ids": ids[1:6]}),
    ):
        with pytest.raises(ValueError):
            probe.relevance_order(bad, pool)


def test_anchor_requires_one_whole_physical_span_and_counts_it_once(probe: ModuleType) -> None:
    span = probe.Span
    anchors = [span(1, 2, 10, 22)]
    partial = [span(1, 2, 5, 17), span(1, 2, 14, 24), span(2, 2, 0, 30), span(1, 3, 0, 30)]
    assert probe.contained(partial, anchors) == 0
    assert probe.contained([*partial, span(1, 2, 10, 22), span(1, 2, 0, 24)], anchors) == 1


class UnitEncoder:
    def encode(self, texts: Sequence[str], *, query: bool) -> list[tuple[float, ...]]:
        return [(1.0,)] * len(texts)


class TiedScores:
    def score(self, query: str, passages: Sequence[str]) -> list[float]:
        return [1.0] * len(passages)


def test_earlier_channel_coverage_is_left_intact(
    probe: ModuleType, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(embedding, "local_encoder", lambda _: UnitEncoder())
    base = papers(36)
    assert base.pdf_index
    found = base.with_retrieval("embedding").search_ranked(SearchArgs(terms=("method",), limit=5))
    row = probe.describe(1, found.ranking, base.pdf_index.passages, [])
    # First paper fills the unbounded top 36. The second was already kept at channel depth.
    assert row["candidate_paper_counts"] == [31, 1]
    assert row["promoted_ranks"] == [32]


@pytest.fixture
def fixture_paths(tmp_path: Path, probe: ModuleType, monkeypatch: pytest.MonkeyPatch) -> list[Path]:
    pdf = import_module("test_pdf_research").pdf
    text = "PRIVATE alpha bravo charlie delta"
    paths = [tmp_path / f"PRIVATE-{n}.pdf" for n in (6, 2)]
    for path, n in zip(paths, (6, 2), strict=True):
        path.write_bytes(pdf("", *([text] * n)))
    case = {
        "papers": [
            {"title": "PRIVATE", "arxiv": str(i), "sha256": sha256(path.read_bytes()).hexdigest()}
            for i, path in enumerate(paths, 1)
        ]
    }
    queries = [
        {"terms": [term], "match": "any", "limit": 5}
        for term in ("alpha", "bravo", "charlie", "delta")
    ]
    anchors = {
        "a": ["1", 2, 0, 3],
        "b": ["1", 6, 0, 1],
        "c": ["2", 2, 0, 1],
        "d": ["2", 3, 0, 1],
    }
    raw = json.dumps([case, queries, anchors], sort_keys=True, separators=(",", ":")).encode()
    (tmp_path / "feedback.json").write_text(json.dumps(case))
    (tmp_path / "context-queries.json").write_text(json.dumps(queries))
    (tmp_path / "context_probe.py").write_text(f"PROBES = {anchors!r}")
    monkeypatch.setattr(probe, "SOURCE", tmp_path)
    monkeypatch.setattr(probe, "PROTOCOL_SHA256", sha256(raw).hexdigest())
    return paths


def test_four_modes_one_search_per_query_exclusive_redacted_export(
    fixture_paths: list[Path],
    tmp_path: Path,
    probe: ModuleType,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    calls: list[str] = []
    production = LocalCorpus.search_ranked

    def count(corpus: LocalCorpus, query: SearchArgs) -> RankedSearch:
        calls.append(query.terms[0])
        return production(corpus, query)

    monkeypatch.setattr(LocalCorpus, "search_ranked", count)
    monkeypatch.setattr(embedding, "local_encoder", lambda _: UnitEncoder())
    monkeypatch.setattr(reranker, "local_reranker", lambda _: TiedScores())
    out = tmp_path / "out.json"
    args = [*(str(p) for p in fixture_paths), "--models", str(tmp_path)]
    with pytest.raises(SystemExit):
        probe.main(args)
    capsys.readouterr()
    assert not calls
    args.extend(["--output", str(out)])
    assert probe.main(args) == 0 and not capsys.readouterr().out
    raw = out.read_text()
    assert all(term not in raw for term in ("PRIVATE", "alpha", "ev-", str(tmp_path), "%PDF"))
    data = json.loads(raw)
    assert data["post_hoc"] and not data["formal_evaluation"] and not data["paid_requests"]
    assert list(data["runs"]) == ["bm25", "embedding", "rrf", "rerank"]
    for arm in data["runs"].values():
        assert [row["number"] for row in arm["searches"]] == [1, 2, 3, 4]
        summary = arm["summary"]
        assert summary["overlap"] == 16 and summary["promoted_ranks"] == [7] * 4
        assert summary["relevance"]["both_papers"] == 0
        assert summary["display"] == {
            "paper_counts": [16, 4],
            "both_papers": 4,
            "unique_windows": 5,
            "contained": 2,
        }
        assert arm["searches"][0]["candidate_contained"] == 4
    with pytest.raises(SystemExit):
        probe.main(args)
    assert out.read_text() == raw and calls == ["alpha", "bravo", "charlie", "delta"] * 4


def test_wrong_order_and_changed_protocol_fail_before_model_loading(
    fixture_paths: list[Path], tmp_path: Path, probe: ModuleType
) -> None:
    with pytest.raises(ValueError, match="PDF 摘要"):
        probe.run(fixture_paths[::-1], tmp_path)
    path = tmp_path / "context-queries.json"
    path.write_text(json.dumps(json.loads(path.read_bytes())[::-1]))
    with pytest.raises(ValueError, match="检索条件"):
        probe.run(fixture_paths, tmp_path)
