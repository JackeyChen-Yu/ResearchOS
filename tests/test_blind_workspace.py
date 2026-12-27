"""Local UI contract fixtures only. Never used as research data."""

import json
import os
from base64 import b64encode
from hashlib import sha256
from pathlib import Path

import pytest

from researchos.evaluation.quality import Result
from researchos.evaluation.scoring import PacketClaim, PacketEvidence, ReviewPacket
from researchos.evidence.ledger import digest
from researchos.storage import write_json, write_jsonl


@pytest.fixture
def builder(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "benchmarks"))
    import build_blind_review

    return build_blind_review


def archive(root, *, count=2):
    packets, results = [], []
    for i in range(count):
        raw = ReviewPacket(
            review_id="",
            question=f"test {i} 🧪",
            claims=(PacketClaim(claim_id="c", kind="fact", text="test", evidence_ids=("e",)),),
            evidence=(
                PacketEvidence(
                    evidence_id="e",
                    title="paper",
                    scope="full_text",
                    text='</ScRiPt><img src="missing"> & test',
                ),
            ),
        )
        identifier = digest(f"test-set:7:task-{i}:F:1:{digest(raw.model_dump_json())}")[:20]
        packets.append(raw.model_copy(update={"review_id": identifier}))
        results.append(
            Result(
                task_id=f"task-{i}",
                strategy="F",
                repeat=1,
                category="comparison",
                label_status="draft",
                success=True,
                required=1,
                abstention_expected=False,
                elapsed_seconds=1.0,
                usage={},
                report="PRIVATE-location",
                review_id=identifier,
            )
        )
    write_json(
        root / "manifest.json",
        {
            "mode": "live",
            "dataset": {"provenance": "published_papers", "version": "test-set"},
            "seed": 7,
            "attempts": count,
            "review_packets": count,
            "model": "PRIVATE-model",
            "finished_at": "2026-01-01T00:00:00+00:00",
        },
    )
    write_jsonl(root / "per_task.jsonl", results)
    write_jsonl(root / "review_packets.jsonl", packets)
    return packets


def test_no_answers_or_metadata_in_workspace(builder, tmp_path, monkeypatch, capsys):
    packets = archive(tmp_path)
    (tmp_path / "grader_only.jsonl").write_text("PRIVATE-grading")
    monkeypatch.setenv("LLM_API_KEY", "PRIVATE-key")
    dest = tmp_path / "local" / "blind.local.html"
    args = ["--run", str(tmp_path), "--workspace", str(dest)]
    assert builder.main(args) == 0
    receipt = json.loads(capsys.readouterr().out)
    assert receipt["packets"] == 2 and receipt["real_model_calls"] == 0 and receipt["local_only"]
    html = dest.read_text(encoding="utf-8")
    left, right = builder.TEMPLATE.read_text(encoding="utf-8").split(builder.SLOT)
    assert html.startswith(left) and html.endswith(right)
    payload = html[len(left) : -len(right)]
    assert not any(x in payload for x in ("<", ">", "&", "PRIVATE", "task-", "strategy", "success"))
    assert "PRIVATE" not in html
    script = html.split("<script>")[1].split("</script>")[0]
    expected = b64encode(sha256(script.encode("utf-8")).digest()).decode()
    assert f"script-src 'sha256-{expected}'" in html
    assert "connect-src 'none'" in html and "default-src 'none'" in html
    assert json.loads(payload) == {
        "batch_sha256": receipt["batch_sha256"],
        "packets": [p.model_dump(mode="json") for p in sorted(packets, key=lambda x: x.review_id)],
    }
    if os.name != "nt":
        assert dest.stat().st_mode & 0o077 == 0
    with pytest.raises(SystemExit):
        builder.main(args)
    assert dest.read_text(encoding="utf-8") == html
    with pytest.raises(ValueError, match="local.html"):
        builder.build(tmp_path, tmp_path / "unsafe.html")
    assert not (tmp_path / "unsafe.html").exists()


def test_batch_identity_independent_of_order_and_bound_to_manifest(builder, tmp_path):
    packets = archive(tmp_path)
    a = builder.build(tmp_path, tmp_path / "a.local.html")
    write_jsonl(tmp_path / "review_packets.jsonl", packets[::-1])
    b = builder.build(tmp_path, tmp_path / "b.local.html")
    assert a == b
    path = tmp_path / "manifest.json"
    write_json(path, {**json.loads(path.read_bytes()), "finished_at": "2026-01-02T00:00:00+00:00"})
    c = builder.build(tmp_path, tmp_path / "c.local.html")
    assert c["batch_sha256"] != a["batch_sha256"]


@pytest.mark.parametrize("damage", ["empty", "tampered", "repeated", "unreadable"])
def test_bad_packets_never_create_a_review_page(builder, tmp_path, capsys, damage):
    packets = archive(tmp_path, count=0 if damage == "empty" else 2)
    dest = tmp_path / "bad.local.html"
    path = tmp_path / "review_packets.jsonl"
    if damage == "repeated":
        write_jsonl(path, [packets[0], packets[0]])
    if damage == "tampered":
        write_jsonl(
            path, [packets[0].model_copy(update={"question": "PRIVATE-tampered"}), packets[1]]
        )
    if damage == "unreadable":
        path.write_text("PRIVATE-invalid")
    with pytest.raises(SystemExit):
        builder.main(["--run", str(tmp_path), "--workspace", str(dest)])
    assert not dest.exists() and "PRIVATE" not in capsys.readouterr().err
