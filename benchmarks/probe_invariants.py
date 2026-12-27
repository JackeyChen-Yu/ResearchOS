"""Check that selected regressions catch one fault at a time in a disposable, Markdown-free tree."""

import os
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from xml.etree import ElementTree

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = "graph/workflow.py"
LEDGER = "evidence/ledger.py"
PAPERS = "tools/papers.py"
FAULTS = {
    "s01": (
        WORKFLOW,
        'status != "completed" for key in task.depends_on',
        'status == "failed" for key in task.depends_on',
    ),
    "s02": (WORKFLOW, "query=gap.suggested_query,", "query=plans[0].tasks[0].query,"),
    "s03": (
        LEDGER,
        "group = self.work_by_source.get(item.source_id, item.source_id)",
        "group = item.evidence_id",
    ),
    "s04": (
        "providers/offline.py",
        "row.done for row in repeats}) > 1",
        "row.done for row in repeats}) > 2",
    ),
    "s05": (LEDGER, "snapshot.text[start:end] == evidence.exact_span", "bool(evidence.exact_span)"),
    "s06": (PAPERS, "delay = backoff(attempt, reply.retry_after_seconds)", "delay = 0"),
    "s07": (PAPERS, "or attempt + 1 == max_attempts", "or attempt == max_attempts"),
    "s08": (WORKFLOW, 'status = "insufficient_evidence"', 'status = "partial"'),
    "s09": (
        "graph/researcher.py",
        "previous = store.get_operation(key) if store else None",
        "previous = None",
    ),
    "s10": (
        WORKFLOW,
        "request.max_tools - self.tool_count(state)",
        "request.max_tools - self.tool_count(state) - 1",
    ),
    "s11": ("persistence/redact.py", 'return LOCAL_PATH.sub("[LOCAL_PATH]", text)', "return text"),
    "s12": (WORKFLOW, 'if decision == "approve" else', 'if decision in ("approve", "deny") else'),
    "test_tool_call_accepts_only": (
        "contracts.py",
        'if (self.tool == "search_local") !=',
        'if False and (self.tool == "search_local") !=',
    ),
    "test_evidence_span_rejects": (
        "contracts.py",
        "if self.end <= self.start:",
        "if self.end < self.start:",
    ),
    "test_budget_bounds": ("config.py", "MAX_MODEL_CALLS = 24", "MAX_MODEL_CALLS = 25"),
}


def check(directory: Path, selector: str, *, fault: bool) -> None:
    report = directory / "result.xml"
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "-xq",
            "-m",
            "not live",
            "-k",
            selector,
            "--junitxml",
            str(report),
        ],
        cwd=directory,
        env={
            **os.environ,
            "PYTHONPATH": str(directory / "src"),
            "PYTHONDONTWRITEBYTECODE": "1",
            "PYTEST_ADDOPTS": "",
            "RESEARCHOS_MODE": "offline",
            "LLM_API_KEY": "",
            "OPENALEX_API_KEY": "",
            "LANGSMITH_TRACING": "false",
            "LANGCHAIN_TRACING_V2": "false",
        },
        capture_output=True,
        text=True,
        timeout=60,
    )
    if result.returncode != int(fault):
        raise RuntimeError(f"{selector}: unexpected pytest exit {result.returncode}")
    cases = ElementTree.parse(report).findall(".//testcase")
    if not cases or any(case.find("skipped") is not None for case in cases):
        raise RuntimeError("Expected nonempty test selection without skips")
    if fault:
        failed = cases[-1]
        error = failed.find("failure")
        if (
            error is None
            or selector not in failed.attrib["name"]
            or not error.get("message", "").startswith(
                ("AssertionError:", "assert ", "Failed: DID NOT RAISE")
            )
        ):
            raise RuntimeError(f"{selector}: expected an assertion failure in the selected test")
        print(selector, failed.attrib["name"], flush=True)
    else:
        print(f"baseline: {len(cases)} passed", flush=True)


def main() -> None:
    with TemporaryDirectory() as tmp:
        directory = Path(tmp)
        files = [ROOT / "pyproject.toml", ROOT / "fixtures/synthetic/corpus.json"]
        files.extend((ROOT / "src/researchos").rglob("*.py"))
        files.extend(
            ROOT / f"tests/test_{name}.py"
            for name in (
                "phase2_graph",
                "phase2_live",
                "phase2_papers",
                "phase3_faults",
                "phase3_recovery",
                "workflow",
                "evidence",
                "contracts_tools",
                "config_cli",
            )
        )
        for file in files:
            target = directory / file.relative_to(ROOT)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(file.read_bytes())
        check(directory, " or ".join(FAULTS), fault=False)
        for selector, (module, old, new) in FAULTS.items():
            copy = directory / "src/researchos" / module
            original = copy.read_text(encoding="utf-8")
            if original.count(old) != 1:
                raise RuntimeError(f"{selector}: stale fault location in {module}")
            copy.write_text(original.replace(old, new), encoding="utf-8")
            check(directory, selector, fault=True)
            copy.write_text(original, encoding="utf-8")


if __name__ == "__main__":
    main()
