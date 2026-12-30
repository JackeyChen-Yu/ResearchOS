"""Task-local roles use the same excerpts at search and critic preselection."""

import pytest
from test_balanced_study import BALANCED, pages

from researchos.contracts import SearchArgs, Task, TaskResult
from researchos.evidence.ledger import Ledger
from researchos.tools.pdf_index import PDFIndex, select_pdf_evidence, study_context_priorities
from researchos.tools.scoped_targets import scoped_choices
from researchos.tools.table_targets import Window

PREVIOUS = {**BALANCED, "explicit_targets": True, "combined_targets": True}
SCOPED = {**PREVIOUS, "scoped_targets": True}
SCORES = "Harbor ice predictions\nFerry 17 43.2\nBuoy 28 62.4\nTable 27. Harbor accuracy."
DURATION = "The models were trained for 83 epochs. Table 27 compares seasonal ice predictions."
GOAL = "Harbor Table 27 accuracy and pre-training epochs"
QUERY = SearchArgs(terms=("Harbor", "Table", "accuracy", "epochs"), match="any", limit=2)


def test_local_schedule_and_two_column_rows_share_the_original_limit():
    noise = "Harbor accuracy Table 27 epochs " * 5
    docs = pages(
        "a",
        noise + "We trained the linear classifier for 55 epochs.",
        noise + "A different chart.",
        "Table 72. Harbor accuracy. We train for 25 epochs.",
        "We pre-trained the Harbor encoder for 50 epochs.",
        SCORES,
        DURATION,
    )
    index = PDFIndex(docs)
    old = index.search_ranked(QUERY, study_goal=GOAL, **PREVIOUS)
    assert old == index.search_ranked(QUERY, study_goal=GOAL, scoped_targets=False, **PREVIOUS)
    scoped = index.search_ranked(QUERY, study_goal=GOAL, **SCOPED)
    assert [h.document.text for h in scoped.hits] == [SCORES, DURATION]
    assert set(old.ranking.candidate_ids) == set(scoped.ranking.candidate_ids)
    assert old.ranking.limit == scoped.ranking.limit == len(scoped.hits)
    assert old.ranking.returned_ids != scoped.ranking.returned_ids


def test_scoped_priority_interleaves_definitions_and_formulas_without_owner_leakage():
    same = "Two views of the same signal constitute our positive pair."
    remaining = "The remaining B - K signals in this batch are negative examples."
    queue = "To decouple capacity, insert current keys into the buffer and remove the oldest."
    update = "Apply a momentum update to the keys via z ← a z + (1 − a) w."
    noise = "We train the model with batch size 405 for 70 epochs, using momentum."
    index = PDFIndex([*pages("a", noise, same, remaining), *pages("b", noise, queue, update)])
    ledger = Ledger()
    rows = []
    for owner, goal, terms in (
        ("a", "定义一个批次中正样本对和负样本数量", ("positive pair", "batch", "negative")),
        ("b", "解释缓冲区如何更新以及动量公式", ("buffer", "keys", "momentum", "batch size")),
    ):
        query = SearchArgs(terms=terms, match="any", limit=3)
        ranked = index.search_ranked(query, paper_ids=(owner * 32,), study_goal=goal, **SCOPED)
        assert all(h.document.title == owner for h in ranked.hits)
        ids = tuple(ledger.register_pdf(owner, h) for h in ranked.hits)
        rows.append(
            (
                Task(id=owner, objective=goal, acceptance="", query=query),
                TaskResult(
                    task_id=owner,
                    status="completed",
                    evidence_ids=ids,
                    relevance_ranks=ranked.ranking.relevance_ranks,
                ),
            )
        )
    entries = ledger.independent(tuple(ledger.evidence))
    preferred = study_context_priorities(entries, rows, **SCOPED)
    selection = select_pdf_evidence(entries, [r for _, r in rows], 4, preferred=preferred)
    assert [e.exact_span for e in selection] == [same, queue, remaining, update]


def test_two_sources_keep_both_rows_before_settings():
    docs = [doc for owner in "ab" for doc in pages(owner, DURATION, SCORES)]
    query = QUERY.model_copy(update={"limit": 4})
    result = PDFIndex(docs).search_ranked(query, study_goal=GOAL, **SCOPED)
    assert [(h.document.title, h.document.text) for h in result.hits] == [
        ("a", SCORES),
        ("b", SCORES),
        ("a", DURATION),
        ("b", DURATION),
    ]


def test_beam_column_companion_is_kept_when_table_already_selected():
    settings = "Parameters Table 91\nDataset Beam width Length\nSnow 6 100\nStorm 9 500"
    windows = [
        Window("control", "b", "See beam width in Table 91.", "", False, {"beam", "width"}, 1, 0),
        Window("value", "b", settings, "", False, {"beam", "width"}, 2, 0),
    ]
    assert scoped_choices("表 91 与束宽", windows, ["result"]) == ["result", "value"]
    assert scoped_choices("表 91", windows, ["result"]) == ["result"]


@pytest.mark.parametrize(
    "text",
    [
        SCORES.replace("27.", "271."),
        SCORES.replace("27.", "27.2:"),
        SCORES.replace("Table", "See Table"),
        "Table 27. Harbor\nOne 12 45.0",
        "Table 27. Harbor\nTable 2. Another\nA 12 45.0\nB 44 13.1",
        "Table 27. The downstream classifier was trained for 25 epochs.",
        "Table 18. We train for 7 epochs.",
    ],
)
def test_wrong_table_unrelated_rows_and_classifier_training_are_not_targets(text):
    window = Window("bad", "a", text, "", False, {"harbor", "table"}, 1, 0)
    assert not scoped_choices(GOAL, [window], [])


def test_non_target_goals_do_not_promote_mentions():
    index = PDFIndex(pages("a", SCORES, DURATION, "Harbor geography and high tides"))
    assert index.search_ranked(QUERY, study_goal="Discuss tides", **SCOPED) == index.search_ranked(
        QUERY, study_goal="Discuss tides", **PREVIOUS
    )


def test_chinese_training_sentence_and_prose_table_reference_are_not_rows():
    text = "我们预训练 27 轮。最终实验见表 15。"
    item = Window("setup", "a", text, "", False, {"训练"}, 1, 0)
    assert scoped_choices("表 15 的预训练轮数", [item], []) == ["setup"]
    assert scoped_choices("表 15 的分数", [item], []) == []


@pytest.mark.parametrize(
    "section,structured,matched",
    [
        ("Related work", False, {"queue"}),
        ("Methods", True, {"queue"}),
        ("Methods", False, set()),
    ],
)
def test_unrelated_or_absent_definition_is_not_promoted(section, structured, matched):
    text = "Enqueue new observations in the queue and dequeue the oldest."
    window = Window("bad", "b", text, section, structured, matched, 9, 0)
    assert scoped_choices("How is the queue updated?", [window], []) == []


def test_equal_support_preserves_bm25_order():
    windows = [
        Window(
            key,
            "a",
            "Views of the same record form a positive pair.",
            "Methods",
            False,
            {"positive"},
            1,
            i,
        )
        for i, key in enumerate(("second", "first"))
    ]
    assert scoped_choices("Define the positive pair", windows, []) == ["second"]
