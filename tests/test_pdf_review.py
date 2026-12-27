"""Temporary graph runs and HTTP contracts, excluded from research data."""

import json
from hashlib import sha256
from pathlib import Path

import pytest
from test_library import intercept
from test_pdf_research import model_contract, pdf
from test_phase2_live import output, settings


def repair_contract(roles):
    respond = model_contract(roles, assign_facts=True)

    def handler(request):
        response = respond(request)
        if roles[-1] != "verify":
            return response
        review = json.loads(response.json()["choices"][0]["message"]["content"])
        # The second draft reuses claim IDs. Its rejected fact and accepted
        # inference reference the same passage.
        rejected = "claim" if roles.count("verify") == 1 else "f0"
        next(i for i in review["items"] if i["claim_id"] == rejected)["verdict"] = "contradicted"
        return output(review)

    return handler


@pytest.fixture
def recorded(tmp_path, monkeypatch, request):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "benchmarks"))
    import review_pdf_run as tool
    from run_pdf_comparison import AnnotationReceipt, run_case

    paths, papers, evidence = [], [], []
    for i, title in enumerate(("Alpha", "Beta")):
        raw = pdf("", f"{title} feedback", "Unretrieved control")
        path = tmp_path / f"{i}.pdf"
        path.write_bytes(raw)
        paths.append(path)
        arxiv = f"0000.000{i}v1"
        papers.append(dict(arxiv=arxiv, sha256=sha256(raw).hexdigest(), title=title))
        evidence.append(dict(arxiv=arxiv, page=2, start=0, end=len(title), quote=title))
    purpose = getattr(request, "param", "holdout")
    plan = tmp_path / "saved.json" if purpose != "regression" else None
    repair = purpose == "repair"
    neural = purpose == "neural"
    if neural:
        from test_probe_depth import Encoder, Scorer

        monkeypatch.setattr("researchos.tools.embedding.local_encoder", lambda _: Encoder())
        monkeypatch.setattr("researchos.tools.reranker.local_reranker", lambda _: Scorer())
    case = tool.Case(
        id="test",
        papers=papers,
        question="Study feedback",
        purpose="holdout" if plan else purpose,
    )
    other = dict(arxiv=papers[0]["arxiv"], page=3, start=0, end=11, quote="Unretrieved")
    labels = json.dumps(
        dict(
            case=case.model_dump(),
            extraction_version=tool.EXTRACTION_VERSION,
            status="human_reviewed",
            reviewer_id="PRIVATE",
            facts=[dict(text="PRIVATE", evidence=[e]) for e in [*evidence, other]],
            conditions=[dict(text="PRIVATE", evidence=evidence, comparable=False)],
        )
    ).encode()
    receipt = None
    if case.purpose == "holdout":
        receipt = AnnotationReceipt.model_validate(
            tool.check(case, tool.load_pages(case, paths), labels)
        )
    roles = []
    intercept(monkeypatch, repair_contract(roles) if repair else model_contract(roles))
    config = settings().model_copy(update={"max_model_calls": 6 if repair else 4})
    retrieval = "rerank" if neural else "baseline"
    if plan:
        run_case(
            case,
            paths,
            config,
            tmp_path / "runs",
            paid=False,
            receipt=receipt,
            write_plan=plan,
            retrieval=retrieval,
        )
    result = run_case(
        case,
        paths,
        config,
        tmp_path / "runs",
        paid=True,
        receipt=receipt,
        plan=plan,
        retrieval=retrieval,
    )
    assert roles == ["planner", "critic"] + ["writer", "verify"] * (2 if repair else 1)
    return tool, case, paths, labels, Path(result["output"])


@pytest.mark.parametrize("recorded", ["neural"], indirect=True)
def test_pdf_budget_pins_inference_and_reviews_archived_values(recorded, monkeypatch):
    tool, case, paths, labels, run = recorded
    budget, manifest = run.parent / "budget.json", run / "manifest.json"
    saved = json.loads(budget.read_bytes())
    meta = json.loads(manifest.read_bytes())
    assert saved["inference"] == meta["inference"]
    assert "frozen_search" not in saved["inference"]
    original = budget.read_bytes()
    rewrite(budget, inference=dict(saved["inference"], frozen_search="group-equal-inputs-v1"))
    with pytest.raises(ValueError, match="PDF 预算"):
        tool.review(case, paths, labels, run)
    budget.write_bytes(original)
    monkeypatch.setattr("researchos.tools.inference.version", lambda _: "9999.1")
    result = tool.review(case, paths, labels, run)
    assert result["audit_complete"] and result["inference"] == saved["inference"]
    assert result["plan_status"] == "verified"
    config = meta["inference"]
    config["reranker"]["batch_size"] += 1
    rewrite(manifest, inference=config)
    with pytest.raises(ValueError, match="清单"):
        tool.review(case, paths, labels, run)
    rewrite(budget, inference=config)
    changed = tool.review(case, paths, labels, run)
    assert changed["plan_status"] == "conflict" and not changed["audit_complete"]
    del meta["inference"], saved["inference"]
    manifest.write_text(json.dumps(meta))
    budget.write_text(json.dumps(saved))
    legacy_budget(budget)
    legacy = tool.review(case, paths, labels, run)
    assert legacy["inference_status"] == "legacy_unknown" and legacy["inference"] is None


def test_live_artifacts_reproduce_physical_anchors_and_do_not_grade(recorded, capsys, tmp_path):
    tool, case, paths, labels, run = recorded
    result = tool.review(case, paths, labels, run)
    assert result["corpus_matches"] is True and result["human_success"] is None
    assert result["audit_complete"] is result["budget_ok"] is True
    assert result["budget_issues"] == []
    with pytest.raises(ValueError, match="回归"):
        tool.audit_run(case, paths, run)
    assert result["retrieval_status"] == result["ledger_status"] == "verified"
    assert result["publication_status"] == "verified"
    assert result["model_calls"] == 4 and result["local_tool_calls"] == 1
    assert result["citation_valid"] == result["citation_total"] == 2
    # Anchors shared between a fact and a condition count once. Blank pages keep their slots.
    assert result["coverage"] == dict(
        unique_anchors=3, candidate_hits=2, returned_hits=2, selected_hits=2, cited_hits=2
    )
    assert result["by_paper"][case.papers[0].arxiv]["unique_anchors"] == 2
    decision = tool.Decision(
        reviewer_id="PRIVATE",
        success=False,
        report_sha256=result["report_sha256"],
        annotations_sha256=result["annotations_sha256"],
    )
    case_path, raw_path, verdict = (tmp_path / name for name in ("case", "labels", "decision"))
    case_path.write_text(case.model_dump_json())
    raw_path.write_bytes(labels)
    verdict.write_text(decision.model_dump_json())
    assert (
        tool.main(
            [
                "--case",
                str(case_path),
                "--pdf",
                str(paths[0]),
                "--pdf",
                str(paths[1]),
                "--annotations",
                str(raw_path),
                "--decision",
                str(verdict),
                "--run",
                str(run),
            ]
        )
        == 0
    )
    text = capsys.readouterr().out
    assert json.loads(text)["human_success"] is False
    for forbidden in ("PRIVATE", "feedback", "Alpha", "Unretrieved", str(run)):
        assert forbidden not in text
    with pytest.raises(ValueError, match="人工复核"):
        tool.review(
            case, paths, labels, run, decision.model_copy(update={"report_sha256": "0" * 64})
        )
    with pytest.raises(ValueError, match="标注不一致"):
        tool.review(case, paths, labels + b" ", run)
    with pytest.raises(ValueError, match="原件"):
        tool.review(case, paths[::-1], labels, run)


def rewrite(path, **updates):
    path.write_text(json.dumps({**json.loads(path.read_bytes()), **updates}))


def before_launch_binding(path, *, keep_launch=False):
    if not keep_launch:
        path.with_name("launch.json").unlink(missing_ok=True)
    (manifest,) = path.parent.glob("*/manifest.json")
    fields = json.loads(manifest.read_bytes())
    fields.pop("pdf_budget_sha256")
    manifest.write_text(json.dumps(fields))
    data = json.loads(path.read_bytes())
    data.pop("launch_sha256", None)
    path.write_text(json.dumps(data))


def legacy_budget(path):
    # Reproduce the old budget's fields, not a modern one with its checksum removed.
    before_launch_binding(path)
    data = json.loads(path.read_bytes())
    for key in (
        "plan_schema",
        "plan_sha256",
        "plan_verified",
        "pages_sha256",
        "controls_sha256",
        "model_sha256",
        "endpoint_sha256",
        "receipt_sha256",
        "context_limit",
        "temperature",
        "window",
        "overlap",
        "max_active_seconds",
        "max_concurrency",
    ):
        del data[key]
    path.write_text(json.dumps(data))


def test_version_pair_supports_legacy_and_newer_archives(recorded):
    tool, *args, run = recorded
    budget = run.parent / "budget.json"
    legacy_budget(budget)
    manifest = run / "manifest.json"
    keys = ("prompt_version", "context_policy")
    for path in (budget, manifest):
        record = json.loads(path.read_bytes())
        for key in keys:
            record.pop(key)
        path.write_text(json.dumps(record))
    assert tool.review(*args, run)["audit_complete"]
    rewrite(manifest, prompt_version="phase7-roles-v1")
    assert tool.review(*args, run)["audit_complete"]
    future = dict(prompt_version="pdf-comparison-v12", context_policy="pdf-next-v9")
    rewrite(manifest, **future)
    with pytest.raises(ValueError, match="清单"):
        tool.review(*args, run)
    rewrite(budget, **future)
    assert tool.review(*args, run)["audit_complete"]


def test_launch_verification_includes_prior_attempts_and_refuses_swaps(recorded, tmp_path):
    tool, case, paths, labels, run = recorded
    from run_pdf_comparison import AnnotationReceipt, run_case

    plan = tmp_path / "saved.json"
    launch, budget = run.parent / "launch.json", run.parent / "budget.json"
    data, raw = json.loads(launch.read_bytes()), budget.read_bytes()
    receipt = AnnotationReceipt.model_validate(
        tool.check(case, tool.load_pages(case, paths), labels)
    )
    retry = run_case(
        case,
        paths,
        settings().model_copy(update={"max_model_calls": 4}),
        tmp_path / "other",
        receipt=receipt,
        plan=plan,
        paid=True,
        retry_after=data["launch_id"],
    )
    second = Path(retry["output"])
    for archive in (run, second):
        result = tool.review(case, paths, labels, archive, plan=plan)
        assert result["audit_complete"] and result["launch_history_matches"]
        assert result["launch_status"] == "verified" and result["budget_file_matches"]
    assert result["retry_after"] == data["launch_id"]
    for corrupt in (
        (second.parent / "launch.json").read_bytes(),
        json.dumps({**data, "retry_after": "PRIVATE"}).encode(),
        b'{"launch_id":"PRIVATE",' + json.dumps(data).encode()[1:],
        None,
    ):
        if corrupt is None:
            launch.unlink()
        else:
            launch.write_bytes(corrupt)
        result = tool.review(case, paths, labels, run, plan=plan)
        assert result["launch_status"] == "conflict" and not result["audit_complete"]
        assert result["model_calls"] == 4 and "PRIVATE" not in json.dumps(result)
    launch.write_text(json.dumps(data))
    rewrite(budget, plan_verified=False)
    result = tool.review(case, paths, labels, run, plan=plan)
    assert not result["budget_file_matches"] and "conflict:launch" in result["budget_issues"]
    budget.write_bytes(raw)
    alias = tmp_path / "other" / "untracked.json"
    alias.write_bytes(plan.read_bytes())
    result = tool.review(case, paths, labels, run, plan=alias)
    assert result["external_plan_matches"] and result["launch_history_matches"] is False
    assert result["launch_status"] == "conflict" and not result["audit_complete"]


def test_legacy_v2_unknown_launch_is_not_verified(recorded, tmp_path):
    tool, *args, run = recorded
    plan = tmp_path / "saved.json"
    before_launch_binding(run.parent / "budget.json", keep_launch=True)
    result = tool.review(*args, run, plan=plan)
    assert result["launch_status"] == "legacy_unbound" and result["launch_history_matches"]
    assert result["budget_file_matches"] is None and result["audit_complete"]
    (run.parent / "launch.json").unlink()
    result = tool.review(*args, run)
    assert result["launch_status"] == "legacy_unknown" and result["budget_ok"] is None
    assert not result["audit_complete"] and result["model_calls"] == 4
    result = tool.review(*args, run, plan=plan)
    assert result["launch_status"] == "conflict" and result["budget_ok"] is False


@pytest.mark.parametrize("recorded", ["planned"], indirect=True)
def test_external_plan_and_partial_or_stale_budget_remain_distinct(recorded, tmp_path):
    tool, *args, run = recorded
    plan, budget = tmp_path / "saved.json", run.parent / "budget.json"
    original = json.loads(budget.read_bytes())
    row = tool.review(*args, run, plan=plan)
    assert row["plan_status"] == "verified"
    assert row["plan_sha256"] == json.loads(plan.read_bytes())["plan_sha256"]
    assert row["audit_complete"] and row["plan_verified_at_run"] and row["external_plan_matches"]
    assert tool.review(*args, run)["external_plan_matches"] is None

    for key, value in (
        ("plan_sha256", "PRIVATE"),
        ("endpoint_sha256", "0" * 64),
        ("plan_schema", "obsolete"),
        ("plan_verified", 1),
        ("window", 123),
        ("max_concurrency", False),
    ):
        budget.write_text(json.dumps({**original, key: value}))
        result = tool.review(*args, run)
        assert result["plan_status"] == "conflict" and result["plan_sha256"] is None
        assert result["plan_verified_at_run"] is None and not result["audit_complete"]
        assert "conflict:plan_sha256" in result["budget_issues"]
        assert "PRIVATE" not in json.dumps(result)
        assert result["model_calls"] == 4 and result["citation_valid"] == 2

    missing = {k: v for k, v in original.items() if k != "plan_sha256"}
    budget.write_text(json.dumps(missing))
    assert tool.review(*args, run)["plan_status"] == "conflict"
    # Rehashing substituted page data or receipt metadata cannot supersede the inputs.
    for key in ("pages_sha256", "receipt_sha256", "controls_sha256", "model_sha256"):
        forged = {**json.loads(plan.read_bytes()), key: "0" * 64}
        del forged["plan_sha256"]
        budget.write_text(
            json.dumps({**original, **forged, "plan_sha256": tool.digest_json(forged)})
        )
        assert tool.review(*args, run)["plan_status"] == "conflict"

    # Two internally consistent versions still cannot share an external preview.
    newer = {"context_policy": "pdf-next-v9", "prompt_version": "pdf-comparison-v12"}
    rewrite(run / "manifest.json", **newer)
    changed = {**json.loads(plan.read_bytes()), **newer}
    del changed["plan_sha256"]
    from run_pdf_comparison import launch_digest

    launch = run.parent / "launch.json"
    rewrite(launch, plan_sha256=tool.digest_json(changed))
    record = json.loads(launch.read_bytes())
    budget.write_text(
        json.dumps(
            {
                **original,
                **changed,
                "plan_sha256": record["plan_sha256"],
                "launch_sha256": launch_digest(record, original["request_sha256"]),
            }
        )
    )
    rewrite(run / "manifest.json", pdf_budget_sha256=sha256(budget.read_bytes()).hexdigest())
    assert tool.review(*args, run)["audit_complete"]
    result = tool.review(*args, run, plan=plan)
    assert result["plan_status"] == "verified" and result["external_plan_matches"] is False
    assert not result["audit_complete"] and "conflict:external_plan" in result["budget_issues"]


@pytest.mark.parametrize("recorded", ["regression"], indirect=True)
def test_audit_cli_checks_external_plan_without_upgrading_legacy_archives(
    recorded, tmp_path, capsys
):
    from run_pdf_comparison import run_case
    from test_pdf_annotations import cli_args

    tool, case, paths, _, run = recorded
    plan = tmp_path / "review-plan.json"
    config = settings().model_copy(update={"max_model_calls": 4})
    run_case(case, paths, config, tmp_path, paid=False, write_plan=plan)
    args = [*cli_args(tmp_path, case, paths), "--audit-only", "--run", str(run)]
    external = [*args, "--plan", str(plan)]
    assert tool.main(external) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["external_plan_matches"] and result["plan_verified_at_run"] is False
    original = plan.read_bytes()
    for data in (b"{", b'{"private":"PRIVATE"}', None):
        if data is None:
            plan.unlink()
        else:
            plan.write_bytes(data)
        assert tool.main(external) == 1
        result = json.loads(capsys.readouterr().out)
        assert not result["audit_complete"] and result["external_plan_matches"] is False
        assert result["plan_status"] == "verified" and result["model_calls"] == 4
        assert "conflict:external_plan" in result["budget_issues"]
        assert "PRIVATE" not in json.dumps(result)

    legacy_budget(run.parent / "budget.json")
    plan.write_bytes(original)
    assert tool.main(args) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["audit_complete"] and result["plan_status"] == "legacy"
    assert result["plan_sha256"] is result["plan_verified_at_run"] is None
    assert result["external_plan_matches"] is None
    assert tool.main(external) == 1
    result = json.loads(capsys.readouterr().out)
    assert result["plan_status"] == "legacy" and result["external_plan_matches"] is False
    assert result["citation_valid"] == 2 and result["budget_ok"] is False


@pytest.mark.parametrize("key", ["prompt_version", "context_policy"])
def test_partial_mismatched_or_invalid_version_declarations_are_rejected(recorded, key):
    tool, *args, run = recorded
    paths = (run.parent / "budget.json", run / "manifest.json")
    for path in paths:
        raw = path.read_bytes()
        record = json.loads(raw)
        record.pop(key)
        path.write_text(json.dumps(record))
        with pytest.raises(ValueError, match="清单"):
            tool.review(*args, run)
        rewrite(path, **{key: "other-v99"})
        with pytest.raises(ValueError, match="清单"):
            tool.review(*args, run)
        path.write_bytes(raw)
    for value in (None, False, 2, ["v2"], "", "  "):
        for path in paths:
            rewrite(path, **{key: value})
        with pytest.raises(ValueError, match="清单"):
            tool.review(*args, run)


@pytest.mark.parametrize("recorded", ["regression"], indirect=True)
def test_unlabelled_audit_only_for_regression(recorded):
    tool, case, paths, _, run = recorded
    result = tool.audit_run(case, paths, run)
    assert result["audit_complete"] and result["human_success"] is None
    assert result["annotations_sha256"] is result["coverage"] is result["by_paper"] is None
    assert result["candidate_windows"] == result["returned_windows"] == 2
    assert result["selected_windows"] == 2 and result["context_status"] == "verified"
    assert result["citation_valid"] == result["citation_total"] == 2
    assert result["token_budget_accounted"] == result["input_tokens"] + result["output_tokens"]
    assert not any(
        term in json.dumps(result)
        for term in ("feedback", "Alpha", "Unretrieved", "PRIVATE", "ev-")
    )


@pytest.mark.parametrize(
    ("filename", "field"),
    [
        ("events.jsonl", "events_status"),
        ("retrieval.json", "retrieval_status"),
        ("plan_versions.json", "retrieval_status"),
        ("task_results.json", "retrieval_status"),
        ("usage.json", "usage_status"),
        ("snapshots.jsonl", "ledger_status"),
        ("evidence.jsonl", "ledger_status"),
        ("sources.jsonl", "ledger_status"),
    ],
)
def test_missing_or_malformed_files_only_disable_dependent_checks(recorded, filename, field):
    tool, *args, run = recorded
    path = run / filename
    path.unlink()
    for status in ("missing", "invalid"):
        result = tool.review(*args, run)
        assert result[field] == status and not result["audit_complete"]
        if field == "ledger_status":
            assert result["citation_total"] == 2
            assert result["citation_valid"] is result["coverage"]["cited_hits"] is None
            assert result["coverage"]["candidate_hits"] == result["coverage"]["returned_hits"] == 2
        else:
            assert result["citation_valid"] == result["coverage"]["cited_hits"] == 2
            assert (
                result["coverage"]["candidate_hits"] is result["coverage"]["returned_hits"] is None
            )
        if field in {"usage_status", "events_status"}:
            assert result["budget_ok"] is None and result["budget_issues"]
        else:
            assert result["budget_ok"] is True
        if field == "events_status":
            assert result["publication_status"] == status and result["ledger_status"] == "verified"
        path.write_text("{")


def test_real_window_substitution_and_inconsistent_tasks_do_not_count(recorded):
    tool, case, paths, labels, run = recorded
    pages = tool.load_pages(case, paths)
    ids = tool.Request.model_validate_json((run / "request.json").read_bytes()).library_ids
    p = case.papers[0]
    corpus = tool.LocalCorpus(list(tool.page_documents(ids[0], p.title, p.sha256, pages[p.arxiv])))
    key = next(piece.evidence_id for piece in corpus.pdf_index.passages if piece.doc.pdf.page == 3)
    for name in ("retrieval.json", "plan_versions.json", "task_results.json", "events.jsonl"):
        path = run / name
        original = path.read_bytes()
        if name == "events.jsonl":
            rows = [json.loads(line) for line in original.splitlines()]
            step = next(
                row["details"]["ranking"] for row in rows if row["event_type"] == "tool_finished"
            )
            step["candidate_ids"][0] = step["returned_ids"][0] = key
            path.write_text("".join(json.dumps(row) + "\n" for row in rows))
        else:
            doc = json.loads(original)
            if name == "retrieval.json":
                step = doc["searches"][0]
                for field in ("candidate_ids", "returned_ids", "merged_ids"):
                    step[field][0] = key
            elif name == "plan_versions.json":
                doc[0]["tasks"][0]["objective"] = "changed"
            else:
                next(iter(doc.values()))["evidence_ids"][0] = key
            path.write_text(json.dumps(doc))
        result = tool.review(case, paths, labels, run)
        # Ranked events with a different returned ID fail search_steps validation directly.
        expected = "invalid" if name == "events.jsonl" else "conflict"
        assert not result["audit_complete"] and result["retrieval_status"] == expected
        assert result["coverage"]["candidate_hits"] is result["coverage"]["returned_hits"] is None
        assert result["citation_valid"] == 2
        path.write_bytes(original)


def test_ambiguous_or_conflicting_usage_is_not_a_budget_pass(recorded):
    tool, *args, run = recorded
    path = run / "usage.json"
    original = path.read_bytes()
    for field, value, issue in (
        ("model_calls", 7, "limit:model_calls"),
        ("model_calls", 3, "conflict:model_calls"),
        ("output_tokens", 1234567, "conflict:output_tokens"),
        ("token_budget_accounted", 0, "conflict:token_budget_accounted"),
        ("rounds", 0, "conflict:rounds"),
        ("external_tool_calls", 1, "limit:external_tool_calls"),
        ("local_tool_calls", 0, "conflict:local_tool_calls"),
        ("unknown_operations", 1, "unknown:operations"),
        ("active_seconds", -1, "unknown:active_seconds"),
    ):
        rewrite(path, **{field: value})
        result = tool.review(*args, run)
        assert not result["audit_complete"] and issue in result["budget_issues"]
        if issue.startswith("unknown:"):
            assert result["budget_ok"] is None
        else:
            assert result["budget_ok"] is False and result[field] is None
        assert result["citation_valid"] == 2
        path.write_bytes(original)
    rewrite(run.parent / "budget.json", max_model_requests=99)
    result = tool.review(*args, run)
    assert result["budget_ok"] is False and "conflict:max_model_requests" in result["budget_issues"]
    assert result["model_calls"] == 4


def test_truncated_ledger_or_disputed_publication_do_not_mean_zero_hits(recorded):
    tool, *args, run = recorded
    path = run / "evidence.jsonl"
    path.write_bytes(path.read_bytes().splitlines()[0] + b"\n")
    result = tool.review(*args, run)
    assert result["ledger_status"] == "incomplete" and result["citation_total"] == 2
    assert result["coverage"]["cited_hits"] is result["citation_valid"] is None
    rewrite(run / "retrieval.json", published_ids=[])
    result = tool.review(*args, run)
    assert result["ledger_status"] == "conflict" and result["citation_total"] is None
    assert result["coverage"]["cited_hits"] is None and result["coverage"]["returned_hits"] == 2


def assert_disputed(recorded, rows, expected):
    tool, *args, run = recorded
    for number, row in enumerate(rows, 1):
        row["event_id"] = number
    (run / "events.jsonl").write_text("".join(json.dumps(row) + "\n" for row in rows))
    result = tool.review(*args, run)
    assert result["events_status"] == result["context_status"] == "verified"
    assert result["publication_status"] == result["ledger_status"] == expected
    assert not result["audit_complete"] and result["budget_ok"] is True
    assert result["citation_valid"] is result["citation_total"] is None
    assert result["coverage"]["selected_hits"] == result["coverage"]["returned_hits"] == 2
    assert result["coverage"]["cited_hits"] is None
    assert all(p["cited_hits"] is None for p in result["by_paper"].values())
    assert "PRIVATE" not in json.dumps(result)


def test_published_claim_needs_its_own_unique_supported_verdict(recorded):
    *_, run = recorded
    rows = [json.loads(line) for line in (run / "events.jsonl").read_bytes().splitlines()]
    semantic = next(r for r in rows if r["event_type"] == "semantic_reviewed")
    checked = next(r for r in rows if r["event_type"] == "citations_checked")
    (item,) = semantic["details"]["items"]
    for verdict in ("contradicted", "partial", "insufficient"):
        semantic["details"]["items"] = [{**item, "verdict": verdict}]
        assert_disputed(recorded, rows, "conflict")
    other = {**item, "claim_id": "PRIVATE"}
    for items in ([], [other], [item, item], [item, other, other]):
        semantic["details"]["items"] = items
        assert_disputed(recorded, rows, "conflict")
    semantic["details"]["items"] = [{**item, "verdict": True}]
    assert_disputed(recorded, rows, "invalid")
    semantic["details"]["items"] = [item]
    checked["details"]["invalid"] = {item["claim_id"]: "PRIVATE"}
    assert_disputed(recorded, rows, "conflict")
    checked["details"]["invalid"] = []
    assert_disputed(recorded, rows, "invalid")
    del checked["details"]["invalid"]
    assert_disputed(recorded, rows, "incomplete")


def test_claim_digest_binds_text_kind_and_evidence_order_and_survives_legacy(recorded):
    tool, *args, run = recorded
    assert tool.review(*args, run)["claim_binding_status"] == "verified"
    rows = [json.loads(line) for line in (run / "events.jsonl").read_bytes().splitlines()]
    checked = next(r for r in rows if r["event_type"] == "citations_checked")
    report = run / "report.json"
    (claim,) = json.loads(report.read_bytes())["summary_claims"]
    assert len(claim["evidence_ids"]) == 2
    for change in (
        {"text": "PRIVATE"},
        {"kind": "proposal"},
        {"evidence_ids": list(reversed(claim["evidence_ids"]))},
    ):
        rewrite(report, summary_claims=[{**claim, **change}])
        assert_disputed(recorded, rows, "conflict")
        assert tool.review(*args, run)["claim_binding_status"] == "conflict"
    rewrite(report, summary_claims=[claim])
    del checked["details"]["cited_claims_sha256"]
    assert_disputed(recorded, rows, "incomplete")
    budget = run.parent / "budget.json"
    legacy_budget(budget)
    result = tool.review(*args, run)
    assert result["audit_complete"] and result["claim_binding_status"] == "legacy"


def test_duplicate_or_ungrounded_report_claims_cannot_borrow_a_verdict(recorded):
    *_, run = recorded
    rows = [json.loads(line) for line in (run / "events.jsonl").read_bytes().splitlines()]
    report = run / "report.json"
    (claim,) = json.loads(report.read_bytes())["summary_claims"]
    for second in (claim, {**claim, "claim_id": "PRIVATE", "evidence_ids": []}):
        rewrite(report, summary_claims=[claim, second])
        assert_disputed(recorded, rows, "conflict")


@pytest.mark.parametrize("recorded", ["planned"], indirect=True)
def test_v1_pdf_plan_can_only_be_used_for_reading_its_original_archive(recorded, tmp_path):
    tool, *args, run = recorded
    from run_pdf_comparison import verify_plan

    path = tmp_path / "saved.json"
    current = json.loads(path.read_bytes())
    assert current["plan_schema"] == "pdf-comparison-plan-v2"
    old = {**current, "plan_schema": "pdf-comparison-plan-v1"}
    del old["plan_sha256"]
    old["plan_sha256"] = tool.digest_json(old)
    old_path = tmp_path / "legacy.json"
    old_path.write_text(json.dumps(old))
    with pytest.raises(ValueError):
        verify_plan(old_path, current)
    before_launch_binding(run.parent / "budget.json")
    rewrite(run.parent / "budget.json", **old)
    path = run / "events.jsonl"
    rows = [json.loads(line) for line in path.read_bytes().splitlines()]
    for row in rows:
        row["details"].pop("cited_claims_sha256", None)
    path.write_text("".join(json.dumps(row) + "\n" for row in rows))
    result = tool.review(*args, run, plan=old_path)
    assert result["claim_binding_status"] == "legacy"
    assert result["external_plan_matches"] and result["audit_complete"]
    assert not tool.review(*args, run, plan=tmp_path / "saved.json")["audit_complete"]


@pytest.mark.parametrize("recorded", ["repair"], indirect=True)
def test_only_final_verdicts_count_even_when_evidence_or_claim_ids_are_shared(recorded):
    tool, *args, run = recorded
    result = tool.review(*args, run)
    assert result["publication_status"] == "verified" and result["audit_complete"]
    assert result["citation_valid"] == result["coverage"]["cited_hits"] == 2
    raw = (run / "events.jsonl").read_bytes().splitlines()
    for damage, status in (
        ("missing", "incomplete"),
        ("unavailable", "verification_unavailable"),
        ("duplicate", "conflict"),
        ("before_draft", "conflict"),
        ("after_check", "conflict"),
        ("rejected_fact", "conflict"),
    ):
        rows = [json.loads(line) for line in raw]
        first, last = [r for r in rows if r["event_type"] == "semantic_reviewed"]
        assert first["details"]["items"][0]["verdict"] == "contradicted"
        if damage == "missing":
            rows.remove(last)
        elif damage == "unavailable":
            last["event_type"] = "semantic_review_unavailable"
        elif damage == "duplicate":
            rows.insert(rows.index(last), last.copy())
        elif damage in ("before_draft", "after_check"):
            rows.remove(last)
            marker = "report_drafted" if damage == "before_draft" else "citations_checked"
            index = max(i for i, r in enumerate(rows) if r["event_type"] == marker)
            rows.insert(index + int(damage == "after_check"), last)
        else:
            items = last["details"]["items"]
            next(item for item in items if item["claim_id"] == "f1")["verdict"] = "insufficient"
        assert_disputed(recorded, rows, status)


def test_unknown_usage_and_verification_do_not_count_as_budget_pass_or_citation_miss(recorded):
    tool, *args, run = recorded
    path = run / "events.jsonl"
    rows = [json.loads(line) for line in path.read_bytes().splitlines()]
    model = next(row for row in rows if row["event_type"] == "model_finished")
    model["usage"] = {"model_calls": 1}
    rewrite(run / "usage.json", model_calls_without_usage=1, input_tokens=None, output_tokens=None)
    trace = json.loads((run / "retrieval.json").read_bytes())
    trace["drafts"][-1]["verify_error"] = "time_budget"
    rewrite(run / "retrieval.json", **trace)
    checked = next(row for row in reversed(rows) if row["event_type"] == "citations_checked")
    checked["details"]["draft"] = trace["drafts"][-1]
    path.write_text("".join(json.dumps(row) + "\n" for row in rows))
    result = tool.review(*args, run)
    assert result["budget_ok"] is result["input_tokens"] is result["output_tokens"] is None
    assert result["model_calls_without_usage"] == 1 and result["model_calls"] == 4
    assert result["ledger_status"] == "verification_unavailable"
    assert result["coverage"]["cited_hits"] is None and result["coverage"]["candidate_hits"] == 2
    model["details"]["model"] = "another-model"
    path.write_text("".join(json.dumps(row) + "\n" for row in rows))
    result = tool.review(*args, run)
    assert result["budget_ok"] is False and "conflict:model" in result["budget_issues"]


def test_unavailable_or_uncertain_artifacts_stay_unknown(recorded):
    tool, *args, run = recorded
    rewrite(run / "usage.json", model_calls_without_usage=1, output_tokens=42)
    rewrite(run / "retrieval.json", complete_ranking=False)
    result = tool.review(*args, run)
    assert result["input_tokens"] is result["output_tokens"] is None
    assert result["coverage"]["candidate_hits"] is result["coverage"]["returned_hits"] is None
    assert result["coverage"]["cited_hits"] == 2
    rewrite(run / "manifest.json", dataset_hash="0" * 64)
    result = tool.review(*args, run)
    assert result["corpus_matches"] is False
    assert result["citation_valid"] is result["coverage"]["cited_hits"] is None
    (run / "report.json").unlink()
    result = tool.review(*args, run)
    assert result["status"] == "incomplete" and result["model_calls"] == 4
    assert result["human_success"] is result["citation_total"] is None


def test_changed_snapshot_and_unknown_candidate_are_never_counted(recorded):
    tool, *args, run = recorded
    path = run / "snapshots.jsonl"
    snapshots = [json.loads(line) for line in path.read_bytes().splitlines()]
    snapshots[0]["text"] += " changed"
    path.write_text("".join(json.dumps(row) + "\n" for row in snapshots))
    trace = json.loads((run / "retrieval.json").read_bytes())
    trace["searches"][0]["candidate_ids"].append("ev-" + "0" * 16)
    rewrite(run / "retrieval.json", **trace)
    result = tool.review(*args, run)
    assert result["citation_valid"] == result["coverage"]["cited_hits"] == 1
    assert result["coverage"]["candidate_hits"] is None
    rewrite(run.parent / "budget.json", request_sha256="0" * 64)
    with pytest.raises(ValueError, match="运行"):
        tool.review(*args, run)


def test_preserved_excerpts_after_writer_failure_are_not_answer_citations(recorded):
    tool, *args, run = recorded
    path = run / "retrieval.json"
    trace = json.loads(path.read_bytes())
    trace["drafts"][-1]["writer_error"] = "time_budget"
    rewrite(path, **{**trace, "published_ids": []})
    result = tool.review(*args, run)
    assert result["writer_failed"] and result["coverage"]["returned_hits"] == 2
    assert result["coverage"]["cited_hits"] is None
    assert result["citation_valid"] is result["citation_total"] is None


def test_coverage_requires_full_containment_in_one_window(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "benchmarks"))
    from review_pdf_run import Span

    target = Span("a", 2, 10, 20)
    assert target.covered_by({Span("a", 2, 10, 20)})
    assert target.covered_by({Span("a", 2, 9, 21)})
    assert not target.covered_by({Span("b", 2, 10, 20), Span("a", 1, 0, 30)})
    assert not target.covered_by({Span("a", 2, 0, 15), Span("a", 2, 14, 25)})
    assert target.covered_by(None) is None


@pytest.mark.parametrize("recorded", ["regression", "holdout"], indirect=True)
def test_audit_cli_cannot_evaluate_or_accept_labels(recorded, tmp_path, capsys):
    tool, case, paths, _, run = recorded
    src = tmp_path / "case.json"
    src.write_text(case.model_dump_json(), encoding="utf-8")
    args = [
        "--audit-only",
        "--case",
        str(src),
        "--pdf",
        str(paths[0]),
        "--pdf",
        str(paths[1]),
        "--run",
        str(run),
    ]
    if case.purpose == "regression":
        assert tool.main(args) == 0
        row = json.loads(capsys.readouterr().out)
        assert row["audit_complete"] and row["coverage"] is row["human_success"] is None
    else:
        with pytest.raises(SystemExit):
            tool.main(args)
    for flag in ("--decision", "--annotations"):
        with pytest.raises(SystemExit):
            tool.main([*args, flag, str(src)])


@pytest.mark.parametrize("damage", ["duplicate", "swapped", "outside", "removed", "absent"])
def test_context_tampering_does_not_erase_retrieval_or_become_zero_hits(recorded, damage):
    tool, *args, run = recorded
    path = run / "retrieval.json"
    trace = json.loads(path.read_bytes())
    draft = trace["drafts"][0]
    a, b = draft["selected_ids"]
    draft["selected_ids"] = {
        "duplicate": [a, b, a],
        "swapped": [b, a],
        "outside": [a, "ev-" + "f" * 16],
        "removed": [a],
        "absent": [],
    }[damage]
    rewrite(path, **trace)
    # A second copy matching the trace cannot overrule verified search results.
    log = run / "events.jsonl"
    rows = [json.loads(line) for line in log.read_bytes().splitlines()]
    event = next(r for r in rows if r["event_type"] == "citations_checked")
    event["details"]["draft"] = draft
    log.write_text("".join(json.dumps(r) + "\n" for r in rows))
    result = tool.review(*args, run)
    assert not result["audit_complete"] and result["context_status"] == "conflict"
    assert result["coverage"]["returned_hits"] == 2
    assert result["coverage"]["selected_hits"] is result["selected_windows"] is None
