"""Isolated launcher tests. No connections to providers or reads from a real profile."""

import json
import os
import shutil
import stat
import subprocess
import sys
from contextlib import contextmanager
from pathlib import Path
from queue import Empty, Queue
from threading import Thread
from types import SimpleNamespace

import pytest
from test_macos_verification import VERIFY

from researchos import desktop

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def web(tmp_path):
    folder = tmp_path / "web"
    (folder / "assets").mkdir(parents=True)
    (folder / "index.html").write_text("<title>Fixture</title>", encoding="utf-8")
    return folder


def launch(data, web):
    data.mkdir(exist_ok=True)
    env = VERIFY["verification_environment"](data)
    env["PYTHONPATH"] = str(ROOT / "src")
    return {
        "args": [
            sys.executable,
            "-B",
            "-m",
            "researchos.desktop",
            "--app-data",
            data,
            "--web-dir",
            web,
        ],
        "env": env,
        "cwd": data,
    }


@contextmanager
def running(data, web):
    # The real helper binds only to loopback. Observe its launcher handshake
    # and close the pipe exactly as the Swift application does on normal quit.
    with subprocess.Popen(
        **launch(data, web), stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE
    ) as child:
        try:
            lines = Queue()
            Thread(target=lambda: lines.put(child.stdout.readline()), daemon=True).start()
            try:
                first = lines.get(timeout=35)
            except Empty:
                pytest.fail("No desktop startup handshake")
            assert first, child.wait(timeout=5)
            session = json.loads(first)
            assert 0 < session["port"] <= 65535 and session["token"]
            yield child
            if child.poll() is None:
                child.stdin.close()
                assert child.wait(timeout=20) == 0
        finally:
            if child.poll() is None:
                child.kill()
                child.wait(timeout=10)


def test_process_exclusion_is_per_directory_and_recovers_after_crash_and_quit(tmp_path, web):
    first, second = tmp_path / "甲", tmp_path / "乙"
    with running(first, web) as owner:
        conflict = launch(first, web)
        # A stale or invalid configuration must never be loaded by a competing launcher.
        conflict["env"]["MAX_MODEL_CALLS"] = "0"
        duplicate = subprocess.run(
            **conflict, stdin=subprocess.DEVNULL, capture_output=True, timeout=35
        )
        assert duplicate.returncode == desktop.BUSY_EXIT == 75
        assert duplicate.stdout == b"" and "已有窗口" in duplicate.stderr.decode("utf-8")
        assert owner.poll() is None
        with running(second, web) as independent:
            owner.kill()
            assert owner.wait(timeout=10) != 0
            with running(first, web) as restarted:
                assert restarted.poll() is None and independent.poll() is None
            assert independent.poll() is None
    # Both normal EOF shutdowns released their locks. The file itself can stay.
    for data in (first, second):
        path = data / desktop.LOCK_NAME
        assert path.read_bytes() == b""
        if sys.platform != "win32":
            assert stat.S_IMODE(path.stat().st_mode) == 0o600
        os.close(desktop.acquire_desktop_lock(data))


def test_startup_error_releases_lock_without_reading_configuration(tmp_path, web, monkeypatch):
    data = tmp_path / "failed"
    monkeypatch.setattr(sys, "argv", ["desktop", "--app-data", str(data), "--web-dir", str(web)])
    monkeypatch.chdir(tmp_path)

    def fail():
        raise desktop.ConfigError("synthetic startup error")

    monkeypatch.setattr(desktop, "load_settings", fail)
    original = os.umask(0o077)
    try:
        assert desktop.main() == 2
    finally:
        os.umask(original)
    os.close(desktop.acquire_desktop_lock(data))


def test_redirected_lock_never_touches_another_file(tmp_path, monkeypatch):
    other = tmp_path / "untouched"
    other.write_bytes(b"keep")
    path = tmp_path / desktop.LOCK_NAME
    with monkeypatch.context() as patch:
        if sys.platform == "win32":
            # Sandboxed Windows may prohibit creating hard links too.
            path.touch()
            linked = SimpleNamespace(st_mode=stat.S_IFREG, st_nlink=2)
            patch.setattr(os, "fstat", lambda fd: linked)
        else:
            path.hardlink_to(other)
        with pytest.raises(OSError, match="无效"):
            desktop.acquire_desktop_lock(tmp_path)
    path.unlink()
    if sys.platform == "win32":
        # Symlink creation can require Developer Mode. Simulate a reparse point.
        path.touch()
        original = Path.lstat
        redirected = SimpleNamespace(
            st_mode=stat.S_IFREG, st_file_attributes=stat.FILE_ATTRIBUTE_REPARSE_POINT
        )
        monkeypatch.setattr(Path, "lstat", lambda p: redirected if p == path else original(p))
    else:
        path.symlink_to(other)
    with pytest.raises(OSError):
        desktop.acquire_desktop_lock(tmp_path)
    assert other.read_bytes() == b"keep"


@pytest.mark.skipif(
    sys.platform != "darwin" or not shutil.which("swiftc"), reason="Needs macOS Swift"
)
def test_native_launcher_does_not_truncate_an_active_helpers_log(tmp_path):
    # Process.run duplicates the descriptor onto the helper's stderr. Verify
    # that its lock survives closing the launcher's copy until helper exit.
    probe = tmp_path / "Probe.swift"
    probe.write_text(
        r"""
import Foundation

@main
struct Probe {
    static func main() throws {
        let url = URL(fileURLWithPath: CommandLine.arguments[1])
        let original = Data("first instance".utf8)
        let log = try openDesktopLog(url)
        try log.write(contentsOf: original)
        let pipe = Pipe()
        let helper = Process()
        helper.executableURL = URL(fileURLWithPath: "/bin/cat")
        helper.standardInput = pipe
        helper.standardOutput = FileHandle.nullDevice
        helper.standardError = log
        try helper.run()
        try log.close()
        do {
            _ = try openDesktopLog(url)
            fatalError("Duplicate launcher opened a live log")
        } catch {}
        let preserved = try Data(contentsOf: url)
        precondition(preserved == original)
        try pipe.fileHandleForWriting.close()
        helper.waitUntilExit()
        let reopened = try openDesktopLog(url)
        try reopened.close()
        let empty = try Data(contentsOf: url)
        precondition(empty.isEmpty)
    }
}
""",
        encoding="utf-8",
    )
    binary = tmp_path / "probe"
    subprocess.run(
        [
            "swiftc",
            "-parse-as-library",
            "-module-cache-path",
            tmp_path / "modules",
            "-D",
            "RESEARCHOS_POLICY_TESTS",
            ROOT / "macos/ResearchOS.swift",
            probe,
            "-o",
            binary,
        ],
        check=True,
        timeout=60,
    )
    subprocess.run([binary, tmp_path / "desktop.log"], check=True, timeout=15)
