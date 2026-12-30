"""Only original table fragments may be promoted; derived text is never a citation."""

import pytest
from test_balanced_study import BALANCED, pages

from researchos.contracts import Evidence, Locator, SearchArgs, Task, TaskResult
from researchos.evidence.ledger import Ledger
from researchos.tools.pdf_index import (
    PDFIndex,
    retain_split_tables,
    select_pdf_evidence,
    study_context_priorities,
    window_context_limit,
)
from researchos.tools.table_targets import Window, split_table_ids, table_targets

GOAL = "Table 12, Quartz model scores on Rainfall and Snow"
HEADER = "Rainfall Snow\nF1 F2 F3 F1 F2 F3\n"
ROW = "Quartz 0.1 0.2 0.3 0.4 0.5 0.6\n"
CAPTION = "Table 12: Predictions on test days.\n"
BRIDGE = "Granite 0.3 0.2 0.1 0.4 0.5 0.6\n"


def window(key, text, *, start=0, page=1, owner="a", structured=False):
    return Window(key, owner, text, "", structured, set(), page, start)


@pytest.mark.parametrize("caption_first", [False, True])
def test_data_and_caption_reunited_in_page_order_without_altering_either(caption_first):
    first = (CAPTION if caption_first else "") + HEADER
    second = ROW + ("" if caption_first else CAPTION)
    a, b = window("a", first + BRIDGE), window("b", BRIDGE + second, start=len(first))
    distractor = window("x", "Table 11: " + GOAL + "\n" + ROW + BRIDGE, page=3)
    assert table_targets(GOAL, [distractor, b, a]) == ("a", "b")
    assert b.text == BRIDGE + second
    assert table_targets(GOAL, [window("solo", first + BRIDGE + second)]) == ("solo",)


@pytest.mark.parametrize(
    "kwargs", [{"owner": "b"}, {"page": 2}, {"start": 300}, {"structured": True}]
)
def test_do_not_stitch_across_pages_owners_or_gaps(kwargs):
    a = window("a", HEADER + BRIDGE)
    b = window("b", BRIDGE + ROW + CAPTION, **({"start": len(HEADER)} | kwargs))
    assert table_targets(GOAL, [a, b]) != ("a", "b")


def test_ambiguous_fragments_and_unrelated_numbers_do_not_form_a_target():
    a = window("a", HEADER + BRIDGE)
    b = window("b", "broken" + ROW + CAPTION, start=len(HEADER))
    assert table_targets(GOAL, [a, b]) != ("a", "b")
    for text in (
        HEADER + ROW + "Table 120. Predictions",
        HEADER + ROW + "Table 12.1: Predictions",
        HEADER + ROW + "See Table 12: Predictions",
        CAPTION + HEADER,
        "A narrative about Quartz and Table 12.",
        CAPTION + "quartz results are missing",
        CAPTION + BRIDGE + BRIDGE,
    ):
        assert not table_targets(GOAL, [window("other", text)])
    assert not table_targets("What training corpus?", [window("x", HEADER + ROW + CAPTION)])


def test_beam_requires_setting_or_measurement_table():
    overview = window("a", "We vary beam size and check sensitivity for quartz.")
    value = window("b", "At inference, we set beam size to 7.")
    table = window("c", "Beam width for Quartz\n" + ROW + BRIDGE)
    assert not table_targets("Beam size for Quartz", [overview])
    assert table_targets("束宽 Beam width for Quartz", [overview, table]) == ("c",)
    assert table_targets("Beam size for Quartz", [overview, value]) == ("b",)


def test_combined_setting_retains_a_value_only_once_and_keeps_legacy_table_priority():
    goal = GOAL + " and beam width"
    a = window("a", HEADER + BRIDGE)
    b = window("b", BRIDGE + ROW + CAPTION, start=len(HEADER))
    c = window("c", "Quartz uses beam width 7.", page=2)
    noise = window("d", "Beam width for Quartz\n" + ROW + BRIDGE, page=3)
    assert table_targets(goal, [c, b, a]) == ("a", "b")
    assert table_targets(goal, [noise, c, b, a], include_settings=True) == ("a", "b", "c")
    assert table_targets(goal, [noise, b, a], include_settings=True) == ("a", "b")
    assert table_targets(GOAL, [c, b, a], include_settings=True) == ("a", "b")
    complete = window("full", HEADER + ROW + CAPTION + "Beam size is 7.")
    assert table_targets(goal, [complete], include_settings=True) == ("full",)


def test_index_and_context_share_choices_without_changing_candidate_pool_or_limit():
    noise = ["Table 12 Quartz Rainfall Snow scores. " * 6 + str(i) for i in range(6)]
    text = "Preamble " * 70 + "\n" + HEADER + BRIDGE * 8 + ROW + CAPTION
    index = PDFIndex(pages("a", *noise, text))
    query = SearchArgs(
        terms=("Quartz", "Rainfall", "Snow", "Table", "12", "Granite"), match="any", limit=3
    )
    old = index.search_ranked(query, study_goal=GOAL, **BALANCED)
    new = index.search_ranked(query, study_goal=GOAL, **BALANCED, explicit_targets=True)
    assert len(old.hits) == len(new.hits) == query.limit
    assert set(old.ranking.candidate_ids) == set(new.ranking.candidate_ids)
    assert new.hits[0].document.text == new.hits[1].document.text == text.strip()
    assert new.hits[0].start < new.hits[1].start
    ledger = Ledger()
    ids = tuple(ledger.register_pdf("first", hit) for hit in new.hits)
    assert ids == new.ranking.returned_ids
    task = Task(id="first", objective=GOAL, acceptance="", query=query)
    result = TaskResult(task_id="first", status="completed", evidence_ids=ids)
    prefs = study_context_priorities(
        ledger.independent(ids), [(task, result)], **BALANCED, explicit_targets=True
    )
    assert prefs[:2] == ids[:2]
    assert all(ledger.verifies(key) for key in ids)
    assert window_context_limit(2, ledger.independent(ids), prefs) == 9
    assert window_context_limit(2, ledger.independent(ids), prefs[:1]) == 8
    assert window_context_limit(2, ledger.independent(ids), [ids[1]] * 8) == 8
    split = list(ledger.independent(ids))
    assert split_table_ids(GOAL, split[::-1]) == [(ids[0], ids[1])]
    assert not split_table_ids(GOAL, split[1:])
    assert not split_table_ids("Beam size for Quartz", split)
    split[0] = split[0].model_copy(update={"snapshot_id": "different"})
    assert window_context_limit(2, split, prefs) == 8
    assert not split_table_ids(GOAL, split)


def test_combined_retrieval_and_context_preserve_bound_and_original_ids():
    goal = GOAL + " and beam size"
    noise = ["Quartz Rainfall Snow scores. " * 6 + str(i) for i in range(5)]
    text = "Preamble " * 70 + "\n" + HEADER + BRIDGE * 8 + ROW + CAPTION
    setting = "Quartz uses beam size 7."
    index = PDFIndex(pages("a", *noise, text, setting))
    query = SearchArgs(
        terms=("Quartz", "Rainfall", "Snow", "Table", "12", "Granite"), match="any", limit=3
    )
    options = {**BALANCED, "explicit_targets": True, "combined_targets": True}
    raw = index.search_ranked(query)
    ranked = index.search_ranked(query, study_goal=goal, **options)
    assert len(ranked.hits) == query.limit
    assert set(raw.ranking.candidate_ids) == set(ranked.ranking.candidate_ids)
    assert [h.document.text for h in ranked.hits] == [text.strip(), text.strip(), setting]
    ledger = Ledger()
    ids = tuple(ledger.register_pdf("first", hit) for hit in ranked.hits)
    task = Task(id="first", objective=goal, acceptance="", query=query)
    result = TaskResult(task_id="first", status="completed", evidence_ids=ids[::-1])
    prefs = study_context_priorities(ledger.independent(ids), [(task, result)], **options)
    assert prefs == ids


def fragment(owner, key, text, offset=0, page=1):
    return Evidence(
        evidence_id=owner + key,
        source_id=owner,
        snapshot_id=f"{owner}-{page}",
        exact_span=text,
        task_id="first",
        locator=Locator(start=offset, end=offset + len(text), page=page),
    )


@pytest.mark.parametrize("reverse", [True, False])
def test_supplement_does_not_displace_the_other_half_outside_the_cut(reverse):
    head = [fragment(owner, "h", HEADER + BRIDGE) for owner in "ab"]
    tail = [fragment(owner, "r", BRIDGE + ROW + CAPTION, len(HEADER)) for owner in "ab"]
    if reverse:
        head, tail = tail, head
    noise = [fragment("a", str(i), f"other setting {i}", page=i + 2) for i in range(6)]
    entries = noise[:2] + head + noise[2:] + tail
    keys = tuple(e.evidence_id for e in entries)
    results = [TaskResult(task_id="first", status="completed", evidence_ids=keys)]
    assert window_context_limit(2, entries, keys) == 8
    prefs, cap = retain_split_tables(GOAL, entries, results, keys, 2)
    assert cap == 10
    assert set(prefs[:6]) == set(keys[:4] + keys[-2:])
    kept = select_pdf_evidence(entries, results, cap, preferred=prefs)
    assert {e.evidence_id for e in kept} == set(keys)
    assert retain_split_tables("Method only", entries, results, keys, 2) == (keys, 8)
    truncated = [TaskResult(task_id="first", status="completed", evidence_ids=keys[:8])]
    assert retain_split_tables(GOAL, entries, truncated, keys[:8], 2) == (keys[:8], 8)


def test_companion_limit_is_per_paper_even_if_two_pages_are_split():
    entries = [fragment("a", str(i), HEADER + BRIDGE, page=i) for i in (1, 2)]
    entries.extend(
        fragment("a", f"row{i}", BRIDGE + ROW + CAPTION, len(HEADER), page=i) for i in (1, 2)
    )
    keys = tuple(e.evidence_id for e in entries)
    results = [TaskResult(task_id="first", status="completed", evidence_ids=keys)]
    assert retain_split_tables(GOAL, entries, results, keys, 2)[1] == 9
