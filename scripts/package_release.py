"""Create the portable source archive using an explicit file allowlist."""

from __future__ import annotations

import argparse
import hashlib
import tomllib
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

ROOT = Path(__file__).resolve().parents[1]
FILES = (
    ".env.example",
    ".github/workflows/ci.yml",
    ".gitignore",
    ".nvmrc",
    "HANDOFF.md",
    "PROGRESS.md",
    "README.md",
    "ResearchOS_Codex_Plan.md",
    "pyproject.toml",
    "uv.lock",
    "scripts/build_macos.sh",
    "scripts/package_release.py",
    "scripts/verify_macos.py",
    "web/index.html",
    "web/package-lock.json",
    "web/package.json",
    "web/playwright.config.ts",
    "web/tsconfig.json",
    "web/vite.config.ts",
)
SOURCE_TREES = {
    "benchmarks": {".json", ".jsonl", ".md", ".py"},
    "docs": {".md"},
    "examples/phase6": {".csv", ".json", ".jsonl", ".md"},
    "examples/phase7": {".csv"},
    "examples/phase8": {".csv"},
    "fixtures": {".json", ".md"},
    "macos": {".plist", ".py", ".swift", ".txt"},
    "src/researchos": {".py"},
    "tests": {".py"},
    "tests/fixtures": {".json"},
    "web/e2e": {".mjs", ".ts"},
    "web/src": {".css", ".ts", ".vue"},
}


def source_files(root: Path) -> list[Path]:
    paths = [root / name for name in FILES]
    for name, suffixes in SOURCE_TREES.items():
        paths.extend(
            path
            for path in (root / name).rglob("*")
            if path.suffix in suffixes
            and path.is_file()
            and not any(part.startswith(".") for part in path.relative_to(root).parts)
        )
    for path in paths:
        relative = path.relative_to(root)
        if path.resolve() != path or not path.is_file():
            raise ValueError(f"Missing file or symlink in source archive: {relative}")
    return sorted(paths)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True, help="New source ZIP path")
    args = parser.parse_args()
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    archive_root = f"{project['name']}-{project['version']}"
    paths = source_files(ROOT)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with ZipFile(args.output, "x", compression=ZIP_DEFLATED) as archive:
        for path in paths:
            entry = ZipInfo(f"{archive_root}/{path.relative_to(ROOT).as_posix()}")
            entry.create_system = 3
            entry.external_attr = 0o100644 << 16
            archive.writestr(entry, path.read_bytes(), compress_type=ZIP_DEFLATED)
    digest = hashlib.sha256(args.output.read_bytes()).hexdigest()
    print(f"{args.output} ({len(paths)} files, SHA-256 {digest})")


if __name__ == "__main__":
    main()
