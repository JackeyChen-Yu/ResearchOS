"""Verify a trusted local macOS build. Ad-hoc signatures do not authenticate a publisher."""

import argparse
import os
import platform
import plistlib
import re
import stat
import struct
import subprocess
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from mmap import ACCESS_READ, mmap
from pathlib import Path
from tempfile import TemporaryDirectory, mkdtemp

from audit_package import ROOT, audit_app, audit_dmg, project_version, required
from verify_macos import verify

APP = "ResearchOS.app"
SYSTEM_FOLDERS = {".fseventsd", ".Spotlight-V100", ".Trashes", ".TemporaryItems"}
MACOS_TARGET = 14 << 16  # Mach-O packed major.minor.patch, matching the Swift target.
ARM64 = 0x0100000C
MACH64_LE = b"\xcf\xfa\xed\xfe"
THIN = {MACH64_LE, MACH64_LE[::-1], b"\xce\xfa\xed\xfe", b"\xfe\xed\xfa\xce"}
# FAT headers can use either byte order and either 32- or 64-bit slice offsets.
FAT = {
    b"\xca\xfe\xba\xbe": struct.Struct(">IIIII"),
    b"\xbe\xba\xfe\xca": struct.Struct("<IIIII"),
    b"\xca\xfe\xba\xbf": struct.Struct(">IIQQII"),
    b"\xbf\xba\xfe\xca": struct.Struct("<IIQQII"),
}


def arm64_slice(data: mmap) -> tuple[int, int]:
    """Locate a normal arm64 slice. A device-specific arm64e slice alone won't do."""
    layout = FAT.get(data[:4])
    if layout is None:
        return 0, len(data)
    (count,) = struct.unpack_from(layout.format[0] + "I", data, 4)
    table_end = 8 + count * layout.size
    if not count or table_end > len(data):
        raise ValueError("invalid universal binary header")
    selected = None
    for index in range(count):
        cpu, subtype, offset, size, *_ = layout.unpack_from(data, 8 + index * layout.size)
        if offset < table_end or size == 0 or offset + size > len(data):
            raise ValueError("invalid universal binary slice")
        if cpu == ARM64 and subtype & 0xFFFFFF == 0:
            if selected is not None:
                raise ValueError("duplicate arm64 slice")
            selected = (offset, offset + size)
    if selected is None:
        raise ValueError("missing arm64 slice")
    return selected


def macos_minimum(data: mmap) -> int:
    """Read only the selected Mach-O load commands, never the SDK as the OS requirement."""
    start, end = arm64_slice(data)
    if data[start : start + 4] != MACH64_LE:
        raise ValueError("expected 64-bit little-endian arm64 Mach-O")
    if end - start < 32:
        raise ValueError("truncated Mach-O header")
    cpu, subtype, _, count, size = struct.unpack_from("<5I", data, start + 4)
    if cpu != ARM64 or subtype & 0xFFFFFF:
        raise ValueError("missing arm64 architecture")
    pos = start + 32
    limit = pos + size
    if limit > end or count > size // 8:
        raise ValueError("invalid Mach-O load command table")
    versions: list[int] = []
    for _ in range(count):
        if pos + 8 > limit:
            raise ValueError("truncated Mach-O load command")
        cmd, length = struct.unpack_from("<II", data, pos)
        if length < 8 or length % 8 or pos + length > limit:
            raise ValueError("invalid Mach-O load command size")
        if cmd == 0x32:  # LC_BUILD_VERSION
            if length < 24:
                raise ValueError("truncated LC_BUILD_VERSION")
            target, minimum, _, tools = struct.unpack_from("<4I", data, pos + 8)
            if length != 24 + tools * 8:
                raise ValueError("invalid LC_BUILD_VERSION tool list")
            if target == 1:  # PLATFORM_MACOS. Ignore other platforms in zippered binaries.
                versions.append(minimum)
        elif cmd == 0x24:  # LC_VERSION_MIN_MACOSX
            if length != 16:
                raise ValueError("invalid LC_VERSION_MIN_MACOSX")
            versions.append(struct.unpack_from("<I", data, pos + 8)[0])
        pos += length
    if pos != limit or not versions or not all(versions):
        raise ValueError("missing or invalid macOS minimum for arm64")
    return max(versions)


def version_text(packed: int) -> str:
    return f"{packed >> 16}.{packed >> 8 & 255}.{packed & 255}"


def check_runtime(app: Path) -> None:
    """audit_app already validates links. Visit only the physical files they point to."""
    pending = [app]
    while pending:
        for path in pending.pop().iterdir():
            if path.is_symlink() or path.is_junction():
                continue
            if path.is_dir():
                pending.append(path)
                continue
            with path.open("rb") as stream:
                magic = stream.read(4)
                if magic not in THIN and magic not in FAT:
                    continue
                if magic == b"\xca\xfe\xba\xbe" and path.suffix.lower() == ".class":
                    # The two Java version fields overlap nfat_arch. Don't skip a
                    # native file merely because it has a Java filename.
                    fields = stream.read(4)
                    if len(fields) == 4 and int.from_bytes(fields[2:]) >= 45:
                        continue
                try:
                    with mmap(stream.fileno(), 0, access=ACCESS_READ) as binary:
                        minimum = macos_minimum(binary)
                except (ValueError, struct.error) as exc:
                    raise ValueError(f"{path.relative_to(app)}: {exc}") from None
            if minimum > MACOS_TARGET:
                raise ValueError(
                    f"{path.relative_to(app)} requires macOS {version_text(minimum)} on arm64 "
                    f"(target {version_text(MACOS_TARGET)}). Rebuild with a compatible runtime."
                )


def run(*args: str | Path) -> None:
    subprocess.run(
        args,
        check=True,
        stdin=subprocess.DEVNULL,
        env={"PATH": "/usr/bin:/bin:/usr/sbin:/sbin"},
    )


def readonly(path: Path) -> bool:
    if sys.platform != "darwin":
        raise RuntimeError("Read-only DMG checks require macOS")
    return bool(os.statvfs(path).f_flag & os.ST_RDONLY)


@contextmanager
def mounted(image: Path) -> Iterator[Path]:
    # Keep the mount outside the build and installation directories. A failed
    # detach must never lead to recursively deleting a still-mounted filesystem.
    parent = Path(mkdtemp(prefix="researchos-volume-")).resolve()
    point = parent / "volume"
    try:
        point.mkdir(mode=0o700)
        run(
            "/usr/bin/hdiutil",
            "attach",
            "-readonly",
            "-nobrowse",
            "-noautoopen",
            "-mountpoint",
            point,
            image,
        )
        if not point.is_mount() or not readonly(point):
            raise ValueError("Expected a read-only DMG mount at the private mount point")
        yield point
    finally:
        # Also handle attach failing after it has created the mount.
        if point.is_mount():
            run("/usr/bin/hdiutil", "detach", point)
        if point.exists():
            point.rmdir()
        parent.rmdir()


def layout(volume: Path) -> Path:
    entries = {entry.name: entry for entry in volume.iterdir()}
    if APP not in entries or "Applications" not in entries:
        raise ValueError("DMG requires ResearchOS.app and an Applications shortcut")
    app = entries.pop(APP)
    shortcut = entries.pop("Applications")
    if app.is_symlink() or app.is_junction() or not app.is_dir():
        raise ValueError("Expected an application directory")
    if not shortcut.is_symlink() or os.readlink(shortcut) != "/Applications":
        raise ValueError("Unexpected Applications shortcut")
    for name, path in entries.items():
        if name not in SYSTEM_FOLDERS or path.is_symlink() or not path.is_dir():
            raise ValueError("Unexpected item at the root of the DMG")
    return app


def check_launch_minimum(info: dict[str, object], *, helper: bool) -> None:
    """Launch Services can reject a compatible binary based on the bundle metadata."""
    overrides = info.get("LSMinimumSystemVersionByArchitecture", {})
    if not isinstance(overrides, dict):
        raise ValueError("Invalid per-architecture macOS minimum")
    versions = []
    if not helper or "LSMinimumSystemVersion" in info:
        versions.append(info.get("LSMinimumSystemVersion"))
    if "arm64" in overrides:
        versions.append(overrides["arm64"])
    target = tuple(map(int, version_text(MACOS_TARGET).split(".")))
    for version in versions:
        if not isinstance(version, str) or not re.fullmatch(r"[0-9]+(?:\.[0-9]+){0,2}", version):
            raise ValueError("Missing or invalid macOS minimum in Info.plist")
        parts = tuple(map(int, version.split(".")))
        minimum = parts + (0,) * (3 - len(parts))
        if minimum > target or (not helper and minimum < target):
            raise ValueError(f"Info.plist macOS minimum {version} conflicts with arm64 target")


def check_bundle(path: Path, version: str, *, helper: bool) -> None:
    contents = path / "Contents"
    executable = "researchos-engine" if helper else "ResearchOS"
    program = contents / "MacOS" / executable
    plist = contents / "Info.plist"
    for item in (program, plist):
        required(item)
        if item.resolve(strict=True) != item:
            raise ValueError("Linked bundle executable or metadata")
    info = plistlib.loads(plist.read_bytes())
    expected = {
        "CFBundleIdentifier": "org.researchos.desktop" + (".engine" if helper else ""),
        "CFBundleExecutable": executable,
        "CFBundlePackageType": "APPL",
        "CFBundleShortVersionString": version,
        "CFBundleVersion": version,
    }
    if any(info.get(k) != v for k, v in expected.items()):
        raise ValueError(f"Incorrect {executable} bundle identity or version")
    check_launch_minimum(info, helper=helper)
    if helper:
        if info.get("LSBackgroundOnly") is not True:
            raise ValueError("The engine must be a background helper")
    else:
        if info.get("CFBundleIconFile") != "ResearchOS.icns":
            raise ValueError("Incorrect ResearchOS application icon")
        required(contents / "Resources/ResearchOS.icns")
    mode = program.stat().st_mode
    if mode & (stat.S_ISUID | stat.S_ISGID | stat.S_IWOTH) or not os.access(program, os.X_OK):
        raise ValueError(f"Unsafe permissions or non-executable file: {executable}")
    run("/usr/bin/lipo", program, "-verify_arch", "arm64")
    run("/usr/bin/codesign", "--verify", "--deep", "--strict", path)


def check_app(app: Path, version: str) -> None:
    audit_app(app, version)
    helper = app / "Contents/Helpers/researchos-engine.app"
    check_bundle(helper, version, helper=True)
    check_bundle(app, version, helper=False)
    check_runtime(app)
    notices = app / "Contents/Resources/ThirdPartyNotices"
    required(notices / "CPython/LICENSE.txt")
    for ecosystem in ("Python", "JavaScript"):
        if not any(
            item.is_file() and item.stat().st_size for item in (notices / ecosystem).rglob("*")
        ):
            raise ValueError(f"Missing {ecosystem} distribution notices")


def verify_distribution(image: Path, version: str, models: Path | None = None) -> None:
    audit_dmg(image, version)
    image = image.resolve(strict=True)
    run("/usr/bin/hdiutil", "verify", image)
    with TemporaryDirectory(prefix="researchos-install-") as tmp:
        copy = Path(tmp).resolve() / APP
        with mounted(image) as volume:
            source = layout(volume)
            check_app(source, version)
            run("/usr/bin/ditto", source, copy)
        # Check the installed copy again after detach. Absolute links back to
        # the builder or the mounted volume cannot make the smoke test pass.
        check_app(copy, version)
        with TemporaryDirectory(prefix="researchos-check-") as data:
            verify(copy, Path(data))
        if models is not None:
            with TemporaryDirectory(prefix="researchos-model-check-") as data:
                verify(copy, Path(data), models)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("image", type=Path, help="Locally built DMG with its adjacent .sha256")
    parser.add_argument("--models", type=Path, help="Optional external E5 and reranker directory")
    args = parser.parse_args(argv)
    if sys.platform != "darwin" or platform.machine() != "arm64":
        parser.error("Distribution verification requires Apple Silicon macOS")
    try:
        version = project_version(ROOT)
        models = args.models.resolve(strict=True) if args.models else None
        verify_distribution(args.image, version, models)
    except (
        OSError,
        ValueError,
        KeyError,
        TypeError,
        RuntimeError,
        subprocess.CalledProcessError,
    ) as exc:
        parser.error(str(exc))
    print(
        f"ResearchOS {version}: DMG, signatures, arm64 deployment targets "
        f"(macOS {version_text(MACOS_TARGET)}) and isolated installation checks passed."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
