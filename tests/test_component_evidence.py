"""Placement and defaults must be tied to a named component and a scoped scored hit."""

import pytest
from test_evidence_focus import A, B, corpus

from researchos.contracts import SearchArgs, Task, TaskResult
from researchos.evidence.ledger import Ledger
from researchos.graph.researcher import Job, Researcher
from researchos.persistence.library import page_documents
from researchos.storage import Trace
from researchos.tools.component_evidence import component_choices, component_terms
from researchos.tools.local import LocalCorpus
from researchos.tools.method_context import retain_training_steps
from researchos.tools.pdf_index import focus_procedures
from researchos.tools.procedure import study_query_limit

GOAL = "核对 normalization 加在哪里，以及是否保留默认设置"
TERMS = ("normalization", "encoder")
DEFAULT = "We remove the default normalization in our network."
PLACE = "We apply normalization after the second layer of the block."
HEADING = (
    "Normalization\nOur experiments use the same scale. "
    "For this setting, we inject noise in the input embeddings."
)
NOISE = "The encoder uses normalization. Normalization results for the encoder."
QUERY = SearchArgs(terms=TERMS, match="any", limit=8)


def test_names_must_match_an_approved_term_and_an_explicit_setting_goal():
    assert component_terms(GOAL, TERMS) == ("normalization",)
    assert component_terms("Where is normalization applied?", TERMS) == ("normalization",)
    assert not component_terms("Where is the layer applied?", ("applied", "layer"))
    assert not component_terms("Report normalization scores", TERMS)
    assert not component_terms("Where is normalization applied?", ("normalize",))
    assert study_query_limit(GOAL, TERMS, enabled=True, context=32_000) == 8
    assert study_query_limit(GOAL, TERMS, enabled=True, context=31_999) == 5
    assert study_query_limit(GOAL, TERMS, enabled=False, context=64_000) == 5


@pytest.mark.parametrize(
    "text",
    [
        "In the baseline we remove the default normalization.",
        "In prior work we apply normalization after the first layer.",
        "If we remove the default normalization, scores may fall.",
        "We keep the standard estimator. Normalization is discussed below.",
        "We add normalization to improve results.",
        "Normalization: references. We inject noise in the input embeddings.",
        "We apply renormalization to the input layer.",
        "The benchmark compares our default normalization results against others.",
    ],
)
def test_no_bonus_for_incidental_or_hypothetical_mentions(text):
    assert component_choices(GOAL, TERMS, [("x", A, text)]) == ()


def test_find_one_action_per_source_and_setting_in_original_rank_order():
    hits = [
        ("x", A, NOISE),
        ("y", B, PLACE),
        ("a", A, DEFAULT),
        ("b", B, DEFAULT),
        ("c", A, HEADING),
        ("z", B, HEADING),
        ("d", A, PLACE),
    ]
    assert component_choices(GOAL, TERMS, hits) == ("a", "b", "y", "c")
    assert component_choices(
        GOAL, TERMS, [("x", A, PLACE.replace("normalization", "normal-\nization"))]
    ) == ("x",)
    assert not component_choices(
        GOAL,
        TERMS,
        [
            ("x", A, "Normalization"),
            ("y", B, "For this setting we inject noise in the input layer."),
        ],
    )


def test_no_cross_document_swaps_or_extra_unapproved_slots():
    index = corpus([NOISE] * 9, [DEFAULT, PLACE])
    order = list(range(11))
    assert focus_procedures(order, index.passages, GOAL, QUERY) == order
    index = corpus([NOISE] * 9 + [DEFAULT, PLACE])
    assert (
        focus_procedures(order, index.passages, GOAL, QUERY.model_copy(update={"limit": 5}))
        == order
    )
    assert focus_procedures(order, index.passages, "normalization scores", QUERY) == order


def test_real_researcher_preserves_ranks_scores_coordinates_and_one_call(tmp_path):
    pages = [f"{NOISE} Example {i}." for i in range(11)] + [DEFAULT, PLACE, "No matching word"]
    library = LocalCorpus(tuple(page_documents(A, "A", "a" * 64, pages)))
    task = Task(id="q", objective=GOAL, acceptance="Exact", library_ids=(A,), query=QUERY)
    baseline = library.search_ranked(QUERY, paper_ids=(A,))
    strict = library.search_ranked(
        QUERY.model_copy(update={"match": "all"}), paper_ids=(A,), procedure_goal=GOAL
    )
    assert len(strict.ranking.candidate_ids) == 11
    assert all(h.document.text not in (DEFAULT, PLACE) for h in strict.hits)
    assert all(h.document.text not in (DEFAULT, PLACE) for h in baseline.hits)
    worker = Researcher(
        Trace("test", tmp_path / "trace.jsonl"),
        corpus=library,
        procedure_focus=True,
        procedure_context_tokens=32_000,
    ).compile()
    actual = worker.invoke({"job": Job(task, max_attempts=1, budget_limit=1)})["outcomes"]["q"]
    assert actual.local_calls == 1 and len(actual.hits) == 8
    assert actual.hits[:5] == baseline.hits[:5]
    assert {DEFAULT, PLACE} <= {h.document.text for h in actual.hits[5:]}
    assert all(h.matched_terms and h.score > 0 for h in actual.hits)
    ledger = Ledger()
    ids = tuple(ledger.register_pdf(task.id, h) for h in actual.hits)
    assert all(ledger.verifies(k) for k in ids)
    result = TaskResult(task_id="q", status="completed", evidence_ids=ids)
    selected = retain_training_steps(
        tuple(ledger.evidence.values()), [(task, result)], ids[:5], extra=2
    )
    assert selected[:5] == ids[:5]
    assert {ledger.evidence[k].exact_span for k in selected[5:]} == {DEFAULT, PLACE}
