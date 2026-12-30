"""Source-grounded column checks; numerical examples here are test fixtures only."""

import json

import httpx
import pytest
from test_adaptive_study import (
    ALPHA,
    fixed_draft,
    output,
    query,
    read_request,
    review,
    setup,
    supported,
)
from test_pdf_research import pdf

from researchos.contracts import Claim, Evidence, Locator
from researchos.evidence.paired_metrics import attach_metric_rows, metric_rows, swapped_claims
from researchos.persistence.library import Library
from researchos.service import execute

TABLE = """Model top-1 top-5
Sample-7 20.0 / 18.50 6.2 / 5
Sample-8 19 / 15 5 / 4
Table 8: The top-1 and top-5 error rates on the
Example validation set, with single-crop / 10-
crop testing.
Details of other methods."""
BAD = (
    "Sample-7 在 Example 验证集 10-crop 下 top-1 20%、top-5 6.20%，单裁剪下 top-1 18.5%、top-5 5%。"
)
OK = (
    "Sample-7 在 Example 验证集 10-crop 下 top-1 18.5%、top-5 5%，单裁剪下 top-1 20%、top-5 6.20%。"
)


def ref(text=TABLE, **changes):
    return Evidence(
        evidence_id="e1",
        snapshot_id="snapshot",
        source_id="source",
        exact_span=text,
        scope="full_text",
        task_id="task",
        locator=Locator(page=3, start=0, end=len(text)),
    ).model_copy(update=changes)


def check(text, refs=None):
    refs = [ref()] if refs is None else refs
    evidence = {item.evidence_id: item for item in refs}
    c = Claim(claim_id="s", kind="fact", text=text, evidence_ids=tuple(evidence))
    return swapped_claims([c], evidence)


def test_table_is_expanded_by_protocol_with_original_precision_and_bound_to_excerpt():
    data = [{"scope": "full_text", "text": TABLE}, {"scope": "abstract", "text": TABLE}]
    attach_metric_rows(data, "What are the results of SAMPLE-7?")
    assert data[0]["text"] == TABLE
    assert "paired_metrics" not in data[1]
    assert data[0]["paired_metrics"] == [
        {
            "table": "8",
            "dataset": "Example",
            "split": "validation",
            "model": "sample-7",
            "error_rates": {
                "1-crop": {"top-1": "20.0", "top-5": "6.2"},
                "10-crop": {"top-1": "18.50", "top-5": "5"},
            },
        }
    ]
    reverse = TABLE.replace("single-crop / 10-\ncrop", "5-crop / single-crop")
    assert metric_rows(reverse)[0].payload()["error_rates"]["5-crop"]["top-5"] == "6.2"
    assert check(OK.replace("10-crop", "5-crop"), [ref(reverse)])
    assert not check(BAD.replace("10-crop", "5-crop"), [ref(reverse)])


@pytest.mark.parametrize(
    "text",
    [
        TABLE.split("Table")[0],
        TABLE.split("\n", 1)[1],
        TABLE.replace("20.0", "101"),
        TABLE.replace("Sample-8", "SAMPLE-7"),
        TABLE.replace("top-1 top-5", "top-5 top-1"),
        TABLE.replace("single-crop", "ten-crop"),
        TABLE.replace(" / 18.50", ""),
        TABLE.replace("20.0", "20.0*"),
        TABLE.replace("error rates", "accuracy"),
        TABLE.replace("10-\ncrop", "multi-crop"),
    ],
)
def test_ambiguous_or_partial_table_has_no_effect(text):
    assert not metric_rows(text)
    assert not check(BAD, [ref(text)])


def test_detects_exact_inversions_inside_mixed_claims_only():
    assert check(BAD)
    assert check(BAD.replace("top-1 ", "top-1 错误率为").replace("top-5 ", "top-5 错误率为"))
    assert check(BAD + "两组数字不能用于推断因果。")
    assert check(
        "Example 10-crop 结果，Alpha-4 为 26%/8%，Sample-7 为 20%/6.2%；"
        "Sample-7 的单裁剪错误率为 18.5%/5%。"
    )
    assert check(
        "Example 表 8 中 Sample-7 的 top-1 为 20% / 18.5%，top-5 为 6.2% / 5%，即 "
        + BAD.split("验证集 ")[1]
    )
    assert not check(BAD, [ref(scope="abstract")])
    assert not check(BAD, [ref(), ref(TABLE.replace("Table 8", "Table 9"), evidence_id="e2")])
    assert not check(BAD, [])
    assert not check(BAD, [ref(TABLE.replace("Sample-7", "Another-7"))])


@pytest.mark.parametrize(
    "text",
    [
        OK,
        "误写为" + BAD,
        BAD.replace("验证集", "测试集"),
        BAD.replace("验证集", "训练集"),
        BAD.replace("Example", "Other"),
        BAD.replace("。", "？"),
        BAD.replace("。", "的说法与论文相反。"),
        BAD.replace("验证集", "与另一个模型比较，后者"),
        BAD.replace("Sample-7", "Sample-71"),
        BAD.replace("Sample-7", "XSample-7"),
        BAD.replace("20%", "20.1%"),
        BAD.replace("10-crop", "5-crop"),
        BAD.replace("单裁剪", "Other-9 单裁剪"),
        BAD.split("，")[0],
        BAD.replace("验证集", "验证集准确率"),
        BAD.replace("top-1", ""),
        "Sample-7 在验证集 top-1 为 20%/18.5%，top-5 为 6.2%/5%。",
    ],
)
def test_do_not_reject_unrelated_or_inconclusive_claims(text):
    assert not check(text)


@pytest.mark.parametrize(
    ("revision", "repair", "tight"),
    [(9, False, False), (10, False, False), (10, True, False), (10, True, True)],
)
def test_real_graph_uses_source_binding_before_preserving_or_repairing(
    tmp_path, revision, repair, tight, monkeypatch
):
    from researchos.providers.chat import ChatClient

    if tight:
        original_fits = ChatClient.fits

        def fits(client, role, instruction, context, schema):
            excerpts = context.get("evidence", context.get("cited_evidence", []))
            if "verified_claims" in context or any("paired_metrics" in row for row in excerpts):
                return False
            return original_fits(client, role, instruction, context, schema)

        monkeypatch.setattr(ChatClient, "fits", fits)
    config, original = setup(tmp_path, model_calls=6 if repair else 4)
    lib = Library(config.researchos_data_dir)
    paper = lib.find(arxiv_id=ALPHA)
    lib.remove_pdf(paper.id)
    lib.put_pdf(pdf("Alpha feedback.\n" + TABLE), paper_id=paper.id)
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
        evidence = body.get("evidence", body.get("cited_evidence"))
        item = next(row for row in evidence if row["title"] == "Alpha")
        assert ("paired_metrics" in item) == (revision == 10 and not tight)
        if role == "writer":
            if roles.count(role) == 1:
                answer = fixed_draft(body)
                answer["summary_claims"][0]["text"] = BAD
                return output(answer)
            assert "对调" in body["validation_feedback"][0]
            assert "alpha" not in body["existing_claim_ids"]
            assert ("verified_claims" in body) != tight
            assert all(row["text"] != BAD for row in body.get("verified_claims", []))
            return output(
                {
                    "claims": [
                        dict(
                            claim_id="correct",
                            kind="fact",
                            text=OK,
                            evidence_ids=[item["evidence_id"]],
                        )
                    ],
                    "assignments": {"correct": "result"},
                }
            )
        return output(supported(body))

    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        run = execute(request, tmp_path / "runs", settings=config, client=client)
    assert roles == ["planner", "critic", "writer", "verify"] + (
        ["writer", "verify"] if repair else []
    )
    events = [
        json.loads(line) for line in (run.directory / "events.jsonl").read_bytes().splitlines()
    ]
    details = next(e["details"] for e in events if e["event_type"] == "citations_checked")
    assert details.get("protocol_swap_count", 0) == int(revision == 10)
    texts = {c.text for c in run.report.iter_claims()}
    assert (BAD in texts) == (revision == 9)
    assert (OK in texts) == repair
    assert run.report.status == ("completed" if revision == 9 or repair else "partial")
