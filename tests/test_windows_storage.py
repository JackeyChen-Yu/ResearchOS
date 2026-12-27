import errno
from pathlib import Path

import pytest

from researchos import storage
from researchos.api.views import run_header


def denied(code):
    error = PermissionError("file is busy")
    error.winerror = code
    return error


@pytest.fixture
def retries(monkeypatch):
    delays = []
    monkeypatch.setattr(storage, "platform", "win32")
    monkeypatch.setattr(storage, "sleep", delays.append)
    return delays


def test_run_header_retries_concurrent_manifest_and_request_reads(tmp_path, monkeypatch, retries):
    storage.write_json(tmp_path / "manifest.json", {"status": "running"})
    storage.write_json(tmp_path / "request.json", {"question": "Why?"})
    conflicts = {"manifest.json": denied(32), "request.json": PermissionError(errno.EACCES, "busy")}
    original = Path.read_bytes

    def read(path):
        if path.name in conflicts:
            raise conflicts.pop(path.name)
        return original(path)

    monkeypatch.setattr(Path, "read_bytes", read)
    header, request = run_header(tmp_path, active=True)
    assert header["status"] == "running" and request.question == "Why?"
    assert len(retries) == 2


@pytest.mark.parametrize("persistent", [False, True])
def test_replace_retries_without_losing_previous_file(tmp_path, monkeypatch, retries, persistent):
    target = tmp_path / "manifest.json"
    storage.write_text(target, "old")
    original = Path.replace

    def replace(source, dest):
        assert dest.read_text() == "old"
        if persistent or not retries:
            raise denied(5)
        return original(source, dest)

    monkeypatch.setattr(Path, "replace", replace)
    if persistent:
        with pytest.raises(PermissionError):
            storage.write_text(target, "new")
        assert target.read_text() == "old"
        assert 0 < sum(retries) < 0.1
    else:
        storage.write_text(target, "new")
        assert target.read_text() == "new" and len(retries) == 1
    assert list(tmp_path.iterdir()) == [target]


@pytest.mark.parametrize(("platform", "code"), [("darwin", 32), ("win32", 1314)])
def test_unrelated_errors_propagate_immediately(monkeypatch, retries, platform, code):
    monkeypatch.setattr(storage, "platform", platform)

    def fail():
        raise denied(code)

    with pytest.raises(PermissionError):
        storage.retry_sharing_violation(fail)
    assert not retries
