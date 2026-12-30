"""Contract-only tests for a local arithmetic review. No paid provider is contacted."""

import json

import httpx
import pytest
from test_paper_study import ALPHA, add_alpha, study
from test_pdf_research import model_contract
from test_phase2_live import output, settings

from researchos.evidence.percent_claims import PERCENT_GAP, percent_mismatch
from researchos.persistence.library import Library
from researchos.service import execute

CONFLICT = "换算为准确率 68.21%，与 Beta 的 69.44% 一致，说明两组数值同源。"


@pytest.mark.parametrize(
    "text",
    [
        CONFLICT,
        "准确率 ５６．２１％ 与 Alpha-35 的 53.21% 完全相同。",
        "17% 与 21% 相等。",
        "The estimate 65.20% is equal to 70.13%.",
        "下降了 3.4 个百分点（23.2% − 19.8% = 1.0 个百分点）。",
        "28.20 - 23.41 = -4.79 pp",
        "12.5% - 11.2% = 4.3 percentage points",
    ],
)
def test_explicitly_incompatible_percentages(text):
    assert percent_mismatch(text)


@pytest.mark.parametrize(
    "text",
    [
        "68.21% 与 Beta 的 68.21% 一致",
        "68% 与 Beta 的 68.44% 一致",
        "68.21% 与 Beta 的 69.44% 大致一致",
        "68.21% 与 Beta 的 69.44% 并不一致",
        "约 68.21%，与 Beta 的 69.44% 一致",
        "68% 与 78% 一致性得分为 0.6。",
        "Top-1 为 68.21%，与另一个测试中的 69.44% 趋势一致。",
        "失败率 31.79%，换算为 68.21%，与表中 68.21% 相同。",
        "差距 69.44% - 68.21% = 1.23 个百分点。",
        "11.2 - 12.5 = −1.3 pp",
        "74.2% − 60% = 14.3 个百分点。",
        "25.0% - 14.0% = 3.0%",  # no unit for an absolute change
        "2% - 1.5 = 9.0 pp",  # different scales
        "23% ± 0.2% 与 12% 没有显著差异。",
    ],
)
def test_abstain_when_units_or_precision_do_not_establish_a_contradiction(text):
    assert not percent_mismatch(text)


@pytest.mark.parametrize("fixed", [True, False])
def test_supported_claim_is_checked_after_both_drafts(tmp_path, fixed):
    config = settings().model_copy(update={"researchos_data_dir": tmp_path / "data"})
    add_alpha(Library(config.researchos_data_dir))
    roles = []
    original = model_contract(roles, assign_facts=True)
    replacement = "Only Alpha" if fixed else "依然是 44% 与 30% 一致。"
    submitted = []

    def respond(request):
        body = json.loads(json.loads(request.content)["messages"][1]["content"])
        if "issues" in body:
            roles.append("writer")
            (issue,) = body["issues"]
            assert issue["claim_id"] == "claim" and issue["reason"] == PERCENT_GAP
            return output({"edits": [{"claim_id": "claim", "text": replacement}]})
        reply = original(request)
        if roles[-1] == "writer":
            data = json.loads(reply.json()["choices"][0]["message"]["content"])
            data["summary_claims"][0]["text"] = CONFLICT
            return output(data)
        if roles[-1] == "verify":
            submitted.append(body["claims"][0])
        return reply

    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        run = execute(
            study(ALPHA, procedure_focus=True, max_model_calls=6),
            tmp_path,
            settings=config,
            client=client,
        )
    assert roles == ["planner", "critic", "writer", "verify", "writer", "verify"]
    assert submitted[0]["text"] == CONFLICT
    assert submitted[1] == {**submitted[0], "text": replacement}
    texts = {c.claim_id: c.text for c in run.report.summary_claims}
    assert texts.get("claim") == (replacement if fixed else None)
    assert texts["f0"] == "Alpha feedback"
    assert run.report.status == ("completed" if fixed else "partial")
