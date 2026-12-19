import json
from collections import Counter

import httpx
import pytest

from researchos.cli import main
from researchos.config import Settings
from researchos.contracts import Request
from researchos.providers.chat import ChatClient, ModelError
from researchos.service import run_online
from researchos.storage import Trace

LEFT_WORK = {
    "id": "https://openalex.org/W99911",
    "display_name": "Fictitious left evidence",
    "abstract_inverted_index": {"Method": [0], "A": [1], "improved": [2], "outcomes.": [3]},
}
RIGHT_FEED = b"""<feed xmlns="http://www.w3.org/2005/Atom">
    <entry>
      <id>https://arxiv.org/abs/9912.99992v1</id>
      <title>Fictitious right evidence</title>
      <summary>Method A reduced outcomes in a different setup.</summary>
    </entry>
</feed>"""


def output(value=None, *, call=None):
    message = {
        "role": "assistant",
        "content": json.dumps(value) if value is not None else None,
        "reasoning_content": "mock-private-reasoning",
    }
    if call:
        message["tool_calls"] = [
            {
                "id": "mock-call",
                "type": "function",
                "function": {"name": call, "arguments": '{"query":"method A outcome","limit":2}'},
            }
        ]
    return httpx.Response(
        200,
        json={
            "choices": [{"finish_reason": "tool_calls" if call else "stop", "message": message}],
            "usage": {"prompt_tokens": 20, "completion_tokens": 10, "prompt_cache_hit_tokens": 2},
        },
    )


def planned_task(identifier, tool, dependencies=()):
    return {
        "id": identifier,
        "objective": f"find {identifier} evidence",
        "acceptance": "an abstract",
        "depends_on": dependencies,
        "allowed_tools": [tool],
        "query": {"terms": [identifier, "method"]},
    }


def settings():
    return Settings(
        _env_file=None,
        llm_base_url="https://api.deepseek.com",
        llm_model="deepseek-flash",
        llm_api_key="mock-deepseek",
        openalex_api_key="mock-openalex",
    )


def test_live_http_native_tool_calls_structured_repair_conflict_and_semantic_review(tmp_path):
    calls = Counter()
    fixture_by_id = {}

    def handler(request):
        destination = request.url.host
        calls[destination] += 1
        if destination == "api.openalex.org":
            assert request.url.path == "/works"
            assert request.url.params["api_key"] == "mock-openalex"
            assert "authorization" not in request.headers
            return httpx.Response(200, json={"results": [LEFT_WORK]})
        if destination == "export.arxiv.org":
            assert "authorization" not in request.headers
            return httpx.Response(200, content=RIGHT_FEED)
        assert destination == "api.deepseek.com"
        assert request.url.path == "/chat/completions"
        assert request.headers["authorization"] == "Bearer mock-deepseek"
        payload = json.loads(request.content)
        assert payload["model"] == "deepseek-flash"
        assert payload["thinking"] == {"type": "disabled"}
        system, user = payload["messages"]
        role = system["content"].split("的 ")[1].split("。")[0]
        data = json.loads(user["content"])
        calls[role] += 1
        if role != "researcher":
            assert payload["response_format"] == {"type": "json_object"}
        if role == "planner":
            if calls[role] == 1:
                return output(
                    {
                        "version": 1,
                        "tasks": [
                            planned_task("left", "search_openalex", ["left"]),
                        ],
                    }
                )
            assert "validation_feedback" in data
            return output(
                {
                    "version": 1,
                    "tasks": [
                        planned_task("left", "search_openalex"),
                        planned_task("right", "search_arxiv"),
                    ],
                }
            )
        if role == "researcher":
            (tool,) = [item["function"]["name"] for item in payload["tools"]]
            if tool == "search_openalex":
                calls["left_choice"] += 1
                if calls["left_choice"] == 1:
                    return output(call="search_web")
            return output(call=tool)
        if role == "critic":
            fixture_by_id.update({item["text"]: item["evidence_id"] for item in data["evidence"]})
            left = fixture_by_id["Method A improved outcomes."]
            right = fixture_by_id["Method A reduced outcomes in a different setup."]
            return output(
                {
                    "task_id": "comparison",
                    "verdict": "conflict",
                    "stop_recommendation": True,
                    "support_ids": [left],
                    "counter_ids": [right],
                    "summary": "两份合成摘要方向相反且实验条件不同。",
                }
            )
        if role == "writer":
            note = data["review"]
            left, right = note["support_ids"][0], note["counter_ids"][0]
            if calls[role] == 2:
                assert any(
                    "伪造" in error or "无法定位" in error for error in data["validation_feedback"]
                )
                assert any("contradicted" in error for error in data["validation_feedback"])
            return output(
                {
                    "summary_claims": [
                        {
                            "claim_id": "left",
                            "text": "第一份材料观察到改善。",
                            "kind": "fact",
                            "evidence_ids": [left],
                        },
                        {
                            "claim_id": "right",
                            "text": "第二份材料观察到下降。",
                            "kind": "fact",
                            "evidence_ids": [right],
                        },
                        {
                            "claim_id": "invalid-id",
                            "text": "伪造的来源。",
                            "kind": "fact",
                            "evidence_ids": ["fake-id"],
                        },
                        {
                            "claim_id": "semantic-failure",
                            "text": "第一份材料观察到下降。",
                            "kind": "fact",
                            "evidence_ids": [left],
                        },
                    ],
                    "limitations": [
                        {
                            "claim_id": "conflict",
                            "text": "两份材料方向相反，适用条件可能不同。",
                            "kind": "limitation",
                            "evidence_ids": [left, right],
                        },
                        {
                            "claim_id": "misclassified",
                            "text": "材料证明该方法在所有设置中更好。",
                            "kind": "limitation",
                        },
                    ],
                }
            )
        assert role == "verify"
        assert "invalid-id" not in [item["claim_id"] for item in data["claims"]]
        return output(
            {
                "items": [
                    {
                        "claim_id": item["claim_id"],
                        "verdict": (
                            "contradicted"
                            if item["claim_id"] in {"semantic-failure", "misclassified"}
                            else "supported"
                        ),
                        "reason": "模拟独立复核",
                    }
                    for item in data["claims"]
                ]
            }
        )

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        run = run_online(
            Request(question="What are both sides of the reported outcome?", mode="live"),
            settings(),
            tmp_path,
            client,
        )
    assert calls["planner"] == calls["writer"] == calls["verify"] == 2
    assert calls["left_choice"] == 2
    assert calls["api.openalex.org"] == calls["export.arxiv.org"] == 1
    assert run.report.mode == "live" and run.report.status == "partial"
    assert [claim.claim_id for claim in run.report.summary_claims] == ["left", "right"]
    assert run.report.dropped_claims == 3
    assert len(run.report.references) == 2
    assert len(run.report.limitations[0].evidence_ids) == 2
    usage = json.loads((run.directory / "usage.json").read_text())
    assert usage["model_calls"] == calls["api.deepseek.com"]
    assert usage["input_tokens"] == usage["model_calls"] * 20
    assert usage["external_tool_calls"] == 2 and usage["cost"] is None
    for artifact in run.directory.iterdir():
        content = artifact.read_bytes()
        assert b"mock-deepseek" not in content
        assert b"mock-openalex" not in content
        assert b"mock-private-reasoning" not in content
    assert "contradicted" in (run.directory / "semantic_reviews.jsonl").read_text()


def test_compatible_json_action_and_status_error(tmp_path):
    trace = Trace("mock-id", tmp_path / "events.jsonl")

    def handler(request):
        message = json.loads(request.content)
        assert "tools" not in message and "thinking" not in message
        assert message["response_format"] == {"type": "json_object"}
        if request.headers["authorization"] == "Bearer valid-test-token":
            return output({"tool": "search_arxiv", "args": {"query": "method"}})
        return httpx.Response(401, json={"error": request.headers["authorization"]})

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        chat = ChatClient(
            client,
            "http://localhost:1234/v1",
            "local",
            "valid-test-token",
            8,
            trace,
            float("inf"),
        )
        assert chat.action({"task": "test"}, ("search_arxiv",), "t1").tool == "search_arxiv"
        unauthenticated = ChatClient(
            client,
            "http://localhost:1234/v1",
            "local",
            "invalid-test-token",
            8,
            trace,
            float("inf"),
        )
        with pytest.raises(ModelError, match="http_401") as error:
            unauthenticated.action({"task": "test"}, ("search_arxiv",), "t1")
        assert "invalid-test-token" not in str(error.value)
    assert "test-token" not in (tmp_path / "events.jsonl").read_text()


def test_cli_preview_exposes_limits_without_requests_or_credentials(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("LLM_BASE_URL", "https://api.deepseek.com")
    monkeypatch.setenv("LLM_MODEL", "deepseek-flash")
    monkeypatch.setenv("LLM_API_KEY", "mock-cli-do-not-display")
    result = main(
        [
            "run",
            "--mode",
            "live",
            "--question",
            "test",
            "--dry-run",
            "--max-models",
            "8",
            "--max-tools",
            "3",
        ]
    )
    printed = capsys.readouterr().out
    data = json.loads(printed)
    assert result == 0 and not (tmp_path / "runs").exists()
    assert data["max_external_requests"] == 3 and data["max_model_requests"] == 8
    assert "api.deepseek.com" in data["destinations"]
    assert "mock-cli-do-not-display" not in printed


def test_s02_live_critic_adds_gap_and_retains_previous_evidence(tmp_path):
    decisions = []
    search_terms = []

    def handler(request):
        if request.url.host == "api.openalex.org":
            terms = request.url.params["search"]
            search_terms.append(terms)
            if "controlled" not in terms:
                return httpx.Response(200, json={"results": [LEFT_WORK]})
            return httpx.Response(
                200,
                json={
                    "results": [
                        {
                            "id": "https://openalex.org/W99912",
                            "display_name": "Fictitious matched study",
                            "abstract_inverted_index": {
                                "Same": [0],
                                "model": [1],
                                "and": [2],
                                "budget.": [3],
                            },
                        }
                    ]
                },
            )
        payload = json.loads(request.content)
        system, user = payload["messages"]
        role = system["content"].split("的 ")[1].split("。")[0]
        data = json.loads(user["content"])
        if role == "planner":
            return output({"version": 1, "tasks": [planned_task("left", "search_openalex")]})
        if role == "researcher":
            query = " ".join(data["task"]["query"]["terms"])
            reply = output(call="search_openalex").json()
            reply["choices"][0]["message"]["tool_calls"][0]["function"]["arguments"] = json.dumps(
                {"query": query, "limit": 2}
            )
            return httpx.Response(200, json=reply)
        if role == "critic":
            keys = {row["evidence_id"] for row in data["evidence"]}
            decisions.append(keys)
            if len(keys) == 1:
                return output(
                    {
                        "task_id": "review",
                        "verdict": "insufficient",
                        "stop_recommendation": False,
                        "support_ids": list(keys),
                        "summary": "缺少同模型与相同预算",
                        "gap": {
                            "gap_id": "matched-budget",
                            "evidence_type": "controlled comparison",
                            "description": "查找同模型和相同工具预算下的实验",
                            "suggested_query": {"terms": ["controlled", "same", "model", "budget"]},
                            "acceptance": "原始文献摘要描述同模型与相同预算",
                        },
                    }
                )
            return output(
                {
                    "task_id": "review",
                    "verdict": "supported",
                    "stop_recommendation": True,
                    "support_ids": list(keys),
                    "summary": "已取得有预算条件的材料。",
                }
            )
        if role == "writer":
            return output(
                {
                    "summary_claims": [
                        {
                            "claim_id": "summary",
                            "text": "第二份材料明确说明同模型与相同预算。",
                            "kind": "fact",
                            "evidence_ids": data["review"]["support_ids"],
                        }
                    ],
                }
            )
        assert role == "verify"
        return output(
            {
                "items": [
                    {"claim_id": "summary", "verdict": "supported", "reason": "模拟复核通过"}
                ],
            }
        )

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        run = run_online(
            Request(question="Was the comparison controlled?", mode="live"),
            settings(),
            tmp_path,
            client,
        )
    assert run.report.status == "completed"
    assert len(decisions) == 2 and decisions[0] < decisions[1]
    assert search_terms == ["left method", "controlled same model budget"]
    plan = json.loads((run.directory / "plan_versions.json").read_text())
    assert plan[1]["gap_id"] == "matched-budget"
