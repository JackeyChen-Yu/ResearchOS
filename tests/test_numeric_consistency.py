"""Synthetic claim text, no archived evaluation data or model calls."""

import pytest

from researchos.contracts import Claim, Report, ReportDraft, Section
from researchos.evidence.numeric_consistency import numeric_conflicts

SCOPE = "Example-24 在 Corpus-X 验证集上"
TABLE = SCOPE + "的单裁剪/10-crop 错误率为：top-1 17.20%/15%，top-5 6%/4.1%。"
SWAP = SCOPE + "单裁剪的 top-1/top-5 错误率为 15%/4.1%，其 10-crop 结果为 17.2%/6%。"
PARALLEL = (
    "两份报告显示，Other-7 在 Corpus-X 验证集 10-crop 测试的 top-1/top-5 错误率为 31%/11%；"
    "Example-24 的 10-crop 结果为 17.2%/6%，其单裁剪结果为 15%/4.10%。随后报告另有说明。"
)


def claim(name, text, refs=("table",), kind="fact"):
    return Claim(claim_id=name, text=text, kind=kind, evidence_ids=refs)


def test_cross_model_sentence_matches_only_its_second_model_once_in_report_order():
    draft = ReportDraft(
        summary_claims=(claim("summary", PARALLEL, ("other", "table", "same"), "inference"),),
        sections=(
            Section(
                title="Results",
                claims=(
                    claim("body", "论文附表报告，" + TABLE, ("same", "table")),
                    claim("different-model", TABLE.replace("Example-24", "Other-7")),
                    claim("another", SWAP),
                ),
            ),
        ),
    )
    report = Report(
        **draft.model_dump(),
        question="Test",
        title="Test",
        status="completed",
        stop_reason="evidence_sufficient",
    )
    for document in (draft, report):
        snapshot = document.model_dump_json()
        assert numeric_conflicts(document) == (("summary", "body"), ("body", "another"))
        assert document.model_dump_json() == snapshot


def test_both_layouts_and_reversed_header_order_use_the_same_metric_bindings():
    reversed_header = TABLE.replace("单裁剪/10-crop", "10-crop/single-crop")
    usual_rows = (
        SCOPE + "10-crop 测试下的 top-1/top-5 错误率为 15％/4.10％；"
        "单裁剪 top-1/top-5 错误率为 17.2％/6％。"
    )
    items = [TABLE, usual_rows, reversed_header, SWAP.replace("-", "‑")]
    draft = ReportDraft(summary_claims=tuple(claim(str(i), row) for i, row in enumerate(items)))
    assert numeric_conflicts(draft) == (("0", "2"), ("0", "3"), ("1", "2"), ("1", "3"))


@pytest.mark.parametrize(
    "other",
    [
        SWAP.replace("Example-24", "Example-25"),
        SWAP.replace("Corpus-X", "Corpus-Y"),
        SWAP.replace("验证集", "测试集"),
        SWAP.replace("验证集", "训练集"),
        SWAP.replace("错误率", "准确率"),
        SWAP.replace("top-5", "top-3"),
        SWAP.replace("top-1/top-5", "top-5/top-1"),
        SWAP.replace("10-crop", "5-crop"),
        SWAP.replace("10-crop", "1-crop"),
        SWAP.replace("单裁剪", "10-crop"),
        SWAP.replace("17.2%", "17.3%"),
        SWAP.replace("6%", "4.1%"),
        SWAP.replace("6%", "106%"),
        SWAP.replace("15%", "15"),
        SWAP.replace("在 Corpus-X 验证集上", "的"),
        SWAP.replace("其", "Other-7 的"),
        SWAP.replace("其 10-crop 结果", "其 10-crop top-1/top-5 准确率"),
        PARALLEL.replace("；", "。"),
        PARALLEL.replace("错误率", "准确率"),
        "假设，" + SWAP,
        "训练预算 15，批次 4.1，参数量 17.2，延迟 6。",
    ],
)
def test_no_guess_when_context_protocol_or_any_of_the_four_values_differ(other):
    draft = ReportDraft(summary_claims=(claim("first", TABLE), claim("second", other)))
    assert numeric_conflicts(draft) == ()


def test_shared_evidence_and_two_distinct_factual_or_inferential_claims_required():
    draft = ReportDraft(
        summary_claims=(
            claim("a", TABLE),
            claim("a", SWAP),
            claim("other", SWAP, ("other-passage",)),
            claim("no-evidence", SWAP, ()),
            claim("plan", SWAP, kind="proposal"),
        ),
        limitations=(claim("limit", SWAP, kind="limitation"),),
    )
    assert numeric_conflicts(draft) == ()
    assert numeric_conflicts(ReportDraft()) == ()
