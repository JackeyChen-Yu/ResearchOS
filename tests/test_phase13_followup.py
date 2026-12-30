"""Safe CLI boundaries and paired-run audit contracts. No provider, credentials or real data."""

import json
import runpy
import sys
from hashlib import sha256
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from researchos.cli import main
from researchos.config import Settings
from researchos.contracts import Event, Request, SearchArgs, Task, TaskResult
from researchos.evidence.ledger import Ledger
from researchos.persistence.library import page_documents
from researchos.retrieval import DraftStep, RetrievalTrace, SearchStep
from researchos.service import run_offline
from researchos.tools.local import LocalCorpus, default_corpus
from researchos.tools.pdf_index import PDFIndex

ROOT = Path(__file__).resolve().parents[1]
REGRESSION_ARMS = ("v9", "v10", "v11", "v12", "v13", "v14", "v15", "v16", "v17")
NATIVE_ARMS = ("v8", *REGRESSION_ARMS)


def _new_case(module):
    source = json.loads(module["CASE"].read_bytes())
    return {
        "question": "Compare the studies.",
        "model": "fixture",
        "order": ["default", "v8"],
        "inputs": "pypdf-native-pages-bm25",
        "repeats": 1,
        "max_external_paper_calls": 0,
        "judge_calls": 0,
        "context": 24000,
        "limits": source["limits"],
        "papers": [
            dict(id=f"2501.1000{i}v1", title=f"Study {i}", sha256=str(i) * 64) for i in (1, 2)
        ],
    }


def test_paired_budget_is_per_arm_and_missing_values_are_not_zero():
    module = runpy.run_path(str(ROOT / "examples/phase13/verify_pair.py"))
    case = json.loads(module["CASE"].read_bytes())
    assert len(case["checks_not_for_agent"]) == 7
    assert case["order"] == ["default", "v7"]
    assert case["repeats"] == 1
    usage = dict(
        model_calls=8,
        local_tool_calls=8,
        rounds=2,
        active_seconds=120,
        input_tokens=400,
        output_tokens=300,
        token_budget_accounted=100000,
        external_tool_calls=0,
        shared_local_tool_calls=0,
        shared_model_calls=0,
        shared_model_calls_without_usage=0,
        pending_model_calls=0,
        model_calls_without_usage=0,
        unknown_operations=0,
        pending_operations=0,
    )
    module["check_budget"](case, usage)
    for field in usage:
        with pytest.raises(ValueError):
            module["check_budget"](case, {k: v for k, v in usage.items() if k != field})
    for change in (
        {"model_calls": 9},
        {"rounds": 3},
        {"active_seconds": 120.1},
        {"input_tokens": None},
        {"model_calls_without_usage": 1},
        {"pending_model_calls": 1},
        {"shared_model_calls_without_usage": 1},
        {"rounds": 0},
        {"output_tokens": 0},
        {"external_tool_calls": True},
        {"token_budget_accounted": 600},
    ):
        with pytest.raises(ValueError):
            module["check_budget"](case, usage | change)


def _event(kind, details, *, usage=None, node="researcher", seq=1):
    return Event(
        event_id=seq,
        run_id="fixture",
        task_id="t",
        node=node,
        event_type=kind,
        timestamp="2026-01-01T00:00:00Z",
        duration_ms=1,
        public_summary="",
        details=details,
        usage=usage or {},
    )


def test_duplicate_attempts_and_mismatched_models_cannot_hide_in_totals():
    check = runpy.run_path(str(ROOT / "examples/phase13/verify_pair.py"))["check_operations"]
    tokens = dict(model_calls=1, input_tokens=10, output_tokens=5)
    usage = dict(tokens, local_tool_calls=1, rounds=1)
    plan = _event("plan_created", {})
    model = _event("model_finished", {"model": "fixture"}, node="planner", usage=tokens)
    start = _event("tool_started", dict(tool="search_local", task_id="t", call_id="c", attempt=1))
    end = _event(
        "tool_finished", dict(provider="local", call_id="c"), usage={"local_tool_calls": 1}
    )
    events = (plan, model, start, end)
    assert check(events, usage, "fixture") == {"t": start}
    for bad in (
        (*events, start),
        (*events[:2], start.model_copy(update={"details": start.details | {"attempt": True}}), end),
        (*events, end),
        events[:-1],
        events[1:],
        (plan, model.model_copy(update={"details": {"model": "other"}}), start, end),
        (*events[:-1], end.model_copy(update={"details": dict(provider="local", call_id="other")})),
        (*events, _event("extra", {}, usage={"external_tool_calls": 1})),
        (*events, _event("approval_requested", {})),
        (*events, _event("approval_resolved", {})),
    ):
        with pytest.raises(ValueError):
            check(bad, usage, "fixture")


def test_trace_matches_plan_ranks_and_available_writer_context():
    module = runpy.run_path(str(ROOT / "examples/phase13/verify_pair.py"))
    key = "ev-" + "a" * 16
    other = "ev-" + "b" * 16
    query = SearchArgs(terms=("fixture",), limit=8)
    task = Task(id="t", objective="search", acceptance="found", query=query)
    result = TaskResult(task_id="t", status="completed", evidence_ids=(key,), relevance_ranks=(1,))
    discovery = SimpleNamespace(task=task, result=result, gap_id=None, plan_version=1)
    registry = SimpleNamespace(tasks={"t": discovery})
    rank = dict(
        method="pdf_bm25",
        candidate_ids=(key,),
        returned_ids=(key,),
        relevance_ranks=(1,),
        limit=5,
    )
    step = SearchStep(**rank, round=1, task=1, supplement=False, duration_ms=1, merged_ids=(key,))
    draft = DraftStep(attempt=1, selected_ids=(key,), cited_ids=(key,), rejected_ids=())
    trace = RetrievalTrace(
        searches=(step,), complete_ranking=True, drafts=(draft,), published_ids=(key,)
    )
    start = _event("tool_started", {"validated_args": query.model_dump() | {"limit": 5}})
    events = (
        start,
        _event("tool_finished", {"ranking": rank}, seq=2),
        _event("worker_merged", {"evidence_ids": [key]}, seq=3),
        _event("pdf_context_selected", {"evidence_ids": [key]}, node="writer", seq=4),
        _event("citations_checked", {"draft": draft.model_dump()}, seq=5),
    )
    assert module["check_searches"](registry, trace, events, {"t": start}, 1)["t"].limit == 5
    module["check_trace"](events, trace, (key,))
    with pytest.raises(ValueError):
        module["event_ids"](key)
    for delta in ({"task": 2}, {"shared": True}, {"relevance_ranks": ()}, {"merged_ids": ()}):
        altered = trace.model_copy(update={"searches": (step.model_copy(update=delta),)})
        with pytest.raises(ValueError):
            module["check_searches"](registry, altered, events, {"t": start}, 1)
    with pytest.raises(ValueError):
        module["check_trace"](events, trace, (other,))
    with pytest.raises(ValueError):
        module["check_trace"]((events[3], *events[:3], events[4]), trace, (key,))
    with pytest.raises(ValueError):
        module["check_trace"](events, trace.model_copy(update={"drafts": ()}), (key,))
    # A skipped task occupies its original plan position, but no tool budget.
    skipped = SimpleNamespace(
        task=task.model_copy(update={"id": "previous"}),
        result=TaskResult(task_id="previous", status="skipped", reason="equivalent_query"),
        gap_id=None,
        plan_version=1,
    )
    registry.tasks = {"previous": skipped, "t": discovery}
    shifted = trace.model_copy(update={"searches": (step.model_copy(update={"task": 2}),)})
    with pytest.raises(ValueError):
        module["check_searches"](registry, shifted, events, {"t": start}, 1)
    note = _event("task_skipped", {}).model_copy(update={"task_id": "previous"})
    module["check_searches"](registry, shifted, (note, *events), {"t": start}, 1)


def test_amendment_retains_only_citations_with_matching_draft_context():
    check = runpy.run_path(str(ROOT / "examples/phase13/verify_pair.py"))["check_trace"]
    a, b = ("ev-" + char * 16 for char in ("a", "b"))
    first = DraftStep(attempt=1, selected_ids=(a,), cited_ids=(a,), rejected_ids=())
    second = DraftStep(attempt=2, selected_ids=(b,), cited_ids=(b,), rejected_ids=())
    trace = RetrievalTrace(
        searches=(), complete_ranking=True, drafts=(first, second), published_ids=(a, b)
    )
    events = (
        _event("worker_merged", {"evidence_ids": [a, b]}),
        _event("pdf_context_selected", {"evidence_ids": [a]}, node="writer"),
        _event("citations_checked", {"draft": first.model_dump()}),
        _event("pdf_context_selected", {"evidence_ids": [b]}, node="writer"),
        _event("citations_checked", {"draft": second.model_dump()}),
    )
    check(events, trace, (a, b))
    forged = second.model_copy(update={"cited_ids": (a,)})
    bad = (*events[:-1], _event("citations_checked", {"draft": forged.model_dump()}))
    with pytest.raises(ValueError):
        check(bad, trace.model_copy(update={"drafts": (first, forged)}), (a, b))


@pytest.mark.parametrize("variant", NATIVE_ARMS)
def test_replay_uses_registered_native_search_and_counts_unique_spans(variant):
    module = runpy.run_path(str(ROOT / "examples/phase13/verify_pair.py"))
    noise = ["Orchid benchmark discussion. " * 10 + str(i) for i in range(6)]
    table = (
        "Orchid benchmark\nModel accuracy speed\n"
        "A 78.2 75.1\nB 79.3 72.6\nTable 1. Test set results"
    )
    index = PDFIndex(
        [
            *page_documents("a" * 32, "Alpha", "1" * 64, [*noise, table]),
            *page_documents("b" * 32, "Beta", "2" * 64, ["Bench notes."]),
        ]
    )
    query = SearchArgs(terms=("Orchid", "benchmark"), match="any", limit=3)
    task = Task(
        id="t",
        objective="Report test set results",
        acceptance="Check the table",
        query=query,
        library_ids=("a" * 32,),
    )
    expected_options = {
        "v12": {"explicit_targets": True},
        "v13": {"explicit_targets": True, "combined_targets": True},
        "v14": {"explicit_targets": True, "combined_targets": True},
        "v15": {"explicit_targets": True, "combined_targets": True},
        "v16": {"explicit_targets": True, "combined_targets": True, "scoped_targets": True},
        "v17": {
            "explicit_targets": True,
            "combined_targets": True,
            "scoped_targets": True,
            "mechanism_targets": True,
        },
    }.get(variant, {})
    ranking = index.search_ranked(
        query,
        paper_ids=task.library_ids,
        study_goal=f"{task.objective} {task.acceptance}",
        native_targets=True,
        balanced_targets=variant != "v8",
        **expected_options,
    ).ranking
    step = SearchStep(
        **ranking.model_dump(),
        round=1,
        task=1,
        supplement=False,
        duration_ms=1,
        merged_ids=ranking.returned_ids,
    )
    replay = module["replay_search"]
    ledger = Ledger()
    with patch.object(index, "search_ranked", wraps=index.search_ranked) as recorded:
        assert replay(index, variant, task, query, step, ledger) == ranking
        options = recorded.call_args.kwargs
        assert options["native_targets"] is True
        assert options["balanced_targets"] == (variant != "v8")
        for key in ("explicit_targets", "combined_targets", "scoped_targets", "mechanism_targets"):
            if key in expected_options:
                assert options[key] is True
            else:
                assert key not in options
    assert tuple(ledger.evidence) == ranking.returned_ids
    for wrong in ("default", "v7"):
        with pytest.raises(ValueError):
            replay(index, wrong, task, query, step, Ledger())
    stages = dict(
        candidates=set(ranking.candidate_ids),
        returned=set(ledger.evidence),
        critic={ranking.returned_ids[0]},
        writer=set(ledger.evidence),
        cited={ranking.returned_ids[1]},
    )
    result = module["passage_counts"](index, stages)
    assert set(result) == {"passage_counts", "by_paper"}
    assert result["passage_counts"] == dict(candidates=7, returned=3, critic=1, writer=3, cited=1)
    assert result["by_paper"] == [result["passage_counts"], dict.fromkeys(stages, 0)]
    with pytest.raises(ValueError):
        module["passage_counts"](index, stages | dict(critic={ranking.candidate_ids[-1]}))


@pytest.mark.parametrize("variant", NATIVE_ARMS)
def test_explicit_case_cli_keeps_arms_and_answers_separate(tmp_path, monkeypatch, capsys, variant):
    module = runpy.run_path(str(ROOT / "examples/phase13/verify_pair.py"))
    entry = module["main"]
    case = _new_case(module) | {"order": ["default", variant]}
    case["checks_not_for_agent"] = ["not an evidence target"]
    path = tmp_path / "case.json"
    path.write_text(json.dumps(case), encoding="utf-8")
    calls = []

    def audit(incoming, arm, run, pdfs):
        assert incoming == case
        calls.append(arm)
        return {"index": "common"}

    monkeypatch.setitem(entry.__globals__, "audit", audit)
    args = ["verify_pair", "--default", "baseline", "--pdfs", "folder"]
    option = f"--{variant}"
    monkeypatch.setattr(sys, "argv", [*args, option, "native", "--case", str(path)])
    entry()
    result = json.loads(capsys.readouterr().out)
    assert list(result["runs"]) == calls == ["default", variant]
    assert "purpose" not in result
    assert result["case_sha256"] == sha256(path.read_bytes()).hexdigest()
    for options in (
        [option, "native"],
        ["--case", str(path), "--v7", "old"],
        ["--case", str(path), "--v7", "old", option, "native"],
        ["--case", str(path), "--v13", "old", "--v14", "native"],
        ["--case", str(path), "--v14", "old", "--v15", "native"],
        ["--case", str(path), "--v15", "old", "--v16", "native"],
        ["--case", str(path), "--v16", "old", "--v17", "native"],
        ["--case", str(path), option, "baseline"],
    ):
        monkeypatch.setattr(sys, "argv", [*args, *options])
        with pytest.raises(SystemExit) as failure:
            entry()
        assert failure.value.code == 2
    assert calls == ["default", variant]
    for invalid in (
        {"order": ["default", "v7"]},
        {"order": ["default", "v18"]},
        {"order": ["default", "default"]},
        {"judge_calls": 1},
        {"judge_calls": False},
        {"max_external_paper_calls": False},
        {"limits": case["limits"] | {"max_model_calls": True}},
        {"papers": [case["papers"][0]] * 2},
        {"papers": [case["papers"][0], case["papers"][1] | {"id": "../foreign"}]},
    ):
        with pytest.raises(ValueError):
            module["case_arms"](case | invalid)


@pytest.mark.parametrize("variant", REGRESSION_ARMS)
@pytest.mark.parametrize(
    ("parent", "summary", "other_parent"),
    [
        ("resnet-densenet.json", "v8-audit.json", "bart-pegasus.json"),
        ("bart-pegasus.json", "summarization-audit.json", "resnet-densenet.json"),
        ("simclr-moco.json", "contrast-audit.json", "bart-pegasus.json"),
        ("detr-deformable.json", "detection-audit.json", "simclr-moco.json"),
        ("wav2vec-hubert.json", "speech-audit.json", "detr-deformable.json"),
    ],
)
def test_known_single_regression_keeps_original_question_and_budget(
    tmp_path, monkeypatch, capsys, variant, parent, summary, other_parent
):
    module = runpy.run_path(str(ROOT / "examples/phase13/verify_pair.py"))
    prior = module["CASE"].with_name(parent).read_bytes()
    different = module["CASE"].with_name(other_parent).read_bytes()
    trial = json.loads(prior) | {
        "parent_case_sha256": sha256(prior).hexdigest(),
        "order": [variant],
        "purpose": "known-regression",
    }
    assert module["case_arms"](trial) == (variant,)
    for delta in (
        {"purpose": "holdout"},
        {"parent_case_sha256": "changed"},
        {"parent_case_sha256": sha256(different).hexdigest()},
        {"base_zip_sha256": "missing"},
        {"question": "other"},
        {"papers": json.loads(different)["papers"]},
        {"checks_not_for_agent": trial["checks_not_for_agent"][:-1]},
        {"order": ["default", variant]},
        {"order": ["v8"]},
        {"order": ["v18"]},
        {"limits": trial["limits"] | {"max_rounds": 3}},
    ):
        with pytest.raises(ValueError):
            module["case_arms"](trial | delta)

    entry = module["main"]
    case = tmp_path / "case.json"
    case.write_text(json.dumps(trial), encoding="utf-8")
    original = json.loads(module["CASE"].with_name(summary).read_bytes())
    index = original["runs"]["default"]["index"]

    def audit(incoming, arm, run, pdfs):
        assert incoming == trial and arm == variant
        return {"index": index}

    monkeypatch.setitem(entry.__globals__, "audit", audit)
    args = ["verify_pair", "--pdfs", "folder", "--case", str(case)]
    group = [f"--{variant}", "fixture"]
    monkeypatch.setattr(sys, "argv", [*args, *group])
    entry()
    result = json.loads(capsys.readouterr().out)
    assert result["purpose"] == "known-regression"
    assert list(result["runs"]) == [variant]
    other = {"v9": "--v10", "v12": "--v13", "v13": "--v14", "v14": "--v13"}.get(variant, "--v9")
    for options in ([*group, "--default", "old"], [other, "wrong"]):
        monkeypatch.setattr(sys, "argv", [*args, *options])
        with pytest.raises(SystemExit):
            entry()
    other_audit = module["REGRESSION_PARENTS"][module["CASE"].with_name(other_parent)]
    index = json.loads(other_audit.read_bytes())["runs"]["default"]["index"]
    assert index != original["runs"]["default"]["index"]
    monkeypatch.setattr(sys, "argv", [*args, *group])
    with pytest.raises(SystemExit):
        entry()


@pytest.mark.parametrize("changed", ["case", "arms", "index", "missing_index"])
def test_regression_requires_registered_parent_and_both_original_indexes(
    tmp_path, monkeypatch, changed
):
    module = runpy.run_path(str(ROOT / "examples/phase13/verify_pair.py"))
    path = module["SUMMARY_CASE"]
    raw = path.read_bytes()
    trial = json.loads(raw) | {
        "parent_case_sha256": sha256(raw).hexdigest(),
        "purpose": "known-regression",
        "order": ["v12"],
    }
    summary = json.loads(module["REGRESSION_PARENTS"][path].read_bytes())
    if changed == "case":
        summary["case_sha256"] = sha256(module["NATIVE_CASE"].read_bytes()).hexdigest()
    elif changed == "arms":
        summary["runs"].pop("default")
    elif changed == "index":
        summary["runs"]["v11"]["index"] = "a" * 64
    else:
        for run in summary["runs"].values():
            run["index"] = ""
    changed_path = tmp_path / "other.json"
    changed_path.write_text(json.dumps(summary), encoding="utf-8")
    monkeypatch.setitem(module["REGRESSION_PARENTS"], path, changed_path)
    with pytest.raises(ValueError, match="原始对照"):
        module["case_arms"](trial)


@pytest.mark.parametrize(
    "name", ["bert-roberta.json", "resnet-densenet.json", "bart-pegasus.json", "simclr-moco.json"]
)
@pytest.mark.parametrize("variant", REGRESSION_ARMS)
def test_published_cases_cannot_be_relabelled_as_new_pairs(name, variant):
    module = runpy.run_path(str(ROOT / "examples/phase13/verify_pair.py"))
    original = json.loads(module["CASE"].with_name(name).read_bytes())
    arms = module["case_arms"]
    assert arms(original) == tuple(original["order"])
    trial = _new_case(module) | {"order": ["default", variant]}
    assert arms(trial) == ("default", variant)
    if original["order"] != ["default", variant]:
        with pytest.raises(ValueError):
            arms(original | {"order": ["default", variant]})
    with pytest.raises(ValueError):
        arms(original | {"order": ["default", variant], "question": "Changed question"})
    prior = original["papers"][::-1]
    first, second = trial["papers"]
    for delta in (
        {"papers": prior},
        {"question": "  " + original["question"].swapcase() + "\n"},
        {
            "papers": [
                p | {"sha256": q["sha256"]} for p, q in zip([first, second], prior, strict=True)
            ]
        },
        {
            "papers": [
                p | {"id": q["id"][:-1] + "8"} for p, q in zip([first, second], prior, strict=True)
            ]
        },
        {"papers": [first, second | {"id": first["id"][:-1] + "2"}]},
        {"purpose": "known-regression"},
        {"parent_case_sha256": "not-independent"},
    ):
        with pytest.raises(ValueError):
            arms(trial | delta)


@pytest.mark.parametrize(
    "variant",
    ["v7", *NATIVE_ARMS, *(f"regression-{arm}" for arm in REGRESSION_ARMS)],
)
def test_receipts_bind_registration_order_and_per_arm_physical_counts(tmp_path, variant):
    module = runpy.run_path(str(ROOT / "examples/phase13/verify_pair.py"))
    check = module["check_receipts"]
    if variant.startswith("regression-"):
        variant = variant.removeprefix("regression-")
        parent = (
            "SUMMARY_CASE"
            if variant in ("v12", "v13", "v14", "v15", "v16", "v17")
            else "NATIVE_CASE"
        )
        prior = module[parent].read_bytes()
        raw = json.dumps(
            json.loads(prior)
            | {
                "base_zip_sha256": sha256(b"source").hexdigest(),
                "parent_case_sha256": sha256(prior).hexdigest(),
                "purpose": "known-regression",
                "order": [variant],
            }
        ).encode()
    elif variant == "v7":
        raw = module["CASE"].read_bytes()
    else:
        raw = json.dumps(_new_case(module) | {"order": ["default", variant]}).encode()
    case = json.loads(raw)
    arms = module["case_arms"](case)
    runs = {arm: tmp_path / arm for arm in arms}
    results = {arm: dict(index="idx", status="partial", usage={"model_calls": 2}) for arm in arms}
    assert check(None, raw, runs, results) == {"scope": "logs_only", "physical_requests": None}

    def save(path, data):
        path.write_text(json.dumps(data), encoding="utf-8")

    def stamp(n):
        return f"2026-01-01T00:00:{n:02d}Z"

    def event_log(start):
        rows = []
        for i, dt in enumerate([0, 3, 6], 1):
            event = _event("run_started" if i == 1 else "model_finished", {}, seq=i)
            rows.append(
                json.dumps(event.model_dump(mode="json") | {"timestamp": stamp(start + dt)})
            )
        return "\n".join(rows)

    (tmp_path / "pair.py").write_bytes(b"fixture")
    (tmp_path / "base.zip").write_bytes(b"source")
    design = dict(
        base_files=sha256(b"source").hexdigest(),
        driver=sha256(b"fixture").hexdigest(),
        versions={p["id"]: p["sha256"] for p in case["papers"]},
        case_sha256=sha256(raw).hexdigest(),
        model=case["model"],
        dataset="ds",
        index="idx",
        requests={a: {"arm": a} for a in arms},
        max_physical_requests=8 * len(arms),
    )
    path = tmp_path / "registration.json"
    save(path, dict(utc=stamp(0), design=design))
    save(
        tmp_path / "started.json",
        dict(utc=stamp(1), registration=sha256(path.read_bytes()).hexdigest()),
    )
    for i, (arm, run) in enumerate(runs.items()):
        run.mkdir()
        start = 2 + i * 8
        (run / "events.jsonl").write_text(event_log(start), encoding="utf-8")
        save(run / "manifest.json", dict(finished_at=stamp(start + 7), dataset_hash="ds"))
        save(run / "request.json", design["requests"][arm])
        receipt = dict(arm=arm, id=arm, status="partial", requests=2)
        save(tmp_path / f"{arm}.json", receipt)
        for n, dt in [(1, 1), (2, 4)]:
            save(tmp_path / f"{arm}-{n}.json", dict(request=n, utc=stamp(start + dt)))
            save(tmp_path / f"{arm}-response-{n}.json", dict(status=200, utc=stamp(start + dt + 1)))
    assert check(tmp_path, raw, runs, results)["physical_requests"] == 2 * len(arms)
    for delta in ({"id": "default"}, {"requests": 3}, {"requests": True}, {"requests": 9}):
        save(tmp_path / f"{variant}.json", receipt | delta)
        with pytest.raises(ValueError):
            check(tmp_path, raw, runs, results)
    save(tmp_path / f"{variant}.json", receipt)
    for name, delta in (
        ("1", {"request": True}),
        ("2", {"request": 1}),
        ("2", {"utc": stamp(start + 2)}),  # Overlaps prior completion.
        ("response-1", {"status": 429}),
        ("response-1", {"status": 200.0}),
        ("response-1", {"utc": stamp(start)}),  # Before the request.
        ("response-1", {"utc": stamp(start + 4)}),  # After the model event.
    ):
        item = tmp_path / f"{variant}-{name}.json"
        original = item.read_bytes()
        save(item, json.loads(original) | delta)
        with pytest.raises(ValueError):
            check(tmp_path, raw, runs, results)
        item.write_bytes(original)
    for name in ("pair.py", "base.zip"):
        item = tmp_path / name
        original = item.read_bytes()
        item.write_bytes(original + b" ")
        with pytest.raises(ValueError, match="脚本或源码包"):
            check(tmp_path, raw, runs, results)
        item.write_bytes(original)
    for name in (f"{variant}-3", f"{variant}-response-3", "v20", "v20-1"):
        extra = tmp_path / f"{name}.json"
        save(extra, {})
        with pytest.raises(ValueError, match="登记外"):
            check(tmp_path, raw, runs, results)
        extra.unlink()
    for name in ("1", "response-2"):
        missing = tmp_path / f"{variant}-{name}.json"
        original = missing.read_bytes()
        missing.unlink()
        with pytest.raises(FileNotFoundError):
            check(tmp_path, raw, runs, results)
        missing.write_bytes(original)
    log = runs[variant] / "events.jsonl"
    original = log.read_bytes()
    for broken in (event_log(0), event_log(start).split("\n")[0]):
        log.write_text(broken, encoding="utf-8")
        with pytest.raises(ValueError):
            check(tmp_path, raw, runs, results)
    log.write_bytes(original)
    assert check(tmp_path, raw, runs, results)["physical_requests"] == 2 * len(arms)
    path.write_bytes(path.read_bytes() + b" ")
    with pytest.raises(ValueError):
        check(tmp_path, raw, runs, results)


def test_topic_and_pdf_modes_cannot_bleed_into_each_other(monkeypatch, capsys):
    config = Settings(
        _env_file=None,
        llm_model="fixture",
        llm_base_url="https://example.invalid",
        llm_api_key="fixture",
        enable_remote_tracing=False,
    )
    monkeypatch.setattr("researchos.cli.load_settings", lambda: config)
    monkeypatch.setattr("researchos.service.run_online", lambda *a, **k: pytest.fail("live"))
    base = [
        "run",
        "--mode",
        "live",
        "--question",
        "topic",
        "--dry-run",
        "--max-rounds",
        "2",
        "--max-tools",
        "6",
        "--max-models",
        "6",
        "--max-tokens",
        "80000",
    ]

    def preview():
        data = json.loads(capsys.readouterr().out)
        assert data["max_rounds"] == 2 and data["max_total_tool_calls"] == 6
        assert data["max_estimated_tokens"] == 80_000 and data["max_model_requests"] == 6
        assert data["max_active_seconds"] > 0 and data["max_concurrency"] > 0
        return data

    topic = ["--topic-study", "--paper-source", "arxiv", "--years", "2020", "2024"]
    assert main([*base, *topic]) == 0
    data = preview()
    assert data["publication_years"] == [2020, 2024]
    assert data["material_scope"] == "metadata_and_abstracts"
    assert set(data["destinations"]) == {"example.invalid", "export.arxiv.org"}
    paper = ["--paper", "2101.12345v1", "--adaptive-study"]
    for version in ("7", *(arm[1:] for arm in NATIVE_ARMS)):
        assert main([*base, *paper, "--adaptive-revision", version]) == 0
        assert preview()["adaptive_revision"] == int(version)
    for args in (
        [*paper, "--topic-study"],
        ["--adaptive-revision", "8"],
        ["--years", "2024", "2020"],
        ["--topic-study", "--years", "2024", "2020"],
    ):
        assert main([*base, *args]) == 2


def test_postprocessing_cli_reads_checked_artifacts_without_settings(tmp_path, monkeypatch, capsys):
    run = run_offline(
        Request(question="甲和乙哪个更好？请检查实验条件是否一致。"),
        LocalCorpus.load(default_corpus()),
        tmp_path / "runs",
    )
    monkeypatch.setattr("researchos.cli.load_settings", lambda: pytest.fail("model config"))
    args = ["--run-dir", str(run.directory)]
    assert main(["topic-registry", *args, "--limit", "1"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert len(data["shortlist"]) == 1 and data["model_requests"] == 0
    work = data["shortlist"][0]
    assert main(["topic-registry", *args, "--pin", work, "--exclude", work]) == 2
    assert main(["review-draft", *args, "--output", str(run.directory / "draft")]) == 2
    path = tmp_path / "draft"
    assert main(["review-draft", *args, "--output", str(path), "--outline-only"]) == 0
    assert (path / "outline.json").is_file() and not (path / "review.md").exists()
    assert main(["review-draft", *args, "--output", str(path)]) == 0
    assert (path / "review.md").is_file()
