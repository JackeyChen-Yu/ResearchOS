"""Open-topic graph tests use a synthetic transport, including both literature and model calls."""

import json
from datetime import date

import httpx
import pytest
from pydantic import ValidationError

from researchos.config import Settings
from researchos.contracts import Request, TaskResult
from researchos.graph.workflow import Workflow
from researchos.providers.papers import LivePlan
from researchos.providers.topic import TOPIC_POLICY, TopicPlan, TopicReview
from researchos.service import execute, resume_run, run_online
from researchos.tools.local import LocalCorpus
from researchos.topic_registry import read_registry


def query(intent, words):
    return {"intent": intent, "objective": intent, "acceptance": "traceable", "query": words}


OUTLINE = [
    query("explore", "Memory Agents"),
    query("original", "Recall Architecture"),
    query("counterexample", "memory failures"),
]


def gap(terms):
    return {
        "gap_id": "missing",
        "evidence_type": "counterexample",
        "description": "Underspecified exception",
        "acceptance": "Contrasting evidence",
        "suggested_query": {"terms": terms, "limit": 9, "match": "any"},
    }


def topic(**options):
    return Request.model_validate(
        {
            "question": "Which methods work under different conditions?",
            "topic_study": True,
            "mode": "live",
            "paper_sources": ["search_openalex"],
            "max_tools": 4,
            "max_rounds": 2,
            "max_model_calls": 5,
            "max_concurrency": 1,
            "publication_dates": [date(2024, 1, 1), date(2024, 12, 31)],
            **options,
        }
    )


@pytest.fixture
def settings(tmp_path):
    return Settings(
        _env_file=None,
        researchos_data_dir=tmp_path / "private",
        llm_base_url="https://example.invalid",
        llm_api_key="mock-chat-token",
        llm_model="test-fixture",
        openalex_api_key="",
        enable_long_term_memory=True,
    )


class Transport:
    def __init__(self, *, supplement=("unseen exception",), fail_first=False, metadata_first=False):
        self.supplement = supplement
        self.fail_first = fail_first
        self.metadata_first = metadata_first
        self.roles = []
        self.searches = []
        self.reviews = []

    def handle(self, req):
        if req.method == "GET":
            assert req.url.host == "api.openalex.org"
            assert "authorization" not in req.headers
            assert (
                req.url.params["filter"]
                == "from_publication_date:2024-01-01,to_publication_date:2024-12-31"
            )
            # A single bounded page has two spare rows for duplicates or dates.
            assert req.url.params["per_page"] == "5"
            self.searches.append(req.url.params["search"])
            n = len(self.searches)
            if self.fail_first and n == 1:
                return httpx.Response(503)
            source = {
                "id": f"https://openalex.org/W9990{n}",
                "display_name": f"Fixture paper {n}",
                "publication_date": "2024-01-01",
            }
            if n != 2 and (not self.metadata_first or n > 3):
                source["abstract_inverted_index"] = {"Evidence": [0], str(n): [1]}
            return httpx.Response(200, json={"results": [source]})

        assert req.url.host == "example.invalid"
        system, user = json.loads(req.content)["messages"]
        role = system["content"].split("的 ")[1].split("。")[0]
        self.roles.append(role)
        data = json.loads(user["content"])
        if role == "planner":
            assert data["optional_search_hints"] == []
            value = {"searches": OUTLINE}
        elif role == "critic":
            self.reviews.append(data)
            first = len(self.reviews) == 1
            value = {
                "task_id": "topic",
                "verdict": "supported",
                "support_ids": [item["evidence_id"] for item in data["evidence"]],
                "summary": "Synthetic assessment",
                "stop_recommendation": not first,
                "gap": gap(self.supplement) if first else None,
            }
        elif role == "writer":
            evidence = data["evidence"][0]
            value = {
                "summary_claims": [
                    {
                        "claim_id": "sample",
                        "text": evidence["text"],
                        "kind": "fact",
                        "evidence_ids": [evidence["evidence_id"]],
                    }
                ]
            }
        else:
            assert role == "verify"
            value = {"items": [{"claim_id": "sample", "verdict": "supported", "reason": "mock"}]}
        return httpx.Response(
            200,
            json={
                "choices": [{"finish_reason": "stop", "message": {"content": json.dumps(value)}}],
                "usage": {"prompt_tokens": 4, "completion_tokens": 8},
            },
        )


def read(run, name):
    return json.loads((run.directory / f"{name}.json").read_bytes())


def test_topic_scope_and_budget_survive_a_fresh_draft(settings, tmp_path):
    from researchos.api.views import run_view, select

    trace = Transport()
    original = topic(report_language="en", require_approval=True)
    with httpx.Client(transport=httpx.MockTransport(trace.handle)) as client:
        run = run_online(original, settings, tmp_path, client, paper_source="search_arxiv")
    stored = select(run.directory, "SELECT value FROM state WHERE key='preferred_source'")
    assert json.loads(stored[0][0]) == "search_openalex"
    view = run_view(run.directory, False)
    assert view["topic_options"] == {
        "report_language": "en",
        "max_tools": 4,
        "max_rounds": 2,
        "max_model_calls": 5,
        "require_approval": True,
    }
    assert list(view["paper_sources"]) == ["search_openalex"]
    assert view["publication_dates"] == original.publication_dates


def test_topic_search_budget_approval_and_durable_coverage(settings, tmp_path):
    trace = Transport()
    with httpx.Client(transport=httpx.MockTransport(trace.handle)) as client:
        waiting = run_online(topic(require_approval=True), settings, tmp_path, client)
        assert waiting.report is None
        assert trace.searches == ["memory agents", "recall architecture", "memory failures"]
        assert trace.roles == ["planner", "critic"]
        assert read(waiting, "manifest")["status"] == "awaiting_approval"
        changed = topic(require_approval=True, paper_sources=["search_arxiv"])
        with pytest.raises(ValueError, match="请求已变化"):
            resume_run(
                waiting.run_id,
                tmp_path,
                settings,
                decision="deny",
                client=client,
                authorized_topic=changed,
            )
        assert trace.roles == ["planner", "critic"]
        run = resume_run(waiting.run_id, tmp_path, settings, decision="approve", client=client)
    assert trace.searches[-1] == "unseen exception"
    assert trace.roles == ["planner", "critic", "critic", "writer", "verify"]
    assert trace.reviews[0]["remaining_tools"] == 1
    assert trace.reviews[1]["remaining_rounds"] == 0
    assert trace.reviews[0]["searches"][1]["source_count"] == 1
    assert not trace.reviews[0]["searches"][1]["evidence_ids"]
    assert run.report.status == "completed" and len(run.report.leads) == 1
    manifest = read(run, "manifest")
    assert manifest["tools"] == ["search_openalex"]
    assert manifest["prompt_version"] == manifest["topic_policy"] == TOPIC_POLICY
    initial, supplement = read(run, "plan_versions")
    assert [t["search_intent"] for t in initial["tasks"]] == [s["intent"] for s in OUTLINE]
    assert supplement["tasks"][0]["search_intent"] == "counterexample"
    lead = read(run, "task_results")["topic-original"]
    assert lead["source_ids"] == [run.report.leads[0].source_id] and not lead["evidence_ids"]
    registry = read_registry(run.directory)
    (work_id,) = registry.tasks["topic-original"].work_ids
    work = registry.works[work_id]
    assert work.source_ids == (run.report.leads[0].source_id,)
    assert not work.evidence_ids and not work.claim_ids
    usage = read(run, "usage")
    assert usage["external_tool_calls"] == 4 and usage["model_calls"] == 5
    assert not settings.researchos_data_dir.exists()


@pytest.mark.parametrize(
    ("options", "expected", "stop"),
    [
        ({"max_tools": 1}, 1, "tool_budget"),
        ({"max_model_calls": 4}, 3, "model_budget"),
        ({"max_rounds": 1}, 3, "round_limit"),
        ({}, 3, "no_new_strategy"),
    ],
)
def test_limits_and_equivalent_queries_stop_before_new_dispatch(
    settings, tmp_path, options, expected, stop
):
    trace = Transport(supplement=["agents", "MEMORY!"] if not options else ["unseen"])
    with httpx.Client(transport=httpx.MockTransport(trace.handle)) as client:
        run = run_online(topic(**options), settings, tmp_path, client)
    assert len(trace.searches) == expected
    assert trace.roles == ["planner", "critic", "writer", "verify"]
    assert run.report.stop_reason == stop and run.report.status == "partial"


def test_serial_retry_cannot_spend_other_intents_or_followup(settings, tmp_path):
    trace = Transport(fail_first=True)
    with httpx.Client(transport=httpx.MockTransport(trace.handle)) as client:
        run = run_online(topic(), settings, tmp_path, client)
    assert trace.searches == [
        "memory agents",
        "recall architecture",
        "memory failures",
        "unseen exception",
    ]
    assert read(run, "task_results")["topic-explore"]["status"] == "failed"


@pytest.mark.parametrize("empty", [False, True])
def test_no_candidates_stop_after_planning_and_archive_retrieval_outcomes(
    settings, tmp_path, empty
):
    trace = Transport()
    attempts = []

    def handle(req):
        if req.method == "POST":
            return trace.handle(req)
        attempts.append(req.url.params["search"])
        if empty:
            return httpx.Response(200, json={"results": []})
        if len(attempts) < 3:
            raise httpx.ReadTimeout("simulated timeout")
        return httpx.Response(429)

    with httpx.Client(transport=httpx.MockTransport(handle)) as client:
        run = run_online(topic(require_approval=True), settings, tmp_path, client)
    assert len(attempts) == 3 and trace.roles == ["planner"]
    assert run.report.status == run.report.stop_reason == "insufficient_evidence"
    assert not run.report.references and not run.report.leads and not run.report.summary_claims
    assert not read_registry(run.directory).works
    assert len(read(run, "plan_versions")) == 1
    results = read(run, "task_results").values()
    text = run.report.limitations[0].text
    if empty:
        assert all(row["status"] == "empty" for row in results)
        assert "没有符合条件" in text and "检索异常" not in text
    else:
        assert all(row["status"] == "failed" for row in results)
        assert {row["reason"] for row in results} == {"timeout", "http_429"}
        assert "timeout" in text and "http_429" in text
    usage = read(run, "usage")
    assert usage["model_calls"] == 1 and usage["external_tool_calls"] == 3
    assert usage["supplement_plans"] == 0
    for name in ("reviews", "semantic_reviews", "evidence"):
        assert not (run.directory / f"{name}.jsonl").read_bytes().strip()


def test_unconfirmed_topic_tool_is_not_repeated_or_misclassified_as_model(settings, tmp_path):
    trace = Transport()

    def interrupted(req):
        if req.method == "GET":
            raise RuntimeError("interrupted tool")
        return trace.handle(req)

    with httpx.Client(transport=httpx.MockTransport(interrupted)) as client:
        with pytest.raises(RuntimeError, match="interrupted tool"):
            run_online(topic(max_tools=1), settings, tmp_path, client)
        directory = next(tmp_path.glob("*/run.sqlite3")).parent
        run = resume_run(directory.name, tmp_path, settings, client=client)
    assert trace.roles == ["planner"]
    assert run.report.stop_reason == "insufficient_evidence"
    assert "检索请求结果未确认" in run.report.limitations[0].text
    assert read(run, "task_results")["topic-explore"]["reason"] == "unknown_operation"
    assert read(run, "usage")["unknown_operations"] == 1


@pytest.mark.parametrize(
    ("options", "reason"),
    [
        ({"max_tools": 1}, "tool_budget"),
        ({"max_rounds": 1}, "round_limit"),
        ({"max_model_calls": 4}, "model_budget"),
    ],
)
def test_no_paid_review_for_metadata_without_an_affordable_supplement(
    settings, tmp_path, options, reason
):
    trace = Transport(metadata_first=True)
    with httpx.Client(transport=httpx.MockTransport(trace.handle)) as client:
        run = run_online(topic(**options), settings, tmp_path, client)
    assert trace.roles == ["planner"]
    assert run.report.stop_reason == reason and run.report.status == "insufficient_evidence"
    assert len(run.report.leads) == len(trace.searches) and not run.report.references
    assert "题录" in run.report.limitations[0].text


@pytest.mark.parametrize("decision", ["approve", "deny"])
def test_metadata_review_survives_interruption_and_honors_approval(
    settings, tmp_path, monkeypatch, decision
):
    trace = Transport(metadata_first=True)
    review = Workflow.critic

    def interrupted(self, state):
        review(self, state)
        raise RuntimeError("interrupted after critic response")

    with httpx.Client(transport=httpx.MockTransport(trace.handle)) as client:
        with monkeypatch.context() as patch:
            patch.setattr(Workflow, "critic", interrupted)
            with pytest.raises(RuntimeError, match="interrupted after critic"):
                run_online(topic(require_approval=True), settings, tmp_path, client)
        directory = next(tmp_path.glob("*/run.sqlite3")).parent
        waiting = resume_run(directory.name, tmp_path, settings, client=client)
        assert waiting.report is None and trace.roles == ["planner", "critic"]
        run = resume_run(directory.name, tmp_path, settings, decision=decision, client=client)
    assert len(run.report.leads) == 3
    if decision == "approve":
        assert trace.searches[-1] == "unseen exception"
        assert run.report.status == "completed" and len(run.report.references) == 1
        assert trace.roles == ["planner", "critic", "critic", "writer", "verify"]
    else:
        assert run.report.stop_reason == "approval_denied" and not run.report.references
        assert len(trace.searches) == 3 and trace.roles == ["planner", "critic"]


def test_failed_supplement_keeps_metadata_and_existing_review_without_more_calls(
    settings, tmp_path
):
    trace = Transport(metadata_first=True)

    def handle(req):
        if req.method == "GET" and req.url.params["search"] == "unseen exception":
            return httpx.Response(429)
        return trace.handle(req)

    with httpx.Client(transport=httpx.MockTransport(handle)) as client:
        run = run_online(
            topic(max_rounds=3, max_tools=5, max_model_calls=6), settings, tmp_path, client
        )
    assert trace.roles == ["planner", "critic"]
    assert len(run.report.leads) == 3 and not run.report.references
    assert "http_429" in run.report.limitations[0].text
    assert read(run, "usage")["external_tool_calls"] == 4
    assert len(read_registry(run.directory).reviews) == 1


class FailedSupplement(Transport):
    """Keep first-round abstracts. Intercept only the follow-up query."""

    def __init__(self, failure="timeout", *, reviewed=True):
        super().__init__()
        self.failure = failure
        self.reviewed = reviewed
        self.attempts = 0
        self.writer_review = None

    def handle(self, req):
        if req.method == "GET" and req.url.params["search"] == "unseen exception":
            self.attempts += 1
            if self.failure == "unknown_operation":
                raise RuntimeError("interrupted paper request")
            if self.failure == "timeout":
                raise httpx.ReadTimeout("synthetic timeout")
            if self.failure == "empty":
                return httpx.Response(200, json={"results": []})
            return httpx.Response(404)
        response = super().handle(req)
        if req.method == "GET":
            return response
        body = response.json()
        message = body["choices"][0]["message"]
        answer = json.loads(message["content"])
        if self.roles[-1] == "planner":
            answer["type"] = "json_object"
        elif self.roles[-1] == "critic" and answer["gap"]:
            if self.reviewed:
                answer["counter_ids"] = [answer["support_ids"].pop()]
            else:
                answer["support_ids"] = []
        elif self.roles[-1] == "writer":
            self.writer_review = json.loads(json.loads(req.content)["messages"][1]["content"])[
                "review"
            ]
        message["content"] = json.dumps(answer)
        return httpx.Response(200, json=body)


@pytest.mark.parametrize("failure", ["timeout", "unknown_operation"])
def test_failed_supplement_reuses_real_review_after_approval_and_resume(
    settings, tmp_path, monkeypatch, failure
):
    trace = FailedSupplement(failure)
    critic = Workflow.critic

    def interrupted(self, state):
        result = critic(self, state)
        if result.get("topic_supplement_failure"):
            raise RuntimeError("interrupt after routing")
        return result

    with httpx.Client(transport=httpx.MockTransport(trace.handle)) as client:
        waiting = run_online(topic(require_approval=True), settings, tmp_path, client)
        assert waiting.report is None and trace.attempts == 0
        assert trace.roles == ["planner", "critic"]
        with monkeypatch.context() as patch:
            patch.setattr(Workflow, "critic", interrupted)
            with pytest.raises(RuntimeError, match="interrupt"):
                resume_run(waiting.run_id, tmp_path, settings, decision="approve", client=client)
        run = resume_run(waiting.run_id, tmp_path, settings, client=client)
    assert trace.attempts == 1
    assert trace.roles == ["planner", "critic", "writer", "verify"]
    assert run.report.status == "partial" and run.report.stop_reason == "tool_budget"
    assert run.report.references and failure in run.report.limitations[-1].text
    assert "未解决" in run.report.limitations[-1].text
    assert read(run, "task_results")["supplement-1"]["reason"] == failure
    assert read(run, "usage")["unknown_operations"] == int(failure == "unknown_operation")
    (prior,) = read_registry(run.directory).reviews
    assert prior.verdict == "insufficient" and prior.gap and not prior.stop_recommendation
    assert prior.support_ids and prior.counter_ids
    assert prior.summary == "Synthetic assessment"
    assert trace.writer_review["support_ids"] == list(prior.support_ids)
    assert trace.writer_review["counter_ids"] == list(prior.counter_ids)
    assert trace.writer_review["gap"] == prior.gap.model_dump(mode="json")
    assert trace.writer_review["stop_recommendation"] is True
    assert prior.summary in trace.writer_review["summary"]
    assert failure in trace.writer_review["summary"]
    events = [json.loads(v) for v in (run.directory / "events.jsonl").read_bytes().splitlines()]
    (skip,) = [e["details"] for e in events if e["details"].get("review_skipped")]
    assert skip["gap_id"] == prior.gap.gap_id and skip["error_codes"] == [failure]
    assert skip["reused_review_round"] == 1


@pytest.mark.parametrize(("failure", "reviewed"), [("empty", True), ("timeout", False)])
def test_confirmed_empty_or_unassessed_abstracts_still_need_review(
    settings, tmp_path, failure, reviewed
):
    trace = FailedSupplement(failure, reviewed=reviewed)
    with httpx.Client(transport=httpx.MockTransport(trace.handle)) as client:
        run = run_online(topic(), settings, tmp_path, client)
    assert len(trace.reviews) == 2
    assert len(read_registry(run.directory).reviews) == 2
    assert not run.report.limitations


def test_failed_supplement_stops_without_filling_spare_rounds(settings, tmp_path):
    trace = FailedSupplement("http_404")
    with httpx.Client(transport=httpx.MockTransport(trace.handle)) as client:
        run = run_online(
            topic(max_tools=6, max_rounds=3, max_model_calls=6, report_language="en"),
            settings,
            tmp_path,
            client,
        )
    assert trace.roles == ["planner", "critic", "writer", "verify"]
    assert run.report.stop_reason == "no_new_strategy" and run.report.status == "partial"
    assert "http_404" in run.report.limitations[-1].text
    assert "gap remains open" in run.report.limitations[-1].text
    assert trace.attempts == 1


@pytest.mark.parametrize("confirmed", [False, True])
def test_existing_critic_operation_takes_precedence_over_skipping_after_restart(
    settings, tmp_path, monkeypatch, confirmed
):
    trace = FailedSupplement()
    critic = Workflow.critic

    def interrupted(self, state):
        result = critic(self, state)
        if len(state["plans"]) > 1:
            raise RuntimeError("interrupt after critic response")
        return result

    def handle(req):
        reply = trace.handle(req)
        if req.method == "POST" and trace.roles[-1] == "critic" and len(trace.reviews) > 1:
            if not confirmed:
                raise RuntimeError("interrupt before critic receipt")
            data = reply.json()
            message = data["choices"][0]["message"]
            answer = json.loads(message["content"])
            answer.update(verdict="insufficient", summary="A persisted second review.")
            message["content"] = json.dumps(answer)
            return httpx.Response(200, json=data)
        return reply

    with httpx.Client(transport=httpx.MockTransport(handle)) as client:
        with monkeypatch.context() as patch:
            # Seed the critical restart window with an operation already on disk.
            patch.setattr(Workflow, "topic_failed_supplement", lambda *_: None)
            patch.setattr(Workflow, "critic", interrupted)
            with pytest.raises(RuntimeError, match="interrupt"):
                run_online(topic(), settings, tmp_path, client)
        directory = next(tmp_path.glob("*/run.sqlite3")).parent
        run = resume_run(directory.name, tmp_path, settings, client=client)
    assert len(trace.reviews) == 2 and trace.attempts == 1
    assert b"reused_review_round" not in (directory / "events.jsonl").read_bytes()
    if confirmed:
        assert trace.writer_review["summary"] == "A persisted second review."
        assert len(read_registry(run.directory).reviews) == 2
    else:
        assert run.report.stop_reason == "critic_unconfirmed"
        assert trace.roles == ["planner", "critic", "critic"]
        assert read(run, "usage")["unknown_operations"] == 1


def test_year_filter_excludes_out_of_scope_provider_hits(settings, tmp_path):
    trace = Transport()

    def mismatched_provider(req):
        result = trace.handle(req)
        if req.method == "GET" and len(trace.searches) == 1:
            data = result.json()
            data["results"][0]["publication_date"] = "2023-12-31"
            return httpx.Response(200, json=data)
        return result

    request = topic(publication_dates=None, publication_years=(2024, 2024))
    with httpx.Client(transport=httpx.MockTransport(mismatched_provider)) as client:
        run = run_online(request, settings, tmp_path, client)
    assert not read(run, "task_results")["topic-explore"].get("source_ids")
    assert trace.reviews[0]["searches"][0]["source_count"] == 0
    assert trace.reviews[0]["searches"][2]["source_count"] == 1


def test_topic_citation_order_prevents_fallback_to_arxiv_even_on_empty_hits(settings, tmp_path):
    trace = Transport()

    def ordered(req):
        result = trace.handle(req)
        if req.method == "GET":
            assert req.url.params["sort"] == "cited_by_count:desc"
            if len(trace.searches) == 1:
                return httpx.Response(200, json={"results": []})
        return result

    request = topic(
        paper_sources=["search_arxiv", "search_openalex"],
        paper_sort="citations",
        max_tools=8,
        require_approval=True,
    )
    with httpx.Client(transport=httpx.MockTransport(ordered)) as client:
        waiting = run_online(request, settings, tmp_path, client, paper_source="search_arxiv")
        run = resume_run(waiting.run_id, tmp_path, settings, decision="approve", client=client)
    assert trace.searches == [
        "memory agents",
        "recall architecture",
        "memory failures",
        "unseen exception",
    ]
    assert read(run, "request")["paper_sources"] == ["search_openalex"]
    assert read(run, "manifest")["tools"] == ["search_openalex"]
    assert all(
        task["allowed_tools"] == ["search_openalex"]
        for plan in read(run, "plan_versions")
        for task in plan["tasks"]
    )
    assert read(run, "task_results")["topic-explore"]["status"] == "empty"


def test_only_explicit_live_reports_can_enable_topic_search(tmp_path):
    for case in (
        {"mode": "offline"},
        {"mode": "papers"},
        {"output": "literature"},
        {"library_ids": ["a" * 32]},
        {"paper_study": {"identifiers": ["1706.03762"]}},
        {"strategy": "B1"},
        {"retrieval": "rerank"},
        {"paper_sort": "citations", "paper_sources": ["search_arxiv"]},
        {"topic_study": "true"},
    ):
        with pytest.raises(ValidationError):
            topic(**case)
    with pytest.raises(ValueError, match="冻结语料"):
        execute(topic(), tmp_path, corpus=LocalCorpus([]))
    assert "topic_study" not in Request(question="legacy").model_dump()
    assert "search_intent" not in json.dumps(LivePlan.model_json_schema())
    assert "source_ids" not in TaskResult(task_id="legacy", status="empty").model_dump()


def test_topic_model_cannot_expand_scope_or_duplicate_its_searches():
    for items in (
        OUTLINE[1:],
        [OUTLINE[0], OUTLINE[1] | {"intent": "explore"}],
        [OUTLINE[0], OUTLINE[1] | {"query": "agents MEMORY"}],
        [OUTLINE[0] | {"allowed_tools": ["search_local"]}],
        [OUTLINE[0] | {"query": "."}],
    ):
        with pytest.raises(ValidationError):
            TopicPlan(searches=items)
    with pytest.raises(ValidationError):
        TopicReview(
            task_id="topic",
            summary="blocked",
            verdict="insufficient",
            stop_recommendation=False,
            gap=gap(["other"]) | {"evidence_type": "download"},
        )
