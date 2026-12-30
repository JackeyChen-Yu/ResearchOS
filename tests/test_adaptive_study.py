"""Exercise the opt-in PDF decisions with fixed documents and no network dispatch."""

import json

import httpx
import pytest
from test_pdf_research import pdf
from test_phase2_live import output, settings

from researchos.api.views import checked_materials, citation_export
from researchos.contracts import PaperStudy, Request
from researchos.evidence.report import cited_claims_digest
from researchos.persistence.library import Library, LibraryPaper
from researchos.providers.library import LibraryAdapter
from researchos.service import execute, resume_run

ALPHA, BETA = "2401.00001", "2401.00002"
QUESTION = "Compare feedback and the main experiment, including training resources."


def setup(tmp_path, *, approval=False, model_calls=7):
    config = settings().model_copy(update={"researchos_data_dir": tmp_path / "data"})
    library = Library(config.researchos_data_dir)
    texts = {
        ALPHA: ("Alpha feedback, 28 BLEU and 8 GPU days.",),
        BETA: (
            "Beta feedback method and model description.",
            "4 Results\nTable 2 Beta scored 87 percent. TPUv3 training cost 680 core days.",
            "Protocol control for the evaluation condition.",
        ),
    }
    for name, identifier in (("Alpha", ALPHA), ("Beta", BETA)):
        paper = library.add(LibraryPaper(title=name, arxiv_id=identifier))
        library.put_pdf(pdf(*texts[identifier]), paper_id=paper.id)
    request = Request(
        question=QUESTION,
        mode="live",
        max_tools=6,
        max_model_calls=model_calls,
        require_approval=approval,
        paper_study=PaperStudy(identifiers=(ALPHA, BETA), adaptive=True, adaptive_revision=5),
    )
    return config, request


def read_request(http):
    assert http.url.host == "api.deepseek.com"
    system, user = json.loads(http.content)["messages"]
    return system["content"].split("的 ")[1].split("。")[0], json.loads(user["content"])


def query(words, papers=(1, 2), *, match="any"):
    return {
        "objective": "Find method and experiment evidence",
        "acceptance": "Use the same setup for the measurement and training resources",
        "papers": papers,
        "query": {"terms": words, "match": match},
    }


def review(body, action, *, gap=None, verdict="insufficient"):
    return {
        "task_id": "review",
        "verdict": verdict,
        "stop_recommendation": gap is None,
        "summary": "Locate the result with the matched setup.",
        "support_ids": [row["evidence_id"] for row in body["evidence"]],
        "gap": gap,
        "action": action,
    }


def gap(terms, match="all"):
    return {
        "gap_id": "beta-budget",
        "evidence_type": "experiment",
        "description": "Find Beta's result and actual resource use in the same experiment.",
        "acceptance": "Find a result and hardware budget for the same configuration.",
        "suggested_query": {"terms": terms, "match": match},
    }


def fixed_draft(body, *, incomplete=False):
    def find(paper, term=""):
        return next(
            row["evidence_id"]
            for row in body["evidence"]
            if row["title"] == paper and term in row["text"]
        )

    alpha = find("Alpha")
    beta = find("Beta")
    facts = [
        {
            "claim_id": "alpha",
            "kind": "fact",
            "text": "Alpha reports 28 BLEU.",
            "evidence_ids": [alpha],
        },
        {"claim_id": "beta", "kind": "fact", "text": "Beta uses feedback.", "evidence_ids": [beta]},
    ]
    assignments = {"alpha": "result", "beta": "method"}
    if not incomplete:
        beta = next(
            (
                row["evidence_id"]
                for row in body["evidence"]
                if row["title"] == "Beta" and "680 core days" in row["text"]
            ),
            beta,
        )
        facts[1] = {
            "claim_id": "beta",
            "kind": "fact",
            "text": "Beta reports 87 percent using 680 core days.",
            "evidence_ids": [beta],
        }
        assignments["beta"] = "result"
        facts.append(
            {
                "claim_id": "scope",
                "kind": "inference",
                "text": "These outputs use distinct metrics.",
                "evidence_ids": [alpha, beta],
            }
        )
        assignments["scope"] = "conditions"
    return {"summary_claims": facts, "assignments": assignments}


def supported(body):
    assert {e["evidence_id"] for e in body["cited_evidence"]} == {
        key for claim in body["claims"] for key in claim["evidence_ids"]
    }
    result = {
        "items": [
            {"claim_id": claim["claim_id"], "verdict": "supported", "reason": "Local fixture."}
            for claim in body["claims"]
        ]
    }
    if goals := body.get("research_goals"):
        claim_ids = [claim["claim_id"] for claim in body["claims"] if claim["evidence_ids"]]
        result["coverage"] = [
            {"goal_id": key, "status": "covered", "claim_ids": claim_ids} for key in goals
        ]
    return result


@pytest.mark.parametrize("revision", [8, 9])
def test_protocol_swap_only_affects_opt_in_revision_even_if_judge_accepts_both(tmp_path, revision):
    from test_numeric_consistency import SWAP, TABLE

    config, original = setup(tmp_path, model_calls=4)
    study = original.paper_study.model_copy(update={"adaptive_revision": revision})
    request = original.model_copy(update={"paper_study": study})
    roles = []

    def respond(http):
        role, body = read_request(http)
        roles.append(role)
        if role == "planner":
            return output({"queries": [query(["feedback", "TPUv3"])]})
        if role == "critic":
            return output(
                review(body, {"kind": "write", "reason": "Fixture."}, verdict="supported")
            )
        if role == "writer":
            result = fixed_draft(body)
            for key, text in (("row", TABLE), ("swapped", SWAP)):
                result["summary_claims"].append(
                    result["summary_claims"][0] | {"claim_id": key, "text": text}
                )
                result["assignments"][key] = "result"
            return output(result)
        return output(supported(body))

    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        run = execute(request, tmp_path / "runs", settings=config, client=client)
    assert roles == ["planner", "critic", "writer", "verify"]
    events = [json.loads(row) for row in (run.directory / "events.jsonl").read_bytes().splitlines()]
    checked = next(e["details"] for e in events if e["event_type"] == "citations_checked")
    assert checked.get("numeric_conflict_count", 0) == int(revision == 9)
    assert run.report and run.report.status == ("partial" if revision == 9 else "completed")
    if revision == 9:
        assert set(checked["invalid"]) == {"row", "swapped"}
        assert not {c.claim_id for c in run.report.iter_claims()} & {"row", "swapped"}


def test_final_coverage_reports_partial_despite_early_supported_verdict(tmp_path):
    config, request = setup(tmp_path, model_calls=4)
    roles = []

    def respond(http):
        role, body = read_request(http)
        roles.append(role)
        if role == "planner":
            return output({"queries": [query(["feedback", "TPUv3"])]})
        if role == "critic":
            return output(
                review(body, {"kind": "write", "reason": "Have both methods."}, verdict="supported")
            )
        if role == "writer":
            return output(fixed_draft(body))
        result = supported(body)
        result["coverage"] = [
            {"goal_id": "question", "status": "open"},
            {"goal_id": "pdf-1", "status": "covered", "claim_ids": ["not-verified"]},
        ]
        return output(result)

    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        run = execute(request, tmp_path / "runs", settings=config, client=client)
    assert roles == ["planner", "critic", "writer", "verify"]
    assert run.report and run.report.status == "partial"
    assert run.report.stop_reason == "unresolved_requirements"
    assert any(item.claim_id == "study-unresolved-goals" for item in run.report.limitations)
    assert len(run.report.references) == 2
    events = [
        json.loads(line) for line in (run.directory / "events.jsonl").read_text().splitlines()
    ]
    coverage = next(row for row in events if row["event_type"] == "study_coverage_checked")
    assert coverage["details"]["unresolved"] == ["question", "pdf-1"]


def test_scoped_followup_obeys_approval_and_keeps_old_evidence(tmp_path):
    config, request = setup(tmp_path, approval=True)
    calls = []

    def respond(http):
        role, body = read_request(http)
        calls.append(role)
        if role == "planner":
            assert body["question"] == QUESTION and list(body["papers"]) == ["1", "2"]
            return output({"queries": [query(["feedback"])]})
        if role == "critic":
            assert body["completed_tasks"][0]["acceptance"].startswith("Use the same setup")
            evidence = body["evidence"]
            if calls.count("critic") == 1:
                assert not any("680 core days" in row["text"] for row in evidence)
                return output(
                    review(
                        body,
                        {
                            "kind": "search",
                            "papers": [2],
                            "reason": "Focus on the experiment table.",
                        },
                        gap=gap(["TPUv3", "training"]),
                        verdict="supported",
                    )
                )
            assert any("680 core days" in row["text"] for row in evidence)
            return output(
                review(body, {"kind": "write", "reason": "Now supported."}, verdict="supported")
            )
        if role == "writer":
            return output(fixed_draft(body))
        assert role == "verify"
        return output(supported(body))

    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        pending = execute(request, tmp_path / "runs", settings=config, client=client)
        assert pending.report is None and calls == ["planner", "critic"]
        final = resume_run(
            pending.run_id, pending.directory.parent, config, decision="approve", client=client
        )
    assert final.report.status == "completed"
    assert calls == ["planner", "critic", "critic", "writer", "verify"]
    plans = json.loads((pending.directory / "plan_versions.json").read_bytes())
    beta_id = final.report.study_papers[1].library_id
    assert plans[1]["tasks"][0]["library_ids"] == [beta_id]
    assert plans[1]["tasks"][0]["query"]["match"] == "all"
    assert {ref.source.title for ref in final.report.references} == {"Alpha", "Beta"}


def test_an_empty_scoped_followup_stops_without_another_critic(tmp_path):
    config, request = setup(tmp_path, model_calls=5)
    calls = []

    def respond(http):
        role, body = read_request(http)
        calls.append(role)
        if role == "planner":
            return output({"queries": [query(["feedback"])]})
        if role == "critic":
            return output(
                review(
                    body,
                    {
                        "kind": "search",
                        "papers": [2],
                        "reason": "Test another phrase.",
                    },
                    gap=gap(["absentterm"]),
                )
            )
        if role == "writer":
            return output(fixed_draft(body, incomplete=True))
        return output(supported(body))

    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        run = execute(request, tmp_path / "runs", settings=config, client=client)
    assert run.report.status == "partial"
    assert calls == ["planner", "critic", "writer", "verify"]
    assert "no_new_evidence" in (run.directory / "events.jsonl").read_text()


def test_repeated_empty_conjunction_is_relaxed_once_within_same_paper(tmp_path):
    config, request = setup(tmp_path, model_calls=5)
    terms = ["TPUv3", "unknown"]
    roles = []

    def respond(http):
        role, body = read_request(http)
        roles.append(role)
        if role == "planner":
            return output({"queries": [query(["feedback"], [1]), query(terms, [2], match="all")]})
        if role == "critic":
            if roles.count("critic") == 1:
                assert {row["title"] for row in body["evidence"]} == {"Alpha"}
                return output(
                    review(
                        body,
                        {"kind": "search", "papers": [2], "reason": "Need the resource."},
                        gap=gap(terms),
                    )
                )
            assert any("680 core days" in row["text"] for row in body["evidence"])
            return output(
                review(body, {"kind": "write", "reason": "Resource found."}, verdict="supported")
            )
        if role == "writer":
            return output(fixed_draft(body))
        return output(supported(body))

    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        run = execute(request, tmp_path / "runs", settings=config, client=client)
    assert run.report and run.report.status == "completed"
    plans = json.loads((run.directory / "plan_versions.json").read_bytes())
    assert plans[0]["tasks"][1]["query"]["match"] == "all"
    assert plans[1]["tasks"][0]["query"]["match"] == "any"
    assert plans[1]["tasks"][0]["library_ids"] == plans[0]["tasks"][1]["library_ids"]


def test_long_conjunction_uses_any_before_dispatch(tmp_path):
    config, request = setup(tmp_path, model_calls=4)

    def respond(http):
        role, body = read_request(http)
        if role == "planner":
            return output(
                {"queries": [query(["feedback", "TPUv3", "training", "missing"], match="all")]}
            )
        if role == "critic":
            assert body["completed_tasks"][0]["match"] == "any"
            assert {row["title"] for row in body["evidence"]} == {"Alpha", "Beta"}
            return output(
                review(body, {"kind": "write", "reason": "Found both."}, verdict="supported")
            )
        if role == "writer":
            return output(fixed_draft(body))
        return output(supported(body))

    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        run = execute(request, tmp_path / "runs", settings=config, client=client)
    assert run.report and run.report.status == "completed"


def test_table_page_safely_binds_unresolved_limit_to_an_original(tmp_path):
    config, request = setup(tmp_path, model_calls=4)

    def respond(http):
        role, body = read_request(http)
        if role == "planner":
            return output(
                {"queries": [query(["feedback"]), query(["TPUv3", "training"], [2], match="all")]}
            )
        if role == "critic":
            excerpt = next(row for row in body["evidence"] if "Table 2" in row["text"])
            return output(
                review(
                    body,
                    {
                        "kind": "inspect_page",
                        "reason": "The source requires a table check.",
                        "evidence_ids": [excerpt["evidence_id"], "unlisted"],
                    },
                )
            )
        if role == "writer":
            return output(fixed_draft(body, incomplete=True))
        return output(supported(body))

    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        run = execute(request, tmp_path / "runs", settings=config, client=client)
    assert run.report.status == "partial"
    item = next(claim for claim in run.report.limitations if claim.claim_id == "study-table-check")
    reference = next(
        ref for ref in run.report.references if ref.evidence.evidence_id in item.evidence_ids
    )
    assert reference.evidence.locator.page == 2 and reference.source.title == "Beta"
    assert len(item.evidence_ids) == 1
    assert checked_materials(run.directory)[0] == run.report


@pytest.mark.parametrize("disputed", [False, True])
def test_repair_dropping_a_verified_fact_rolls_back_without_extra_requests(tmp_path, disputed):
    config, request = setup(tmp_path, model_calls=6)
    calls = []

    def respond(http):
        role, body = read_request(http)
        calls.append(role)
        if role == "planner":
            return output({"queries": [query(["feedback"])]})
        if role == "critic":
            return output(
                review(
                    body,
                    {"kind": "write", "reason": "Draft the known results."},
                    verdict="supported",
                )
            )
        if role == "writer":
            draft = fixed_draft(body, incomplete=calls.count("writer") == 1)
            if calls.count("writer") == 2 and not disputed:
                draft["summary_claims"] = [
                    c for c in draft["summary_claims"] if c["claim_id"] != "alpha"
                ]
                del draft["assignments"]["alpha"]
            return output(draft)
        result = supported(body)
        if disputed and calls.count("verify") == 2:
            item = next(row for row in result["items"] if row["claim_id"] == "alpha")
            item["verdict"] = "contradicted"
        return output(result)

    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        run = execute(request, tmp_path / "runs", settings=config, client=client)
    assert calls == ["planner", "critic", "writer", "verify", "writer", "verify"]
    expected = {"beta"} if disputed else {"alpha", "beta"}
    assert {c.claim_id for c in run.report.summary_claims} == expected
    assert checked_materials(run.directory)[0] == run.report
    log = run.directory / "events.jsonl"
    events = [json.loads(row) for row in log.read_bytes().splitlines()]
    receipt = next(e for e in events if e["event_type"] == "study_revision_rejected")
    assert receipt["details"]["restored_claims_sha256"] == cited_claims_digest(run.report)
    # Legacy exports only retained the original and rejected draft digests.
    (run.directory / "run.sqlite3").unlink()
    del receipt["details"]["restored_claims_sha256"]
    log.write_text("".join(json.dumps(e) + "\n" for e in events), "utf8")
    if disputed:
        _, checked, allowed = citation_export(run.directory, "json", attachment=False)
        assert not checked and not allowed
        with pytest.raises(ValueError, match="仅供阅读"):
            checked_materials(run.directory)
    else:
        assert checked_materials(run.directory)[0] == run.report


@pytest.mark.parametrize("outcome", ["repaired", "regressed", "legacy", "context"])
def test_verified_goal_gap_can_trigger_one_revision(tmp_path, monkeypatch, outcome):
    config, request = setup(tmp_path, model_calls=6)
    if outcome == "legacy":
        request = request.model_copy(
            update={"paper_study": request.paper_study.model_copy(update={"adaptive_revision": 4})}
        )
    if outcome == "context":
        bounded_evidence = LibraryAdapter.bounded_evidence

        def bounded(adapter, role, instruction, context, schema, evidence, **options):
            if role == "writer" and "verified_claims" in context:
                return context, ()
            return bounded_evidence(
                adapter, role, instruction, context, schema, evidence, **options
            )

        monkeypatch.setattr(LibraryAdapter, "bounded_evidence", bounded)
    roles = []
    first_claims = []

    def respond(http):
        role, body = read_request(http)
        roles.append(role)
        if role == "planner":
            return output({"queries": [query(["feedback", "TPUv3"])]})
        if role == "critic":
            return output(
                review(
                    body,
                    {"kind": "write", "reason": "Use the original results."},
                    verdict="supported",
                )
            )
        if role == "writer":
            draft = fixed_draft(body)
            if roles.count("writer") == 1:
                first_claims.extend(draft["summary_claims"])
            else:
                assert set(body["open_goals"]) == {"question"}
                assert [c["claim_id"] for c in body["verified_claims"]] == [
                    "alpha",
                    "beta",
                    "scope",
                ]
                assert [c["text"] for c in body["verified_claims"]] == [
                    c["text"] for c in first_claims
                ]
                draft["summary_claims"].append(
                    {
                        "claim_id": "alpha-budget",
                        "kind": "fact",
                        "text": "Alpha used 8 GPU days.",
                        "evidence_ids": first_claims[0]["evidence_ids"],
                    }
                )
                draft["assignments"]["alpha-budget"] = "budget"
            return output(draft)
        result = supported(body)
        if roles.count("verify") == 1:
            result["coverage"][0] = {"goal_id": "question", "status": "open"}
        elif outcome == "regressed":
            result["coverage"][1] = {"goal_id": "pdf-1", "status": "open"}
        return output(result)

    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        run = execute(request, tmp_path / "runs", settings=config, client=client)
    assert run.report
    assert roles[:4] == ["planner", "critic", "writer", "verify"]
    assert roles[4:] == ([] if outcome in ("legacy", "context") else ["writer", "verify"])
    expected = {"alpha", "beta", "scope"}
    if outcome == "repaired":
        expected.add("alpha-budget")
    assert {claim.claim_id for claim in run.report.summary_claims} == expected
    assert run.report.status == ("completed" if outcome == "repaired" else "partial")
    assert checked_materials(run.directory)[0] == run.report
    events = (run.directory / "events.jsonl").read_text()
    assert ("study_revision_rejected" in events) == (outcome in ("regressed", "context"))
    assert all(item.claim_id != "citation-degradation" for item in run.report.limitations)
    if outcome == "context":
        assert (
            run.report.comparison is not None
            and run.report.stop_reason == "unresolved_requirements"
        )
        assert any(
            item.claim_id == "study-repair-context-budget" for item in run.report.limitations
        )


def test_reselection_uses_an_already_returned_passage_with_same_four_call_budget(tmp_path):
    def run_study(root, adaptive):
        config = settings().model_copy(update={"researchos_data_dir": root / "data"})
        library = Library(config.researchos_data_dir)
        alpha = library.add(LibraryPaper(title="Alpha", arxiv_id=ALPHA))
        library.put_pdf(
            pdf(*(f"Alpha feedback session {i} reports 28 BLEU." for i in range(1, 7))),
            paper_id=alpha.id,
        )
        beta = library.add(LibraryPaper(title="Beta", arxiv_id=BETA))
        library.put_pdf(
            pdf(
                *(
                    f"Beta protocol session {i} scored 87 percent in 680 core days."
                    for i in range(1, 7)
                )
            ),
            paper_id=beta.id,
        )
        calls = []
        rescued = []

        def respond(http):
            role, body = read_request(http)
            calls.append(role)
            if role == "planner":
                tasks = [query(["feedback"], [1]), query(["protocol"], [2])]
                return output(
                    {
                        "queries": tasks
                        if adaptive
                        else [
                            {"objective": item["objective"], "terms": item["query"]["terms"]}
                            for item in tasks
                        ]
                    }
                )
            if role == "critic":
                if adaptive:
                    selected = set(body["usual_writer_ids"])
                    extra = next(
                        row["evidence_id"]
                        for row in body["evidence"]
                        if row["title"] == "Beta" and row["evidence_id"] not in selected
                    )
                    rescued.append(extra)
                    action = {
                        "kind": "reselect",
                        "reason": "Reuse a retained finding.",
                        "evidence_ids": [extra],
                    }
                else:
                    action = {"kind": "write", "reason": "Use the current selection."}
                reply = review(body, action, verdict="supported")
                if not adaptive:
                    del reply["action"]
                return output(reply)
            if role == "writer":
                result = fixed_draft(body)
                if adaptive:
                    assert rescued[0] in {row["evidence_id"] for row in body["evidence"]}
                    for claim in result["summary_claims"]:
                        if claim["claim_id"] == "beta":
                            claim["evidence_ids"] = rescued.copy()
                return output(result)
            return output(supported(body))

        request = Request(
            question=QUESTION,
            mode="live",
            max_model_calls=4,
            max_rounds=1,
            max_tools=5,
            paper_study=PaperStudy(identifiers=(ALPHA, BETA), adaptive=adaptive),
        )
        with httpx.Client(transport=httpx.MockTransport(respond)) as client:
            report = execute(request, root / "runs", settings=config, client=client)
        assert calls == ["planner", "critic", "writer", "verify"]
        used = json.loads((report.directory / "usage.json").read_bytes())
        return report.report, used, rescued

    legacy, legacy_usage, _ = run_study(tmp_path / "legacy", False)
    adaptive, adaptive_usage, rescued = run_study(tmp_path / "adaptive", True)
    assert legacy.status == adaptive.status == "completed"
    assert (legacy_usage["local_tool_calls"], adaptive_usage["local_tool_calls"]) == (4, 2)
    assert (legacy_usage["model_calls"], adaptive_usage["model_calls"]) == (4, 4)
    assert rescued[0] in {ref.evidence.evidence_id for ref in adaptive.references}


@pytest.mark.parametrize("mode", ["accepted", "prior-only", "duplicate-id", "missing-tag"])
@pytest.mark.parametrize("revision", [None, 8, 9], ids=["default-adaptive", "explicit-v8", "v9"])
def test_adaptive_verifies_only_additions_and_requires_new_evidence_for_coverage(
    tmp_path, mode, revision
):
    config, request = setup(tmp_path, model_calls=6)
    request = request.model_copy(
        update={
            "paper_study": request.paper_study.model_copy(update={"adaptive_revision": revision}),
        }
    )
    roles = []
    originals = []

    def respond(http):
        role, body = read_request(http)
        roles.append(role)
        if role in {"critic", "writer"}:
            # A follow-up may receive only one paper. Keep the original indices.
            numbered = revision in (8, 9) or (role == "writer" and roles.count("writer") == 1)
            assert body["evidence"]
            for row in body["evidence"]:
                if numbered:
                    assert row["paper_index"] == {"Alpha": 1, "Beta": 2}[row["title"]]
                else:
                    assert "paper_index" not in row
            instruction = json.loads(http.content)["messages"][0]["content"]
            assert ("必须明示转述" in instruction) == (revision in (8, 9))
            assert ("明确绑定模型" in instruction) == (revision == 9)
        if role == "planner":
            return output({"queries": [query(["feedback", "TPUv3"])]})
        if role == "critic":
            result = review(
                body, {"kind": "write", "reason": "Use the original sources."}, verdict="supported"
            )
            result["goal_evidence"] = {"pdf-1": [row["evidence_id"] for row in body["evidence"]]}
            return output(result)
        if role == "writer" and roles.count("writer") == 1:
            result = fixed_draft(body)
            originals.extend(result["summary_claims"])
            return output(result)
        if role == "writer":
            assert set(body["open_goals"]) == {"question"}
            assert body["existing_claim_ids"] == ["alpha", "beta", "scope"]
            assert "verified_claims" not in body
            key = "alpha" if mode == "duplicate-id" else "alpha-budget"
            return output(
                {
                    "claims": [
                        {
                            "claim_id": key,
                            "kind": "fact",
                            "text": "Alpha used 8 GPU days.",
                            "evidence_ids": originals[0]["evidence_ids"],
                        }
                    ]
                    + (
                        [
                            {
                                "claim_id": "extra",
                                "kind": "fact",
                                "text": "Alpha uses a GPU.",
                                "evidence_ids": originals[0]["evidence_ids"],
                            }
                        ]
                        if mode == "accepted"
                        else []
                    ),
                    "assignments": {} if mode == "missing-tag" else {key: "budget"},
                }
            )
        if roles.count("verify") == 1:
            result = supported(body)
            result["coverage"][0] = {"goal_id": "question", "status": "open"}
            return output(result)
        assert [item["claim_id"] for item in body["claims"]] == (
            ["alpha-budget", "extra"] if mode == "accepted" else ["alpha-budget"]
        )
        assert {item["claim_id"] for item in body["verified_prior"]} == {"alpha", "beta", "scope"}
        assert {row["evidence_id"] for row in body["cited_evidence"]} == set(
            originals[0]["evidence_ids"]
        )
        result = supported(body)
        result["coverage"][0]["claim_ids"] = (
            ["beta"] if mode == "prior-only" else ["beta", "alpha-budget"]
        )
        return output(result)

    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        run = execute(request, tmp_path / "runs", settings=config, client=client)
    assert run.report
    manifest = json.loads((run.directory / "manifest.json").read_bytes())
    assert manifest["study_policy"] == f"pdf-adaptive-v{revision or 7}"
    assert roles == ["planner", "critic", "writer", "verify", "writer"] + (
        [] if mode == "duplicate-id" else ["verify"]
    )
    assert [item.model_dump(mode="json") for item in run.report.summary_claims[:3]] == originals
    assert [item.claim_id for item in run.report.summary_claims[3:]] == (
        ["alpha-budget"] if mode == "accepted" else []
    )
    assert run.report.status == ("completed" if mode == "accepted" else "partial")


def test_adaptive_v6_carries_goal_evidence_into_writer_when_critic_chooses_write(tmp_path):
    config, _ = setup(tmp_path, model_calls=4)
    library = Library(config.researchos_data_dir)
    for identity, name, term in ((ALPHA, "Alpha", "feedback"), (BETA, "Beta", "protocol")):
        paper = library.find(arxiv_id=identity)
        library.remove_pdf(paper.id)
        library.put_pdf(
            pdf(*(f"{name} {term} session {i} has recorded evidence." for i in range(1, 7))),
            paper_id=paper.id,
        )
    rescued = []

    def respond(http):
        role, body = read_request(http)
        if role == "planner":
            return output({"queries": [query(["feedback"], [1]), query(["protocol"], [2])]})
        if role == "critic":
            key = next(
                row["evidence_id"]
                for row in body["evidence"]
                if row["title"] == "Beta" and row["evidence_id"] not in body["usual_writer_ids"]
            )
            rescued.append(key)
            result = review(
                body, {"kind": "write", "reason": "Enough evidence."}, verdict="supported"
            )
            result["goal_evidence"] = {"pdf-2": [key, "not-shown"]}
            return output(result)
        if role == "writer":
            assert rescued[0] in {row["evidence_id"] for row in body["evidence"]}
            draft = fixed_draft(body)
            draft["summary_claims"][1]["evidence_ids"] = rescued.copy()
            return output(draft)
        return output(supported(body))

    request = Request(
        question=QUESTION,
        mode="live",
        max_tools=4,
        max_model_calls=4,
        max_rounds=1,
        paper_study=PaperStudy(identifiers=(ALPHA, BETA), adaptive=True),
    )
    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        run = execute(request, tmp_path / "runs", settings=config, client=client)
    assert run.report and run.report.status == "completed"
    assert rescued[0] in {ref.evidence.evidence_id for ref in run.report.references}
