"""Local sampler regressions. The official QASPER archive is not required in CI."""

import json
import tarfile
from collections import Counter
from io import BytesIO
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def builders(monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT / "benchmarks"))
    import build_qasper
    import build_qasper_holdout

    return build_qasper, build_qasper_holdout


def test_pinned_legacy_manifest_and_corrupt_input(builders, tmp_path):
    _, holdout = builders
    record = json.loads((ROOT / "examples/phase9/qasper-06.json").read_bytes())
    assert holdout.LEGACY_SHA256 == record["dataset"]["sha256"]
    archive = tmp_path / "wrong.tgz"
    archive.write_bytes(b"wrong archive")
    with pytest.raises(ValueError, match="upstream checksum"):
        holdout.build(archive, tmp_path / "new")
    assert not (tmp_path / "new").exists()


def test_released_metadata_excludes_questions_and_binds_paper_groups(builders):
    _, holdout = builders
    record = json.loads((ROOT / "examples/phase11/holdout.json").read_bytes())
    assert record["seed"] == holdout.HOLDOUT_SEED
    assert record["archive_sha256"] == holdout.ARCHIVE_SHA256
    assert record["legacy_m9"]["files"] == holdout.LEGACY_SHA256
    assert record["memory_reconstructed"]["sha256"] == holdout.MEMORY_PAPERS_SHA256
    assert record["overlap"] == 0 and record["excluded"]["count"] == 28
    assert record["categories"] == holdout.EXPECTED
    assert record["selected"]["count"] == sum(holdout.EXPECTED.values())
    assert record["shortfall"] == {"fact_check": 0, "synthesis": 6}
    assert record["dataset"]["split_counts"] == {"dev": 0, "frozen": 14}
    for name in ("question", "answer", "evidence", "reviewer", "arxiv_id"):
        assert name not in json.dumps(record)


def test_rare_papers_are_reserved_once_without_filling_the_shortfall(builders):
    qasper, holdout = builders

    def row(paper, category):
        return qasper.Candidate(paper, "id", "question", category, (), ())

    pool = [row(f"0000.{i:04d}", "fact_check") for i in range(16)]
    pool.extend(
        [
            row("0000.0000v2", "synthesis"),
            row("0000.0000v3", "synthesis"),
            row("0000.0016", "synthesis"),
        ]
    )
    selected, eligible = holdout.select(iter(pool))
    assert eligible == {"fact_check": 16, "synthesis": 2}
    assert Counter(r.category for r in selected) == {"fact_check": 12, "synthesis": 2}
    assert len({qasper.paper_key(r.paper_id) for r in selected}) == 14
    assert selected == pool[1:13] + [pool[-3], pool[-1]]
    assert holdout.select(pool) == (selected, eligible)


def test_legacy_selection_keeps_its_original_first_eligible_question(builders, monkeypatch):
    qasper, _ = builders
    pool = [
        qasper.Candidate(f"0000.{i:04d}", kind, "question", kind, (), ())
        for i in range(20)
        for kind in ("fact_check", "synthesis")
    ]
    monkeypatch.setattr(qasper, "candidates", lambda archive, seed: iter(pool))
    selected = qasper.legacy_sample(None)
    assert selected == pool[:24:2] + pool[25::2]
    pool.pop()
    with pytest.raises(ValueError, match="Not enough eligible"):
        qasper.legacy_sample(None)


def test_revision_exclusion_and_distinct_freeze_metadata(builders, tmp_path, monkeypatch):
    qasper, holdout = builders
    paragraph = "An example paragraph."
    answer = {"extractive_spans": ["example"], "evidence": [paragraph]}
    paper = {
        "title": "Test",
        "abstract": paragraph,
        "full_text": [],
        "qas": [
            {
                "question": "Find the word",
                "question_id": "test-question",
                "answers": [{"answer": answer}] * 2,
            }
        ],
    }
    archive = tmp_path / "fixture.tgz"
    data = json.dumps(dict.fromkeys(("0000.1001", "0000.1001v3", "0000.1002"), paper)).encode()
    with tarfile.open(archive, "w:gz") as bundle:
        info = tarfile.TarInfo("qasper-test-v0.3.json")
        info.size = len(data)
        bundle.addfile(info, BytesIO(data))
    monkeypatch.setattr(qasper, "ARCHIVE_SHA256", qasper.file_hash(archive))
    excluded = frozenset({"0000.1001v2"})
    sample = list(qasper.candidates(archive, qasper.HOLDOUT_SEED, excluded))
    assert [row.paper_id for row in sample] == ["0000.1002"]
    output = tmp_path / "holdout"
    dataset = qasper.freeze_sample(sample, output, 9, holdout=True)
    duplicate = qasper.freeze_sample(sample, tmp_path / "rebuilt", 9, holdout=True)
    assert duplicate.manifest == dataset.manifest
    assert dataset.manifest.version == "qasper-v0.3-holdout-v1-1-m9"
    assert holdout.papers(dataset) == {"0000.1002"}
    (task,) = dataset.tasks
    assert task.id == "qasper-holdout-01" and task.max_models == 9
    assert dataset.labels()[task.id].status == "draft"
    assert "example" not in (output / "public.jsonl").read_text(encoding="utf-8")
    metadata = json.loads((output / "alignment.json").read_bytes())
    assert metadata["seed"] == 202611 and metadata["archive_sha256"] == qasper.file_hash(archive)
    with pytest.raises(ValueError, match="输出目录已存在数据"):
        qasper.freeze_sample(sample, output, 9, holdout=True)
