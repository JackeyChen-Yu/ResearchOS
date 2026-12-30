"""Opt-in selector tests. No providers, model weights, labels or archived answers."""

import pytest
from pydantic import ValidationError

from researchos.contracts import PaperStudy, Plan, Request, SearchArgs, Task, TaskResult
from researchos.evidence.ledger import Ledger
from researchos.graph.workflow import Workflow
from researchos.persistence.library import page_documents
from researchos.tools.pdf_index import WINDOW, PDFIndex, focus_context_priorities, focus_definition

A = "a" * 32
B = "b" * 32
TITLE = "Meaning Meaning Meaning. contact@example.org"
BODY = "Meaning. We call the first condition growth. We call the second condition decay."
GOAL = "How do we distinguish the two conditions?"
QUERY = SearchArgs(terms=("meaning",), limit=1)


def study(**extra):
    return PaperStudy(identifiers=("arxiv:9912.99991v1",), sources=(), **extra)


def test_default_stays_unserialized_and_rejects_implicit_enablement():
    assert "evidence_focus" not in study().model_dump()
    assert "evidence_focus" not in study(evidence_focus=False).model_dump_json()
    assert study(evidence_focus=True).model_dump()["evidence_focus"] is True
    for invalid in (1, "true", "false", None):
        with pytest.raises(ValidationError):
            study(evidence_focus=invalid)


def corpus(first, second=()):
    docs = page_documents(A, "First", "a" * 64, list(first))
    if second:
        docs = (*docs, *page_documents(B, "Other", "b" * 64, list(second)))
    return PDFIndex(docs)


def test_scoped_search_swaps_one_window_without_rewriting_scores_or_origin():
    index = corpus([TITLE, BODY], [BODY])
    old = index.search_ranked(QUERY, paper_ids=(A,))
    new = index.search_ranked(QUERY, paper_ids=(A,), focus_goal=GOAL)
    assert old.ranking.returned_ids == (index.passages[0].evidence_id,)
    assert new.ranking.returned_ids == (index.passages[1].evidence_id,)
    assert new.ranking.candidate_ids == old.ranking.candidate_ids[::-1]
    assert new.ranking.relevance_ranks == (2,)
    assert len(old.hits) == len(new.hits) == 1 and new.hits[0].document.pdf.paper_id == A
    assert index.search_ranked(QUERY, paper_ids=(A,)) == old
    book = Ledger()
    key = book.register_pdf("study", new.hits[0])
    assert book.verifies(key) and book.evidence[key].exact_span == BODY
    assert len(book.evidence[key].exact_span) <= WINDOW


def test_no_unrelated_substitution_or_cross_paper_coverage_loss():
    index = corpus([TITLE], [BODY])
    assert focus_definition([0, 1], index.passages, GOAL, 1) == [0, 1]
    index = corpus([TITLE, BODY])
    for goal in ("", "Report sample sizes"):
        assert focus_definition([0, 1], index.passages, goal, 1) == [0, 1]
    assert focus_definition([0], index.passages, GOAL, 1) == [0]
    assert focus_definition([0, 1], index.passages, GOAL, 0) == [0, 1]
    for text in (TITLE + "\nAbstract: evidence", "Meaning studied across institutions."):
        current = corpus([text, BODY])
        assert focus_definition([0, 1], current.passages, GOAL, 1) == [0, 1]
    current = corpus([TITLE, "We call the first condition common."])
    assert focus_definition([0, 1], current.passages, GOAL, 1) == [0, 1]
    current = corpus([TITLE, "条件甲定义为增长，条件乙定义为下降。"])
    assert focus_definition([0, 1], current.passages, "区分两种条件", 1) == [1, 0]
    order = list(range(33))
    current = corpus([TITLE] * 32 + [BODY])
    assert focus_definition(order, current.passages, GOAL, 1) == order


def test_preselection_uses_only_returned_spans_and_one_new_gap_hit():
    index = corpus([TITLE, BODY, "Meaning tradeoff", "Meaning follow-up", "Meaning alternative"])
    book = Ledger()
    search = index.search_ranked(QUERY.model_copy(update={"limit": 5}))
    returned = {h.document.text: book.register_pdf("test", h) for h in search.hits}
    a, b, c, d, e = (returned[p.doc.text] for p in index.passages)
    first = Task(id="first", objective=GOAL, acceptance="Evidence", query=QUERY, library_ids=(A,))
    last = Task(id="next", objective="limitation", acceptance="Evidence", query=QUERY)
    earlier = TaskResult(
        task_id=first.id,
        status="completed",
        evidence_ids=(a, b, c, e),
        relevance_ranks=(1, 21, 2, 30),
    )
    gap = TaskResult(
        task_id=last.id, status="completed", evidence_ids=(a, d, e), relevance_ranks=(1, 17, 18)
    )
    entries = book.independent(tuple(returned.values()))
    priority = focus_context_priorities(entries, [(last, gap), (first, earlier)], {"next"})
    assert priority[:2] == (b, d) and a not in priority and priority.index(c) < priority.index(e)
    assert (
        focus_context_priorities(entries, [(last, gap), (first, earlier)], {"next"}, (e,))[0] == e
    )
    workflow = Workflow.__new__(Workflow)
    workflow.ledger = book
    base = Request(mode="live", question="Review", paper_study=study(), library_ids=(A,))
    state = {
        "plans": (Plan(version=1, tasks=(first,)), Plan(version=2, tasks=(last,))),
        "request": base,
        "evidence_ids": tuple(returned.values()),
        "results": {"first": earlier, "next": gap},
    }
    assert tuple(item.evidence_id for item in workflow.evidence(state, 2)) == (a, c)
    state["request"] = base.model_copy(update={"paper_study": study(evidence_focus=True)})
    assert tuple(item.evidence_id for item in workflow.evidence(state, 2)) == (b, d)
    assert workflow.evidence(state, 0) == ()


@pytest.mark.parametrize("reverse", [False, True])
def test_competing_supplement_passages_do_not_displace_earlier_evidence(reverse):
    index = corpus(
        ["Meaning theory", "Meaning results"], ["Meaning base", "Meaning gap", "Meaning test"]
    )
    book = Ledger()
    search = index.search_ranked(QUERY.model_copy(update={"limit": 5}))
    keys = {h.document.text: book.register_pdf("study", h) for h in search.hits}
    a, b, c, d, e = (keys[p.doc.text] for p in index.passages)
    initial = Task(id="base", objective="Review", acceptance="Support", query=QUERY)
    first = initial.model_copy(update={"id": "extra"})
    second = initial.model_copy(update={"id": "more"})
    old = TaskResult(
        task_id=initial.id, status="completed", evidence_ids=(a, c, b), relevance_ranks=(1, 2, 3)
    )
    gap = TaskResult(
        task_id=first.id, status="completed", evidence_ids=(a, d), relevance_ranks=(2, 7)
    )
    more = TaskResult(
        task_id=second.id, status="completed", evidence_ids=(b, e), relevance_ranks=(3, 9)
    )
    supplementary = [(first, gap), (second, more)]
    if reverse:
        supplementary.reverse()
    entries = book.independent(tuple(keys.values()))
    tasks = [*supplementary, (initial, old)]
    preferred = focus_context_priorities(entries, tasks, {"extra", "more"})
    assert preferred[:3] == (a, c, b)
    assert preferred == focus_context_priorities(entries, tasks, set())
    # A genuinely new passage reported twice is still only one new item.
    repeated = more.model_copy(update={"evidence_ids": (b, d)})
    duplicate = [(first, gap), (second, repeated), (initial, old)]
    assert focus_context_priorities(entries, duplicate, {"extra", "more"})[0] == d
    # A repeated passage from an earlier round gets no novelty bonus.
    known = gap.model_copy(update={"evidence_ids": (a, b)})
    assert focus_context_priorities(entries, [(first, known), (initial, old)], {"extra"})[0] == a
