"""Balanced study uses only selected, ranked PDF spans. No model or provider."""

import pytest

from researchos.contracts import SearchArgs, Task, TaskResult
from researchos.evidence.ledger import Ledger
from researchos.persistence.library import page_documents
from researchos.tools.pdf_index import PDFIndex, select_pdf_evidence, study_context_priorities

QUERY = SearchArgs(terms=("Opal", "benchmark", "mapping", "optimization"), match="any", limit=4)
TABLE = (
    "Opal benchmark top-2 err. top-7 err.\nSmall 73.5 88.6\nLarge 74.3 89.7\n"
    "Table 2. Error on the\nvalidation set using 6-\ncrop evaluation."
)
METHOD = "3. Models\nWe define the Opal benchmark mapping as y = h(z) for each layer."
TRAIN = (
    "4. Training\nOpal benchmark optimization uses a batch size of 432 for 58 epochs. "
    "The learning rate starts from 0.07 and is lowered after each plateau."
)
GOAL = "Explain how the mapping works and report validation set 6-crop top-2/top-7 accuracy"
BALANCED = {"native_targets": True, "balanced_targets": True}


def pages(owner, *texts):
    return list(page_documents(owner * 32, owner, owner * 64, list(texts)))


def row(ledger, idx, key, goal, **kwargs):
    result = idx.search_ranked(QUERY, study_goal=goal, **kwargs)
    ids = tuple(ledger.register_pdf(key, hit) for hit in result.hits)
    assert ids == result.ranking.returned_ids
    return (
        Task(id=key, objective=goal, acceptance="", query=QUERY),
        TaskResult(
            task_id=key,
            status="completed",
            evidence_ids=ids,
            relevance_ranks=result.ranking.relevance_ranks,
        ),
    )


def test_both_papers_keep_definitions_and_protocol_tables_within_original_pool():
    noise = ["Opal benchmark mapping optimization. " * 10 + str(i) for i in range(5)]
    docs = [doc for owner in "ab" for doc in pages(owner, *noise, TABLE, METHOD)]
    index = PDFIndex(docs)
    old = index.search_ranked(QUERY, study_goal=GOAL, native_targets=True)
    assert old == index.search_ranked(
        QUERY, study_goal=GOAL, native_targets=True, balanced_targets=False
    )
    assert all(hit.document.text != TABLE for hit in old.hits)
    new = index.search_ranked(QUERY, study_goal=GOAL, **BALANCED)
    assert [(h.document.title, h.document.text) for h in new.hits] == [
        ("a", TABLE),
        ("b", TABLE),
        ("a", METHOD),
        ("b", METHOD),
    ]
    assert set(new.ranking.candidate_ids) == set(old.ranking.candidate_ids)
    assert len(new.ranking.candidate_ids) == len(docs)
    assert min(new.ranking.relevance_ranks) > QUERY.limit
    scoped = index.search_ranked(QUERY, study_goal=GOAL, paper_ids=("b" * 32,), **BALANCED)
    assert all(hit.document.title == "b" for hit in scoped.hits)


@pytest.mark.parametrize(
    "goal",
    [
        GOAL,
        "验证集 6 次裁剪 top-2 / top-7 准确率",
        "Compare multi-crop scores on validation",
    ],
)
def test_multiline_caption_beats_wrong_crop_split_and_larger_distractor(goal):
    noise = "Opal benchmark " * 8 + "\n"
    docs = pages(
        "a",
        noise + TABLE.replace("6-", "single-"),
        noise + TABLE.replace("validation", "test"),
        noise + "validation scores from 6-crop evaluation were 63.3 and 75.8.",
        TABLE,
    )
    ranked = PDFIndex(docs).search_ranked(QUERY, study_goal=goal, **BALANCED)
    assert ranked.hits[0].document == docs[-1]


def test_structured_result_is_preferred_without_relabelling_unrelated_or_native_tables():
    docs = pages("a", TABLE)
    template = docs[0]
    for n, split in enumerate(("test", "validation"), 1):
        docs.append(
            template.model_copy(
                update={
                    "id": f"structured-{n}",
                    "pdf": template.pdf.model_copy(update={"table_index": n}),
                    "text": f"Table {n}. Opal benchmark {split} 6-crop top-2 error\nSmall | 73.5",
                }
            )
        )
    ledger = Ledger()
    task, result = row(ledger, PDFIndex(docs), "q", GOAL, **BALANCED)
    entries = ledger.independent(tuple(ledger.evidence))
    priority = study_context_priorities(
        entries, [(task, result)], prefer_requirements=True, **BALANCED
    )
    assert priority[0] == result.evidence_ids[0]
    assert ledger.evidence[priority[0]].locator.table_index == 2


@pytest.mark.parametrize(
    "goal",
    [
        "Find batch size, epochs and initial learning rate schedule",
        "列出训练批量大小、训练步数和学习率衰减时机",
    ],
)
def test_quantified_schedule_keeps_complete_configuration(goal):
    docs = pages(
        "a",
        "Opal benchmark optimization. " * 6 + "We use a batch size of 12 for 16 epochs.",
        "Opal benchmark optimization. " * 7 + "Learning rate starts at 0.07.",
        TRAIN,
    )
    ranked = PDFIndex(docs).search_ranked(QUERY, study_goal=goal, **BALANCED)
    assert ranked.hits[0].document == docs[-1]


def test_task_rotation_protects_original_tables_from_single_paper_followup():
    ledger = Ledger()
    original = pages("a", TABLE, METHOD, TRAIN, TABLE, METHOD, TRAIN)
    docs = [*original[:3], *pages("b", TABLE, METHOD, TRAIN)]
    index = PDFIndex(docs)
    training = row(ledger, index, "setup", "Batch size, epochs and learning rate", **BALANCED)
    mixed = row(ledger, index, "main", GOAL, **BALANCED)
    extra = original[3:]
    supplement = row(
        ledger, PDFIndex(extra), "supplement", GOAL + " and training schedule", **BALANCED
    )
    rows = [supplement, mixed, training]
    entries = ledger.independent(tuple(ledger.evidence))
    preferred = study_context_priorities(entries, rows, prefer_requirements=True, **BALANCED)
    assert len(preferred) == len(set(preferred))
    assert preferred[:3] == tuple(result.evidence_ids[0] for _, result in rows)
    selected = select_pdf_evidence(entries, [r for _, r in rows], 8, preferred=preferred)
    assert len(selected) == 8
    assert {item.evidence_id for item in selected} >= {
        key for key in mixed[1].evidence_ids if ledger.evidence[key].exact_span == TABLE
    }
    # A task can only offer IDs explicitly present in its own result.
    visible = entries[:-1]
    assert set(study_context_priorities(visible, rows, prefer_requirements=True, **BALANCED)) <= {
        entry.evidence_id for entry in visible
    }
