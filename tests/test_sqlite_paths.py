"""Real SQLite transactions in disposable paths, including the Win32 journal boundary."""

import sqlite3
import sys
from contextlib import closing
from pathlib import Path
from urllib.parse import unquote

import pytest

from researchos.api.views import select
from researchos.persistence.checkpoint import checkpointer
from researchos.persistence.library import Library, LibraryPaper
from researchos.persistence.memory import Memory, Scope
from researchos.persistence.run import RunStore
from researchos.persistence.sqlite_paths import readonly_uri, sqlite_path, windows_path


def units(path):
    return len(str(path).encode("utf-16-le")) // 2


def nested(tmp_path, filename, length):
    root = tmp_path / "论文 日本語 한국어 # 100% 📚"
    padding = max(1, length - units(root / filename) - 1)
    path = root / ("x" * padding) / filename
    windows_path(path.parent).mkdir(parents=True, exist_ok=True)
    assert units(path) >= length
    return path


def test_short_paths_and_lexical_normalization(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    relative = Path("missing") / ".." / "paper.sqlite3"
    short = Path("C:/paper.sqlite3") if sys.platform == "win32" else Path("paper.sqlite3")
    assert sqlite_path(short) == short
    if sys.platform != "win32":
        assert windows_path(relative) == sqlite_path(relative) == relative
        return

    def no_resolve(*args, **kwargs):
        pytest.fail("Do not follow links when preparing a Windows database path")

    monkeypatch.setattr(Path, "resolve", no_resolve)
    full = windows_path(relative)
    assert full == windows_path(Path.cwd() / "paper.sqlite3")
    assert full.is_absolute() and str(full).startswith("\\\\?\\") and ".." not in full.parts
    assert sqlite_path(full.parent / relative) == windows_path(full) == full
    # Lexical only. No file operation is made on these UNC names.
    unc = Path(r"\\server\share\folder\..\file #%.db")
    expected = Path(r"\\?\UNC\server\share\file #%.db")
    assert windows_path(unc) == windows_path(expected) == expected
    assert unquote(readonly_uri(expected)) == f"file:{expected}?mode=ro"


def test_prefix_boundary_counts_utf16_and_the_whole_journal_suffix():
    short = Path("C:/") / ("x" * 246 + "📚")
    long = short.with_name(short.name + "a")
    if sys.platform == "win32":
        assert units(short) == 251 and units(long) == 252 and len(str(long)) == 251
        assert sqlite_path(short) == short
        assert sqlite_path(long) == windows_path(long) != long
    else:
        assert sqlite_path(long) == windows_path(long) == long


@pytest.mark.parametrize("length", [0, 252, 280])
def test_journal_and_read_only_uri_round_trip(tmp_path, monkeypatch, length):
    path = nested(tmp_path, "存档 #%20.sqlite3", length)
    monkeypatch.chdir(tmp_path)
    relative = path.relative_to(tmp_path)
    with closing(sqlite3.connect(sqlite_path(relative))) as db:
        db.execute("PRAGMA journal_mode=DELETE")
        db.execute("CREATE TABLE records(value TEXT)")
        db.execute("INSERT INTO records VALUES ('中文 日本語 한글')")
        assert Path(str(windows_path(path)) + "-journal").is_file()
        db.commit()
    for candidate in (relative, windows_path(path)):
        uri = readonly_uri(candidate)
        assert uri.endswith("?mode=ro") and uri.count("?") == 1 and "#" not in uri
        with closing(sqlite3.connect(uri, uri=True)) as reader:
            assert reader.execute("SELECT value FROM records").fetchone() == ("中文 日本語 한글",)
            with pytest.raises(sqlite3.OperationalError):
                reader.execute("DELETE FROM records")
    missing = path.with_name("missing #%.sqlite3")
    with (
        pytest.raises(sqlite3.OperationalError),
        closing(sqlite3.connect(readonly_uri(missing), uri=True)),
    ):
        pytest.fail("Read-only access created a missing database")
    assert not windows_path(missing).exists()


def test_checkpoints_and_wal_visible_to_history(tmp_path):
    checkpoint = nested(tmp_path, "checkpoints.sqlite3", 252)
    with checkpointer(checkpoint) as saver:
        saver.setup()
    with closing(sqlite3.connect(readonly_uri(checkpoint), uri=True)) as db:
        assert db.execute("SELECT COUNT(*) FROM checkpoints").fetchone() == (0,)
    run = nested(tmp_path, "run.sqlite3", 280)
    with closing(RunStore(run)) as store:
        store.put("probe", 9)
        assert Path(str(windows_path(run)) + "-wal").is_file()
        assert select(run.parent, "SELECT value FROM state WHERE key='probe'") == [("9",)]


def test_deep_library_and_memory_can_reopen(tmp_path):
    database = nested(tmp_path, "library.sqlite3", 280)
    paper = Library(database.parent).add(LibraryPaper(title="数据库"))
    assert Library(database.parent).papers() == [paper]
    memory = database.with_name("memory.sqlite3")
    scope = Scope("local", "fixture")
    Memory(memory).set_preference(scope, "max_rounds", 2)
    assert Memory(memory).preferences(scope) == {"max_rounds": 2}
