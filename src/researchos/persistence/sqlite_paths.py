"""Keep SQLite databases and their journal files accessible on Windows."""

import os
import sys
from pathlib import Path
from urllib.parse import quote

_EXTENDED = "\\\\?\\"
_MAX_PATH = 260  # UTF-16 code units including the terminating NUL.


def windows_path(path: Path) -> Path:
    """Make a Win32 extended path without following symlinks or junctions."""
    if sys.platform != "win32":
        return path
    # Normalize relative components before adding the prefix: extended paths
    # are otherwise passed to the filesystem without Win32 normalization.
    absolute = os.path.abspath(path)
    if absolute.startswith((_EXTENDED, "\\\\.\\")):
        return Path(absolute)
    if absolute.startswith("\\\\"):
        absolute = "UNC\\" + absolute[2:]
    return Path(_EXTENDED + absolute)


def sqlite_path(path: Path) -> Path:
    """Leave short filenames untouched, reserving space for SQLite sidecars."""
    if sys.platform != "win32":
        return path
    absolute = os.path.abspath(path)
    # A database may open successfully and fail only on its first write.
    # The rollback journal suffix is longer than either -wal or -shm.
    units = len(absolute.encode("utf-16-le", "surrogatepass")) // 2
    if absolute.startswith(_EXTENDED) or units + len("-journal") >= _MAX_PATH:
        return windows_path(Path(absolute))
    return path


def readonly_uri(path: Path) -> str:
    """Open an existing file only. Escape UNC paths as filenames, not URI hosts."""
    if sys.platform == "win32":
        absolute = sqlite_path(Path(os.path.abspath(path)))
        if str(absolute).startswith("\\\\"):
            # as_uri() would expose '?' from the extended prefix as a query.
            return "file:" + quote(str(absolute), safe="") + "?mode=ro"
    else:
        absolute = path.resolve()
    return absolute.as_uri() + "?mode=ro"
