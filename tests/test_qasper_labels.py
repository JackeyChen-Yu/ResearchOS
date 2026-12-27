"""Synthetic QASPER-shaped fixtures only. Never access a real held-out question or run."""

import json
import os
from base64 import b64encode
from hashlib import sha256
from pathlib import Path

import pytest

from researchos.evaluation.dataset import Aspect, file_hash
from researchos.storage import write_json


@pytest.fixture
def labels(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "benchmarks"))
    import review_qasper_labels

    return review_qasper_labels


@pytest.fixture
def frozen(labels, monkeypatch, tmp_path):
    import build_qasper as builder

    def candidate(i):
        paper = f"0000.000{i}v2"
        docs = builder.paragraph_sources(
            paper,
            {
                "title": "Fixture <Title>",
                "abstract": "UNRELATED text must not appear in a review file",
                "full_text": [
                    {
                        "section_name": "Test",
                        "paragraphs": [
                            'PRIVATE </script><img src="/leak"> & (X+1)   0.5% 𠮷',
                            "A second PRIVATE paragraph contains (X+1)\n0.5%.",
                            "Additional PRIVATE evidence.",
                        ],
                    }
                ],
            },
        )
        aspects = (
            Aspect(
                id="span-1",
                patterns=(builder.span_pattern("(x+1) 0.5%"),),
                source_groups=(("p002", "p001"),),
            ),
        )
        if i == 2:
            aspects += (
                Aspect(
                    id="span-2",
                    patterns=(builder.span_pattern("additional"),),
                    source_groups=(("p003",),),
                ),
            )
        return builder.Candidate(
            paper,
            f"PRIVATE-id-{i}",
            f"PRIVATE question {i} & </script>",
            "synthesis" if i == 2 else "fact_check",
            docs,
            aspects,
        )

    root = tmp_path / "data"
    dataset = builder.freeze_sample([candidate(1), candidate(2)], root, 9, holdout=True)
    snapshot = tmp_path / "fixture-metadata.json"
    write_json(
        snapshot,
        {
            "dataset": dataset.manifest.model_dump(mode="json"),
            "alignment_sha256": file_hash(root / "alignment.json"),
            "archive_sha256": builder.ARCHIVE_SHA256,
        },
    )
    monkeypatch.setattr(labels, "HOLDOUT", snapshot)
    return root


def review(work, last="confirmed"):
    return {
        "schema_id": "qasper-labels-v1",
        "batch_sha256": work["batch_sha256"],
        "status": "reviewed",
        "rows": [
            {
                "task_sha256": q["task_sha256"],
                "decision": last if i else "confirmed",
                "note": "PRIVATE note\nsecond line",
            }
            for i, q in enumerate(work["questions"])
        ],
    }


def test_private_empty_workspace_has_only_cited_exact_passages(frozen, labels, tmp_path, capsys):
    dst = tmp_path / "private" / "fixture.local.html"
    before = {p: file_hash(p) for p in frozen.iterdir()}
    args = ["--dataset", str(frozen), "--reviewer", "PRIVATE-code", "--workspace", str(dst)]
    assert labels.main(args) == 0
    out = capsys.readouterr()
    assert not out.err and "PRIVATE" not in out.out and str(tmp_path) not in out.out
    result = json.loads(out.out)
    assert result["local_only"] is True and result["real_model_calls"] == 0
    assert result["questions"] == 2 and result["published_holdout"] is True
    assert result["status"] == "draft" and result["eligible_for_formal_evaluation"] is False
    html = dst.read_text(encoding="utf-8")
    left, right = labels.TEMPLATE.read_text(encoding="utf-8").split(labels.SLOT)
    embedded = html[len(left) : -len(right)]
    assert not any(
        part in embedded for part in ("<", ">", "&", "UNRELATED", '"decision"', '"note"')
    )
    payload = json.loads(embedded)
    assert payload["batch_sha256"] == result["batch_sha256"]
    assert payload["reviewer"] == "PRIVATE-code"
    first, second = payload["questions"]
    assert first["source"]["paper_id"] == "0000.0001v2"
    assert first["source"]["question_id"] == "PRIVATE-id-1"
    assert first["aspects"][0]["span"] == "(x+1) 0.5%"
    assert first["aspects"][0]["evidence_ids"] == ["p002", "p001"]
    assert set(first["passages"]) == {"p001", "p002"}
    assert set(second["passages"]) == {"p001", "p002", "p003"}
    assert (
        first["passages"]["p001"]["text"] == 'PRIVATE </script><img src="/leak"> & (X+1)   0.5% 𠮷'
    )
    script = html.split("<script>")[1].split("</script>")[0]
    expected = b64encode(sha256(script.encode()).digest()).decode()
    assert f"script-src 'sha256-{expected}'" in html
    assert "connect-src 'none'" in html and "default-src 'none'" in html
    assert "localStorage" not in script and "innerHTML" not in script
    if os.name != "nt":
        assert dst.stat().st_mode & 0o077 == 0
    with pytest.raises(SystemExit):
        labels.main(args)
    assert dst.read_text(encoding="utf-8") == html
    assert before == {p: file_hash(p) for p in frozen.iterdir()}


@pytest.mark.parametrize("last,exit_code", [("confirmed", 0), ("issue", 1), ("pending", 1)])
def test_summary_requires_all_positive_decisions_for_published_data(
    labels, frozen, tmp_path, capsys, last, exit_code
):
    work = labels.prepare(frozen, "PRIVATE-code")
    original = {p: file_hash(p) for p in frozen.iterdir()}
    path = tmp_path / "PRIVATE-reviewed.json"
    data = review(work, last)
    data["rows"].reverse()
    write_json(path, data)
    args = ["--dataset", str(frozen), "--reviewer", "PRIVATE-code", "--review", str(path)]
    assert labels.main(args) == exit_code
    out = capsys.readouterr()
    assert not out.err and "PRIVATE" not in out.out and str(tmp_path) not in out.out
    summary = json.loads(out.out)
    assert summary["confirmed"] == 1 + int(last == "confirmed")
    assert summary["issues"] == int(last == "issue")
    assert summary["pending"] == int(last == "pending")
    assert summary["eligible_for_formal_evaluation"] is (exit_code == 0)
    assert summary["review_sha256"] == file_hash(path)
    assert summary["dataset_sha256"] == work["dataset_sha256"]
    assert summary["batch_sha256"] == work["batch_sha256"]
    assert original == {p: file_hash(p) for p in frozen.iterdir()}


def test_reviewer_alignment_and_all_frozen_files_bind_decisions(labels, frozen):
    work = labels.prepare(frozen, "a-01")
    data = json.dumps(review(work)).encode()
    other = labels.prepare(frozen, "a-02")
    assert work["dataset_sha256"] == other["dataset_sha256"]
    assert work["batch_sha256"] != other["batch_sha256"]
    with pytest.raises(ValueError):
        labels.check(other, data)
    # Even a change to an uncited source paragraph changes the exact frozen batch.
    corpus = frozen / "corpora.jsonl"
    corpus.write_bytes(corpus.read_bytes().replace(b"UNRELATED", b"CHANGED"))
    with pytest.raises(ValueError):
        labels.prepare(frozen, "a-01")
    manifest = frozen / "manifest.json"
    snapshot = json.loads(manifest.read_bytes())
    snapshot["sha256"]["corpora.jsonl"] = file_hash(corpus)
    write_json(manifest, snapshot)
    changed = labels.prepare(frozen, "a-01")
    assert changed["dataset_sha256"] != work["dataset_sha256"]
    with pytest.raises(ValueError):
        labels.check(changed, data)
    updated = labels.check(changed, json.dumps(review(changed)).encode())
    assert not changed["published_holdout"] and not updated["eligible_for_formal_evaluation"]
    mapping = frozen / "alignment.json"
    mapping.write_bytes(mapping.read_bytes() + b"\n")
    assert labels.prepare(frozen, "a-01")["batch_sha256"] != changed["batch_sha256"]


def test_invalid_results_never_disclose_content(labels, frozen, tmp_path, capsys):
    work = labels.prepare(frozen, "r1")
    doc = review(work)
    first, second = doc["rows"]
    path = tmp_path / "PRIVATE-results.json"
    args = ["--dataset", str(frozen), "--reviewer", "r1", "--review", str(path)]
    for invalid in (
        {**doc, "status": "draft"},
        {**doc, "schema_id": "other"},
        {**doc, "batch_sha256": "wrong"},
        {**doc, "rows": [first]},
        {**doc, "rows": [first, first]},
        {**doc, "rows": [first, second, second]},
        {**doc, "rows": [first, {**second, "task_sha256": "wrong"}]},
        {**doc, "rows": [first, {**second, "decision": True}]},
        {**doc, "rows": [first, {**second, "decision": None}]},
        {**doc, "rows": [first, {**second, "extra": "PRIVATE"}]},
        {**doc, "rows": [first, {**second, "note": 123}]},
    ):
        write_json(path, invalid)
        with pytest.raises(SystemExit) as error:
            labels.main(args)
        assert error.value.code == 2
        out = capsys.readouterr()
        assert not out.out and "PRIVATE" not in out.err and str(tmp_path) not in out.err
    duplicate = json.dumps(doc).replace('"decision":', '"decision":"pending","decision":', 1)
    with pytest.raises(ValueError):
        labels.check(work, duplicate.encode())


@pytest.mark.parametrize("defect", ["missing", "wrong-paper", "unsafe-rule", "absent-evidence"])
def test_invalid_inputs_do_not_create_a_workspace(labels, frozen, tmp_path, capsys, defect):
    mapping = frozen / "alignment.json"
    path = tmp_path / "PRIVATE.local.html"
    if defect == "missing":
        mapping.unlink()
    elif defect == "wrong-paper":
        mapping.write_bytes(mapping.read_bytes().replace(b"0000.0001v2", b"0000.0999v1"))
    else:
        grader = frozen / "grader_only.jsonl"
        rows = [json.loads(line) for line in grader.read_bytes().splitlines()]
        aspect = rows[0]["aspects"][0]
        if defect == "unsafe-rule":
            aspect["patterns"] = ["(a+)+$"]
        else:
            aspect["source_groups"] = [["p999"]]
        grader.write_bytes(b"".join(json.dumps(row).encode() + b"\n" for row in rows))
        manifest = frozen / "manifest.json"
        snapshot = json.loads(manifest.read_bytes())
        snapshot["sha256"]["grader_only.jsonl"] = file_hash(grader)
        write_json(manifest, snapshot)
    args = ["--dataset", str(frozen), "--reviewer", "r1", "--workspace", str(path)]
    with pytest.raises(SystemExit) as error:
        labels.main(args)
    assert error.value.code == 2 and not path.exists()
    out = capsys.readouterr()
    assert not out.out and "PRIVATE" not in out.err and str(tmp_path) not in out.err
