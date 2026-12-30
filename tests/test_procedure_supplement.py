"""Same-query, deeper PDF supplements through the graph, with offline transports."""

import json

import httpx
import pytest
from test_adaptive_study import read_request
from test_paper_study import ALPHA, BETA, study
from test_pdf_research import model_contract, pdf
from test_phase2_live import output
from test_procedure_policy import fixture
from test_training_evidence import GOAL, NOISE, STEPS, TERMS, A, B

from researchos import service
from researchos.contracts import Gap, SearchArgs, StudyAction
from researchos.graph.workflow import resolve_supplement_query
from researchos.persistence.library import LibraryPaper
from researchos.tools.procedure import METHOD_HITS, STANDARD_HITS


def test_supplement_resolution_preserves_small_limits_and_adaptive_scope():
    request = study(
        ALPHA, BETA, sources=(), procedure_focus=True, max_context_tokens=32_000
    ).model_copy(update={"library_ids": (A, B)})
    small = SearchArgs(terms=TERMS, match="any", limit=3)
    gap = Gap(
        gap_id="missing",
        evidence_type="full_text",
        description=GOAL,
        acceptance="Find operations",
        suggested_query=small,
    )
    assert resolve_supplement_query(request, gap) == (small, None)
    large = small.model_copy(update={"limit": METHOD_HITS})
    gap = gap.model_copy(update={"suggested_query": large})
    assert resolve_supplement_query(request, gap) == (large, (A, B))
    adaptive = request.paper_study.model_copy(update={"adaptive": True})
    request = request.model_copy(update={"paper_study": adaptive})
    action = StudyAction(kind="search", reason="Need details", library_ids=(B,))
    assert resolve_supplement_query(request, gap, action) == (large, (B,))
    assert resolve_supplement_query(request, gap) == (large, None)


@pytest.mark.parametrize("limit", [3, 5])
def test_named_result_may_use_selection_but_never_exceeds_requested_depth(limit):
    request = study(
        ALPHA, BETA, sources=(), procedure_focus=True, max_context_tokens=32000
    ).model_copy(update={"library_ids": (A, B)})
    query = SearchArgs(terms=("Table 8", "Vision-50", "Top-1"), match="any", limit=limit)
    gap = Gap(
        gap_id="row",
        evidence_type="full_text",
        description="Table 8 的 Vision-50 Top-1 结果",
        acceptance="find result",
        suggested_query=query,
    )
    resolved, scope = resolve_supplement_query(request, gap)
    assert resolved == query
    assert scope == ((A, B) if limit == 5 else None)
    assert resolve_supplement_query(
        request, gap.model_copy(update={"description": "Table 5 的 Vision-50 Top-1 结果"})
    ) == (query, None)


def searches(run):
    events = (run.directory / "events.jsonl").read_bytes().splitlines()
    return [
        e["details"] for row in events if (e := json.loads(row))["event_type"] == "tool_started"
    ]


def exercise(
    tmp_path,
    *,
    decision=None,
    limit=METHOD_HITS,
    goal="Find evidence about results",
    pages=11,
    rounds=2,
    **options,
):
    config, library = fixture(tmp_path)
    paper = library.add(LibraryPaper(title="Alpha", arxiv_id=ALPHA + "v1"))
    library.put_pdf(pdf(*[f"{NOISE} {n}" for n in range(pages)], STEPS), paper_id=paper.id)
    request = study(
        ALPHA, sources=(), **({"max_model_calls": 6, "procedure_focus": True} | options)
    ).model_copy(update={"require_approval": decision is not None, "max_rounds": rounds})
    roles = []
    ordinary = model_contract(roles)

    def offline(http):
        role, _ = read_request(http)
        if role == "planner":
            roles.append(role)
            return output({"queries": [{"objective": goal, "terms": TERMS}]})
        if role == "critic":
            roles.append(role)
            # Deliberately ask again after the expansion to exercise deduplication.
            return output(
                {
                    "task_id": "c",
                    "verdict": "insufficient",
                    "stop_recommendation": False,
                    "summary": "Missing training operations",
                    "gap": {
                        "gap_id": "needed",
                        "evidence_type": "full_text",
                        "description": GOAL,
                        "acceptance": "Find the list of augmentations",
                        "suggested_query": {"terms": TERMS, "match": "any", "limit": limit},
                    },
                }
            )
        return ordinary(http)

    with httpx.Client(transport=httpx.MockTransport(offline)) as client:
        run = service.execute(request, tmp_path / "runs", settings=config, client=client)
        if decision:
            assert run.report is None and roles == ["planner", "critic"]
            (first,) = searches(run)
            assert first["validated_args"]["limit"] == STANDARD_HITS
            run = service.resume_run(
                run.run_id, run.directory.parent, config, decision=decision, client=client
            )
    calls = searches(run)
    usage = json.loads((run.directory / "usage.json").read_bytes())
    assert usage["model_calls"] == len(roles) <= request.max_model_calls
    assert usage["local_tool_calls"] == len(calls) <= request.max_tools
    assert usage["external_tool_calls"] == 0
    assert usage["rounds"] == len(calls) <= request.max_rounds
    assert usage["supplement_plans"] == len(calls) - 1
    assert all(call["library_ids"] == [paper.id] for call in calls)
    return run.report, [call["validated_args"]["limit"] for call in calls]


@pytest.mark.parametrize("decision, limit", [(None, 10), ("approve", METHOD_HITS)])
def test_full_standard_search_can_expand_only_once(tmp_path, decision, limit):
    report, sizes = exercise(tmp_path, decision=decision, limit=limit)
    assert sizes == [STANDARD_HITS, METHOD_HITS]
    assert report.stop_reason == "no_new_strategy"
    assert any(ref.evidence.locator.page == 12 for ref in report.references)


@pytest.mark.parametrize(
    "options, stop",
    [
        ({"goal": GOAL}, "no_new_strategy"),
        ({"pages": 2}, "no_new_strategy"),
        ({"procedure_focus": False}, "no_new_strategy"),
        ({"max_context_tokens": 12_000}, "no_new_strategy"),
        ({"limit": 3}, "no_new_strategy"),
        ({"limit": 7}, "no_new_strategy"),
        ({"max_tools": 1}, "tool_budget"),
        ({"max_model_calls": 4}, "model_budget"),
        ({"rounds": 1}, "round_limit"),
        ({"decision": "deny"}, "approval_denied"),
    ],
)
def test_expansion_respects_depth_approval_and_budgets(tmp_path, options, stop):
    report, sizes = exercise(tmp_path, **options)
    assert sizes == [METHOD_HITS if options.get("goal") == GOAL else STANDARD_HITS]
    assert report.stop_reason == stop
