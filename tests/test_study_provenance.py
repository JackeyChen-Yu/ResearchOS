"""Checks for original-source attribution, not semantic or numeric grading."""

from datetime import UTC, datetime

import pytest

from researchos.contracts import Claim, Evidence, Locator, Source
from researchos.evidence.study_provenance import attribution_gaps

PAIR = "AlphaNet 表 9 的准确率为 74.80%，BetaNet 表 2 为 63.1%，相差 11.7 个百分点。"
TABLE = "Method Model Params Top-1\nAlphaNet (ours) X-19 8 74.8\nBetaNet X-19 8 63.1"
OTHER = "BetaNet trained for 450 epochs with weight decay 0.0005."
MESSAGE = "BetaNet 的数值仅见于另一篇的对照结果。请引用该方法原论文的结果行或正文。"


def source(key, title):
    return Source(
        source_id=key,
        library_id=key * 32,
        source_type="paper",
        title=title,
        canonical_url=None,
        content_hash=key * 64,
        retrieved_at=datetime(2025, 5, 5, tzinfo=UTC),
    )


def span(key, owner, text):
    return Evidence(
        evidence_id=key,
        source_id=owner,
        snapshot_id="page-" + key,
        task_id="first",
        scope="full_text",
        exact_span=text,
        locator=Locator(page=1, start=0, end=len(text)),
    )


def check(
    text=PAIR,
    a=TABLE,
    b=OTHER,
    *,
    names=("AlphaNet: A new method", "BetaNet: A second model"),
    refs=("left", "right"),
    extra=(),
    kind="inference",
    shared=False,
):
    sources = {"a": source("a", names[0]), "b": source("b", names[1])}
    if shared:
        sources["b"] = sources["b"].model_copy(update={"library_id": sources["a"].library_id})
    evidence = {
        item.evidence_id: item for item in (span("left", "a", a), span("right", "b", b), *extra)
    }
    claim = Claim(claim_id="c", kind=kind, text=text, evidence_ids=refs)
    return attribution_gaps(iter([claim]), evidence, sources)


@pytest.mark.parametrize(
    "text",
    [
        PAIR,
        "BetaNet obtained 63.10% while AlphaNet reached 74.8%.",
        "AlphaNet 与 BetaNet 的准确率分别为 74.8% 和 63.1%。",
        "BetaNet and AlphaNet scored 63.1% and 74.8%, respectively.",
        "Top-1 accuracy for AlphaNet was 74.8 vs. BetaNet at 63.1",
        "AlphaNet 得分 74.8，BetaNet 得分 63.1。",
        "AlphaNet 得分 74.8%；BetaNet 得分 63.1%。",
        "AlphaNet 得分 74.8% 与 BetaNet 得分 63.1% 相差 11.7 个百分点；BetaNet 训练 450 轮。",
    ],
)
def test_both_named_rows_appear_in_only_one_of_the_cited_papers(text):
    assert check(text) == {"c": MESSAGE}
    assert check(text, refs=("right", "left")) == {"c": MESSAGE}


def test_attribution_follows_the_owning_publication_in_either_direction():
    a = "AlphaNet was trained on unlabelled images."
    b = "BetaNet (ours) 63.1\nAlphaNet 74.8"
    assert check(a=a, b=b) == {"c": MESSAGE.replace("BetaNet", "AlphaNet")}
    assert check(a=TABLE, b="AlphaNet 74.8\nBetaNet 63.1") == {}


def test_detect_an_explicit_self_label_and_two_stem_acronym_instead_of_list_order():
    names = ("Learning new features", "Beta Networks for Evaluation")
    assert check(names=names) == {"c": MESSAGE}
    assert check(names=names, a=TABLE.replace("(ours)", "")) == {}
    assert check(names=("Learning new features", "Another training method")) == {}


def test_chinese_titles_and_full_width_percentages():
    assert check(
        "星图准确率为７４．８％，雾塔准确率为６３．１％。",
        a="星图 74.8\n雾塔 63.1",
        b="雾塔 训练设置",
        names=("星图：模型", "雾塔：模型"),
    ) == {"c": MESSAGE.replace("BetaNet", "雾塔")}


def test_zero_and_fractional_reporting():
    text = "AlphaNet reported .75% while BetaNet reported 0.00%."
    assert check(text, a="AlphaNet 0.750\nBetaNet 0") == {"c": MESSAGE}
    assert check(text, a="AlphaNet .75%\nBetaNet 0", b="BetaNet scored 0%.") == {}
    assert check(b="BetaNet achieves accuracy .631") == {}
    assert check("AlphaNet F1 .748 vs BetaNet F1 .631", a="AlphaNet .748\nBetaNet 0.631") == {
        "c": MESSAGE
    }


def test_evidence_must_be_cited_here_and_is_grouped_across_pages():
    result = span("result", "b", "64 / 63.10 / 58")
    assert check(extra=(result,)) == {"c": MESSAGE}
    assert check(extra=(result,), refs=("right", "left", "result")) == {}
    # If the referenced source itself is unknown the regular ledger gate handles it.
    assert check(refs=("left", "right", "missing")) == {}
    assert check(extra=(span("other", "d", "BetaNet 63.1"),), refs=("left", "right", "other")) == {}


@pytest.mark.parametrize(
    "text",
    [
        "AlphaNet led BetaNet by 11.7%.",
        "AlphaNet has a 74.8% score and beats BetaNet by 63.1%.",
        "AlphaNet 与 BetaNet 相差 11.7 个百分点，数值为 74.8% 和 63.1%。",
        "AlphaNet 74.8% 的结果与 BetaNet 相差 63.1 个百分点。",
        "AlphaNet 2023 vs BetaNet 2022.",
        "AlphaNet has 74.8M parameters and BetaNet has 63.1M.",
        "AlphaNet 74.8% and BetaNet 74.8%.",
        "AlphaNet and BetaNet reached 74.8% and 63.1%.",
        "AlphaNet 和 BetaNet 分别为 63.1%、74.8%。",
        "AlphaNet 74.8% versus BetaNet 63.1% and 59.0%.",
        "According to a follow-up, AlphaNet 74.8% versus BetaNet 63.1%.",
        "AlphaNet publishes 74.8%. The improvement is 63.1%.",
        "In 2023, AlphaNet used 74.8 million parameters vs BetaNet with 63.1 million.",
    ],
)
def test_do_not_treat_ambiguous_derived_or_unlabelled_numbers_as_two_paper_results(text):
    assert not check(text)


def test_conservative_scope_and_value_boundaries():
    for kind in ("fact", "limitation", "proposal"):
        assert not check(kind=kind)
    assert not check(shared=True)
    assert not check(refs=("left",))
    assert not check(names=("AlphaNet and BetaNet", "BetaNet"))
    assert not check(a="AlphaNet 74.8\nOther baseline 63.1")
    assert not check(a="AlphaNet 74.8\nBetaNet 63.12")
    assert not check(a="AlphaNet 74.8\nSuperBetaNet 63.1")
    assert not check(a="AlphaNet 74.8\nBetaNet-X 63.1")
    assert not check(a="AlphaNet 74.8\nBetaNet 63.1M parameters")
    assert not check(a="AlphaNet 74.8\nBetaNet 63.1 million parameters")
    assert not check(a="BetaNet 63.9 AlphaNet 74.8 63.1")
    assert not check(a="AlphaNet 74.8\nBetaNet uses SGD. An unrelated result: 63.1")
    assert not check(a="AlphaNet 74.8\nBetaNet 63.1 percentage points higher")
    assert not check(a="AlphaNet 74.8\nBetaNet improved by 63.1%")
    assert not check(a="AlphaNet 74.8\nBetaNet 63.1", b="BetaNet 63.1")


@pytest.mark.parametrize(
    "first,second",
    [
        ({"arxiv_id": "2111.00001v1"}, {"arxiv_id": "2111.00001v2"}),
        ({"doi": "10.1234/fixture"}, {"doi": "10.1234/FIXTURE"}),
        ({"work_id": "same-work"}, {"work_id": "same-work"}),
    ],
)
def test_versions_of_the_same_work_are_not_two_distinct_papers(first, second):
    sources = {
        "a": source("a", "AlphaNet").model_copy(update=first),
        "b": source("b", "BetaNet").model_copy(update=second),
    }
    evidence = {"x": span("x", "a", TABLE), "y": span("y", "b", OTHER)}
    item = Claim(claim_id="compare", kind="inference", text=PAIR, evidence_ids=("x", "y"))
    assert attribution_gaps([item], evidence, sources) == {}
