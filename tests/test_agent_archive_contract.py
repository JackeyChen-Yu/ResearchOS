"""Synthetic archive contracts only. No graph, provider or evaluation input."""

import json
from importlib import import_module
from pathlib import Path
from uuid import uuid4

import pytest
from test_compare_live_runs import archive, change

from researchos.evaluation.batch import BUDGET_KEYS, batch_fields, read_plan
from researchos.persistence.sqlite_paths import windows_path
from researchos.storage import write_json


@pytest.fixture
def bench(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "benchmarks"))
    return import_module("agent_benchmark")


def read(path):
    return [json.loads(line) for line in path.read_bytes().splitlines()]


def save(path, rows):
    path.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")


def bind(root, rows, diagnostics):
    save(root / "per_task.jsonl", rows)
    save(root / "retrieval.jsonl", diagnostics)
    change(root, label_statuses=["draft"], **batch_fields(root, read_plan(root / "batch.json")))


def sidecars(directory, source, step):
    directory.mkdir(parents=True)
    plan = {
        "version": 1,
        "tasks": [
            {"id": "w", "objective": "synthetic", "query": {"terms": ["x"]}, "acceptance": "x"}
        ],
    }
    results = {"w": {"task_id": "w", "status": "completed", "evidence_ids": step["merged_ids"]}}
    write_json(directory / "plan_versions.json", [plan])
    write_json(directory / "task_results.json", results)
    events = []

    def event(kind, details, task=None, summary=""):
        events.append(
            dict(
                event_id=len(events) + 1,
                run_id=directory.name,
                node="worker",
                task_id=task,
                event_type=kind,
                timestamp="2026-01-01T00:00:00Z",
                duration_ms=1,
                public_summary=summary,
                details=details,
            )
        )

    if source:
        event("shared_first_round", {"source_run": source, "model": 2, "local": 1})
    else:
        ranking = {k: step[k] for k in ("method", "candidate_ids", "returned_ids", "limit")}
        event("plan_created", plan)
        event("tool_finished", {"ranking": ranking, "search_ms": step["duration_ms"]}, "w")
        event("worker_merged", {"evidence_ids": step["merged_ids"]}, "w", "completed")
    event("artifacts_saved", {})
    save(directory / "events.jsonl", events)


@pytest.fixture
def batch(tmp_path):
    root = archive(windows_path(tmp_path / "b"), "baseline", size=1, bound=True)
    rows = read(root / "per_task.jsonl")
    diagnostics = read(root / "retrieval.jsonl")
    parents = {}
    directories = []
    for row, diagnostic in zip(rows, diagnostics, strict=True):
        strategy, repeat, ident = row["strategy"], row["repeat"], str(uuid4())
        if strategy == "F":
            parents[repeat] = ident
        source = parents[repeat] if strategy == "A1" else None
        relative = f"tasks/{row['task_id']}/{strategy}/{repeat}/{ident}"
        row.update(
            report=f"{relative}/report.json",
            trace=f"{relative}/events.jsonl".replace("/", "\\"),
            shared_from=source,
            evidence_required=1,
        )
        row["usage"]["rounds"] = 1
        diagnostic["usage"] = row["usage"].copy()
        directories.append(root / relative)
        sidecars(directories[-1], source, diagnostic["trace"]["searches"][0])
    bind(root, rows, diagnostics)
    return root, rows, diagnostics, directories


def test_live_validates_shared_prefix_in_source_order_but_keeps_row_order(bench, batch):
    root, rows, diagnostics, _ = batch
    bind(root, rows[::-1], diagnostics[::-1])
    data = bench.live(root)
    assert data["rows"][0]["strategy"] == "A1"
    assert data["task_limits"].keys() == BUDGET_KEYS
    assert data["status"]["total_model_requests"] == 12
    assert data["board"]["F"]["model_calls"] == 8
    control = data["board"]["A1"]
    assert control["strict"] == 1 and control["attempts"] == 2
    assert control["shared_model_calls"] == control["model_calls"] == 4
    assert control["complete"] == control["complete_known"] == 2
    assert control["judge_calls"] == 0
    for row in data["rows"]:
        assert row["planned"] == row["completed"] == 1
        assert row["trajectory_status"] == "complete"
        assert row["rates"]["candidate_recall"] == row["rates"]["returned_recall"] == (1, 1)
        assert row["budget_status"] == "unknown"  # fixture lacks active time and token budget
        assert row["answer_available"] and row["evidence_complete"]
        assert row["proposed"] == 0 and not row["timeout"]


@pytest.mark.parametrize("defect", ["repeat", "parent", "uuid", "path", "category", "usage"])
def test_live_rejects_inconsistent_bound_records_even_if_row_count_matches(bench, batch, defect):
    root, rows, diagnostics, directories = batch
    if defect == "repeat":
        rows[1]["repeat"] = diagnostics[1]["repeat"] = 3
    elif defect == "parent":
        rows[2]["shared_from"] = directories[1].name
    elif defect == "uuid":
        for name in ("trace", "report"):
            rows[2][name] = rows[2][name].replace(directories[2].name, directories[0].name)
    elif defect == "path":
        rows[0]["trace"] = rows[0]["trace"].replace("\\F\\1\\", "\\F\\2\\..\\1\\")
    elif defect == "category":
        for row in rows:
            row["category"] = "synthesis"
    else:
        rows[0]["usage"]["model_calls"] = diagnostics[0]["usage"]["model_calls"] = 3
        rows[1]["usage"]["model_calls"] = diagnostics[1]["usage"]["model_calls"] = 5
    bind(root, rows, diagnostics)
    with pytest.raises(ValueError):
        bench.live(root)


@pytest.mark.parametrize(
    "defect", ["empty", "id", "gap", "order", "worker", "result", "prefix", "source", "count"]
)
def test_live_rejects_conflicting_task_sidecars(bench, batch, defect):
    root, _, _, directories = batch
    directory = directories[2 if defect in ("prefix", "source", "count") else 0]
    events = read(directory / "events.jsonl")
    if defect == "empty":
        events.clear()
    elif defect == "id":
        events[0]["run_id"] = directories[1].name
    elif defect == "gap":
        events[1]["event_id"] = 3
    elif defect == "order":
        events[0], events[1] = events[1], events[0]
        events[0]["event_id"], events[1]["event_id"] = 1, 2
    elif defect == "worker":
        events[2]["task_id"] = "unknown"
    elif defect == "source":
        events[0]["details"]["source_run"] = directories[1].name
    elif defect == "count":
        events[0]["details"]["model"] = 7
    else:
        path = directory / "task_results.json"
        results = json.loads(path.read_bytes())
        if defect == "result":
            results["w"]["task_id"] = "other"
        else:
            results["w"]["evidence_ids"] = ["other"]
        write_json(path, results)
    save(directory / "events.jsonl", events)
    with pytest.raises(ValueError):
        bench.live(root)


def test_live_missing_artifacts_remain_unknown_and_failures_still_count(bench, batch):
    root, rows, diagnostics, directories = batch
    (directories[0] / "task_results.json").unlink()
    (directories[1] / "events.jsonl").unlink()
    diagnostics[1]["trace"] = None
    for record in (rows[1], diagnostics[1]):
        del record["usage"]["model_calls_without_usage"]
    bind(root, rows, diagnostics)
    data = bench.live(root)
    full = data["board"]["F"]
    assert full["attempts"] == 2 and full["strict"] == 1
    assert full["complete_known"] == full["complete"] == 1
    assert full["planned"] is full["completed"] is full["searches"] is None
    assert full["input_tokens"] is None and full["unknown_usage"] == 1
    assert [r["trajectory_status"] for r in data["rows"]] == [
        "incomplete",
        "missing",
        "incomplete",
        "incomplete",
    ]
    assert data["rows"][1]["evidence_complete"] is None
    assert data["rows"][3]["unknown_usage"]  # shared usage cannot be recovered from F


def test_live_keeps_execution_error_without_an_identifiable_run(bench, batch):
    root, rows, diagnostics, _ = batch
    rows[3].update(failures=["状态错误"], report=None, trace=None, shared_from=None)
    diagnostics[3]["trace"] = None
    bind(root, rows, diagnostics)
    change(root, system_errors=1, shared_prefixes=1)
    data = bench.live(root)
    assert data["rows"][3]["trajectory_status"] == "missing"
    assert not data["rows"][3]["answer_available"]
    assert data["board"]["A1"]["errors"] == 1
    assert data["board"]["A1"]["attempts"] == 2
    assert data["board"]["A1"]["complete_known"] == 1


def test_compare_requires_the_same_questions_even_without_full_strategy(bench):
    row = dict(
        task="a",
        strategy="B0",
        repeat=1,
        strict=False,
        retrieved=1,
        required=2,
        failures=[],
        category="fact_check",
        seconds=1,
    )
    for edit in ({"task": "b"}, {"required": 3}, {"category": "synthesis"}):
        with pytest.raises(ValueError):
            bench.compare([row, dict(row, strategy="B1", **edit)], None, 1, 42)
    with pytest.raises(ValueError):
        bench.compare([row], {"a": 1, "b": 1}, 1, 42)
    with pytest.raises(ValueError):
        bench.reliability({("a", True): False}, 1)
    old = bench.compare([row], None, 1, 42)["board"]["B0"]
    assert old["complete"] == 0 and old["complete_known"] == 1
