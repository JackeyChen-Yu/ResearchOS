"""Scoped training coverage in the real index and worker graph."""

import json

import pytest
from test_evidence_focus import A, B, corpus

from researchos.contracts import SearchArgs, Task, TaskResult
from researchos.evidence.ledger import Ledger
from researchos.graph.researcher import Job, Researcher
from researchos.persistence.library import page_documents
from researchos.storage import Trace
from researchos.tools.local import LocalCorpus
from researchos.tools.method_context import retain_training_steps
from researchos.tools.pdf_index import focus_procedures
from researchos.tools.training_evidence import TRAINING_DEPTH, training_choices

GOAL = "说明训练流程、变换和监督信号。"
TERMS = ("input transformations", "quality ratings", "pre-training", "loss")
QUERY = SearchArgs(terms=TERMS, limit=8, match="any")
STEPS = "For training transformations, we use three operations: rotate, reflect and crop."
TARGETS = "Our pre-training loss combines binary classification with regression."
CAPTION = "Pre-training signals and loss types. Image regression, text binary. Table 3: Targets."
PREDICT = "After training we fine-tune to predict the rating: y = Wx + b where W is the head."
NOISE = "Training transformations and quality ratings in pre-training loss comparisons."


def test_uses_the_requested_signal_and_deduplicates_by_source():
    rows = (
        ("loss", A, TARGETS),
        ("change", A, STEPS),
        ("twice", A, STEPS),
        ("labels", A, CAPTION),
        ("other", B, STEPS),
        ("predict", A, PREDICT),
    )
    assert training_choices(GOAL, TERMS, rows) == ("labels", "change", "other", "predict")
    assert training_choices("How is the encoder trained?", TERMS, rows)[0] == "loss"
    assert not training_choices("Compare downstream accuracy", TERMS, rows)
    assert not training_choices(GOAL, ("data", "method"), rows)


@pytest.mark.parametrize(
    "text",
    [
        "For training data, we use two steps: read and save.",
        "We evaluate transformations during training. We use three stages: one, two, three.",
        "In previous work, for training transformations we use two steps: sample and rotate.",
        "Pre-training loss may be evaluated on three datasets.",
        "We use two steps: load transformations and save the archive.",
        "During training, the quality rating = 0.5.",
        "For training transformations the algorithm is fixed. "
        "To prepare the appendix we use three steps: listing, numbering, citing.",
        "They use a contrastive cross-entropy loss as the training loss.",
    ],
)
def test_rejects_unrelated_or_unsupported_processes(text):
    assert not training_choices(GOAL, TERMS, [("x", A, text)])


def test_bounded_scan_never_trades_a_paper_or_overrides_direct_definitions():
    idx = corpus([NOISE] * (TRAINING_DEPTH - 1) + [STEPS, PREDICT], [CAPTION])
    order = list(range(len(idx.passages)))
    selected = focus_procedures(order, idx.passages, GOAL, QUERY)
    assert selected[:5] == order[:5] and sorted(selected) == order
    assert TRAINING_DEPTH - 1 in selected[:8]
    assert TRAINING_DEPTH not in selected[:8]
    assert TRAINING_DEPTH + 1 not in selected[:8]
    foreign = corpus([NOISE] * 9, [STEPS])
    assert focus_procedures(list(range(10)), foreign.passages, GOAL, QUERY) == list(range(10))
    direct = "The input transformations are defined as permutations during training."
    idx = corpus([NOISE] * 8 + [STEPS, direct])
    order = list(range(10))
    changed = focus_procedures(order, idx.passages, GOAL, QUERY)
    assert 9 in changed[:8] and 8 not in changed[:8]
    short = QUERY.model_copy(update={"limit": 5})
    other = corpus([NOISE] * 8 + [STEPS])
    assert focus_procedures(list(range(9)), other.passages, GOAL, short) == list(range(9))


def test_a_definition_in_one_paper_does_not_disable_training_evidence_in_another():
    direct = "During training the input transformations are defined as rotations."
    index = corpus([direct], [NOISE] * 7 + [STEPS])
    changed = focus_procedures(list(range(9)), index.passages, GOAL, QUERY)
    assert changed[:5] == list(range(5))
    assert 8 in changed[:8]


def test_actual_worker_keeps_scores_and_original_locations_in_one_search(tmp_path):
    no_match = "We fine-tune to predict the rating: z = Vx + c where V is the head."
    assert training_choices(GOAL, TERMS, [("z", A, no_match)]) == ("z",)
    pages = [f"{NOISE} {i}" for i in range(10)] + [STEPS, TARGETS, PREDICT, no_match]
    library = LocalCorpus(tuple(page_documents(A, "First", "a" * 64, pages)))
    task = Task(id="train", objective=GOAL, acceptance="Check", library_ids=(A,), query=QUERY)
    plain = library.search_ranked(QUERY, paper_ids=(A,))
    assert all(hit.document.text not in (STEPS, TARGETS, PREDICT) for hit in plain.hits)
    assert len(plain.ranking.candidate_ids) == len(pages) - 1
    log = tmp_path / "trace.jsonl"
    graph = Researcher(
        Trace("test", log), corpus=library, procedure_focus=True, procedure_context_tokens=32_000
    ).compile()
    record = graph.invoke({"job": Job(task, max_attempts=1, budget_limit=1)})["outcomes"]["train"]
    assert len(record.hits) == 8 and record.local_calls == 1
    assert record.hits[:5] == plain.hits[:5]
    assert {h.document.text for h in record.hits[5:]} == {STEPS, TARGETS, PREDICT}
    assert all(h.score > 0 and h.matched_terms for h in record.hits)
    events = [json.loads(row) for row in log.read_text("utf8").splitlines()]
    (event,) = (item for item in events if item["event_type"] == "tool_started")
    assert event["details"]["validated_args"]["limit"] == 8
    ledger = Ledger()
    ids = tuple(ledger.register_pdf(task.id, h) for h in record.hits)
    assert all(ledger.verifies(k) for k in ids)
    entries = tuple(ledger.evidence[k] for k in ids)
    assert all(
        pages[e.locator.page - 1][e.locator.start : e.locator.end] == e.exact_span for e in entries
    )
    result = TaskResult(task_id=task.id, status="completed", evidence_ids=ids)
    assert retain_training_steps(entries, [(task, result)], ids[:5], extra=0) == ids[:5]
    assert len(retain_training_steps(entries, [(task, result)], ids[:5], extra=1)) == 6
    assert set(retain_training_steps(entries, [(task, result)], ids[:5], extra=3)) == set(ids)
    unscoped = task.model_copy(update={"library_ids": None})
    assert retain_training_steps(entries, [(unscoped, result)], ids[:5], extra=3) == ids[:5]
