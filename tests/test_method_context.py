"""Method context, including corpus descriptions split across PDF windows."""

import pytest
from test_evidence_focus import A, B, corpus
from test_procedure_focus import piece

from researchos.contracts import Locator, Plan, SearchArgs, Task, TaskResult
from researchos.tools.method_context import method_context, retain_method_coverage
from researchos.tools.pdf_index import focus_procedures
from researchos.tools.procedure import matched_phrases, study_query_limit
from researchos.tools.training_evidence import corpus_lead

GOAL = "查找无监督训练语料和实验方法"
TERMS = ("human ratings", "encoder", "mask", "source data")
HEAD = "(300 samples) and a smaller evaluation set."
EARLIER = "For training, we mix the unlabeled sentences from two sources. We use Open Book "


def query_task(key="gap"):
    return Task(
        id=key,
        objective=GOAL,
        acceptance="Check",
        library_ids=(A, B),
        query=SearchArgs(terms=TERMS, limit=8, match="any"),
    )


def test_exclusive_method_gate_and_matching_whole_terms():
    assert study_query_limit(GOAL, TERMS, enabled=True, context=32_000) == 8
    assert study_query_limit("training corpus", TERMS, enabled=True, context=31_999) == 5
    assert study_query_limit(GOAL, TERMS, enabled=False, context=64_000) == 5
    assert matched_phrases("MASK encoder and a masking model", ("mask", "Mask", "model")) == 1
    assert matched_phrases("Human ra-\ntings, mask and ENCODER", TERMS) == 3
    assert matched_phrases("unmasked encoders", TERMS) == 0


def test_corpus_lead_only_for_cut_sample_count():
    assert corpus_lead(GOAL, HEAD, EARLIER)
    assert not corpus_lead("Compare inference latency", HEAD, EARLIER)
    assert not corpus_lead(GOAL, "(see figure C)", EARLIER)
    assert not corpus_lead(GOAL, HEAD, "Results for the previous paper.")


def test_one_previous_window_must_be_in_ranked_pool():
    # Force the actual 900-character windows to start at the sample count.
    text = EARLIER.rjust(800, "z") + HEAD.ljust(99, "q") + "." + "q" * 280
    index = corpus([text] + ["unrelated"] * 7)
    passages = index.passages
    assert len(passages) == 9 and passages[1].start == 800
    order = [1, 2, 3, 4, 5, 6, 7, 8, 0]
    changed = focus_procedures(order, passages, GOAL, query_task().query)
    assert changed[:5] == order[:5] and 0 in changed[:8] and sorted(changed) == sorted(order)
    assert focus_procedures(order[:-1], passages, GOAL, query_task().query) == order[:-1]


@pytest.mark.parametrize("invalid", ["source", "snapshot", "table", "page", "gap", None])
def test_overlap_never_joins_foreign_versions_or_pages(invalid):
    start = len(EARLIER)
    lead = piece("lead", 0, EARLIER + HEAD[:10])
    head = piece("head", start, HEAD)
    if invalid == "source":
        lead = lead.model_copy(update={"source_id": "another"})
    elif invalid == "snapshot":
        lead = lead.model_copy(update={"snapshot_id": "another"})
    elif invalid == "gap":
        head = piece("head", start + 20, HEAD)
    elif invalid:
        loc = Locator(
            start=0,
            end=lead.locator.end,
            page=2 if invalid == "page" else 3,
            table_index=1 if invalid == "table" else None,
        )
        lead = lead.model_copy(update={"locator": loc})
    result = TaskResult(task_id="gap", status="completed", evidence_ids=("head", "x", "lead"))
    selected = retain_method_coverage(
        [head, lead], [(query_task(), result)], ("head",), {"gap"}, extra=1
    )
    assert selected == (("head",) if invalid else ("head", "lead"))


def test_followup_favors_phrase_coverage_without_regressing_first_paper():
    entries = [
        piece("old", 0, "previous"),
        piece("member", 0, "training", source_id="other"),
        piece("less", 0, "encoder and mask"),
        piece("more", 0, "encoder mask source data"),
        piece("contact", 0, "encoder mask source data human ratings x@example.org"),
    ]
    initial = TaskResult(task_id="initial", status="completed", evidence_ids=("old", "member"))
    gap = TaskResult(task_id="gap", status="completed", evidence_ids=("less", "more", "contact"))
    tasks = [(query_task(), gap), (query_task("initial"), initial)]
    assert retain_method_coverage(entries, tasks, ("old",), {"gap"}, extra=2) == (
        "old",
        "more",
        "member",
    )
    assert retain_method_coverage(entries, tasks, ("old",), {"gap"}, extra=0) == ("old",)
    assert retain_method_coverage(entries, tasks, ("old",), {"gap"}, extra=1) == ("old", "more")


def test_method_context_respects_absolute_capacity():
    entries = [piece(str(n), 0, "encoder and mask", snapshot_id=str(n)) for n in range(20)]
    tasks = [query_task(str(n)) for n in range(4)]
    results = [
        (
            t,
            TaskResult(
                task_id=t.id,
                status="completed",
                evidence_ids=tuple(str(i) for i in range(n * 5, n * 5 + 5)),
            ),
        )
        for n, t in enumerate(tasks)
    ]
    plans = (Plan(version=1, tasks=tuple(tasks)),)
    assert method_context(entries, results, (), 16, paper_count=2, plans=plans, reviews=()) == (
        (),
        16,
    )
