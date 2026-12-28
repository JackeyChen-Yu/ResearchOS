"""Exercise the source packager only on a synthetic project in the test directory."""

import re
import runpy
import shlex
import stat
import sys
from pathlib import Path
from urllib.parse import unquote, urlsplit
from zipfile import ZipFile

import pytest

from researchos.cli import build_parser

ROOT = Path(__file__).resolve().parents[1]
PACKAGER = runpy.run_path(str(ROOT / "scripts/package_release.py"))


def test_guide_links_resolve_in_the_source_archive():
    paths = set(PACKAGER["source_files"](ROOT))
    for guide in paths:
        if guide.suffix != ".md":
            continue
        for link in re.findall(r"\]\(([^()\s]+)\)", guide.read_text(encoding="utf-8")):
            url = urlsplit(link)
            if not url.scheme and not url.netloc and url.path:
                assert (guide.parent / unquote(url.path)).resolve() in paths, (guide, link)


def test_current_guide_examples_parse_without_executing_commands():
    parser = build_parser()
    for name in ("README.md", "benchmarks/README.md", "docs/evaluation.md"):
        source = (ROOT / name).read_text(encoding="utf-8").replace("\\\n", " ")
        for line in source.splitlines():
            if not line.lstrip().startswith("uv run "):
                continue
            args = shlex.split(line)
            if "researchos" in args:
                parser.parse_args(args[args.index("researchos") + 1 :])


def test_source_manifest_includes_public_records_and_developer_tools():
    # Inspect names only. Never copy the developer's working tree into the test archive.
    paths = {path.relative_to(ROOT).as_posix() for path in PACKAGER["source_files"](ROOT)}
    assert {
        ".gitattributes",
        ".env.example",
        "scripts/build_macos.sh",
        "scripts/verify_distribution.py",
        "scripts/verify_upgrade.py",
        "benchmarks/export_qasper_acceptance.py",
        "benchmarks/agent_protocol.json",
        "benchmarks/agent_protocol.py",
        "benchmarks/agent_scorecard.py",
        "benchmarks/research_agent.py",
        "docs/research-agent-benchmark.md",
        "benchmarks/audit_pdf_launches.py",
        "benchmarks/audit_qasper_launches.py",
        "benchmarks/recover_pdf_export.py",
        "scripts/dev-windows.ps1",
        "scripts/install_e5.py",
        "scripts/inspect_contracts.py",
        "benchmarks/probe_context.py",
        "benchmarks/probe_invariants.py",
        "benchmarks/build_qasper_holdout.py",
        "benchmarks/compare_live_runs.py",
        "benchmarks/check_qasper_batch.py",
        "benchmarks/review_qasper_labels.py",
        "benchmarks/qasper_labels.html",
        "benchmarks/blind_review.html",
        "benchmarks/build_blind_review.py",
        "benchmarks/local_workspace.py",
        "benchmarks/check_pdf_annotations.py",
        "benchmarks/pdf_annotation.html",
        "benchmarks/review_pdf_run.py",
        "benchmarks/pdf_run_integrity.py",
        "benchmarks/run_pdf_comparison.py",
        "examples/phase6/live/usage.json",
        "examples/phase7/supplement.csv",
        "examples/phase8/citations.csv",
        "examples/phase9/check_pdf.py",
        "examples/phase9/compare.py",
        "examples/phase9/verify.py",
        "examples/phase9/rerank.py",
        "examples/phase9/qasper-06.json",
        "examples/phase9/qasper-06-retrieval.json",
        "examples/phase9/qasper-06-rerank.json",
        "examples/phase9/pdf-retrieval.json",
        "examples/phase9/pdf-rerank.json",
        "examples/phase10/check_feedback.py",
        "examples/phase10/check_regression.py",
        "examples/phase10/context_probe.py",
        "examples/phase10/context-queries.json",
        "examples/phase10/context-probe.json",
        "examples/phase10/feedback-regression.json",
        "examples/phase10/feedback.json",
        "examples/phase10/feedback-locations.json",
        "examples/phase10/profile_preview.py",
        "examples/phase10/preview.json",
        "examples/phase11/holdout.json",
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
        "examples/phase11/pool_view.html",
        "examples/phase11/pool_report.py",
        "examples/phase11/pool_protocol.json",
        "examples/phase11/probe_pool.py",
        "examples/phase11/m9-pool.json",
        "examples/phase11/blocks_protocol.json",
        "examples/phase11/probe_blocks.py",
        "examples/phase11/blocks_report.py",
        "examples/phase11/m9-blocks.json",
        "examples/phase11/transformers.json",
        "tests/fixtures/conversation_report.json",
        "src/researchos/tools/embedding.py",
        "web/src/components/ComparisonTable.vue",
        "web/e2e/comparison.spec.ts",
    } <= paths


@pytest.fixture
def project(tmp_path):
    root = tmp_path / "source"
    for relative in PACKAGER["FILES"]:
        path = root / relative
        path.parent.mkdir(exist_ok=True, parents=True)
        path.write_bytes(b"fixture\r\n")
    for directory in PACKAGER["SOURCE_TREES"]:
        (root / directory).mkdir(exist_ok=True, parents=True)
    (root / "src/researchos/test.py").write_bytes(b"pass\r\n")
    (root / "pyproject.toml").write_bytes(b'[project]\nname = "test"\nversion = "1.2.3"\n')
    (root / "scripts/build_macos.sh").write_bytes(b"#!/bin/bash\r\nexit 0\r\n")
    return root


def test_zip_excludes_local_data_and_preserves_shell_execution(project, tmp_path):
    for relative in (
        ".env",
        ".connection.json",
        ".researchos/models/model.onnx",
        "runs/raw/answer.json",
        "web/src/models/tokenizer.json",
        "src/researchos/library.sqlite3",
        "docs/private.pdf",
        "docs/github-upload.md",
        "docs/.drafts/notes.md",
        "tests/.secret.py",
        "tests/fixtures/private.json",
        "benchmarks/draft.md",
        "benchmarks/unlisted.local.html",
        "benchmarks/feedback.reviewed.json",
        "benchmarks/feedback.reviewed.jsonl",
        "benchmarks/public.jsonl",
        "benchmarks/frozen/grader_only.jsonl",
        "benchmarks/frozen/corpora.jsonl",
        "examples/phase6/live/private.json",
        "examples/phase9/unlisted.json",
        "examples/phase10/private.csv",
    ):
        path = project / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"PRIVATE-CANARY")

    output = tmp_path / "fixture.zip"
    count = PACKAGER["write_archive"](project, output)
    with ZipFile(output) as archive:
        expected = {*PACKAGER["FILES"], "src/researchos/test.py"}
        assert count == len(expected)
        assert set(archive.namelist()) == {f"test-1.2.3/{name}" for name in expected}
        assert all(b"PRIVATE-CANARY" not in archive.read(name) for name in archive.namelist())
        script = archive.getinfo("test-1.2.3/scripts/build_macos.sh")
        assert script.create_system == 3
        assert stat.S_IMODE(script.external_attr >> 16) == 0o755
        assert archive.read(script) == b"#!/bin/bash\nexit 0\n"
        regular = archive.getinfo("test-1.2.3/src/researchos/test.py")
        assert stat.S_IMODE(regular.external_attr >> 16) == 0o644
        assert archive.read(regular) == b"pass\r\n"
    with pytest.raises(FileExistsError):
        PACKAGER["write_archive"](project, output)


@pytest.mark.parametrize("directory", [True, False])
def test_linked_sources_rejected_before_writing(project, tmp_path, monkeypatch, directory):
    link = project / ("docs/linked" if directory else "src/researchos/linked.py")
    target = tmp_path / "external"
    if directory:
        target.mkdir()
    else:
        target.write_bytes(b"PRIVATE-CANARY")
    try:
        link.symlink_to(target, target_is_directory=directory)
    except OSError as exc:
        if sys.platform != "win32" or exc.winerror != 1314:
            raise
        # A restricted Windows account cannot create an actual symbolic link.
        if directory:
            link.mkdir()
        else:
            link.write_bytes(b"PRIVATE-CANARY")
        original = Path.is_symlink
        monkeypatch.setattr(Path, "is_symlink", lambda path: path == link or original(path))
    output = tmp_path / "linked.zip"
    with pytest.raises(ValueError, match="Linked source"):
        PACKAGER["write_archive"](project, output)
    assert not output.exists()


def test_missing_public_record_rejected_before_writing(project, tmp_path):
    (project / "examples/phase10/feedback.json").unlink()
    output = tmp_path / "missing.zip"
    with pytest.raises(ValueError, match="feedback.json"):
        PACKAGER["write_archive"](project, output)
    assert not output.exists()
