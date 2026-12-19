import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path
from xml.etree import ElementTree

from researchos.contracts import Contract
from researchos.evaluation.artifacts import VERSION, Metric, fraction, write_metrics
from researchos.storage import write_json, write_jsonl, write_text

CHECKS: dict[str, tuple[str, ...]] = {
    "S01": (
        "phase2_graph::test_s01_send_runs_independent_workers_and_waits_for_dependencies",
        "phase2_graph::test_s01_skips_downstream_if_dependency_returns_no_evidence",
    ),
    "S02": (
        "workflow::test_three_counterfactual_runs",
        "phase2_live::test_s02_live_critic_adds_gap_and_retains_previous_evidence",
    ),
    "S03": (
        "phase2_papers::test_index_order_versions_and_s03_same_doi_is_one_independent_source",
        "phase2_papers::test_s03_arxiv_version_alias_and_providers_keep_provenance",
    ),
    "S04": ("workflow::test_same_setting_conflict_preserves_both_sources",),
    "S05": (
        "evidence::test_stable_evidence_and_snapshot_verification",
        "workflow::test_invalid_writer_output_retries_once_and_degrades",
        "phase2_live::test_live_http_native_tool_calls_structured_repair_conflict_and_semantic_review",
    ),
    "S06": ("phase3_faults::test_s06_retry_after_429_succeeds_and_counts_each_attempt",),
    "S07": ("phase3_faults::test_s07_primary_timeouts_use_last_slot_for_fallback",),
    "S08": ("phase3_faults::test_s08_all_sources_empty_ends_cleanly_without_claims",),
    "S09": (
        "phase3_recovery::test_s09_sigkill_after_tool_commit_and_resume_in_a_new_process",
        "phase3_recovery::test_s09_uncertain_external_request_is_not_repeated_after_sigkill",
    ),
    "S10": ("phase3_faults::test_s10_parallel_candidates_with_one_slot_send_one_physical_request",),
    "S11": ("phase3_faults::test_s11_abstract_instruction_cannot_add_tools_or_expose_credentials",),
    "S12": (
        "phase3_recovery::test_s12_deny_approval_keeps_prior_evidence_and_replay_is_idempotent",
    ),
}

MEMORY = (
    "phase3_memory::test_two_run_budget_preference_inheritance_override_optin_isolation_and_removal",
    "phase3_memory::test_experiences_rank_by_overlap_and_age_skip_expired_and_delete_by_scope",
    "phase3_memory::test_remember_requires_opt_in_and_saves_only_reusable_strategy",
)


class CheckResult(Contract):
    id: str
    status: str
    requested: tuple[str, ...]
    observed: tuple[str, ...]
    failures: tuple[str, ...]
    elapsed_seconds: float
    report: str = "junit.xml"
    trace_root: str = "check-runs/"


def node_id(named: str) -> str:
    module, test = named.split("::")
    return f"tests/test_{module}.py::{test}"


def smoke(output: Path, checkout: Path, *, memory_only: bool = False) -> tuple[int, int, int]:
    groups = {"M01": MEMORY} if memory_only else CHECKS
    targets = [node_id(item) for names in groups.values() for item in names]
    if not (checkout / "pyproject.toml").is_file() or any(
        not (checkout / name.split("::")[0]).is_file() for name in targets
    ):
        raise ValueError("机制验收需要包含 tests/ 的项目源码及开发依赖")
    try:
        run = subprocess.run(
            [
                sys.executable,
                "-m",
                "pytest",
                "-q",
                "-m",
                "not live",
                "--disable-socket",
                "--junitxml",
                str(output / "junit.xml"),
                "--basetemp",
                str(output / "check-runs"),
                *targets,
            ],
            cwd=checkout,
            capture_output=True,
            text=True,
            timeout=120,
        )
        exit_code = run.returncode
        logs = run.stdout + run.stderr
    except subprocess.TimeoutExpired as exc:
        exit_code = 124
        logs = f"pytest timed out after {exc.timeout} seconds"
    write_text(output / "pytest.log", logs)
    xml = output / "junit.xml"
    tests = list(ElementTree.parse(xml).getroot().iter("testcase")) if xml.is_file() else []
    results = []
    for case, names in groups.items():
        observed, failures, elapsed = [], [], 0.0
        for name in names:
            module, function = name.split("::")
            selected = [
                row
                for row in tests
                if row.get("classname", "").split(".")[-1] == f"test_{module}"
                and row.get("name", "").split("[", 1)[0] == function
            ]
            if not selected:
                failures.append(f"missing: {node_id(name)}")
            for test in selected:
                full_name = f"tests/test_{module}.py::{test.get('name')}"
                observed.append(full_name)
                elapsed += float(test.get("time") or 0)
                for cause in ("failure", "error", "skipped"):
                    if test.find(cause) is not None:
                        failures.append(f"{cause}: {full_name}")
        results.append(
            CheckResult(
                id=case,
                status="failed" if failures else "passed",
                requested=tuple(node_id(name) for name in names),
                observed=tuple(observed),
                failures=tuple(failures),
                elapsed_seconds=round(elapsed, 6),
            )
        )
    passed = sum(result.status == "passed" for result in results)
    write_jsonl(output / "per_task.jsonl", results)
    title = "记忆机制验收" if memory_only else "离线 Smoke 验收"
    write_text(
        output / "summary.md",
        f"# {title}\n\n通过 {passed}/{len(results)} 组机制检查。"
        "\n\n外部接口通过模拟响应验证。模型质量和费用指标为 N/A。\n\n"
        "| 用例 | 实际状态 | 执行的 pytest 项数 |\n| --- | --- | ---: |\n"
        + "\n".join(f"| {r.id} | {r.status} | {len(r.observed)} |" for r in results)
        + "\n",
    )
    metrics = [
        Metric(
            "F",
            "Mechanism Pass Rate",
            fraction(passed, len(results)),
            passed,
            len(results),
            layer="mechanism",
        )
    ]
    if not memory_only:
        recovery = {
            "test_s06_retry_after_429_succeeds_and_counts_each_attempt",
            "test_s07_primary_timeouts_use_last_slot_for_fallback",
            "test_s09_sigkill_after_tool_commit_and_resume_in_a_new_process",
        }
        recovery_observations = [test for test in tests if test.get("name") in recovery]
        recovered = sum(
            all(test.find(status) is None for status in ("failure", "error", "skipped"))
            for test in recovery_observations
        )
        metrics.append(
            Metric(
                "F",
                "Recovery Rate",
                fraction(recovered, len(recovery_observations)),
                recovered,
                len(recovery_observations),
                layer="mechanism",
            )
        )
    write_metrics(output / "metrics.csv", metrics)
    lines = ["# 验收失败", ""]
    for result in results:
        for failure in result.failures:
            lines.append(f"- {result.id} · `{failure}`")
    if passed == len(results) and exit_code == 0:
        lines.append("本次未观察到失败。")
    elif exit_code:
        lines.append(f"- pytest 退出码 {exit_code}，详见 [运行日志](pytest.log)。")
    write_text(output / "failures.md", "\n".join(lines) + "\n")
    write_json(
        output / "manifest.json",
        {
            "version": VERSION,
            "suite": "memory" if memory_only else "smoke",
            "mode": "offline",
            "pytest_exit_code": exit_code,
            "passed": passed,
            "cases": len(results),
            "observed_pytest_items": len(tests),
            "test_selectors": targets,
            "real_model_calls": 0,
            "finished_at": datetime.now(UTC).isoformat(),
            "report": "summary.md",
            "trace_root": "check-runs/",
        },
    )
    return passed, len(results), exit_code
