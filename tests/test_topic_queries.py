"""Public-topic query policy. Network calls are disabled, including model access."""

import json

import httpx
import pytest
import test_topic_plan as synthetic
from pydantic import ValidationError

from researchos.config import Settings
from researchos.providers.topic import TOPIC_POLICY, TopicGap, TopicPlan, topic_query
from researchos.service import resume_run, run_online


@pytest.fixture
def settings(tmp_path):
    return Settings(
        _env_file=None,
        researchos_data_dir=tmp_path / "private",
        llm_base_url="https://example.invalid",
        llm_api_key="mock-chat-token",
        llm_model="test-fixture",
        openalex_api_key="",
    )


@pytest.mark.parametrize(
    ("query", "expected"),
    [
        (
            "retrieval augmented generation factual errors hallucination mitigation "
            "survey 2020 2024",
            "retrieval augmented generation factual errors",
        ),
        (
            "RAG Self-RAG CRAG retrieval augmented generation factual correctness original paper",
            "rag self crag factual correctness",
        ),
        (
            "retrieval augmented generation failure negative results noisy "
            "hallucination limitations",
            "retrieval augmented generation failure negative",
        ),
        ("Long-Term memory from 2020-01-01 to 2024-12-31", "long term memory"),
        ("ResNet-50 WMT2014 between 2020 and 2024", "resnet 50 wmt2014"),
        ("WMT-2014 translation 2020 至 2024", "wmt 2014 translation"),
        ("Self-RAG submittedDate:[202001010000 TO 202412312359]", "self rag"),
        ("LLM from_publication_date:2020-01-01,to_publication_date:2024-12-31", "llm"),
        ("COVID-19 3D segmentation 2020–2024", "covid 19 3d segmentation"),
        ("BERT bert", "bert"),
    ],
)
def test_plan_and_gap_apply_the_same_and_query_limit(query, expected):
    actual = topic_query(query)
    assert " ".join(actual.terms) == expected
    assert actual.match == "all" and actual.limit == 3
    gap = TopicGap.model_validate(synthetic.gap([query]))
    assert gap.suggested_query == actual


@pytest.mark.parametrize("query", ["2020–2024", "between 2020 and 2024", "!", "x" * 501])
def test_invalid_query_never_becomes_a_catalog_call(query):
    with pytest.raises(ValueError):
        topic_query(query)


@pytest.mark.parametrize("extra", ["2020 2024", "survey"])
def test_planner_compares_effective_queries_after_cleaning_and_trimming(extra):
    first = "retrieval augmented generation factual errors"
    with pytest.raises(ValidationError, match="不能重复"):
        TopicPlan(
            searches=[
                synthetic.query("explore", first),
                synthetic.query("original", f"{first} {extra}"),
            ]
        )


def test_graph_stores_exact_catalog_terms_and_skips_equivalent_supplement(
    monkeypatch, settings, tmp_path
):
    # The synthetic catalog checks the separate date filter on every GET.
    monkeypatch.setattr(
        synthetic,
        "OUTLINE",
        [
            synthetic.query("explore", "Memory Agents 2020–2024"),
            synthetic.query("original", "Recall Architecture"),
            synthetic.query("counterexample", "memory failures"),
        ],
    )
    trace = synthetic.Transport(supplement=["AGENTS", "MEMORY!", "2024"])
    with httpx.Client(transport=httpx.MockTransport(trace.handle)) as client:
        run = run_online(synthetic.topic(), settings, tmp_path, client)
    (initial,) = synthetic.read(run, "plan_versions")
    assert [" ".join(task["query"]["terms"]) for task in initial["tasks"]] == trace.searches
    assert trace.searches == ["memory agents", "recall architecture", "memory failures"]
    assert run.report.stop_reason == "no_new_strategy"
    assert synthetic.read(run, "manifest")["topic_policy"] == TOPIC_POLICY


@pytest.mark.parametrize("waiting", [False, True])
@pytest.mark.parametrize("prior", [f"topic-search-v{i}" for i in range(1, 8)])
def test_prior_archives_readable_but_cannot_switch_policy(settings, tmp_path, waiting, prior):
    trace = synthetic.Transport()
    with httpx.Client(transport=httpx.MockTransport(trace.handle)) as client:
        run = run_online(synthetic.topic(require_approval=waiting), settings, tmp_path, client)
        manifest = synthetic.read(run, "manifest")
        manifest["prompt_version"] = manifest["topic_policy"] = prior
        path = run.directory / "manifest.json"
        path.write_text(json.dumps(manifest), encoding="utf-8")
        before = trace.roles.copy(), trace.searches.copy(), path.read_bytes()
        if waiting:
            assert run.report is None
            with pytest.raises(ValueError, match="策略已改变"):
                resume_run(run.run_id, tmp_path, settings, decision="approve", client=client)
        else:
            previous = resume_run(run.run_id, tmp_path, settings, client=client)
            assert previous.report == run.report and run.report is not None
        assert before == (trace.roles, trace.searches, path.read_bytes())


def test_only_the_planners_display_note_and_literal_format_echo_are_discarded():
    valid = {"searches": synthetic.OUTLINE}
    noted = TopicPlan.model_validate(valid | {"note": "Do not pass this on to a worker."})
    assert noted == TopicPlan.model_validate(valid)
    assert noted == TopicPlan.model_validate(valid | {"type": "json_object"})
    assert noted == TopicPlan.model_validate(valid | {"type": "object"})
    assert set(TopicPlan.model_json_schema()["properties"]) == {"searches"}
    for extra in (
        {"note": {"tool": "search_arxiv"}},
        {"note": "", "sources": []},
        {"type": "json_object", "allowed_tools": []},
        {"type": "object", "properties": {}},
        {"type": "object", "required": ["searches"]},
        {"type": "object", "response_format": {}},
        {"type": " object"},
        {"type": "OBJECT"},
        {"type": ["object"]},
        {"type": "array"},
        {"type": "json_object "},
        {"type": "JSON_OBJECT"},
        {"type": "json_schema"},
        {"type": {"type": "json_object"}},
        {"type": None},
    ):
        with pytest.raises(ValidationError):
            TopicPlan.model_validate(valid | extra)
    for extra in ({"note": "x"}, {"type": "json_object"}, {"type": "object"}):
        with pytest.raises(ValidationError):
            TopicPlan.model_validate({"searches": [synthetic.OUTLINE[0] | extra]})
    with pytest.raises(ValidationError):
        TopicPlan.model_validate({"type": "json_object", "searches": []})
    with pytest.raises(ValidationError):
        TopicPlan.model_validate({"type": "object", "properties": valid})


@pytest.mark.parametrize("marker", ["json_object", "object"])
def test_planner_format_echo_does_not_consume_a_repair_or_modify_the_tasks(
    settings, tmp_path, marker
):
    trace = synthetic.Transport()

    def respond(req):
        reply = trace.handle(req)
        if req.method != "POST" or trace.roles[-1] != "planner":
            return reply
        prompt = json.loads(req.content)["messages"][0]["content"]
        assert "顶层只能有 searches" in prompt and "不要回显 JSON Schema" in prompt
        body = reply.json()
        message = body["choices"][0]["message"]
        message["content"] = json.dumps({"type": marker, **json.loads(message["content"])})
        return httpx.Response(200, json=body)

    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        run = run_online(synthetic.topic(), settings, tmp_path, client)
    assert trace.roles.count("planner") == 1
    assert run.report.status == "completed"
    initial = synthetic.read(run, "plan_versions")[0]
    assert [task["query"]["terms"] for task in initial["tasks"]] == [
        list(topic_query(item["query"]).terms) for item in synthetic.OUTLINE
    ]
    assert b"model_output_rejected" not in (run.directory / "events.jsonl").read_bytes()


QUESTION = "请查找具体方法的原作与反例。"
PREFIX = "agent memory retrieval"


class OriginalTrial(synthetic.Transport):
    """The critic repeats a completed query under another intent and in another order."""

    def __init__(self, third="agent noisy feedback", *, stop=False):
        super().__init__(supplement=["LIMITATIONS!", "memory", "AGENT", "retrieval", "2024"])
        self.outline = [
            synthetic.query("explore", PREFIX + " limitations"),
            synthetic.query("counterexample", third),
            synthetic.query("original", PREFIX + " design"),
        ]
        self.stop = stop

    def handle(self, req):
        response = super().handle(req)
        if req.method == "GET":
            return response
        body = response.json()
        message = body["choices"][0]["message"]
        answer = json.loads(message["content"])
        if self.roles[-1] == "planner":
            answer.update(searches=self.outline, note="Only catalog abstracts.")
        elif self.roles[-1] == "critic" and answer["gap"]:
            answer["stop_recommendation"] = self.stop
            answer["gap"]["evidence_type"] = "original"
            answer["suggested_query"] = {"terms": ["other"], "limit": 8}
        message["content"] = json.dumps(answer)
        return httpx.Response(200, json=body)


@pytest.mark.parametrize("decision", ["approve", "deny"])
def test_new_original_prefix_is_auditable_and_still_requires_approval(settings, tmp_path, decision):
    trace = OriginalTrial()
    request = synthetic.topic(
        question=QUESTION,
        require_approval=True,
        publication_dates=None,
        publication_years=(2024, 2024),
    )
    with httpx.Client(transport=httpx.MockTransport(trace.handle)) as client:
        waiting = run_online(request, settings, tmp_path, client)
        assert waiting.report is None
        assert trace.roles == ["planner", "critic"]
        assert trace.reviews[0]["used_queries"] == trace.searches
        events = [
            json.loads(line)
            for line in (waiting.directory / "events.jsonl").read_bytes().splitlines()
        ]
        (first,) = [e["details"] for e in events if e["event_type"] == "evidence_reviewed"]
        expected = {"terms": PREFIX.split(), "match": "all", "limit": 3}
        assert first["gap"]["suggested_query"] == first["suggested_query"] == expected
        before = trace.searches.copy()
        assert PREFIX not in before
        run = resume_run(waiting.run_id, tmp_path, settings, decision=decision, client=client)
    (change,) = [e["details"] for e in events if e["event_type"] == "topic_query_refined"]
    assert change["effective"] == PREFIX.split()
    assert set(change["proposed"]) == set(before[0].split())
    assert trace.roles.count("planner") == 1
    if decision == "approve":
        assert trace.searches == [*before, PREFIX]
        assert trace.reviews[-1]["used_queries"] == trace.searches
        supplement = synthetic.read(run, "plan_versions")[-1]["tasks"][0]
        assert supplement["search_intent"] == "original"
        assert supplement["query"] == expected
        assert supplement["allowed_tools"] == ["search_openalex"]
    else:
        assert trace.searches == before
        assert run.report.stop_reason == "approval_denied"


@pytest.mark.parametrize(
    ("options", "trial"),
    [
        ({"question": "Find examples."}, {}),
        ({"question": "不要查找原作。"}, {}),
        ({"max_tools": 3}, {}),
        ({"max_rounds": 1}, {}),
        ({"max_model_calls": 4}, {}),
        ({}, {"stop": True}),
        ({}, {"third": PREFIX}),
    ],
)
def test_no_automatic_expansion_without_scope_novelty_and_budget(
    settings, tmp_path, options, trial
):
    trace = OriginalTrial(**trial)
    request = synthetic.topic(**({"question": QUESTION, "require_approval": True} | options))
    with httpx.Client(transport=httpx.MockTransport(trace.handle)) as client:
        run = run_online(request, settings, tmp_path, client)
    assert run.report is not None
    assert trace.searches == trace.reviews[0]["used_queries"]
    assert b"topic_query_refined" not in (run.directory / "events.jsonl").read_bytes()
