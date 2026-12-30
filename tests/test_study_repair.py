import pytest

from researchos.contracts import Claim, ComparisonTag, ReportDraft, Section
from researchos.providers.comparison import CitedText, Finding, FocusedComparison
from researchos.providers.study_repair import novel_additions


def _draft(
    text: str,
    *,
    prior: bool = False,
    refs: tuple[str, ...] = ("ref",),
    tag: ComparisonTag = "result",
) -> ReportDraft:
    key = "old" if prior else "new"
    claim = Claim(claim_id=key, text=text, kind="fact", evidence_ids=refs)
    return ReportDraft(summary_claims=(claim,), assignments={key: tag})


def test_repair_keeps_new_cells_and_does_not_mutate_prior() -> None:
    first = Finding(
        dimension="budget",
        text="模型在生成任务中使用 beam search，宽度为 12。",
        evidence_ids=("x",),
    )
    comparison = CitedText(text="A 优于 B，不能单独归因于结构。", evidence_ids=("x", "y"))
    prior = FocusedComparison(facts=(first,), comparison=(comparison,)).draft(
        amendment=False, english=False
    )
    new = Finding(dimension="result", text="模型在集 C 上的分数为 42。", evidence_ids=("x",))
    proposed = FocusedComparison(
        facts=(first.model_copy(update={"text": "模型在生成任务使用束搜索，宽度为 12。"}), new),
        comparison=(comparison.model_copy(update={"text": "A 优于 B, 不能单独归因于结构"}),),
    ).draft(amendment=True, english=False)
    before = prior.model_dump(), proposed.model_dump()
    result = novel_additions(prior, proposed)
    assert result.summary_claims == (proposed.summary_claims[-1],)
    assert result.assignments == {"new-fact-2": "result"}
    assert before == (prior.model_dump(), proposed.model_dump())


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ("模型在测试集的准确率为 14.25%。", "模型在测试集的准确度达到 14.25%。"),
        ("A uses a fixed batch size of 512.", "A uses a fixed batch size of 512"),
        ("模型在任务甲为 3、7、9（顺序为 P1/P2/P3）。", "模型在任务甲按 P1/P2/P3 为 3/7/9。"),
        ("参数 β 为 0.23。", "参数 beta 为 0.23。"),
        ("XYZ 的实验显示 XYZBASE 配置达到 13 分。", "XYZ 的实验显示 XYZ BASE 配置达到 13 分。"),
        (
            "实验的微调表显示，表 4 中甲组与乙组的权重 β 分别为 0.24 与 0.33。",
            "实验表 4 微调设置中甲组与乙组的权重，前者 beta 为 0.24，后者为 0.33。",
        ),
    ],
)
def test_equivalent_formatting_and_shorter_evidence(old: str, new: str) -> None:
    prior = _draft(old, prior=True, refs=("ref", "caption"))
    assert novel_additions(prior, _draft(new)) == ReportDraft()


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ("模型在测试集达到 42.35%。", "模型在测试集达到 42.36%。"),
        ("模型在测试集达到 42.35%。", "模型在验证集达到 42.35%。"),
        ("模型在测试集达到 42.35%。", "模型仅在测试集达到 42.35%。"),
        ("模型在测试集达到 42.35%。", "模型在测试集未达到 42.35%。"),
        ("模型在测试集达到 42.35%。", "模型在测试集达到 42.35 个百分点。"),
        ("模型的差异为 +3.14。", "模型的差异为 −3.14。"),
        ("模型在两个集合上分别为 13、74。", "模型在两个集合上分别为 74、13。"),
        ("模型的三列结果按 A/B/C 为 3/7/9。", "模型的三列结果按 B/A/C 为 3/7/9。"),
        ("模型 A 的最终分数为 37，模型 B 为 45。", "模型 A 的最终分数为 45。"),
        ("模型 A 的平均延时为 37 毫秒。", "模型 A 的平均延时为 37。"),
        ("模型 A 的平均延时为 37 ms。", "模型 A 的平均延时为 37 s。"),
        ("模型 A 的平均延时为 37 秒。", "模型 A 的平均延时为 37 毫秒。"),
        ("模型 A 的输出为 (p+q)*3。", "模型 A 的输出为 p+q*3。"),
        ("甲组达到 12，乙组在测试时达到 40。", "甲组在测试时达到 40。"),
        ("模型 A 在任务 B 的准确率约为 50%。", "模型 A 在任务 B 的准确率为 50%。"),
        ("模型 A 在任务 B 的准确率为 50%。", "模型 A 在任务 B 的准确率为 50%？"),
        ("X 使用 alpha，Y 使用 beta。", "X 使用 beta，Y 使用 alpha。"),
        ("模型 A 使用固定批量。", "模型 A 使用固定批量，并且在推理时开启缓存。"),
        ("A always outperforms B in all domains.", "A never outperforms B in all domains."),
        ("A is trained on corpus C.", "A is trained on corpus D."),
        ("A is trained on corpus C.", "A is trained on corpus C with dropout."),
    ],
)
def test_never_drop_conflicts_or_conditions(old: str, new: str) -> None:
    proposed = _draft(new)
    assert novel_additions(_draft(old, prior=True), proposed) is proposed


def test_no_merging_evidence_or_assignments_across_claims() -> None:
    text = "The system uses an encoder."
    prior = _draft(text, prior=True, tag="method")
    other = prior.summary_claims[0].model_copy(
        update={"claim_id": "another", "evidence_ids": ("b",)}
    )
    prior = prior.model_copy(
        update={
            "sections": (Section(title="more", claims=(other,)),),
            "assignments": {"old": "method", "another": "method"},
        }
    )
    for item in (
        _draft(text, refs=("ref", "b"), tag="method"),
        _draft(text, tag="budget"),
        _draft(text, refs=(), tag="method"),
        _draft(text, refs=("new",), tag="method"),
        _draft(text, prior=True, tag="method"),
    ):
        assert novel_additions(prior, item) is item


def test_unknown_claim_types_malformed_ids_and_non_writer_fields_stay_visible() -> None:
    prior = _draft("Repeated text", prior=True)
    proposal = _draft("Repeated text")
    claim = proposal.summary_claims[0]
    for kind in ["limitation", "inference", "proposal"]:
        changed = proposal.model_copy(
            update={"summary_claims": (claim.model_copy(update={"kind": kind}),)}
        )
        assert novel_additions(prior, changed) is changed
    invalid = proposal.model_copy(update={"summary_claims": (claim, claim)})
    assert novel_additions(prior, invalid) is invalid
    section = Section(title="Keep", claims=(claim.model_copy(update={"claim_id": "x"}),))
    mixed = proposal.model_copy(
        update={
            "sections": (section,),
            "assignments": {"new": "result", "x": "method", "orphan": "dataset"},
        }
    )
    assert novel_additions(prior, mixed) == ReportDraft(
        sections=(section,), assignments={"x": "method", "orphan": "dataset"}
    )
