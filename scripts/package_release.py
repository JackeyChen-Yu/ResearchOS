"""Create the portable source archive using an explicit file allowlist."""

from __future__ import annotations

import argparse
import hashlib
import re
import stat
import tomllib
from collections.abc import Iterator
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

ROOT = Path(__file__).resolve().parents[1]
FILES = (
    ".env.example",
    ".gitattributes",
    ".github/workflows/ci.yml",
    ".gitignore",
    ".nvmrc",
    "HANDOFF.md",
    "PROGRESS.md",
    "README.md",
    "pyproject.toml",
    "uv.lock",
    "scripts/build_macos.sh",
    "scripts/audit_package.py",
    "scripts/dev-windows.ps1",
    "scripts/install_e5.py",
    "scripts/inspect_contracts.py",
    "scripts/package_release.py",
    "scripts/verify_macos.py",
    "scripts/verify_upgrade.py",
    "scripts/verify_distribution.py",
    "skills/researchos-compare-papers/SKILL.md",
    "benchmarks/README.md",
    "benchmarks/agent_archive.py",
    "benchmarks/agent_benchmark.py",
    "benchmarks/agent_protocol.json",
    "benchmarks/agent_protocol.py",
    "benchmarks/agent_protocol_v2.json",
    "benchmarks/agent_scorecard.py",
    "benchmarks/research_agent.py",
    "benchmarks/agent_replay.py",
    "benchmarks/agent_report.html",
    "benchmarks/context-results.json",
    "benchmarks/probe_context.py",
    "benchmarks/probe_invariants.py",
    "benchmarks/build_qasper.py",
    "benchmarks/build_qasper_holdout.py",
    "benchmarks/revise_qasper_holdout.py",
    "benchmarks/compare_live_runs.py",
    "benchmarks/check_qasper_batch.py",
    "benchmarks/export_qasper_acceptance.py",
    "benchmarks/review_qasper_labels.py",
    "benchmarks/qasper_labels.html",
    "benchmarks/blind_review.html",
    "benchmarks/build_blind_review.py",
    "benchmarks/local_workspace.py",
    "benchmarks/build_qasper_memory.py",
    "benchmarks/check_pdf_annotations.py",
    "benchmarks/pdf_annotation.html",
    "benchmarks/pdf_run_integrity.py",
    "benchmarks/review_pdf_run.py",
    "benchmarks/run_pdf_comparison.py",
    "benchmarks/recover_pdf_export.py",
    "benchmarks/audit_pdf_launches.py",
    "benchmarks/audit_qasper_launches.py",
    "benchmarks/run_qasper_extensions.py",
    "fixtures/synthetic/README.md",
    "fixtures/synthetic/corpus.json",
    "tests/fixtures/conversation_report.json",
    "macos/build-requirements.txt",
    # Public records only. Never collect entire data or evaluation directories.
    "examples/phase6/README.md",
    "examples/phase6/live/connectivity.md",
    "examples/phase6/live/usage.json",
    "examples/phase7/acceptance.csv",
    "examples/phase7/supplement.csv",
    "examples/phase8/citations.csv",
    "examples/phase8/requests.csv",
    "examples/phase9/check_pdf.py",
    "examples/phase9/compare.py",
    "examples/phase9/pdf-rerank.json",
    "examples/phase9/pdf-retrieval.json",
    "examples/phase9/qasper-06-rerank.json",
    "examples/phase9/qasper-06-retrieval.json",
    "examples/phase9/qasper-06.json",
    "examples/phase9/rerank.py",
    "examples/phase9/verify.py",
    "examples/phase10/check_feedback.py",
    "examples/phase10/check_regression.py",
    "examples/phase10/context_probe.py",
    "examples/phase10/context-queries.json",
    "examples/phase10/context-probe.json",
    "examples/phase10/feedback-regression.json",
    "examples/phase10/feedback.json",
    "examples/phase10/feedback-locations.json",
    "examples/phase10/preview.json",
    "examples/phase10/profile_preview.py",
    "examples/phase11/holdout.json",
    "examples/phase11/holdout-v2.json",
    "examples/phase11/m9-regression.json",
    "examples/phase11/m9-replay.json",
    "examples/phase11/m9-depth.json",
    "examples/phase11/m9-depth-replay.json",
    "examples/phase11/probe_depth.py",
    "examples/phase11/probe_queries.py",
    "examples/phase11/probe_batching.py",
    "examples/phase11/probe_pdf_coverage.py",
    "examples/phase11/probe_grouped.py",
    "examples/phase11/probe_pdf_preview.py",
    "examples/phase11/preview_report.py",
    "examples/phase11/preview_view.html",
    "examples/phase11/pdf-preview.json",
    "examples/phase11/coverage_validation.py",
    "examples/phase11/coverage_report.py",
    "examples/phase11/coverage_view.html",
    "examples/phase11/pdf-coverage.json",
    "examples/phase11/probe_lineage.py",
    "examples/phase11/probe_dense_rerank.py",
    "examples/phase11/lineage_validation.py",
    "examples/phase11/dense_validation.py",
    "examples/phase11/lineage_report.py",
    "examples/phase11/lineage_view.html",
    "examples/phase11/m9-lineage.json",
    "examples/phase11/m9-dense-rerank.json",
    "examples/phase11/batch_report.py",
    "examples/phase11/m9-batching.json",
    "examples/phase11/m9-batching-replay.json",
    "examples/phase11/query_protocol.json",
    "examples/phase11/query_effects.py",
    "examples/phase11/query_report.py",
    "examples/phase11/query_view.html",
    "examples/phase11/m9-query.json",
    "examples/phase11/m9-query-replay.json",
    "examples/phase11/probe_regression.py",
    "examples/phase11/view_probe.py",
    "examples/phase11/probe_view.html",
    "examples/phase11/paper_pairs.py",
    "examples/phase11/pairs_view.html",
    "examples/phase11/pool_protocol.json",
    "examples/phase11/probe_pool.py",
    "examples/phase11/m9-pool.json",
    "examples/phase11/pool_report.py",
    "examples/phase11/pool_view.html",
    "examples/phase11/probe_blocks.py",
    "examples/phase11/blocks_protocol.json",
    "examples/phase11/m9-blocks.json",
    "examples/phase11/blocks_report.py",
    "examples/phase11/transformers.json",
    "examples/phase13/bert-roberta.json",
    "examples/phase13/verify_pair.py",
    "examples/phase13/pair-audit.json",
    "examples/phase13/scorecard.py",
    "examples/phase13/resnet-densenet.json",
    "examples/phase13/v8-audit.json",
    "examples/phase13/v9-case.json",
    "examples/phase13/v9-audit.json",
    "examples/phase13/v10-case.json",
    "examples/phase13/v10-audit.json",
    "examples/phase13/v11-case.json",
    "examples/phase13/v11-audit.json",
    "examples/phase13/bart-pegasus.json",
    "examples/phase13/summarization-audit.json",
    "examples/phase13/window_replay.py",
    "examples/phase13/window-replay.json",
    "examples/phase13/v12-case.json",
    "examples/phase13/v12-audit.json",
    "examples/phase13/v13-case.json",
    "examples/phase13/v13-audit.json",
    "examples/phase13/v14-case.json",
    "examples/phase13/v14-audit.json",
    "examples/phase13/v15-case.json",
    "examples/phase13/v15-audit.json",
    "examples/phase13/evidence_flow.py",
    "examples/phase13/evidence-flow.json",
    "examples/phase13/simclr-moco.json",
    "examples/phase13/contrast-audit.json",
    "examples/phase13/contrast-targets.json",
    "examples/phase13/contrast-flow.json",
    "examples/phase13/wav2vec-hubert.json",
    "examples/phase13/speech-audit.json",
    "examples/phase13/v17-detection-case.json",
    "examples/phase13/v17-detection-audit.json",
    "examples/phase13/v17-summary-case.json",
    "examples/phase13/scoped_replay.py",
    "examples/phase13/scoped-replay.json",
    "examples/phase13/v16-contrast-case.json",
    "examples/phase13/v16-contrast-audit.json",
    "examples/phase13/v16-summary-case.json",
    "examples/phase13/v16-summary-audit.json",
    "examples/phase13/detr-deformable.json",
    "examples/phase13/detection-audit.json",
    "examples/phase13/comparison_card.py",
    "examples/phase14/rag-diagnostic.json",
    "examples/phase14/rag-replay.json",
    "examples/phase14/reading-case.json",
    "examples/phase14/reading-audit.json",
    "examples/phase15/review_pair.py",
    "examples/phase15/inspect_gap.py",
    "examples/phase31/README.md",
    "examples/phase31/check_spans.py",
    "examples/phase31/papers.csv",
    "examples/phase31/reproduce.py",
    "examples/phase42/VERIFY.md",
    "examples/phase42/compare.html",
    "examples/phase42/point-matrix.csv",
    "examples/phase42/report.md",
    "examples/phase42/summary.json",
    "examples/phase42/verify_coverage.py",
    "web/index.html",
    "web/package-lock.json",
    "web/package.json",
    "web/playwright.config.ts",
    "web/tsconfig.json",
    "web/vite.config.ts",
)
SOURCE_TREES = {
    "docs": {".md"},
    "macos": {".plist", ".py", ".swift"},
    "src/researchos": {".py"},
    "tests": {".py"},
    "web/e2e": {".mjs", ".ts"},
    "web/src": {".css", ".ts", ".vue"},
}
EXCLUDED_DIRECTORIES = {"__pycache__", "runs", "dist", "node_modules"}


def source_tree(directory: Path, suffixes: set[str]) -> Iterator[Path]:
    # Reject linked directories before traversing them, including Windows junctions.
    if directory.is_symlink() or directory.is_junction() or directory.resolve() != directory:
        raise ValueError(f"Linked source directory: {directory.name}")
    for path in directory.iterdir():
        if path.name.startswith(".") or path.name in EXCLUDED_DIRECTORIES:
            continue
        if getattr(path.lstat(), "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_HIDDEN:
            continue
        if path.is_symlink() or path.is_junction():
            raise ValueError(f"Linked source entry: {path.name}")
        if path.is_dir():
            yield from source_tree(path, suffixes)
        elif path.suffix in suffixes:
            yield path


def source_files(root: Path) -> list[Path]:
    root = root.resolve()
    paths = [root / name for name in FILES]
    for name, suffixes in SOURCE_TREES.items():
        # The local GitHub upload guide describes the developer's own repository.
        paths.extend(
            path
            for path in source_tree(root / name, suffixes)
            if path != root / "docs" / "github-upload.md"
        )
    for path in paths:
        relative = path.relative_to(root)
        if path.is_symlink() or path.resolve() != path or not path.is_file():
            raise ValueError(f"Missing file or symlink in source archive: {relative}")
        if "\\" in relative.as_posix() or ":" in relative.as_posix():
            raise ValueError(f"Invalid source path: {relative}")
    return sorted(paths)


def write_archive(root: Path, output: Path) -> int:
    root = root.resolve()
    paths = source_files(root)
    project = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    archive_root = f"{project['name']}-{project['version']}"
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.+-]*", archive_root):
        raise ValueError("Invalid source archive directory")
    output.parent.mkdir(parents=True, exist_ok=True)
    with ZipFile(output, "x", compression=ZIP_DEFLATED) as archive:
        for path in paths:
            entry = ZipInfo(f"{archive_root}/{path.relative_to(root).as_posix()}")
            entry.create_system = 3
            shell = path.suffix == ".sh"
            entry.external_attr = (0o100755 if shell else 0o100644) << 16
            data = path.read_bytes()
            if shell:
                data = data.replace(b"\r\n", b"\n").replace(b"\r", b"\n")
            archive.writestr(entry, data, compress_type=ZIP_DEFLATED)
    return len(paths)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True, help="New source ZIP path")
    args = parser.parse_args()
    count = write_archive(ROOT, args.output)
    digest = hashlib.sha256(args.output.read_bytes()).hexdigest()
    print(f"{args.output} ({count} files, SHA-256 {digest})")


if __name__ == "__main__":
    main()
