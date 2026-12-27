"""No providers or real plans. Exercise local claims using temporary files only."""

import json
import os
import stat
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
from pathlib import Path
from threading import Barrier
from uuid import UUID, uuid4

import pytest

from researchos.evaluation import launch
from researchos.evaluation.launch import check_available, check_retry, claim_launch

DIGEST = sha256(b"first synthetic plan").hexdigest()
OTHER = sha256(b"second synthetic plan").hexdigest()


@pytest.fixture
def plan(tmp_path: Path) -> Path:
    path = tmp_path / "PRIVATE-plan.json"
    path.write_text('{"question":"PRIVATE", "token":"PRIVATE"}')
    return path


def history(plan: Path, digest: str = DIGEST) -> Path:
    return plan.parent / f".researchos-launch-{digest}"


def snapshot(root: Path) -> dict[Path, tuple[bytes | None, int]]:
    return {
        path: (path.read_bytes() if path.is_file() else None, path.stat().st_mtime_ns)
        for path in root.rglob("*")
    }


def mark_linked(monkeypatch: pytest.MonkeyPatch, path: Path) -> None:
    # Some Windows CI hosts disallow creating any kind of filesystem link.
    original = Path.lstat

    def linked(p: Path) -> os.stat_result:
        info = original(p)
        if p != path:
            return info
        fields = list(info)
        fields[stat.ST_NLINK] = 2
        return os.stat_result(fields)

    monkeypatch.setattr(Path, "lstat", linked)


def test_availability_only_reads_and_never_reserves(plan: Path) -> None:
    before = snapshot(plan.parent)
    check_available(plan, DIGEST)
    check_available(plan, DIGEST)
    assert snapshot(plan.parent) == before
    first = claim_launch(plan, DIGEST)
    before = snapshot(plan.parent)
    with pytest.raises(ValueError, match=first) as exc:
        check_available(plan, DIGEST)
    with pytest.raises(ValueError) as conflict:
        claim_launch(plan, DIGEST)
    assert str(exc.value) == str(conflict.value)
    check_available(plan, OTHER)
    assert snapshot(plan.parent) == before


def test_renaming_copying_or_repeating_preserves_claim(plan: Path) -> None:
    first = claim_launch(plan, DIGEST)
    assert UUID(first).version == 4 and first == UUID(first).hex
    alias = plan.with_name("copy.json")
    alias.write_bytes(plan.read_bytes())
    moved = plan.rename(plan.with_name("renamed.json"))
    before = snapshot(plan.parent)
    for path in (moved, alias):
        with pytest.raises(ValueError) as exc:
            claim_launch(path, DIGEST)
        assert all(term in str(exc.value) for term in (first, "核查", "用量", "重新确认"))
        assert "PRIVATE" not in str(exc.value)
        check_retry(path, DIGEST, first)
    assert snapshot(plan.parent) == before
    second = claim_launch(alias, DIGEST, retry_after=first)
    third = claim_launch(moved, DIGEST, retry_after=second)
    assert len({first, second, third}) == 3
    for stale in first, second:
        with pytest.raises(ValueError, match=third):
            check_retry(alias, DIGEST, stale)
        with pytest.raises(ValueError, match=third):
            claim_launch(moved, DIGEST, retry_after=stale)
    records = [json.loads(p.read_bytes()) for p in sorted(history(plan).iterdir())]
    assert [row["launch_id"] for row in records] == [first, second, third]
    assert [row["retry_after"] for row in records] == [None, first, second]
    assert all(
        set(row) == {"plan_sha256", "launch_id", "retry_after", "record_sha256"}
        and row["plan_sha256"] == DIGEST
        for row in records
    )
    assert "PRIVATE" not in str(records) and plan.parent.name not in str(records)


def test_wrong_budget_and_malformed_ids_do_not_write(plan: Path) -> None:
    before = snapshot(plan.parent)
    for invalid in (DIGEST.upper(), "a" * 63, "../PRIVATE", ""):
        with pytest.raises(ValueError, match="摘要"):
            claim_launch(plan, invalid)
    for value in ("", "0" * 32, str(uuid4()), uuid4().hex):
        with pytest.raises(ValueError):
            check_retry(plan, DIGEST, value)
        with pytest.raises(ValueError):
            claim_launch(plan, DIGEST, retry_after=value)
    assert before == snapshot(plan.parent)
    first = claim_launch(plan, DIGEST)
    with pytest.raises(ValueError, match="没有"):
        claim_launch(plan, OTHER, retry_after=first)
    assert not history(plan, OTHER).exists()
    other = claim_launch(plan, OTHER)
    with pytest.raises(ValueError, match=other):
        claim_launch(plan, OTHER, retry_after=first)
    check_retry(plan, DIGEST, first)
    check_retry(plan, OTHER, other)


def test_only_one_parallel_claim_even_after_all_prechecks(
    plan: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    workers = 6
    gate = Barrier(workers)

    def synchronized() -> UUID:
        gate.wait(timeout=10)  # all claimants saw exactly the same predecessor
        return uuid4()

    def attempt(previous: str | None) -> str | None:
        try:
            return claim_launch(plan, DIGEST, retry_after=previous)
        except ValueError:
            return None

    monkeypatch.setattr(launch, "uuid4", synchronized)
    latest: str | None = None
    with ThreadPoolExecutor(max_workers=workers) as threads:
        for n in range(1, 4):
            results = list(threads.map(attempt, [latest] * workers))
            assert results.count(None) == workers - 1
            latest = next(x for x in results if x is not None)
            check_retry(plan, DIGEST, latest)
            assert len(list(history(plan).iterdir())) == n


@pytest.mark.parametrize(
    "bad", ["truncated", "mutated", "gap", "extra", "link", "replay", "foreign"]
)
def test_incomplete_or_substituted_chain_cannot_be_extended(
    plan: Path, bad: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    first = claim_launch(plan, DIGEST)
    second = claim_launch(plan, DIGEST, retry_after=first)
    root = history(plan)
    a, b = sorted(root.iterdir())
    if bad == "truncated":
        b.write_bytes(b'{"launch_id":')
    elif bad == "mutated":
        a.write_bytes(a.read_bytes().replace(first.encode(), uuid4().hex.encode()))
    elif bad == "gap":
        a.unlink()
    elif bad == "extra":
        (root / "extra").touch()
    elif bad == "link":
        mark_linked(monkeypatch, a)
    elif bad == "replay":
        b.write_bytes(a.read_bytes())
    elif bad == "foreign":
        claim_launch(plan, OTHER)
        a.write_bytes(next(history(plan, OTHER).iterdir()).read_bytes())
    before = snapshot(plan.parent)
    with pytest.raises(ValueError, match="启动记录"):
        check_available(plan, DIGEST)
    with pytest.raises(ValueError, match="启动记录"):
        check_retry(plan, DIGEST, second)
    with pytest.raises(ValueError, match="启动记录"):
        claim_launch(plan, DIGEST, retry_after=second)
    with pytest.raises(ValueError, match="启动记录"):
        claim_launch(plan, DIGEST)
    assert before == snapshot(plan.parent)


def test_interruption_keeps_a_blocking_record(plan: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def fail(*args: object) -> bytes:
        raise OSError("PRIVATE directory")

    with monkeypatch.context() as patch:
        patch.setattr(launch, "_record", fail)
        with pytest.raises(ValueError) as exc:
            claim_launch(plan, DIGEST)
        assert "PRIVATE" not in str(exc.value)
    record = next(history(plan).iterdir())
    assert not record.read_bytes()
    with pytest.raises(ValueError, match="不完整"):
        claim_launch(plan, DIGEST)
    assert not record.read_bytes()


def test_missing_plan_and_linked_directory_fail_closed(
    plan: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with pytest.raises(ValueError):
        claim_launch(plan.with_name("missing"), DIGEST)
    with monkeypatch.context() as patch:
        mark_linked(patch, plan)
        with pytest.raises(ValueError, match="链接"):
            claim_launch(plan, DIGEST)
    directory = history(plan)
    directory.mkdir()
    with pytest.raises(ValueError, match="不完整"):
        claim_launch(plan, DIGEST)
    # Windows junction creation may be unavailable in CI.
    monkeypatch.setattr(Path, "is_junction", lambda path: path == directory)
    with pytest.raises(ValueError, match="链接"):
        claim_launch(plan, DIGEST)
