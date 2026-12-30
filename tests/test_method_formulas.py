"""Bounded formula selection on actual returned spans. No network or model replies."""

import pytest
from test_evidence_focus import A, corpus, study

from researchos.contracts import Plan, Request, SearchArgs, Task, TaskResult
from researchos.evidence.ledger import Ledger
from researchos.graph.workflow import Workflow
from researchos.tools.method_context import retain_formulas
from researchos.tools.procedure import explains_formula, formula_terms

GOAL = "How is the quantity computed?"
QUERY = SearchArgs(terms=("consistency", "signal power", "model"), match="any", limit=8)
FORMULA = "The consistency score is computed as C = |V| / |S|, where S counts all trials."


@pytest.mark.parametrize(
    ("goal", "term", "span"),
    [
        (GOAL, "consistency", FORMULA),
        ("公式", "signal power", "Signal pow-\ner P = ∑ xi²"),
        ("指标加权", "误差", "误差计算公式为 L = f(y) − y，其中 y 为标注值。"),
        ("Weighting", "density", "We use density d = exp(x), where x is the state."),
    ],
)
def test_explained_equations(goal, term, span):
    assert explains_formula(span, formula_terms(goal, (term,)))


@pytest.mark.parametrize(
    "span",
    [
        "consistency = 0.91",
        "consistency = 0.91 where we use 100 trials",
        "consistency = 0.91, where quality is measured with f(x)",
        "consistency = 0.95. The metric x is y/z where x measures intensity.",
        "consistency = 0.95, another value T = x/y where y denotes time",
        "inconsistency X = x/y where x denotes the support",
        "consistency is unrelated. Another variable X = ∑ w",
        "consistency but not precision X = ∑ w",
        "X = ∑ w. We then compute consistency.",
        "consistency != ∑ w",
        "consistency <= ∑ w",
        "consistency == ∑ w",
        "model X = ∑ w",
    ],
)
def test_ordinary_results_and_other_names_do_not_trigger(span):
    assert not explains_formula(span, formula_terms(GOAL, QUERY.terms))
    assert not formula_terms("Compare headline results", QUERY.terms)


def test_formula_in_lower_ranked_hits_keeps_every_selected_span():
    index = corpus([f"consistency signal power model {n}" for n in range(6)] + [FORMULA] * 2)
    book = Ledger()
    hits = index.search_ranked(QUERY, paper_ids=(A,))
    ids = tuple(book.register_pdf("q", h) for h in hits.hits)
    assert len(ids) == 8
    entries = tuple(book.evidence[key] for key in ids)
    formulas = tuple(item.evidence_id for item in entries if item.exact_span == FORMULA)
    selected = tuple(key for key in ids if key not in formulas)
    task = Task(id="q", objective=GOAL, acceptance="Explain", query=QUERY, library_ids=(A,))
    result = TaskResult(task_id="q", status="completed", evidence_ids=ids)
    assert len(formulas) == 2
    assert retain_formulas(entries, [(task, result)], selected, extra=3) == (*selected, formulas[0])
    assert retain_formulas(entries, [(task, result)], selected, extra=0) == selected
    unscoped = task.model_copy(update={"library_ids": None})
    assert retain_formulas(entries, [(unscoped, result)], selected, extra=2) == selected
    missing = result.model_copy(update={"evidence_ids": selected})
    assert retain_formulas(entries, [(task, missing)], selected, extra=2) == selected
    assert all(book.verifies(key) for key in ids)


def test_method_formula_reserve_obeys_caller_and_token_caps():
    index = corpus([f"consistency signal power model {n}" for n in range(9)] + [FORMULA])
    book = Ledger()
    hits = index.search_ranked(QUERY.model_copy(update={"limit": 10}), paper_ids=(A,))
    ids = tuple(book.register_pdf("q", h) for h in hits.hits)
    formula = next(key for key in ids if book.evidence[key].exact_span == FORMULA)
    others = [key for key in ids if key != formula]
    task = Task(id="q", objective=GOAL, acceptance="Explain", query=QUERY, library_ids=(A,))
    second = task.model_copy(update={"id": "b", "objective": "Other"})
    flow = Workflow.__new__(Workflow)
    flow.ledger = book
    state = {
        "plans": (Plan(version=1, tasks=(task, second)),),
        "evidence_ids": ids,
        "results": {
            "q": TaskResult(task_id="q", status="completed", evidence_ids=(*others[:7], formula)),
            "b": TaskResult(task_id="b", status="completed", evidence_ids=tuple(others[4:])),
        },
    }

    def select(cap=32_000, limit=None, enabled=True):
        state["request"] = Request(
            mode="live",
            question="Review",
            library_ids=(A,),
            paper_study=study(procedure_focus=enabled, max_context_tokens=cap),
        )
        return tuple(item.evidence_id for item in flow.evidence(state, limit))

    base = select(enabled=False)
    assert len(base) == 8 and formula not in base
    assert select() == (*base, formula)
    assert select(cap=24_000) == select(limit=8) == base
