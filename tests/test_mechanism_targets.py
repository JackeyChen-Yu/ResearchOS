"""Only real BM25 windows from the current task can be selected as companions."""

from dataclasses import replace

import pytest
from test_balanced_study import pages
from test_v16_selection import SCOPED

from researchos.contracts import SearchArgs, Task, TaskResult
from researchos.evidence.ledger import Ledger
from researchos.tools.mechanism_targets import mechanism_choices
from researchos.tools.pdf_index import PDFIndex, study_context_priorities
from researchos.tools.scoped_targets import scoped_choices
from researchos.tools.table_targets import Window

GOAL = "How is the tidal residual calculated?"
BRIDGE = "Tidal residual r = z + "
START = "We introduce a tidal correction. " + BRIDGE
BODY = BRIDGE + "b, where b denotes drift. We compute tidal residuals from these measurements."
TERMS = {"tidal", "residual"}
ACTIVE = {**SCOPED, "mechanism_targets": True}


def span(key, text, *, start=0, page=5, words=None, heading="Methods"):
    return Window(key, "a", text, heading, False, TERMS if words is None else words, page, start)


def split():
    return span("head", START), span("detail", BODY, start=len(START) - len(BRIDGE))


def test_complementary_math_follows_source_order_despite_distant_ranks():
    head, detail = split()
    noise = span("noise", "We compute tidal residuals for every buoy.", page=4)
    assert mechanism_choices(GOAL, [noise, detail, head]) == ["detail", "head"]
    assert mechanism_choices("潮汐残差如何确定？", [head, noise, detail]) == ["detail", "head"]
    assert mechanism_choices(GOAL, [detail]) == ["detail"]
    assert detail.text == BODY


@pytest.mark.parametrize(
    "change",
    [
        {"page": 9},
        {"owner": "foreign"},
        {"page": None},
        {"start": 1},
        {"text": START[:-1] + "x"},
        {"structured": True},
        {"matched": set()},
        {"section": "Related work"},
    ],
)
def test_no_other_page_document_or_invalid_overlap_is_joined(change):
    head, detail = split()
    assert mechanism_choices(GOAL, [replace(head, **change), detail]) == ["detail"]


def test_operation_after_equation_is_a_supplement_not_a_second_primary_requirement():
    head, detail = split()
    detail = replace(detail, text=BODY + " The pressure signal is sampled, and")
    bridge = "signal is sampled, and"
    tail = span(
        "tail",
        bridge + " then we compute the tide.",
        start=detail.start + len(detail.text) - len(bridge),
    )
    assert mechanism_choices(GOAL, [head, detail, tail]) == ["detail", "head", "tail"]
    deferred = []
    assert mechanism_choices(GOAL, [head, detail, tail], deferred=deferred) == ["detail", "head"]
    assert deferred == ["tail"]


def test_abstract_continuation_must_complete_the_relevant_sentence():
    _, detail = split()
    bridge = "we use a tide gauge to infer"
    words = {"gauge", "tide", "pressure"}
    summary = span("overview", "Abstract. " + bridge, page=2, words=words)
    tail = span(
        "tail", bridge + " the pressure distribution.", start=len("Abstract. "), page=2, words=words
    )
    assert mechanism_choices(GOAL, [detail, summary, tail]) == ["overview", "detail", "tail"]
    unrelated = replace(tail, text=bridge + " constants. Other pressure signals follow.")
    assert mechanism_choices(GOAL, [detail, summary, unrelated]) == ["overview", "detail"]


@pytest.mark.parametrize(
    "goal", ["Discuss tide records", "How accurate are the scores?", "表 2 如何报告准确率"]
)
def test_no_method_promotion_for_unrelated_questions(goal):
    assert mechanism_choices(goal, split()) == []


def test_search_and_context_keep_the_equation_without_expanding_the_budget():
    noise = ["The tidal residual. " * 12 + str(i) for i in range(4)]
    index = PDFIndex(pages("a", *noise, BODY))
    query = SearchArgs(terms=("tidal", "residual"), match="any", limit=2)
    old = index.search_ranked(query, study_goal=GOAL, **SCOPED)
    assert old == index.search_ranked(query, study_goal=GOAL, mechanism_targets=False, **SCOPED)
    new = index.search_ranked(query, study_goal=GOAL, **ACTIVE)
    assert old.hits[0].document.text != BODY
    assert new.hits[0].document.text == BODY
    assert set(new.ranking.candidate_ids) == set(old.ranking.candidate_ids)
    assert len(new.hits) == len(old.hits) == query.limit
    ledger = Ledger()
    ids = tuple(ledger.register_pdf("tides", hit) for hit in new.hits)
    task = Task(id="tides", objective=GOAL, acceptance="", query=query)
    result = TaskResult(task_id="tides", status="completed", evidence_ids=ids)
    assert (
        study_context_priorities(ledger.independent(ids), [(task, result)], **ACTIVE)[0] == ids[0]
    )


def test_main_comparison_schedule_outranks_an_ablation_when_explicitly_requested():
    trial = span("short", "For our ablation we train for 15 epochs.")
    main = span("long", "For comparison we train for 45 epochs.")
    goal = "Table 28 and training epochs"
    assert scoped_choices(goal, [trial, main], []) == ["short"]
    assert scoped_choices(goal, [trial, main], [], mechanism_targets=True) == ["long"]
    assert scoped_choices(goal + " for ablation", [trial, main], [], mechanism_targets=True) == [
        "short"
    ]


def test_a_chart_after_a_self_contained_table_is_deferred_only_for_preselection():
    first = span("rows", "Method Epochs Error Size\nTide 14 6.2 5\nBay 15 4.8 6\nTable 26. Tide.")
    second = span("chart", "Figure 22. Tidal charts")
    goal = "Table 26 Tide epochs"
    windows = [first, second]
    assert scoped_choices(goal, windows, ["rows", "chart"], mechanism_targets=True) == [
        "rows",
        "chart",
    ]
    extra = []
    assert scoped_choices(
        goal, windows, ["rows", "chart"], mechanism_targets=True, deferred=extra
    ) == ["rows"]
    assert extra == ["chart"]
