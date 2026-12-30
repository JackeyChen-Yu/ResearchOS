"""Experimental conditions must not migrate across pages, papers or task types."""

import pytest
from test_evidence_focus import A, B, corpus
from test_procedure_focus import piece

from researchos.contracts import SearchArgs, Task, TaskResult
from researchos.tools.experimental_setup import setup_candidates, setup_choices, setup_question
from researchos.tools.method_context import retain_implementation_pair
from researchos.tools.pdf_index import focus_procedures
from researchos.tools.procedure import study_query_limit

COMPONENT = "核对 adapter 在编码器中的插入位置"
SETUP = "核对训练设置"
PARAMS = ("learning rate", "batch size", "training settings")
USE = ("adapter", "encoder", "optimizer")
LOCATION = "The adapter is inserted after the first projection."
SUBSTITUTION = "We replace the adapter with a mixer using the same configuration."
SECONDARY = "The optimizer has momentum 0.8. The batch size is 64 and learning rate is 0.3."
MAIN = "The learning rate is set to 0.01. Batch size of 128 is used."
HEAD = "Our main training settings. " + MAIN[:20]


def select(goal, terms, spans, offsets=None, top=5):
    return setup_choices(goal, terms, spans, offsets or {}, top)


@pytest.mark.parametrize(
    "goal,terms,expected",
    [
        (COMPONENT, USE, True),
        ("Where is the adapter inserted?", USE, True),
        ("Where were modules inserted?", ("modules",), False),
        ("学习率是多少", PARAMS, True),
        ("两组训练 Vision-30 的设置", PARAMS, True),
        ("accuracy", PARAMS, False),
        (SETUP, ("data augmentation", "unsupervised"), False),
    ],
)
def test_scope(goal, terms, expected):
    assert setup_question(goal, terms) == expected
    assert study_query_limit(goal, terms, enabled=True, context=24000) == 5
    assert study_query_limit(goal, terms, enabled=False, context=32000) == 5


@pytest.mark.parametrize(
    "text",
    [
        "If we insert the adapter after the first activation, would accuracy improve?",
        "Related work: the adapter is inserted after the first projection.",
        "An attention module is inserted after the first projection.",
        "The adapter is evaluated after the test.",
        "The adapter score is reported before runtime.",
        "Our inputs were normalized.",
    ],
)
def test_placement_excludes_hypotheses_and_unmatched_names(text):
    assert not select(COMPONENT, USE, [("x", A, text)])


def test_placement_is_one_per_owner():
    spans = [("x", A, SUBSTITUTION), ("y", A, LOCATION), ("z", B, LOCATION)]
    assert select(COMPONENT, USE, spans) == ("x", "z")
    assert select("What is the speed?", USE, spans) == ()


def test_two_measurements_in_the_same_experiment_and_page_beat_unrelated_parameters():
    spans = [("head", A, HEAD), ("another", A, SECONDARY), ("main", A, MAIN)]
    coordinates = {"head": (3, 0), "another": (7, 0), "main": (3, len(HEAD) - 20)}
    assert select(SETUP, PARAMS, spans, coordinates) == ("main", "head")
    for page, start in [(4, len(HEAD) - 20), (3, len(HEAD)), (3, 0)]:
        modified = {**coordinates, "main": (page, start)}
        assert select(SETUP, PARAMS, spans, modified) == ("another",)
    assert select(SETUP, PARAMS, [("head", B, HEAD), *spans[1:]], coordinates) == ("another",)
    assert select(SETUP, PARAMS, [spans[1], spans[0], spans[2]], coordinates, top=1) == ("another",)


@pytest.mark.parametrize(
    "text",
    [
        "Our learning rate is 0.1. Another learning rate is 0.2.",
        "The batch size and learning rate were tuned over 10 epochs.",
        "Ablation study. We have a batch size of 16 and a learning rate of 0.2.",
        "The model converged after reducing the learning rate at 100 and 200 epochs.",
    ],
)
def test_incidental_training_terms_do_not_promote(text):
    assert not select(SETUP, PARAMS, [("x", A, text)])


def test_implementation_phrases_bind_to_the_operation_and_equation():
    terms = ("weighted mean", "spectral projection", "filter width")
    spans = [
        (
            "other",
            A,
            "Earlier work is implemented by interpolation. The weighted mean is unrelated.",
        ),
        ("similar", A, "This is achieved using an unweighted mean."),
        ("formula", A, "This is implemented by projection with filter width k, i.e., y = Wx."),
        ("direct", B, "This is achieved by using a weighted mean of our samples."),
    ]
    assert select("如何计算", terms, spans) == ("formula", "direct")
    assert select("训练设置", terms, spans) == ()


def test_top_five_and_owners_survive_local_reranking():
    index = corpus(["encoder optimizer adapter"] * 10 + [LOCATION], [SUBSTITUTION])
    query = SearchArgs(terms=USE, match="any", limit=8)
    original = list(range(12))
    result = focus_procedures(original, index.passages, COMPONENT, query)
    assert result[:5] == original[:5] and sorted(result) == original
    assert 10 in result[:8] and 11 not in result[:8]
    assert (
        focus_procedures(original, index.passages, COMPONENT, query.model_copy(update={"limit": 5}))
        == original
    )


FORM_GOAL = "比较甲、乙如何计算滤波响应"
NAMES = ("spectral projection", "weighted mean", "filter width")
PLAIN = "This is implemented by spectral projection."
EQUATION = "This is implemented by spectral projection, i.e., z = Wy."
OTHER = "This is achieved by using a weighted mean of pixels."


def test_exact_implementation_with_equation_beats_prose_without_guessing_names():
    spans = [
        ("earlier", A, PLAIN),
        ("other", B, OTHER),
        ("equation", A, EQUATION),
        ("tie", A, EQUATION),
    ]
    pair = ("equation", "other")
    assert setup_candidates(FORM_GOAL, NAMES, spans, {}, 5) == (pair, pair)
    assert setup_candidates(FORM_GOAL, NAMES, spans[2:], {}, 5) == (("equation",), ())
    weak = [spans[1], ("partial", A, "This is achieved by projection with width k = 3.")]
    assert not setup_candidates(FORM_GOAL, NAMES, weak, {}, 5)[1]


def test_pair_shares_spare_slots_only_when_both_sources_have_protected_hits():
    index = corpus([PLAIN] * 8 + [EQUATION], ["other", OTHER])
    original = [0, 9, *range(1, 9), 10]
    query = SearchArgs(terms=NAMES, match="any", limit=8)
    changed = focus_procedures(original, index.passages, FORM_GOAL, query)
    assert sorted(original) == sorted(changed) and changed[:5] == original[:5]
    assert {8, 10} <= set(changed[:8])
    unbalanced = list(range(11))
    assert 10 not in focus_procedures(unbalanced, index.passages, FORM_GOAL, query)[:8]


def test_implementation_pairs_group_pages_by_paper_and_preserve_ranked_leads():
    query = SearchArgs(terms=NAMES, match="any", limit=8)
    task = Task(id="m", objective=FORM_GOAL, acceptance="formula", library_ids=(A, B), query=query)
    entries = [
        piece("intro", 0, PLAIN, source_id=A, snapshot_id="first"),
        piece("lead", 0, "Outline of the procedure", source_id=B, snapshot_id="second"),
        piece("body", 0, EQUATION, source_id=A, snapshot_id="third"),
        piece("other", 0, OTHER, source_id=B, snapshot_id="fourth"),
    ]
    result = TaskResult(
        task_id="m", status="completed", evidence_ids=tuple(e.evidence_id for e in entries)
    )
    for cap, expected in [(2, ()), (3, ("body", "other")), (4, ("body", "other", "lead"))]:
        assert retain_implementation_pair(entries, [(task, result)], ("intro",), cap) == (
            "intro",
            *expected,
        )
    assert not retain_implementation_pair(entries[:-1], [(task, result)], (), 4)
    narrow = task.model_copy(update={"query": query.model_copy(update={"limit": 5})})
    assert not retain_implementation_pair(entries, [(narrow, result)], (), 4)
