import json
from pathlib import Path

import httpx

from researchos.contracts import ReportDraft, Request
from researchos.evidence.ledger import Ledger
from researchos.graph.workflow import Workflow
from researchos.persistence.run import RunStore
from researchos.providers.chat import ChatClient
from researchos.providers.papers import LiveAdapter
from researchos.storage import Trace
from researchos.tools.local import Fixture


def test_writer_output_reservation_uses_declared_limit(tmp_path: Path):
    store = RunStore(tmp_path / "run.sqlite3")

    def handler(request):
        posted = json.loads(request.content)
        assert posted["max_tokens"] == 3600
        held = store.usage()["token_budget_accounted"]
        assert isinstance(held, int) and held >= posted["max_tokens"]
        return httpx.Response(
            200,
            json={
                "choices": [{"finish_reason": "stop", "message": {"content": "{}"}}],
                "usage": {"prompt_tokens": 20, "completion_tokens": 100},
            },
        )

    try:
        with httpx.Client(transport=httpx.MockTransport(handler)) as http:
            chat = ChatClient(
                http,
                "https://api.deepseek.com",
                "deepseek-flash",
                "mock-writer-key",
                12,
                Trace("run", tmp_path / "events.jsonl", store),
                float("inf"),
            )
            chat.structured("writer", "写报告", {}, ReportDraft)
        assert store.usage()["token_budget_accounted"] == 120
    finally:
        store.close()


def test_truncated_draft_fallback_retains_verbatim_abstract_with_url(tmp_path: Path):
    def handler(request):
        return httpx.Response(
            200,
            json={
                "choices": [{"finish_reason": "length", "message": {"content": "{"}}],
            },
        )

    with httpx.Client(transport=httpx.MockTransport(handler)) as http:
        trace = Trace("run", tmp_path / "events.jsonl")
        chat = ChatClient(
            http,
            "https://api.deepseek.com",
            "deepseek-flash",
            "mock-writer-key",
            12,
            trace,
            float("inf"),
        )
        ledger = Ledger()
        evidence_id = ledger.register(
            "local",
            Fixture(
                id="synthetic",
                title="合成资料",
                text="系统通过环境反馈改进任务。附录 https://example.org",
                tags=("synthetic",),
            ),
        )
        workflow = Workflow(None, LiveAdapter(chat, ledger.sources), ledger, trace)
        from researchos.contracts import Review

        state = {
            "request": Request(question="反馈如何使用？", mode="live"),
            "evidence_ids": (evidence_id,),
            "plans": (),
            "reviews": (
                Review(
                    task_id="local",
                    verdict="insufficient",
                    stop_recommendation=True,
                    summary="缺少比较证据",
                ),
            ),
        }
        draft = workflow.writer(state)
        assert draft["writer_error"] == "incomplete_output"
        assert workflow.verify({**state, **draft})["invalid"] == {}
        report = workflow.publish({**state, **draft, "invalid": {}, "stop_reason": "tool_budget"})
        assert report["report"].references[0].evidence.evidence_id == evidence_id
        assert "https://example.org" in report["report"].references[0].evidence.exact_span
