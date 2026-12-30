"""Cost targets, hardware timings and measured inference speed remain separate excerpts."""

import pytest
from test_evidence_focus import A, B, corpus

from researchos.contracts import SearchArgs
from researchos.tools.inference_cost import cost_choices, cost_question, row_leads
from researchos.tools.pdf_index import focus_procedures
from researchos.tools.procedure import study_query_limit

SEARCH = "核对网络结构、推理开销目标"
SPEED = "核对实际测速条件"
TERMS = ("architecture search", "latency", "FLOPs", "CPU")
TARGET = "We set our target latency as T = 60ms."
FLOPS = "Our FLOPs target is 300M."
MEASURE = "We directly measure the latency on mobile de-\nvices."
TIMING = "Table 7. Latency is measured with one CPU core. Alpha 0.25s Beta 0.38s"
SPACE = "We introduce a new search space"
DETAILS = SPACE + " to search operations per block."


@pytest.mark.parametrize("goal", [SEARCH, SPEED, "What is the measured latency?"])
def test_policy_keeps_the_original_limits_and_requires_approved_cost_terms(goal):
    assert cost_question(goal, TERMS)
    assert not cost_question(goal, ("speed", "GPU"))
    assert not cost_question(goal, ("latency",))
    assert study_query_limit(goal, TERMS, enabled=True, context=32000) == 8
    assert study_query_limit(goal, TERMS, enabled=True, context=31999) == 5
    assert study_query_limit(goal, TERMS, enabled=False, context=32000) == 5


def test_separate_target_from_measurement_and_prefer_an_operational_definition():
    spans = [
        ("paper", A, SPACE),
        ("device", A, MEASURE),
        ("limit", A, TARGET),
        ("compute", B, FLOPS),
        ("table", B, TIMING),
        ("detail", A, DETAILS),
    ]
    assert cost_choices(SEARCH, TERMS, spans) == ("limit", "compute", "detail")
    assert cost_choices(SPEED, TERMS, spans) == ("table", "device")
    assert not cost_choices("论文标题", TERMS, spans)


@pytest.mark.parametrize(
    "span",
    [
        TIMING.replace("CPU", "worker"),
        TIMING.replace("0.38s", "images"),
        TIMING.replace("Table 7.", "Figure 7."),
        TIMING.replace("0.38s", "Table 8. More results 0.42s"),
        TIMING.replace("is measured", "is not measured"),
        "The previous paper achieved a latency of 24ms.",
        "Our target latency was not reported.",
    ],
)
def test_generic_speed_and_cross_table_mentions_do_not_promote(span):
    assert not cost_choices(SEARCH, TERMS, [("x", A, span)])
    assert not cost_choices(SPEED, TERMS, [("x", A, span)])


def test_timing_table_can_use_a_spare_slot_but_never_displace_the_first_five():
    idx = corpus(["device"] * 8, ["device", TIMING])
    original = [0, 8, 1, 2, 3, 4, 5, 6, 7, 9]
    query = SearchArgs(terms=TERMS, match="any", limit=8)
    reordered = focus_procedures(original, idx.passages, SPEED, query)
    assert sorted(reordered) == sorted(original) and reordered[:5] == original[:5]
    assert 9 in reordered[:8]
    other = list(range(10))
    assert focus_procedures(other, idx.passages, SPEED, query) == other


def test_split_model_and_parameter_count_remain_bound_to_their_page():
    terms = ("Demo-A2", "Top-1", "parameters")
    row = "Backbone #Params FLOPs Top-1 Top-5\nDemo-A2 auto 7.2M 340M 74.2 91.0 65ms"
    start = row.index("340M")
    tail = row[start:] + "\nDemo-A3 auto 7.7M 444M 77.2 95.0 83ms"
    spans = [("tail", A, tail), ("row", A, row)]
    offsets = {"row": (7, 0), "tail": (7, start)}
    assert row_leads(terms, spans, offsets, 1) == ("row",)
    assert not row_leads(terms, spans, offsets, 0)
    assert not row_leads(terms[:-1], spans, offsets, 1)
    assert not row_leads(("Demo-A3", *terms[1:]), spans, offsets, 1)
    assert not row_leads(terms, spans, {**offsets, "row": (8, 0)}, 1)
    assert not row_leads(terms, spans, {**offsets, "row": (7, 1)}, 1)
    assert not row_leads(terms, [spans[0], ("row", B, row)], offsets, 1)
    assert not row_leads(terms, [spans[0], ("row", A, row.replace("74.2", "74.1"))], offsets, 1)
    assert not row_leads(terms, [*spans, ("dup", A, row)], {**offsets, "dup": (7, 0)}, 1)
