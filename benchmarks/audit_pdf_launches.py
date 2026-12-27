"""Read-only inventory of one PDF plan's launches. No PDF, label or model access."""

import argparse
import json
import re
import sqlite3
import stat
from collections.abc import Sequence
from hashlib import sha256
from pathlib import Path

from pdf_run_integrity import check_budget, events_for
from run_pdf_comparison import PLAN_SCHEMA, launch_digest

from researchos.contracts import Request
from researchos.evaluation.batch import digest_json, read_record
from researchos.evaluation.launch import launch_history
from researchos.persistence.model_audit import audit_model_calls
from researchos.persistence.usage import display_count, readonly_ledger, recorded_usage

_ID = re.compile(r"[0-9a-f]{12}4[0-9a-f]{3}[89ab][0-9a-f]{15}")
_RUN = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}")
_USAGE = (
    "model_calls",
    "model_calls_without_usage",
    "pending_model_calls",
    "unknown_operations",
    "input_tokens",
    "output_tokens",
)
_TERMINAL = ("completed", "partial", "insufficient_evidence")


def _record(path: Path) -> dict[str, object]:
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size > 256 * 1024:
        raise ValueError("记录路径或格式异常")
    return read_record(path)


def _plan(path: Path) -> tuple[dict[str, object], str]:
    preview = _record(path)
    digest = preview.get("plan_sha256")
    if (
        preview.get("plan_schema") not in ("pdf-comparison-plan-v1", PLAN_SCHEMA)
        or not isinstance(digest, str)
        or digest != digest_json({k: v for k, v in preview.items() if k != "plan_sha256"})
    ):
        raise ValueError("预算计划无效")
    return preview, digest


def _matches(preview: dict[str, object], budget: dict[str, object]) -> bool:
    return preview.keys() <= budget.keys() and digest_json(
        {key: budget[key] for key in preview}
    ) == digest_json(preview)


def audit_launch(
    archive: Path, budget: dict[str, object], plan: Path | None = None
) -> dict[str, object]:
    """Validate the archived claim and, optionally, its place in the original chain."""
    result: dict[str, object] = {
        "launch_status": "conflict",
        "launch_id": None,
        "retry_after": None,
        "launch_history_matches": None,
    }
    digest = budget.get("plan_sha256")
    checked = budget.get("plan_verified")
    bound = "launch_sha256" in budget
    try:
        if plan:
            # The launch history is keyed by directory and digest. A sibling
            # file can address that same history without being the original plan.
            preview, _ = _plan(plan)
            if not _matches(preview, budget):
                return result
        try:
            launch = _record(archive / "launch.json")
        except FileNotFoundError:
            launch = None
        if not bound and launch is None:
            if (
                plan
                and isinstance(digest, str)
                and (checked is True or budget.get("requires_annotations") is True)
                and launch_history(plan, digest)
            ):
                result["launch_history_matches"] = False
                return result
            result["launch_status"] = (
                "unplanned"
                if checked is False and budget.get("requires_annotations") is False
                else "legacy_unknown"
            )
            return result
        if not launch or checked is not True or not isinstance(digest, str):
            return result
        current, previous = launch.get("launch_id"), launch.get("retry_after")
        request = budget.get("request_sha256")
        if (
            set(launch) != {"plan_sha256", "launch_id", "retry_after"}
            or not re.fullmatch("[0-9a-f]{64}", digest)
            or launch["plan_sha256"] != digest
            or not isinstance(current, str)
            or not _ID.fullmatch(current)
            or current == previous
            or (
                previous is not None
                and (not isinstance(previous, str) or not _ID.fullmatch(previous))
            )
            or not isinstance(request, str)
            or (bound and budget["launch_sha256"] != launch_digest(launch, request))
        ):
            return result
        if plan:
            result["launch_history_matches"] = False
            ids = launch_history(plan, digest)
            index = ids.index(current)
            if previous != (ids[index - 1] if index else None):
                return result
            result["launch_history_matches"] = True
    except (OSError, ValueError, RecursionError):
        return result
    result.update(
        launch_status="verified" if bound else "legacy_unbound",
        launch_id=current,
        retry_after=previous,
    )
    return result


def _ledger_binding(run: Path, budget_hash: str) -> bool:
    with readonly_ledger(run) as db:
        saved = db.execute("SELECT value FROM state WHERE key='pdf_budget_sha256'").fetchone()
    if saved is None:
        return False
    if json.loads(saved[0]) != budget_hash:
        raise ValueError("账本所属预算不一致")
    return True


def _usage(
    run: Path, request: Request, budget: dict[str, object], budget_hash: str
) -> dict[str, object]:
    """Keep counts from interrupted runs. A missing archive cannot prove zero spend."""
    journal = recorded_usage(run)
    try:
        exported = _record(run / "usage.json")
    except FileNotFoundError:
        exported = {}
    source = journal or exported
    values = {key: display_count(source.get(key)) for key in _USAGE}
    if journal and any(
        key in exported and display_count(exported[key]) != display_count(journal.get(key))
        for key in (
            *_USAGE,
            "token_budget_accounted",
            "local_tool_calls",
            "external_tool_calls",
            "shared_model_calls",
            "shared_local_tool_calls",
        )
    ):
        raise ValueError("用量不一致")
    # A ledger alone still describes requests after interruption. Only a final
    # event stream tied to those operations can substantiate complete accounting.
    events_path = run / "events.jsonl"
    events = None
    if events_path.exists() or events_path.is_symlink():
        info = events_path.lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise ValueError("事件文件异常")
        events, status = events_for(run)
        if status == "conflict":
            raise ValueError("运行事件不一致")
    usage = {**exported, **journal}
    if "active_seconds" in exported:
        usage["active_seconds"] = exported["active_seconds"]
    limits = check_budget(request, budget, usage, events)
    ledger_status = "unavailable"
    if journal:
        bound = _ledger_binding(run, budget_hash)
        if events:
            audit = audit_model_calls(run, journal, exported, events)
            if audit:
                if audit["status"] == "conflict":
                    raise ValueError("请求与账本事件不一致")
                ledger_status = (
                    "matched" if bound and audit["status"] == "matched" else "incomplete"
                )
    if any(values[key] != 0 for key in _USAGE[1:4]) or any(
        values[key] is None for key in ("model_calls", "input_tokens", "output_tokens")
    ):
        values["input_tokens"] = values["output_tokens"] = None
    return {
        "usage_source": "ledger" if journal else "export" if exported else "unknown",
        "model_audit": ledger_status,
        "budget_ok": limits["budget_ok"],
        "budget_issues": limits["budget_issues"],
        **values,
    }


def _attempt(
    folder: Path, preview: dict[str, object], current: str, previous: str | None
) -> dict[str, object]:
    budget = _record(folder / "budget.json")
    binding = audit_launch(folder, budget)
    if (
        binding["launch_id"] != current
        or binding["retry_after"] != previous
        or not _matches(preview, budget)
    ):
        raise ValueError("预算与启动记录不一致")
    fields: dict[str, object] = {"launch_status": binding["launch_status"], "state": "incomplete"}
    runs = [p for p in folder.iterdir() if _RUN.fullmatch(p.name)]
    if not runs:
        return fields
    (run,) = runs
    if run.is_symlink() or run.is_junction() or not run.is_dir():
        raise ValueError("运行目录异常")
    request = Request.model_validate(_record(run / "request.json"))
    if (
        request.mode != "live"
        or not request.library_ids
        or sha256(request.model_dump_json().encode()).hexdigest() != budget["request_sha256"]
        or digest_json(request.model_dump(mode="json", exclude={"library_ids"}))
        != preview["controls_sha256"]
    ):
        raise ValueError("请求与预算不一致")
    budget_hash = sha256((folder / "budget.json").read_bytes()).hexdigest()
    try:
        fields.update(_usage(run, request, budget, budget_hash))
    except (OSError, ValueError, TypeError, sqlite3.Error, RecursionError):
        fields.update(
            usage_source="conflict",
            model_audit="conflict",
            budget_ok=False,
            budget_issues=["conflict:usage"],
        )
    try:
        manifest = _record(run / "manifest.json")
    except FileNotFoundError:
        return fields
    if (
        manifest.get("run_id") != run.name
        or manifest.get("mode") != "live"
        or manifest.get("retrieval") != "library_pdf"
        or manifest.get("model") != budget.get("model")
        or ("pdf_budget_sha256" in manifest) != ("launch_sha256" in budget)
        or ("pdf_budget_sha256" in manifest and manifest["pdf_budget_sha256"] != budget_hash)
    ):
        raise ValueError("清单与预算不一致")
    status = manifest.get("status")
    if status == "failed" or (status in _TERMINAL and manifest.get("finished_at")):
        fields["state"] = status
    return fields


def inventory(plan: Path, roots: Sequence[Path]) -> dict[str, object]:
    preview, digest = _plan(plan)
    history = launch_history(plan, digest)
    matches: dict[str, set[Path]] = {key: set() for key in history}
    unlinked: set[Path] = set()
    for root in roots:
        if root.is_symlink() or root.is_junction():
            raise ValueError("请提供原始输出目录")
        if not root.exists():
            continue
        for folder in root.iterdir():
            if folder.is_symlink() or folder.is_junction() or not folder.is_dir():
                continue
            try:
                launch = _record(folder / "launch.json")
            except (OSError, ValueError):
                continue
            key = launch.get("launch_id")
            if isinstance(key, str) and key in matches:
                matches[key].add(folder.resolve())
            elif launch.get("plan_sha256") == digest:
                # An intact prefix of a truncated chain still passes its internal checks.
                unlinked.add(folder.resolve())
    rows = []
    previous = None
    for current, folders in matches.items():
        row: dict[str, object] = {
            "launch_id": current,
            "retry_after": previous,
            "launch_status": "missing",
            "state": "missing",
            "usage_source": "unknown",
            "model_audit": "unavailable",
            "budget_ok": None,
            "budget_issues": [],
            **dict.fromkeys(_USAGE),
        }
        if folders:
            try:
                (archive,) = folders
                row.update(_attempt(archive, preview, current, previous))
            except (OSError, KeyError, ValueError, RecursionError):
                row.update(state="conflict", launch_status="conflict")
        rows.append(row)
        previous = current
    if launch_history(plan, digest) != history or _plan(plan)[1] != digest:
        raise ValueError("核对期间计划或启动记录已变化，请重新核对")
    totals = {}
    for name in ("model_calls", "input_tokens", "output_tokens"):
        known = [value for row in rows if type(value := row[name]) is int]
        totals[name] = sum(known) if rows and not unlinked and len(known) == len(rows) else None
    return {
        "plan_sha256": digest,
        "attempts": len(rows),
        "unlinked_archives": len(unlinked),
        "unknown_usage": sum(row["input_tokens"] is None for row in rows),
        "new_model_requests": 0,
        "launches": rows,
        "totals": totals,
        "accounting_complete": bool(rows)
        and None not in totals.values()
        and all(
            row["state"] in (*_TERMINAL, "failed")
            and row["launch_status"] == "verified"
            and row["usage_source"] == "ledger"
            and row["model_audit"] == "matched"
            and row["budget_ok"] is True
            for row in rows
        ),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--plan", type=Path, required=True)
    parser.add_argument("--out-dir", type=Path, required=True, action="append")
    args = parser.parse_args(argv)
    try:
        report = inventory(args.plan, args.out_dir)
    except (OSError, ValueError, RecursionError):
        parser.error("无法核对原计划、启动记录或输出目录，请保留原档并检查完整性。")
    print(json.dumps(report, indent=2))
    return int(not report["accounting_complete"])


if __name__ == "__main__":
    raise SystemExit(main())
