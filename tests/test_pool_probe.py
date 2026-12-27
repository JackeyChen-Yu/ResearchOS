"""Synthetic fixtures test anonymization and accounting, never measured as results."""

import sys
from pathlib import Path

import pytest

from researchos.evaluation.dataset import Aspect, Label
from researchos.evidence.ledger import passage_evidence_id
from researchos.tools.local import Fixture, LocalCorpus

HERE = Path(__file__).resolve().parents[1] / "examples" / "phase11"
sys.path.insert(0, str(HERE))
import probe_blocks as blocks  # noqa: E402
import probe_pool as probe  # noqa: E402


def book(n: int) -> LocalCorpus:
    return LocalCorpus(
        [
            Fixture(
                id=f"p{k}",
                title=f"Title {n}",
                text=f"Sentence {k}",
                tags=(),
                source_type="paper",
                canonical_url=f"https://example.org/paper-{n}",
            )
            for k in range(3)
        ]
    )


def test_roles_never_define_sort_order() -> None:
    papers = [book(n) for n in range(3)]
    trials = [probe.expand(papers, n) for n in range(3)]
    assert len({t.corpus.fingerprint() for t in trials}) == 1
    assert len({tuple(d.id for d in t.corpus.documents) for t in trials}) == 1
    for i, t in enumerate(trials):
        assert set(t.anchor_ids) == {"p0", "p1", "p2"}
        assert len(t.corpus.documents) == 9
        assert {
            d.title for d in t.corpus.documents if passage_evidence_id(d) in t.anchor_ids.values()
        } == {f"Title {i}"}
        for doc in t.corpus.documents:
            assert doc.text == "Sentence " + doc.id[-1]
    assert len({v for t in trials for v in t.anchor_ids.values()}) == 9


def test_wrap_and_duplicates() -> None:
    papers = [book(n) for n in range(20)]
    assert set(probe.expand(papers, 19).members) == {19, 0, 1}
    assert set(probe.expand(papers, 18).members) == {18, 19, 0}
    with pytest.raises(ValueError):
        probe.expand(papers + [book(0)], 0)
    with pytest.raises(ValueError):
        probe.expand(papers[:2], 0)


def test_anchor_vocabulary_and_multigroup_coverage() -> None:
    label = Label(
        id="demo",
        status="draft",
        aspects=(
            Aspect(id="a", patterns=("a",), source_groups=(("a", "b"), ("c",))),
            Aspect(id="b", patterns=("b",), source_groups=(("a",),)),
        ),
    )
    ids = {"a": "i", "b": "j", "c": "k"}
    targets = ["a", "b", "c"]
    row = probe.metrics(label, targets, ids, ("x", "i", "y", "z", "q", "k"))
    assert row == dict(
        candidates=6,
        anchor_candidates=2,
        other_top=[1, 3, 4, 5],
        ranks=[[2, 1], None, [6, 2]],
        covered=1,
    )
    assert probe.metrics(label, targets, ids, ("j", "k"))["covered"] == 1
    assert probe.metrics(label, targets, ids, ("i", "k"))["covered"] == 2
    assert probe.metrics(label, targets, ids, ())["covered"] == 0
    with pytest.raises(ValueError):
        probe.metrics(label, targets, ids, ("i", "i"))


def test_invalid_protocol_prevents_access_to_control(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(probe, "HERE", tmp_path)
    (tmp_path / "pool_protocol.json").write_bytes(b"{}")
    with pytest.raises(ValueError, match="Protocol mismatch"):
        probe.controls()


def test_reused_vectors_are_aligned_to_new_evidence_order() -> None:
    papers = [book(n) for n in range(3)]
    trial = probe.expand(papers, 0)
    archives = [blocks.Dense((), tuple((float(i), float(j)) for j in range(3))) for i in range(3)]
    matrix = blocks.compose(papers, archives, trial)
    assert matrix == tuple((float(i), float(j)) for i in trial.members for j in range(3))
    papers[0] = book(8)
    with pytest.raises(ValueError):
        blocks.compose(papers, archives, trial)


def test_only_observed_anchor_prefix_can_be_checked() -> None:
    single = blocks.Dense(("i", "j", "k"), ((1.0,), (2.0,), (3.0,)))
    joint = blocks.Dense(("z", "a2", "a1"), ((2.0,), (1.0,), (4.0,)))
    separate = blocks.Dense(("z", "a1", "a2"), ((1.0,), (1.0,), (4.0,)))
    original = {"a": "i", "b": "j", "c": "k"}
    mixed = {"a": "a1", "b": "a2", "c": "a3"}
    row = blocks.compare(single, joint, separate, original, mixed)
    assert row["different_vectors"] == 1
    assert row["joint_anchor_prefix_changed"] and row["blocked_anchor_prefix_checked"] == 2
    assert row["top_order_changed"] and row["top_swaps"] == 0
    with pytest.raises(ValueError):
        blocks.compare(single, separate, joint, original, mixed)


def test_refuse_different_e5_files(monkeypatch: pytest.MonkeyPatch) -> None:
    from researchos.tools import embedding

    monkeypatch.setattr(embedding, "FILES", {})
    with pytest.raises(ValueError):
        blocks.control()
