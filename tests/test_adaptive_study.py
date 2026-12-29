"""Exercise the opt-in PDF decisions with fixed documents and no network dispatch."""

import json

import httpx
from test_pdf_research import pdf
from test_phase2_live import output, settings

from researchos.contracts import PaperStudy, Request
from researchos.persistence.library import Library, LibraryPaper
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
        paper_study=PaperStudy(identifiers=(ALPHA, BETA), adaptive=True),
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


def test_repair_dropping_a_verified_fact_rolls_back_without_extra_requests(tmp_path):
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
            if calls.count("writer") == 2:
                draft["summary_claims"] = [
                    c for c in draft["summary_claims"] if c["claim_id"] != "alpha"
                ]
                del draft["assignments"]["alpha"]
            return output(draft)
        return output(supported(body))

    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        run = execute(request, tmp_path / "runs", settings=config, client=client)
    assert calls == ["planner", "critic", "writer", "verify", "writer", "verify"]
    assert {c.claim_id for c in run.report.summary_claims} == {"alpha", "beta"}
    assert "study_revision_rejected" in (run.directory / "events.jsonl").read_text()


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
