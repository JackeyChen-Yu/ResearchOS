"""A valid response with untrustworthy accounting must not be sent again."""

import json
from contextlib import closing

import httpx
import pytest
from test_phase2_live import output, settings

from researchos.contracts import Contract
from researchos.evaluation.judge import judge_packet
from researchos.evaluation.scoring import PacketClaim, PacketEvidence, ReviewPacket
from researchos.persistence.run import RunStore
from researchos.providers.chat import ChatClient, ModelError
from researchos.storage import Trace


class Reply(Contract):
    answer: str


def response(value, usage):
    envelope = output(value).json()
    envelope["usage"] = usage
    return httpx.Response(200, json=envelope)


@pytest.mark.parametrize(
    "raw",
    [
        None,
        {},
        [],
        {"total_tokens": 30},
        {"prompt_tokens": 20},
        {"completion_tokens": 10},
        {"prompt_tokens": -1, "completion_tokens": 10},
        {"prompt_tokens": True, "completion_tokens": 10},
        {"prompt_tokens": 20, "completion_tokens": "10"},
        {"prompt_tokens": 20, "completion_tokens": 10.0},
        {"prompt_tokens": 20, "completion_tokens": None},
        {"prompt_tokens": 20, "completion_tokens": 10, "total_tokens": 31},
        {"prompt_tokens": 0, "completion_tokens": 1, "total_tokens": True},
        {"prompt_tokens": 20, "completion_tokens": 10, "total_tokens": None},
        {"prompt_tokens": 2**63 - 1, "completion_tokens": 1},
    ],
)
def test_unknown_usage_preserves_answer_and_reservation_across_restart(tmp_path, raw):
    calls = []

    def respond(request):
        calls.append(json.loads(request.content))
        return response({"answer": "ok"}, raw)

    events = tmp_path / "events.jsonl"
    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        for trial in range(2):
            with closing(RunStore(tmp_path / "run.sqlite3")) as store:
                trace = Trace("test", events, store)
                chat = ChatClient(
                    client,
                    "https://unit.invalid",
                    "model",
                    "unit-key",
                    3,
                    trace,
                    trace.deadline,
                    max_estimated_tokens=4500,
                )
                assert chat.structured("verify", "check", {}, Reply).answer == "ok"
                assert chat.calls == chat.usage_unavailable == (1 if trial == 0 else 0)
                (sent,) = calls
                size = len(json.dumps(sent, sort_keys=True, ensure_ascii=False).encode())
                usage = store.usage()
                assert usage["model_calls_without_usage"] == usage["model_calls"] == 1
                assert usage["input_tokens"] is usage["output_tokens"] is None
                assert usage["token_budget_accounted"] == size + sent["max_tokens"]
                assert usage["unknown_operations"] == 0
                with pytest.raises(ModelError, match="token_budget"):
                    chat.structured("verify", "different", {}, Reply)
    assert len(calls) == 1
    assert json.loads(events.read_bytes())["usage"] == {"model_calls": 1}


@pytest.mark.parametrize(
    "raw",
    [
        {"prompt_tokens": 0, "completion_tokens": 0},
        {"prompt_tokens": 20, "completion_tokens": 0, "total_tokens": 20},
        {
            "prompt_tokens": 20,
            "completion_tokens": 10,
            "total_tokens": 30,
            "prompt_cache_hit_tokens": 8,
            "prompt_cache_miss_tokens": 12,
            "prompt_tokens_details": {"cached_tokens": 8},
            "completion_tokens_details": {"reasoning_tokens": 5},
        },
    ],
)
def test_explicit_counts_include_cache_and_reasoning_only_once(tmp_path, raw):
    def respond(request):
        return response({"answer": "ok"}, raw)

    with (
        httpx.Client(transport=httpx.MockTransport(respond)) as client,
        closing(RunStore(tmp_path / "run.sqlite3")) as store,
    ):
        trace = Trace("test", tmp_path / "events.jsonl", store)
        chat = ChatClient(
            client, "https://unit.invalid", "model", "unit-key", 3, trace, trace.deadline
        )
        assert chat.structured("verify", "check", {}, Reply).answer == "ok"
        usage = store.usage()
        assert chat.usage_unavailable == usage["model_calls_without_usage"] == 0
        assert usage["input_tokens"] == chat.tokens_in == raw["prompt_tokens"]
        assert usage["output_tokens"] == chat.tokens_out == raw["completion_tokens"]
        assert usage["token_budget_accounted"] == chat.tokens_in + chat.tokens_out
        assert json.loads(trace.path.read_bytes())["usage"] == {
            "model_calls": 1,
            "input_tokens": chat.tokens_in,
            "output_tokens": chat.tokens_out,
        }


def test_judge_keeps_verdict_without_claiming_missing_token_counts(tmp_path):
    packet = ReviewPacket(
        review_id="blind",
        question="Test?",
        claims=(PacketClaim(claim_id="x", kind="fact", text="Test", evidence_ids=("a",)),),
        evidence=(PacketEvidence(evidence_id="a", title="Source", scope="unit", text="Test"),),
    )
    path = tmp_path / "judge.jsonl"

    def respond(request):
        verdict = {"claim_id": "x", "evidence_id": "a", "verdict": "supported"}
        return response({"pairs": [verdict]}, {"total_tokens": 10})

    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        result = judge_packet(packet, settings(), client, path)
    assert result.model_calls == result.supported == result.judged == 1
    assert json.loads(path.read_bytes())["usage"] == {"model_calls": 1}
