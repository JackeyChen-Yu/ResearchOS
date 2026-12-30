"""Native PDF evidence stays within the existing policy's per-query candidate pool."""

import pytest

from researchos.contracts import SearchArgs, Task, TaskResult
from researchos.evidence.ledger import Ledger
from researchos.persistence.library import page_documents
from researchos.tools.pdf_index import (
    PDFIndex,
    _native_result_table,
    _native_training_budget,
    select_pdf_evidence,
    study_context_priorities,
)

NOISE = ["Orchid benchmark technical discussion. " * 9 + str(i) for i in range(5)]
TABLE = (
    "Orchid benchmark\nModel   quality   speed\n"
    "Alpha   66.4   74.8\nBeta   72.1   69.3\nTable 8. Test set results"
)
BUDGET = "We pre-train Orchid for this benchmark with a batch size of 640 for 225,000 steps."
QUERY = SearchArgs(terms=("Orchid", "benchmark"), match="any", limit=3)


def pages(*texts):
    return list(page_documents("a" * 32, "Synthetic", "1" * 64, [*NOISE, *texts]))


def priorities(documents, goal, *, enabled):
    ledger = Ledger()
    ids = tuple(ledger.register("t", doc) for doc in documents)
    task = Task(id="t", objective=goal, acceptance="Check the original", query=QUERY)
    result = TaskResult(task_id="t", status="completed", evidence_ids=ids)
    entries = ledger.independent(ids)
    preferred = study_context_priorities(
        entries, [(task, result)], prefer_requirements=True, native_targets=enabled
    )
    kept = select_pdf_evidence(entries, [result], 2, preferred=preferred)
    return [item.locator.page for item in kept]


@pytest.mark.parametrize(
    "goal,table,budget",
    [
        ("Report test set metrics, pretraining batch size and steps", TABLE, BUDGET),
        (
            "报告测试集数值、预训练批量大小和步数",
            "Orchid benchmark\n测试集结果\n模型 准确率 吞吐量\n方案甲 73.1 84\n方案乙 75.3 90",
            "Orchid benchmark 预训练时批大小为 480，每个模型均训练 32,000 步。",
        ),
        (
            "Test performance and pre-training schedule",
            "Orchid benchmark testing data\nsystem score spread\nA 28 5\nB 29 4",
            "Orchid benchmark\nWe used batches of 512 examples for 48k optimization steps.",
        ),
    ],
)
def test_native_promotion_and_context_are_opt_in(goal, table, budget):
    docs = pages(table, budget)
    index = PDFIndex(docs)
    old = index.search_ranked(QUERY, study_goal=goal)
    assert old == index.search_ranked(QUERY, study_goal=goal, native_targets=False)
    assert [hit.document for hit in old.hits] == docs[:3]
    current = index.search_ranked(QUERY, study_goal=goal, native_targets=True)
    assert [hit.document for hit in current.hits] == [docs[0], docs[-2], docs[-1]]
    assert sorted(old.ranking.candidate_ids) == sorted(current.ranking.candidate_ids)
    assert current.ranking.limit == old.ranking.limit
    # Allow the extra targets to compete for context only among returned IDs.
    assert priorities(docs, goal, enabled=True) == [6, 7]
    assert priorities(docs, goal, enabled=False) != [6, 7]
    assert priorities(docs[:-2], goal, enabled=True) == [1, 2]


@pytest.mark.parametrize(
    "text",
    [
        "Orchid benchmark dev set results\nA 7.3 8.4\nB 7.9 9.2",
        "Orchid benchmark validation split\nA 7.3 8.4\nB 7.9 9.2\nTest set not evaluated",
        "Orchid benchmark test accuracy is described in another paper.",
        "Orchid benchmark test set\nMany scores are discussed in the appendix.",
        "Orchid benchmark uses batch size 512 and the total steps were not reported.",
        "Orchid benchmark used many batches during a total of 18,000 steps.",
        "Orchid benchmark table of training accuracy\nAlpha 77.0 72.4\nBeta 83.2 70.0",
    ],
)
def test_weak_hints_do_not_take_reserved_slots(text):
    index = PDFIndex(pages(text))
    goal = "test results, training batch size and steps"
    old = index.search_ranked(QUERY, study_goal=goal)
    assert old == index.search_ranked(QUERY, study_goal=goal, native_targets=True)


def test_only_eligible_matches_within_the_selected_paper_are_promoted():
    docs = pages(TABLE, BUDGET)
    remote = list(page_documents("b" * 32, "Another", "2" * 64, [TABLE, BUDGET]))
    index = PDFIndex([*docs, *remote])
    goal = "训练预算以及测试集"
    unchanged = index.search_ranked(QUERY, study_goal="Explain the theory", native_targets=True)
    assert unchanged == index.search_ranked(QUERY)
    result = index.search_ranked(QUERY, native_targets=True, study_goal=goal, paper_ids=("a" * 32,))
    assert [hit.document for hit in result.hits] == [docs[0], docs[-2], docs[-1]]
    assert set(result.ranking.relevance_ranks) == {1, 6, 7}
    assert all(hit.document.pdf.table_index is None for hit in result.hits)
    ledger = Ledger()
    ids = tuple(ledger.register_pdf("t", hit) for hit in result.hits)
    assert ids == result.ranking.returned_ids
    assert all(ledger.verifies(key) for key in ids)
    assert all(ledger.evidence[key].locator.table_index is None for key in ids)


def test_structured_test_table_still_wins_over_native_text():
    docs = pages(TABLE)
    original = docs[-1]
    structured = original.model_copy(
        update={
            "id": "table",
            "text": "Table 8. Test set results\nOrchid benchmark 72.1",
            "pdf": original.pdf.model_copy(update={"table_index": 8}),
        }
    )
    index = PDFIndex([*docs, structured])
    goal = "test results"
    current = index.search_ranked(QUERY, study_goal=goal, native_targets=True)
    assert current.hits[1].document == structured
    assert current == index.search_ranked(QUERY, study_goal=goal)


@pytest.mark.parametrize(
    "headers,goal",
    [
        (("Individual models on dev", "Combined models on test"), "Compare dev and test scores"),
        (("验证集", "测试集"), "分别核对验证集和测试集的结果"),
    ],
)
def test_mixed_native_rows_are_reserved_for_comparing_splits_only(headers, goal):
    left, right = headers
    text = f"Orchid benchmark\nModel  score  spread\n{left}\nBlue 45.2 1.7\n{right}\nWhite 57.3 1.9"
    docs = pages(text, BUDGET)
    index = PDFIndex(docs)
    query = QUERY.model_copy(update={"limit": 2})
    both = index.search_ranked(query, study_goal=goal, native_targets=True)
    only = index.search_ranked(query, study_goal="Report test set only", native_targets=True)
    assert only == index.search_ranked(query)
    assert both.hits[1].document == docs[5]
    assert priorities(docs, goal, enabled=True)[0] == 6
    assert priorities(docs, "Report test set only", enabled=True)[0] == 1
    ledger = Ledger()
    key = ledger.register_pdf("read", both.hits[1])
    assert ledger.evidence[key].exact_span == text
    assert ledger.evidence[key].locator.table_index is None


def test_two_native_splits_use_distinct_slots_without_changing_old_studies():
    docs = pages(TABLE, TABLE.replace("Test set", "Development set"))
    goal = "Find test and development set metrics"
    assert priorities(docs, goal, enabled=True) == [6, 7]
    index = PDFIndex(docs)
    old = index.search_ranked(QUERY, study_goal=goal)
    assert old == index.search_ranked(QUERY)
    new = index.search_ranked(QUERY, study_goal=goal, native_targets=True)
    assert [h.document for h in new.hits] == [docs[0], docs[5], docs[6]]


def test_native_targets_cannot_promote_a_hit_matching_only_one_query_term():
    docs = pages(TABLE.replace("Orchid", "Plant"), BUDGET.replace("Orchid", "Plant"))
    index = PDFIndex(docs)
    current = index.search_ranked(
        QUERY, study_goal="test results and pretraining batch size", native_targets=True
    )
    assert current == index.search_ranked(QUERY)


@pytest.mark.parametrize(
    "excerpt",
    [
        "Test set results\nPerformance was 84.9\nand increased by 4.2\nfrom 76.1",
        "On the dev test split we attained 63.2% (gain of 0.8%)\n"
        "and exceeded 47.2% (gain of 1.9%)\nrelative to the baseline.",
        "Dev and test\nAlpha (Jones et al., 2017) - 76.7\nSmith (2019) - 81.3",
        "Dev test results\nA 28.1 36.7",
        "We describe our test set.\nOther corpus\nModel 16 29\nVariant 21 41",
    ],
)
def test_numbers_in_running_text_and_isolated_rows_are_not_multi_column_results(excerpt):
    assert _native_result_table(excerpt) is None


def test_caption_allows_one_row_but_never_merges_two_tables():
    single = "Model score A B\nSol 74.2 83.1\nTable 7. Test scores."
    assert _native_result_table(single) == "test"
    other = (
        "Dev set performance\nGroup score scale\nA 1 2 3 4\nB 5 6 7 8\n"
        "Table 8. Hyperparameters\nA paragraph about tuning.\n"
        "Second corpus dev and test\nY 37.2 38.2"
    )
    assert _native_result_table(other) == "dev"


@pytest.mark.parametrize("header", ["data bsz steps", "Batch size  Steps", "训练批大小 更新步数"])
def test_schedule_table_with_scaled_settings_wins_over_unrelated_prose(header):
    table = (
        f"Orchid benchmark {header} Score\nSystem X\nshort 18GB 4K 50K 27.1\n"
        "long  54GB 4K 1M 29.4\nfull 64GB 512 2M 32.1"
    )
    assert _native_training_budget(table)
    docs = pages(BUDGET, table)
    goal = "Compare pretraining batch size and training steps"
    old = PDFIndex(docs).search_ranked(QUERY, study_goal=goal)
    assert docs[-1] not in [hit.document for hit in old.hits]
    current = PDFIndex(docs).search_ranked(QUERY, study_goal=goal, native_targets=True)
    assert current.hits[1].document == docs[-1]
    assert priorities(docs, goal, enabled=True)[0] == 7


def test_schedule_needs_both_labels_and_adjacent_scaled_values():
    assert not _native_training_budget("Model bsz score\nM 8K 2M")
    assert not _native_training_budget("Model bsz steps\nA 82.1 57.3\nB 91.2 61.2")
    assert not _native_training_budget("Model bsz steps\n" + "filler\n" * 9 + "System 2K 3M")


def test_topic_and_row_density_outrank_unrelated_mixed_sections_and_first_match():
    distractor = (
        "Orchid benchmark. " * 3 + "\nOther corpus dev test\nBlue 14 21 22 42\nRed 72 81 15 28"
    )
    sparse = "Orchid benchmark test set\nLeft 12.7 23.1\nRight 9.1 2.3"
    dense = (
        "Orchid benchmark test set\nRecord X Y Z\nBlue 31.2/21.4 89.6 66.1\n"
        "Red 25.2/23.4 82.5 69.3\nWhite 23.7/21.7 98.1 82.2"
    )
    docs = pages(distractor, sparse, dense)
    goal = "Compare dev and test scores on Orchid benchmark"
    result = PDFIndex(docs).search_ranked(QUERY, study_goal=goal, native_targets=True)
    assert result.hits[1].document == docs[-1]
    assert priorities(docs, goal, enabled=True)[0] == len(docs)


def test_sequence_count_beats_word_count_for_a_goal_asking_for_sequences():
    word = "Orchid benchmark with batch size 10000 words for 2000 steps."
    sequence = "Orchid benchmark with batch size 700 sequences for 800 steps."
    docs = pages(word, sequence)
    goal = "核对训练步数和每批序列数"
    result = PDFIndex(docs).search_ranked(QUERY, study_goal=goal, native_targets=True)
    assert result.hits[1].document == docs[-1]
    assert priorities(docs, goal, enabled=True)[0] == len(docs)
