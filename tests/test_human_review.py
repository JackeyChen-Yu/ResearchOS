"""Local JSONL fixtures for blinded decisions. No providers or stored research data."""

import json
from hashlib import sha256

import pytest

from researchos.evaluation.dataset import DatasetManifest, FrozenDataset, read_rows
from researchos.evaluation.judge import HumanReview
from researchos.evaluation.quality import (
    Result,
    export_quality,
    load_review_archive,
    review_existing,
)
from researchos.evaluation.scoring import PacketClaim, PacketEvidence, ReviewPacket
from researchos.storage import write_json, write_jsonl


@pytest.fixture
def archived(tmp_path):
    dataset = FrozenDataset(
        tmp_path, DatasetManifest(version="unit-v1", sha256={}, split_counts={}), (), {}
    )
    entries, packets = [], []
    for repeat in (1, 2):
        item = ReviewPacket(
            review_id="",
            question="private question",
            claims=(
                PacketClaim(claim_id="c", kind="fact", text=f"claim {repeat}", evidence_ids=("e",)),
            ),
            evidence=(
                PacketEvidence(evidence_id="e", title="Title", scope="fixture", text="excerpt"),
            ),
        )
        # Independent calculation using the original serialized Phase 7 payload.
        payload = sha256(item.model_dump_json().encode()).hexdigest()
        key = sha256(f"unit-v1:42:t:F:{repeat}:{payload}".encode()).hexdigest()[:20]
        packets.append(item.model_copy(update={"review_id": key}))
        entries.append(
            Result(
                task_id="t",
                strategy="F",
                repeat=repeat,
                category="comparison",
                label_status="draft",
                success=True,
                required=1,
                abstention_expected=False,
                elapsed_seconds=1,
                usage={},
                review_sampled=True,
                review_id=key,
            )
        )
    export_quality(
        tmp_path,
        dataset,
        entries,
        packets[::-1],
        suite="dev",
        mode="live",
        seed=42,
        repeats=2,
        strategies=("F",),
        human=(),
        model="test",
        task_budgets={},
    )
    return tmp_path, entries, packets


def test_partial_decisions_use_content_bound_ids_even_when_packets_are_shuffled(archived):
    root, entries, packets = archived
    manifest, loaded, shuffled = load_review_archive(root)
    assert manifest.pop("review_id_scheme") == "packet-sha256-20-v1"
    assert loaded == tuple(entries) and shuffled == tuple(reversed(packets))
    # Before the explicit scheme marker, the original digest format was already in use.
    write_json(root / "manifest.json", manifest)
    manual = root / "manual.jsonl"
    write_jsonl(
        manual, [HumanReview(review_id=packets[1].review_id, success=False, note="private")]
    )
    assert review_existing(root, manual) == {
        "reviewed": 1,
        "packets": 2,
        "rule_disagreements": 1,
        "real_model_calls": 0,
    }
    write_jsonl(
        root / "review_packets.jsonl",
        [packets[0].model_copy(update={"question": "changed"}), packets[1]],
    )
    with pytest.raises(ValueError, match="复核 ID"):
        review_existing(root, manual)


@pytest.mark.parametrize("value", ["true", "false", "0", "yes", 1, 0, 1.0, None])
def test_review_requires_literal_json_boolean(value):
    with pytest.raises(ValueError):
        HumanReview.model_validate_json(json.dumps({"review_id": "one", "success": value}))


def test_invalid_decisions_never_export_or_echo_private_input(archived):
    root, _, packets = archived
    manual = root / "manual.jsonl"
    row = {"review_id": packets[0].review_id, "success": True, "note": "private"}
    for rows in (
        [row, row],
        [{**row, "review_id": "private-id"}],
        [{**row, "success": "private-value"}],
        [{**row, "private-field": "private-text"}],
    ):
        manual.write_text("".join(json.dumps(item) + "\n" for item in rows))
        with pytest.raises(ValueError) as error:
            review_existing(root, manual, out_dir=root)
        assert "private" not in str(error.value) and packets[0].review_id not in str(error.value)
        assert not list(root.glob("human-review-*"))


def test_manifest_and_attempt_keys_bind_all_packets(archived):
    root, entries, packets = archived
    path = root / "manifest.json"
    manifest = json.loads(path.read_bytes())
    for changes in (
        {"seed": 3},
        {"seed": True},
        {"review_packets": 1},
        {"attempts": 1},
        {"dataset": {**manifest["dataset"], "version": "changed"}},
        {"review_id_scheme": "unknown"},
    ):
        write_json(path, {**manifest, **changes})
        with pytest.raises(ValueError):
            load_review_archive(root)
    write_json(path, manifest)
    for change in ({"strategy": "B1"}, {"repeat": 1}, {"review_sampled": False}):
        write_jsonl(root / "per_task.jsonl", [entries[0], entries[1].model_copy(update=change)])
        with pytest.raises(ValueError):
            load_review_archive(root)
    for filename, rows in (("per_task.jsonl", entries), ("review_packets.jsonl", packets)):
        write_jsonl(
            root / filename,
            [row.model_copy(update={"review_id": f"opaque-{i}"}) for i, row in enumerate(rows)],
        )
    with pytest.raises(ValueError, match="复核 ID"):
        load_review_archive(root)


def test_malformed_archive_never_echoes_packet_content(archived):
    root, _, _ = archived
    (root / "review_packets.jsonl").write_text('{"private-field":"private-content"}\n')
    with pytest.raises(ValueError, match="格式") as error:
        load_review_archive(root)
    assert "private" not in str(error.value)


@pytest.mark.parametrize("ending", ["\n", "\r\n"])
def test_jsonl_unicode_quotes_and_notes_stay_with_the_same_decision(tmp_path, ending):
    raw = "A\u0085B\u2028C\u2029D"
    rows = (
        HumanReview(review_id="a", success=False, note=raw),
        HumanReview(review_id="b", success=True, note="β"),
    )
    path = tmp_path / "manual.reviewed.jsonl"
    path.write_bytes(ending.join(row.model_dump_json() for row in rows).encode("utf-8-sig"))
    assert read_rows(path, HumanReview) == rows
