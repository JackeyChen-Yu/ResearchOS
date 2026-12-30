"""An original table's headers, row and caption can occur in adjacent native windows."""

import pytest
from test_evidence_focus import A, B, corpus
from test_procedure_focus import piece

from researchos.contracts import SearchArgs, Task, TaskResult
from researchos.tools.method_context import retain_direct_comparison, retain_results
from researchos.tools.pdf_index import focus_procedures
from researchos.tools.procedure import study_query_limit
from researchos.tools.result_rows import (
    asks_control,
    direct_result_context,
    named_pair,
    named_result,
    ranked_rows,
    requested_captions,
    result_choices,
    target_result,
)
from researchos.tools.table_targets import Window

TERMS = ("Vision-32", "TestSet", "Top-1 accuracy", "Table 7")
GOAL = "提取 Vision-32 在 TestSet 上的 Top-1 准确率对照结果"
HEADER = "Backbone FLOPs Top-1 Top-5"
NUMBERS = "Vision-32 40.6 3.3 73.13(2.4) 90.02"
GROUP = "Vision-32\nOriginal 2.4 69.13 90.44\nNew method 2.4 71.25 91.35"
MORE = "Other 1.2 66.7 88.45"
CAPTION = "Table 7. Top-1 and Top-5 accuracy on TestSet."
ROW = "\n".join((HEADER, NUMBERS, MORE))
END = MORE + "\n" + CAPTION
FULL = ROW + "\n" + CAPTION
OFFSET = ROW.index(MORE)
NOISE = "Vision-32 TestSet Top-1 accuracy Table 7 mentions these conditions."
QUERY = SearchArgs(terms=TERMS, match="any", limit=8)
OPEN_GOAL = "比较 Vision-32 的 Top-1 准确率结果"
DIRECT = "Top-1 err. Top-5 err. GFLOPs\nVision-32 [17] 24.2 5.6 8.7"


def window(key, text, at=0, owner=A, page=3, structured=False):
    return Window(key, owner, text, "", structured, set(), page, at)


def test_only_an_explicit_model_and_metric_can_activate_result_search():
    assert target_result(GOAL, TERMS).datasets == ("TestSet",)
    assert target_result(GOAL.replace("Top-1", "top 1"), TERMS)
    assert not target_result(GOAL.replace("32", "320"), TERMS)
    assert not target_result(GOAL.replace("Top-1", "Top-10"), TERMS)
    assert not target_result(GOAL + " Top-5", (*TERMS, "Top-5"))
    assert not target_result(GOAL + " Vision-20", (*TERMS, "Vision-20"))
    assert not target_result("方法", TERMS)
    assert study_query_limit(GOAL, TERMS, enabled=True, context=32_000) == 8
    assert study_query_limit(GOAL, TERMS, enabled=True, context=31_999) == 5


def test_named_table_requires_matching_number_and_not_every_method_is_a_dataset():
    goal = "Table 7 的 FastNet、NewNet 在 Vision-32 的 Top-1 对比结果"
    terms = (*TERMS, "FastNet", "NewNet")
    assert target_result(goal, terms).datasets == ()
    assert not named_result(goal.replace("7", "70"), terms)
    assert named_result(goal, terms)
    rows = [("body", A, ROW), ("cap", A, END)]
    offsets = {"body": (4, 0), "cap": (4, OFFSET)}
    assert named_pair(goal, terms, rows, offsets) == ("body", "cap")
    assert not named_pair(goal, terms, rows, {"body": (4, 0), "cap": (5, OFFSET)})
    assert not named_pair(goal, terms, [*rows, ("copy", B, FULL)], {**offsets, "copy": (4, 0)})


def test_narrow_followup_keeps_three_leaders_or_abstains_on_ambiguous_scope():
    goal = GOAL + " Table 7"
    query = QUERY.model_copy(update={"limit": 5})
    # Each fixture page is independent, so a self-contained table can move
    # while a split across two pages cannot.
    idx = corpus([NOISE] * 7 + [FULL])
    order = list(range(8))
    updated = focus_procedures(order, idx.passages, goal, query)
    assert updated[:3] == order[:3] and sorted(updated) == order and 7 in updated[:5]
    separate = corpus([NOISE] * 6 + [ROW, END])
    assert focus_procedures(order, separate.passages, goal, query) == order
    assert focus_procedures(order, idx.passages, GOAL, query) == order


def test_same_source_exact_overlap_preserves_two_original_keys():
    refs = [window("r", ROW), window("t", END, OFFSET)]
    assert result_choices(GOAL, TERMS, refs) == (("r",), ("t",))
    spans = [(v.key, v.owner, v.text) for v in refs]
    assert requested_captions(TERMS, ("t",), spans) == ("t",)
    assert requested_captions(("Table 17",), ("t",), spans) == ()
    assert result_choices(GOAL, TERMS, [window("whole", FULL)]) == (("whole",), ())
    assert result_choices(GOAL, TERMS, [window("group", FULL.replace(NUMBERS, GROUP))]) == (
        ("group",),
        (),
    )
    assert result_choices(GOAL, TERMS, [*refs, window("also", END, OFFSET)]) == ((), ())


@pytest.mark.parametrize(
    "caption",
    [
        window("t", END, OFFSET + 1),
        window("t", END, OFFSET, owner=B),
        window("t", END, OFFSET, page=4),
        window("t", END, OFFSET, structured=True),
        window("t", END.replace("88.45", "88.46"), OFFSET),
        window("t", END.replace("TestSet", "AnotherSet"), OFFSET),
        window("t", END.replace("accuracy", "speed"), OFFSET),
        window("t", END + "\nTable 8: error", OFFSET),
    ],
)
def test_reject_ambiguous_or_unrelated_captions(caption):
    assert result_choices(GOAL, TERMS, [window("r", ROW), caption]) == ((), ())


@pytest.mark.parametrize(
    "text",
    [
        FULL.replace("Top-5", "FLOPs"),
        FULL.replace("Vision-32", "Vision-320"),
        FULL.replace(NUMBERS, "Vision-32 was 73.13 while the result was 90.02"),
        FULL.replace(NUMBERS, "Vision-32\nVision-72\nOriginal 20.1 33.0"),
        FULL.replace(NUMBERS, "Vision-32\nAnother section"),
        FULL.replace(HEADER, "Accuracy"),
        FULL.replace(CAPTION, ""),
    ],
)
def test_ordinary_mentions_and_partial_headers_do_not_stand_in_for_rows(text):
    assert result_choices(GOAL, TERMS, [window("x", text)]) == ((), ())


def test_a_control_requires_an_explicit_source_not_comparison_boilerplate():
    terms = ("fair comparison", "baseline")
    goal = "是否可将差距归因于该方法"
    assert asks_control(goal, terms) and not asks_control("模型定义", terms)
    refs = [
        ("a", A, "We use the results of our experiments in this table."),
        ("b", A, "We take the published results of the two controls from [18]."),
    ]
    assert ranked_rows(goal, terms, refs, {"a": (3, 0), "b": (3, 120)}) == ((), ("b",))
    assert ranked_rows(goal, ("paper",), refs, {"b": (3, 120)}) == ((), ())


def test_reuse_only_an_overlapping_caption_on_a_registered_result_page():
    t = Task(id="m", objective=GOAL, acceptance="model", library_ids=(A,), query=QUERY)
    result = TaskResult(task_id="m", status="completed", evidence_ids=("r",))
    rows = [piece("r", 0, ROW), piece("t", OFFSET, END)]
    assert retain_results(rows, [(t, result)], ("a",), 3) == ("a", "r", "t")
    assert retain_results(rows, [(t, result)], ("a",), 1) == ("a",)
    other = rows[1].model_copy(update={"snapshot_id": "other"})
    assert retain_results([rows[0], other], [(t, result)], ("a",), 3) == ("a",)
    assert retain_results(rows, [(t.model_copy(update={"library_ids": None}), result)], (), 3) == ()


def test_only_a_previously_covered_owner_can_use_another_spare_slot():
    index = corpus([NOISE] * 8, [NOISE, FULL])
    order = [0, 8, 1, 2, 3, 4, 5, 6, 7, 9]
    changed = focus_procedures(order, index.passages, GOAL, QUERY)
    assert changed[:5] == order[:5] and sorted(changed) == sorted(order)
    assert 9 in changed[:8]
    normal = list(range(10))
    assert focus_procedures(normal, index.passages, GOAL, QUERY) == normal
    assert (
        focus_procedures(order, index.passages, GOAL, QUERY.model_copy(update={"limit": 5}))
        == order
    )


@pytest.mark.parametrize(
    "text",
    [
        DIRECT.replace("err.", "ms"),
        DIRECT.replace("Top-1 err.", "Top-1 speed"),
        DIRECT.replace("24.2", "24.2 on another dataset"),
        DIRECT.replace("Top-1 err.", "Top-1 errorless"),
        DIRECT.replace("Top-5", "speed"),
        DIRECT.replace("Vision-32", "Vision-320"),
        DIRECT.replace("Vision-32", "Vision-32 variant"),
        DIRECT.replace("24.2 5.6 8.7", "24.2"),
        DIRECT.replace("Vision", "another experiment\nVision"),
        DIRECT + "\nTable 12: results",
        DIRECT + "\n" + DIRECT,
    ],
)
def test_header_only_context_rejects_ambiguous_rows(text):
    assert direct_result_context(OPEN_GOAL, TERMS[:3], [("a", A, text)]) == ()


def test_direct_context_never_fills_in_unknown_table_or_dataset():
    spans = [("a", A, DIRECT)]
    assert direct_result_context(OPEN_GOAL, TERMS[:3], spans) == ("a",)
    assert not direct_result_context(OPEN_GOAL, TERMS, spans)
    assert not direct_result_context(GOAL, TERMS[:3], spans)
    assert not direct_result_context(OPEN_GOAL + " Table 5", TERMS[:3], spans)
    assert not direct_result_context(OPEN_GOAL, TERMS[:3], spans + [("b", A, DIRECT)])
    assert ranked_rows(OPEN_GOAL, TERMS[:3], spans, {"a": (5, 0)}) == ((), ())


def test_second_direct_row_requires_first_caption_same_task_other_source_and_capacity():
    query = QUERY.model_copy(update={"terms": TERMS[:3]})
    task = Task(id="m", objective=OPEN_GOAL, acceptance="model", library_ids=(A, B), query=query)
    result = TaskResult(task_id="m", status="completed", evidence_ids=("r", "d"))
    row = piece("d", 0, DIRECT, source_id="other", snapshot_id="s2")

    def check(item=row, anchor=FULL, scope=task, response=result, selected=("r",), cap=2):
        return retain_direct_comparison(
            [piece("r", 0, anchor), item], [(scope, response)], selected, cap
        )

    assert check() == ("r", "d")
    assert check(cap=1) == ("r",)
    assert check(selected=()) == ()
    assert check(anchor=ROW) == ("r",)
    assert check(scope=task.model_copy(update={"library_ids": (A,)})) == ("r",)
    assert check(item=row.model_copy(update={"source_id": "source"})) == ("r",)
    assert check(item=row.model_copy(update={"snapshot_id": "same"})) == ("r",)
    assert check(response=result.model_copy(update={"evidence_ids": ("d",)})) == ("r",)
    assert check(response=result.model_copy(update={"evidence_ids": ("r",)})) == ("r",)
