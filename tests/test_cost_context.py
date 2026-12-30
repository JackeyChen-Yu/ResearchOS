"""A recovered model row cannot evict the other model's directly labelled primary result."""

import pytest
from test_evidence_focus import A, B
from test_procedure_focus import piece

from researchos.contracts import SearchArgs, Task, TaskResult
from researchos.tools.inference_cost import comparison_cost_rows
from researchos.tools.method_context import retain_cost_rows

TERMS = ("Alpha-Z2", "Beta-Y1", "Top-1 accuracy", "parameters", "FLOPs")
ROW = "Model Top-1 Acc. Top-5 Acc. #Params #FLOPs\nBeta-Y1 74.0% 90.0% 5.4M 1x 0.35B 1x"
GOAL = "Here we optimize FLOPs rather than la-\ntency. We call the resulting model Beta-Y1."


@pytest.mark.parametrize(
    "text",
    [
        ROW.replace("Beta-Y1", "Beta-Y10"),
        ROW.replace("Top-1 ", "Top-10 "),
        ROW.replace("#FLOPs", "latency"),
        ROW.replace("0.35B", "0.35"),
        ROW.replace("5.4M", "5.4"),
        ROW.replace("Params", "latency"),
        ROW.replace("\n", "\nTable 3. Original results\n"),
        ROW + "\n" + ROW,
    ],
)
def test_incomplete_or_ambiguous_rows_are_not_promoted(text):
    assert not comparison_cost_rows(TERMS, [("other", A, text)], design=False)


def test_explicit_objective_is_separate_from_the_actual_result():
    spans = [("goal", B, GOAL), ("row", B, ROW)]
    assert comparison_cost_rows(TERMS, spans, design=False) == ("row",)
    assert comparison_cost_rows(TERMS, spans, design=True) == ("row", "goal")
    assert not comparison_cost_rows(TERMS[1:], spans, design=True)
    assert not comparison_cost_rows(TERMS[:-1], spans, design=True)
    assert not comparison_cost_rows(TERMS, [("goal", A, GOAL + " Compare Alpha-Z2.")], design=True)
    assert not comparison_cost_rows(TERMS, [("a", A, ROW), ("b", A, ROW)], design=True)


def test_pair_context_preserves_existing_order_scope_and_capacity():
    terms = SearchArgs(terms=TERMS, match="any", limit=8)
    result = Task(id="r", objective="results", acceptance="check", library_ids=(A, B), query=terms)
    cost = Task(
        id="c",
        objective="网络结构与推理开销",
        acceptance="check",
        library_ids=(A, B),
        query=SearchArgs(terms=("architecture search", "latency"), match="any", limit=8),
    )
    rows = [piece("goal", 0, GOAL), piece("row", 500, ROW)]

    def keep(task=cost, limit=3):
        tasks = [
            (result, TaskResult(task_id="r", status="completed", evidence_ids=("row",))),
            (task, TaskResult(task_id="c", status="completed", evidence_ids=("goal",))),
        ]
        return retain_cost_rows(rows, tasks, ("alpha",), limit)

    assert keep() == ("alpha", "row", "goal")
    assert keep(limit=2) == ("alpha", "row")
    assert keep(limit=1) == ("alpha",)
    assert keep(cost.model_copy(update={"library_ids": (B,)})) == ("alpha", "row")
    assert keep(cost.model_copy(update={"objective": "Latency on a mobile device"})) == (
        "alpha",
        "row",
    )
