"""Exercise interrupted deletion only in disposable run directories."""

import stat
import sys
from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from threading import Event
from types import SimpleNamespace
from uuid import uuid4

import pytest

from researchos.api import jobs
from researchos.api.jobs import BusyError, Jobs
from researchos.persistence.run import exclusive_run
from researchos.persistence.sqlite_paths import windows_path

ID = "aa112233-4455-6677-8899-aabbccddeeff"


@pytest.fixture
def queue(tmp_path):
    instance = Jobs(tmp_path / "runs")
    try:
        yield instance
    finally:
        instance.close()


def record(queue, name=ID):
    folder = queue.root / name
    folder.mkdir(parents=True)
    (folder / "snapshots.jsonl").write_text("temporary fixture", encoding="utf-8")
    return folder


def test_normal_deletion_respects_active_workers_and_leaves_no_pending_record(queue):
    assert queue.pending_deletions() == []
    folder = record(queue)
    other = record(queue, str(uuid4()))
    with exclusive_run(folder), pytest.raises(ValueError):
        queue.delete(folder)
    queue.running[ID] = Future()
    with pytest.raises(BusyError):
        queue.delete(folder)
    queue.running.clear()
    queue.delete(folder)
    assert not folder.exists() and queue.pending_deletions() == []
    assert list(queue.root.iterdir()) == [other]


def test_partial_cleanup_survives_restart_and_only_explicit_retry_removes_it(queue, monkeypatch):
    folder = record(queue)
    (folder / "request.json").write_text("{}")
    removed = queue.root / f".removing-{ID}"
    other = record(queue, f".removing-{uuid4()}")
    attempts = []

    def fail(path):
        assert path == windows_path(removed)
        attempts.append(path)
        (path / "request.json").unlink(missing_ok=True)
        raise PermissionError("temporary sharing violation")

    with monkeypatch.context() as patch:
        patch.setattr(jobs, "rmtree", fail)
        with pytest.raises(PermissionError):
            queue.delete(folder)
        assert not folder.exists() and (removed / "snapshots.jsonl").exists()
        queue.close()
        with closing(Jobs(queue.root)) as restarted:
            expected = sorted([ID, other.name.removeprefix(".removing-")])
            assert restarted.pending_deletions() == expected and len(attempts) == 1
            with pytest.raises(PermissionError):
                restarted.retry_deletion(ID)
            assert restarted.pending_deletions() == expected and len(attempts) == 2
    with closing(Jobs(queue.root)) as restarted:
        restarted.retry_deletion(ID)
        assert not removed.exists() and other.exists()
        with pytest.raises(FileNotFoundError):
            restarted.retry_deletion(ID)


def test_only_exact_pending_names_are_eligible(queue, tmp_path):
    outside = tmp_path / ID
    outside.mkdir()
    with pytest.raises(ValueError):
        queue.delete(outside)
    untouched = [
        record(queue, name)
        for name in (
            f".removed-{ID}",
            ".removing-other",
            f".removing-{ID.upper()}",
            f".removing-{ID}.backup",
            f".removing-{ID.replace('-', '')}",
        )
    ]
    file_id = str(uuid4())
    ordinary = queue.root / f".removing-{file_id}"
    ordinary.write_text("not a directory")
    assert queue.pending_deletions() == []
    for invalid in ("", ".", "../" + ID, ID.upper(), ID.replace("-", ""), f"{{{ID}}}", file_id):
        with pytest.raises(ValueError):
            queue.retry_deletion(invalid)
    with pytest.raises(ValueError):
        queue.delete(untouched[0])
    with pytest.raises((ValueError, FileNotFoundError)):
        queue.retry_deletion(ID)
    assert outside.is_dir() and ordinary.is_file() and all(path.exists() for path in untouched)


def test_deletion_does_not_follow_case_aliases_on_mac_volumes(queue):
    upper = record(queue, ID.upper())
    with pytest.raises((ValueError, FileNotFoundError)):
        queue.delete(queue.root / ID)
    assert (upper / "snapshots.jsonl").is_file()
    renamed = upper.rename(queue.root / f".REMOVING-{ID}")
    assert not queue.pending_deletions()
    with pytest.raises((ValueError, FileNotFoundError)):
        queue.retry_deletion(ID)
    assert (renamed / "snapshots.jsonl").is_file()


def test_collision_created_after_listing_blocks_retry_and_normal_deletion(queue):
    pending = record(queue, f".removing-{ID}")
    assert queue.pending_deletions() == [ID]
    queue.running[ID] = Future()
    assert not queue.pending_deletions()
    with pytest.raises(BusyError):
        queue.retry_deletion(ID)
    queue.running.clear()
    active = record(queue)
    assert not queue.pending_deletions()
    with pytest.raises(BusyError):
        queue.retry_deletion(ID)
    with pytest.raises(BusyError):
        queue.delete(active)
    assert pending.exists() and active.exists()


@pytest.mark.parametrize("link", ["root", "pending", "junction", "nested", "hardlink"])
def test_links_and_windows_reparse_points_are_rejected_after_listing(queue, monkeypatch, link):
    pending = record(queue, f".removing-{ID}")
    assert queue.pending_deletions() == [ID]
    target = {
        "root": queue.root,
        "pending": pending,
        "junction": pending,
        "nested": pending / "snapshots.jsonl",
        "hardlink": pending / "snapshots.jsonl",
    }[link]
    original = Path.lstat

    def linked(path):
        if path != windows_path(target):
            return original(path)
        if link == "junction":
            return SimpleNamespace(
                st_mode=stat.S_IFDIR, st_file_attributes=stat.FILE_ATTRIBUTE_REPARSE_POINT
            )
        if link == "hardlink":
            return SimpleNamespace(st_mode=stat.S_IFREG, st_nlink=2)
        return SimpleNamespace(st_mode=stat.S_IFLNK)

    monkeypatch.setattr(Path, "lstat", linked)
    assert not queue.pending_deletions()
    with pytest.raises(ValueError):
        queue.retry_deletion(ID)
    assert (pending / "snapshots.jsonl").exists()


@pytest.mark.parametrize("retry", [False, True])
def test_same_record_cannot_be_cleaned_twice_across_instances(queue, monkeypatch, retry):
    folder = record(queue, f".removing-{ID}" if retry else ID)
    started, release = Event(), Event()
    original = jobs.rmtree

    def hold(path):
        started.set()
        assert release.wait(10)
        original(path)

    monkeypatch.setattr(jobs, "rmtree", hold)
    other = Jobs(queue.root)
    with ThreadPoolExecutor(max_workers=1) as pool:
        task = pool.submit(queue.retry_deletion, ID) if retry else pool.submit(queue.delete, folder)
        try:
            assert started.wait(10)
            for instance in (queue, other):
                assert instance.pending_deletions() == []
                with pytest.raises(BusyError):
                    instance.retry_deletion(ID)
        finally:
            release.set()
            other.close()
        task.result(timeout=10)
    assert not list(queue.root.iterdir())


@pytest.mark.parametrize("retry", [False, True])
def test_deep_child_is_checked_and_removable_after_the_pending_rename(tmp_path, monkeypatch, retry):
    # Pin the boundary independently of pytest's own temporary root length.
    root = tmp_path / "研究记录"
    prefix = str(root / ID) + "/"
    length = len(prefix.encode("utf-16-le")) // 2
    leaf = "x" * max(1, 250 - length - 5) + ".json"
    pending = windows_path(root / f".removing-{ID}")
    with closing(Jobs(root)) as instance:
        target = windows_path(root / ID)
        target.mkdir(parents=True)
        (target / leaf).write_text("temporary fixture")
        assert len(str(root / pending.name / leaf).encode("utf-16-le")) // 2 >= 260
        other = windows_path(root / str(uuid4()))
        other.mkdir()
        untouched = other / "unrelated.txt"
        untouched.write_text("untouched")
        if retry:

            def blocked(path):
                assert path == pending and (pending / leaf).is_file()
                raise PermissionError("test interruption")

            with monkeypatch.context() as patch:
                patch.setattr(jobs, "rmtree", blocked)
                with pytest.raises(PermissionError):
                    instance.delete(root / ID)
            assert instance.pending_deletions() == [ID]
            link = pending / ("link-" + leaf)
            with monkeypatch.context() as patch:
                try:
                    link.hardlink_to(untouched)
                except PermissionError:
                    # Windows application sandboxes may forbid creating a link
                    # even between files inside this disposable test directory.
                    link.write_text("temporary fixture")
                    original = Path.lstat

                    def linked(path):
                        if path == link:
                            return SimpleNamespace(st_mode=stat.S_IFREG, st_nlink=2)
                        return original(path)

                    patch.setattr(Path, "lstat", linked)
                assert instance.pending_deletions() == []
                with pytest.raises(ValueError, match="链接"):
                    instance.retry_deletion(ID)
                assert untouched.read_text() == "untouched"
                link.unlink()
            instance.retry_deletion(ID)
        else:
            instance.delete(root / ID)
        assert not target.exists() and not pending.exists()
        assert untouched.read_text() == "untouched"


@pytest.mark.skipif(sys.platform != "win32", reason="Win32 extended filename semantics")
def test_windows_deletion_rejects_ambiguous_root(tmp_path):
    with closing(Jobs(tmp_path / "runs.")) as instance:
        with pytest.raises(ValueError, match="路径不一致"):
            instance.delete(instance.root / ID)


def test_deletion_lock_and_rename_work_when_run_root_is_already_deep(tmp_path):
    root = tmp_path / ("archive-" + "a" * 132) / ("nested-" + "b" * 112)
    assert len(str(root / ID)) > 260
    absolute = windows_path(root)
    with closing(Jobs(root)) as instance:
        (absolute / ID).mkdir(parents=True)
        leaf = absolute / ID / "report.json"
        leaf.write_text("{}")
        with exclusive_run(absolute / ID), pytest.raises(ValueError):
            instance.delete(root / ID)
        assert leaf.is_file()
        instance.delete(root / ID)
        assert not list(absolute.iterdir())
        absolute.rmdir()
        absolute.parent.rmdir()
