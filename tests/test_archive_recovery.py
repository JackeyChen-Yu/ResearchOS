"""Interrupted exports use synthetic frozen inputs and a local HTTP contract fixture."""

import csv
import json
import os

import httpx
import pytest
from test_check_qasper_batch import respond
from test_phase2_live import settings
from test_qasper_labels import frozen as frozen
from test_qasper_labels import labels as labels

from researchos.cli import main
from researchos.evaluation import cli, quality
from researchos.evaluation import recover as recovery
from researchos.evaluation.batch import digest_json, read_record
from researchos.evaluation.dataset import FrozenDataset, file_hash, freeze, read_rows
from researchos.evaluation.diagnostics import Diagnostic
from researchos.evaluation.progress import Journal, batch_status
from researchos.storage import write_json, write_jsonl


def snapshot(root):
    return {
        path.relative_to(root): (file_hash(path), path.stat().st_mtime_ns)
        for path in root.rglob("*")
        if path.is_file()
    }


def recover(root, frozen, *options):
    return main(["eval", "--recover-archive", str(root), "--dataset", str(frozen), *options])


@pytest.fixture
def interrupt(frozen, tmp_path, monkeypatch):
    data = FrozenDataset.load(frozen)
    root = tmp_path / "run"
    scored = []
    blinded = []
    original = Journal.score

    def confirm(journal, index, *args, score_sha256=None, **kwargs):
        if score_sha256:
            path = root / "score-parts" / f"{index + 1:06d}.json"
            assert digest_json(read_record(path)) == score_sha256
        return original(journal, index, *args, score_sha256=score_sha256, **kwargs)

    def stop(output, dataset, entries, packets, **kwargs):
        scored.extend(entries)
        blinded.extend(packets)
        raise OSError("interrupted export")

    def forbidden(*args, **kwargs):
        pytest.fail("Recovery must not load credentials, run candidates or request a judge")

    def run(*, paired=False):
        with (
            monkeypatch.context() as patch,
            httpx.Client(transport=httpx.MockTransport(respond)) as client,
            pytest.raises(OSError, match="interrupted export"),
        ):
            patch.setattr(quality, "export_quality", stop)
            patch.setattr(Journal, "score", confirm)
            quality.evaluate(
                root,
                data,
                data.tasks if paired else data.tasks[:1],
                ("A1", "F") if paired else ("F",),
                suite="frozen",
                mode="live",
                seed=42,
                repeats=2,
                settings=settings(),
                judge=True,
                client=client,
            )
        monkeypatch.setattr(cli, "load_settings", forbidden)
        monkeypatch.setattr(httpx.Client, "send", forbidden)
        monkeypatch.setattr(quality, "execute_public", forbidden)
        monkeypatch.setattr(quality, "judge_packet", forbidden)
        state = batch_status(root)
        assert state["state"] == "unfinished"
        assert state["scored"] == state["judge_requests"] == len(scored) == len(blinded) > 0
        assert state["recorded_score_digests"] == len(scored)
        assert all(row.semantic_judged == row.semantic_supported == 1 for row in scored)
        return root, scored, blinded

    return run


def test_rebuild_same_archive_preserves_repeats_judgments_and_partial_files(
    interrupt, frozen, capsys
):
    root, scored, blinded = interrupt(paired=True)
    assert [(row.task_id, row.repeat, row.strategy) for row in scored] == [
        (task.id, repeat, strategy)
        for task in FrozenDataset.load(frozen).tasks
        for repeat in (1, 2)
        for strategy in ("F", "A1")
    ]
    existing = root / "per_task.jsonl"
    write_jsonl(existing, scored)
    os.utime(existing, (1000000000, 1000000000))
    before = snapshot(root)
    for options, expected in [(("--dry-run",), "ready"), ((), "exported")]:
        assert recover(root, frozen, *options) == 0
        out = capsys.readouterr()
        assert not out.err and "PRIVATE" not in out.out and "mock-deepseek" not in out.out
        result = json.loads(out.out)
        assert result["state"] == expected and result["attempts"] == 8
        assert result["new_model_requests"] == result["new_judge_requests"] == 0
        if options:
            assert snapshot(root) == before
    assert before.items() <= snapshot(root).items()
    manifest, rows, packets = quality.load_review_archive(root)
    assert manifest["recovered_from_scores"] and manifest["recovery_model_requests"] == 0
    assert all(
        manifest["artifact_sha256"][name] == file_hash(root / name)
        for name in manifest["report_files"]
    )
    assert manifest["paper_groups"] == [1, 2]
    (pair,) = manifest["paired_success"]
    assert pair["paired_tasks"] == pair["paired_groups"] == 2
    assert pair["leave_one_group_out_pp"] is not None and pair["bootstrap_95_pp"] is None
    assert [r.model_dump() for r in rows] == [r.model_dump() for r in scored]
    assert packets == tuple(blinded)
    assert read_rows(root / "retrieval.jsonl", Diagnostic) == tuple(r.diagnostic for r in scored)
    assert manifest["judge_requests"] == 8 and manifest["shared_prefixes"] == 4
    state = batch_status(root)
    assert state["state"] == "exported" and state["shared_prefix_requests"] == 12
    assert state["report_hash_status"] == "matched"
    assert state["total_model_requests"] == manifest["candidate_requests"] + 8
    for name in ("summary.md", "failures.md", "metrics.csv"):
        assert (root / name).stat().st_size
    with (root / "acceptance.csv").open(encoding="utf-8-sig") as stream:
        public = list(csv.DictReader(stream))
    assert len(public) == 8 and all(r["judge_calls"] == "1" for r in public)
    assert any(r["recall_at_k"] != "N/A" for r in public)
    assert "PRIVATE" not in str(public)
    before = snapshot(root)
    assert recover(root, frozen) == 2
    assert snapshot(root) == before


@pytest.mark.parametrize("conflict", [False, True])
def test_publication_interrupted_at_second_file_never_overwrites(
    interrupt, frozen, capsys, monkeypatch, conflict
):
    root, scored, blinded = interrupt()
    publish = recovery._publish
    destinations = []

    def fail_second(source, dest):
        destinations.append(dest)
        if len(destinations) == 2:
            if not conflict:
                raise OSError("storage full")
            dest.write_bytes(b"PRIVATE concurrent edit")
        publish(source, dest)

    with monkeypatch.context() as patch:
        patch.setattr(recovery, "_publish", fail_second)
        assert recover(root, frozen) == 2
    first, second = destinations
    assert first.is_file() and not (root / "manifest.json").exists()
    assert batch_status(root)["state"] == "unfinished"
    if conflict:
        assert second.read_bytes() == b"PRIVATE concurrent edit"
        before = snapshot(root)
        assert recover(root, frozen) == 2
        assert "PRIVATE" not in capsys.readouterr().err
        assert snapshot(root) == before
        return
    assert not second.exists()
    before = snapshot(root)
    assert recover(root, frozen) == 0
    assert before.items() <= snapshot(root).items()
    _, rows, packets = quality.load_review_archive(root)
    assert [r.model_dump() for r in rows] == [r.model_dump() for r in scored]
    assert packets == tuple(blinded)


def test_foreign_shared_attempt_is_not_exported(interrupt, frozen):
    root, _, _ = interrupt(paired=True)
    path = root / "score-parts" / "000002.json"
    a = read_record(path)
    other = read_record(root / "score-parts" / "000004.json")
    assert a["result"]["shared_from"] != other["result"]["shared_from"]
    a["result"]["shared_from"] = other["result"]["shared_from"]
    write_json(path, a)
    journal = read_record(root / "progress.json")
    journal.pop("snapshot_sha256")
    journal["steps"][1]["score_sha256"] = digest_json(a)
    write_json(root / "progress.json", {**journal, "snapshot_sha256": digest_json(journal)})
    assert recover(root, frozen) == 2
    assert not (root / "manifest.json").exists()


def test_incomplete_rankings_keep_unknown_retrieval_without_losing_the_attempt(interrupt, frozen):
    root, *_ = interrupt()
    path = root / "score-parts" / "000001.json"
    item = read_record(path)
    detail = item["diagnostic"]
    detail["trace"]["complete_ranking"] = False
    detail["outcomes"] = dict.fromkeys(detail["outcomes"], "unknown")
    detail["counts"] = {"unknown": len(detail["outcomes"])}
    for field in (
        "recall",
        "rerank",
        "retrieved",
        "initial_retrieved",
        "added_evidence",
        "added_target_ids",
        "gained_aspects",
    ):
        detail[field] = None
    write_json(path, item)
    journal = read_record(root / "progress.json")
    journal.pop("snapshot_sha256")
    journal["steps"][0]["score_sha256"] = digest_json(item)
    write_json(root / "progress.json", {**journal, "snapshot_sha256": digest_json(journal)})
    assert recover(root, frozen) == 0
    with (root / "acceptance.csv").open(encoding="utf-8", newline="") as handle:
        first, second = csv.DictReader(handle)
    assert first["recall_at_k"] == "N/A" and second["recall_at_k"] != "N/A"
    assert batch_status(root)["scored"] == 2


def test_interrupted_failure_archive_preserves_unknown_usage_without_resending(
    frozen, tmp_path, monkeypatch
):
    data = FrozenDataset.load(frozen)
    root = tmp_path / "failed"

    def fail(*args, **kwargs):
        raise RuntimeError("fixture before any provider call")

    def stop(*args, **kwargs):
        raise OSError("export stopped")

    with (
        monkeypatch.context() as patch,
        httpx.Client(
            transport=httpx.MockTransport(lambda _: pytest.fail("Network call"))
        ) as client,
        pytest.raises(OSError, match="export stopped"),
    ):
        patch.setattr(quality, "execute", fail)
        patch.setattr(quality, "export_quality", stop)
        quality.evaluate(
            root,
            data,
            data.tasks[:1],
            ("F",),
            suite="frozen",
            mode="live",
            seed=1,
            repeats=1,
            settings=settings(),
            client=client,
        )
    assert batch_status(root)["generation_errors"] == 1
    assert recover(root, frozen, "--dry-run") == 0
    assert recover(root, frozen) == 0
    manifest, rows, packets = quality.load_review_archive(root)
    assert not packets and not rows[0].success and "状态错误" in rows[0].failures
    assert manifest["system_errors"] == 1 and manifest["candidate_requests"] is None
    assert manifest["recovery_model_requests"] == 0 and manifest["recovered_from_scores"] is True
    assert batch_status(root)["total_model_requests"] is None
    failure_page = (root / "failures.md").read_text(encoding="utf-8")
    assert "FROZEN_DATASET" in failure_page and str(frozen) not in failure_page


def test_recovery_rejects_plan_overrides_and_different_frozen_labels(
    interrupt, frozen, tmp_path, capsys
):
    root, _, _ = interrupt()
    before = snapshot(root)
    assert recover(root, frozen, "--dry-run") == 0  # A valid subset needs no new selection.
    for options in (
        ("--allow-paid",),
        ("--judge",),
        ("--case-id", "paper"),
        ("--strategy", "F"),
        ("--repeat", "2"),
        ("--out-dir", str(tmp_path)),
    ):
        assert recover(root, frozen, *options) == 2
    assert main(["eval", "--recover-archive", str(root)]) == 2
    data = FrozenDataset.load(frozen)
    changed = freeze(
        tmp_path / "other",
        data.tasks,
        tuple(data.corpora.values()),
        tuple(
            label.model_copy(update={"forbidden": ("PRIVATE",)}) for label in data.labels().values()
        ),
        version=data.manifest.version,
    )
    assert recover(root, changed.root) == 2
    assert "PRIVATE" not in capsys.readouterr().err
    assert snapshot(root) == before


@pytest.mark.parametrize(
    "bad",
    [
        "missing",
        "tampered",
        "scoring",
        "legacy",
        "order",
        "packet",
        "unlinked",
        "impossible_count",
        "success",
        "recall",
        "ranks",
        "retrieved",
        "joined_retrieved",
        "gained",
        "fresh",
        "impossible_supplement",
        "target_id",
        "outcome",
        "link",
        "diagnostic",
        "conflict",
    ],
)
def test_recovery_fails_closed_even_for_resealed_inconsistencies(interrupt, frozen, capsys, bad):
    root, _, _ = interrupt()
    first, second = sorted((root / "score-parts").glob("*.json"))
    path = root / "progress.json"
    state = read_record(path)
    state.pop("snapshot_sha256")
    a, b = state["steps"]
    if bad == "missing":
        first.unlink()
    elif bad == "tampered":
        altered = read_record(first)
        altered["result"]["semantic_supported"] = 0
        write_json(first, altered)
    elif bad == "scoring":
        b.update(phase="scoring", judge_calls=None)
        b.pop("score_sha256")
    elif bad == "legacy":
        for step in (a, b):
            step.pop("score_sha256")
    elif bad == "conflict":
        (root / "failures.md").write_text("PRIVATE pre-existing file", encoding="utf-8")
    else:
        left, right = read_record(first), read_record(second)
        if bad == "order":
            left, right = {**right, "position": 1}, {**left, "position": 2}
        elif bad == "packet":
            left["packet"]["question"] = "PRIVATE different question"
        elif bad == "unlinked":
            left["packet"] = left["result"]["review_id"] = None
        elif bad == "impossible_count":
            left["result"]["semantic_supported"] = left["result"]["semantic_judged"] + 1
        elif bad == "success":
            left["result"]["success"] = bool(left["result"]["failures"])
        elif bad == "recall":
            saved = left["diagnostic"]["recall"]
            saved["returned_hits"] = saved["targets"] + 1
        elif bad == "ranks":
            left["diagnostic"]["ranks"] = {"unknown": [999]}
        elif bad in ("retrieved", "joined_retrieved"):
            changed = [] if left["result"]["retrieved"] else ["span-1"]
            left["result"].update(initial_retrieved=changed, retrieved=changed)
            if bad == "joined_retrieved":
                left["diagnostic"].update(initial_retrieved=changed, retrieved=changed)
        elif bad == "gained":
            left["diagnostic"]["gained_aspects"] = ["span-1"]
        elif bad == "fresh":
            left["diagnostic"]["added_evidence"] = left["result"]["added_evidence"] = 1
        elif bad == "impossible_supplement":
            left["result"].update(executed=1, proposed=0)
        elif bad == "target_id":
            mapping = left["diagnostic"]["target_ids"]
            mapping[next(iter(mapping))] = "ev-" + "0" * 16
        elif bad == "outcome":
            saved = left["diagnostic"]
            saved["outcomes"] = dict.fromkeys(saved["outcomes"], "writer_failed")
            saved["counts"] = {"writer_failed": len(saved["outcomes"])}
        elif bad == "link":
            left["result"]["report"] = "../../PRIVATE"
        else:
            left["diagnostic"]["repeat"] = 2
        for part, step, value in ((first, a, left), (second, b, right)):
            write_json(part, value)
            step["score_sha256"] = digest_json(value)
    write_json(path, {**state, "snapshot_sha256": digest_json(state)})
    assert batch_status(root)["score_unconfirmed"] == int(bad == "scoring")
    before = snapshot(root)
    for options in (("--dry-run",), ()):
        assert recover(root, frozen, *options) == 2
        out = capsys.readouterr()
        assert not out.out and "PRIVATE" not in out.err
        assert snapshot(root) == before
