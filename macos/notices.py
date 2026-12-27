"""Carry distribution notices for the packaged runtime and frontend."""

import csv
import re
import shutil
import sys
import sysconfig
from pathlib import Path, PurePosixPath, PureWindowsPath

# Some native wheels ship notices alongside the runtime instead of in .dist-info.
NATIVE_PACKAGES = {"onnxruntime", "numpy", "tokenizers"}
NATIVE_NOTICE = re.compile(
    r"(?:licen[cs]es?|copying|(?:third[-_ ]?party[-_ ]?)?notices?(?:text)?)"
    r"(?:\.(?:txt|md|rst))?",
    re.IGNORECASE,
)


def regular_file(path: Path) -> bool:
    # Roots are canonical. Do not follow a link or junction in any child component.
    return path.resolve() == path and path.is_file()


def prepare(target: Path) -> None:
    if target.resolve() != target:
        raise ValueError("Linked notice destination")
    target.parent.mkdir(parents=True, exist_ok=True)


def copy_notice(source: Path, target: Path) -> bool:
    if not regular_file(source) or not source.stat().st_size:
        return False
    prepare(target)
    shutil.copyfile(source, target)
    return True


def is_notice(name: str) -> bool:
    return name.lower().startswith(("license", "licence", "notice", "copying")) or bool(
        NATIVE_NOTICE.fullmatch(name)
    )


def notice_entry(info: str, entry: PurePosixPath) -> bool:
    # RECORD can contain absolute paths and installer-generated ../../../bin entries.
    if (
        len(entry.parts) < 2
        or entry.is_absolute()
        or any(
            part.startswith(".")
            or part.endswith((" ", "."))
            or "\\" in part
            or ":" in part
            or PureWindowsPath(part).is_reserved()
            for part in entry.parts
        )
    ):
        return False
    root = entry.parts[0]
    if root == info:
        return is_notice(entry.name) or "licenses" in entry.parts[1:-1]
    package = info.removesuffix(".dist-info").rpartition("-")[0].lower()
    return (
        package in NATIVE_PACKAGES
        and root.lower() == package
        and NATIVE_NOTICE.fullmatch(entry.name) is not None
    )


def tokenizers_metadata(info: Path, target: Path) -> None:
    """Report the classifier if this wheel has no standalone license text."""
    metadata = info / "METADATA"
    if not regular_file(metadata):
        return
    source = metadata.read_text(encoding="utf-8")
    classifier = "License :: OSI Approved :: Apache Software License"
    upstream = "https://github.com/huggingface/tokenizers/blob/master/LICENSE"
    if f"Classifier: {classifier}" in source and upstream in source:
        prepare(target)
        target.write_text(
            "Hugging Face tokenizers\n"
            "ResearchOS metadata summary. The installed wheel lists no standalone license file.\n"
            f"{classifier}\n{upstream}\n",
            encoding="utf-8",
        )


def python_notices(root: Path, target: Path) -> None:
    if target.is_symlink() or target.is_junction():
        raise ValueError("Linked notice destination")
    root, target = root.resolve(), target.resolve()
    for info in root.glob("*.dist-info"):
        record = info / "RECORD"
        if not regular_file(record):
            continue
        has_license = False
        # Validate wheel paths before resolving them against the installation directory.
        with record.open(encoding="utf-8", newline="") as stream:
            for row in csv.reader(stream):
                if not row:
                    continue
                entry = PurePosixPath(row[0])
                if notice_entry(info.name, entry) and copy_notice(root / entry, target / entry):
                    has_license |= entry.name.lower().startswith(("license", "licence", "copying"))
        if info.name.startswith("tokenizers-") and not has_license:
            tokenizers_metadata(info, target / info.name / "NOTICE-metadata.txt")


def main() -> None:
    destination, builder, node_modules = (Path(arg) for arg in sys.argv[1:])
    # Check before resolving. A stale symlink must not redirect writes outside staging.
    if destination.exists() or destination.is_symlink() or destination.is_junction():
        raise ValueError("Expected a fresh notice destination")
    for root in (builder, node_modules):
        if not root.is_dir() or root.is_symlink() or root.is_junction():
            raise ValueError("Invalid notice source directory")
    destination = destination.resolve()
    destination.mkdir(parents=True, exist_ok=False)
    builder, node_modules = builder.resolve(), node_modules.resolve()
    runtime = Path(sysconfig.get_path("stdlib")).resolve()
    license_path = destination / "CPython" / "LICENSE.txt"
    base = Path(sys.base_prefix).resolve()
    sources = (runtime / "LICENSE.txt", base / "LICENSE.txt", base / "LICENSE")
    if not any(copy_notice(source, license_path) for source in sources):
        raise ValueError("Missing CPython license in the build interpreter")
    roots = (Path(sysconfig.get_path(key)).resolve() for key in ("purelib", "platlib"))
    for root in dict.fromkeys((*roots, builder)):
        python_notices(root, destination / "Python")
    for file in node_modules.rglob("*"):
        if is_notice(file.name):
            copy_notice(file, destination / "JavaScript" / file.relative_to(node_modules))


if __name__ == "__main__":
    main()
