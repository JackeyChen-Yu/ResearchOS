"""Approval order must survive a reversed retrieval, fitting, and claim correction."""

import json
from types import SimpleNamespace

import pytest
from test_verification_context import material, request

from researchos.contracts import Review
from researchos.providers.chat import ModelError
from researchos.providers.claim_revision import Revision
from researchos.providers.library import LibraryAdapter
from researchos.providers.study_conditions import numeric_guidance
from researchos.providers.verification_context import indexed_context


class Captured(Exception):
    pass


def test_numeric_instructions_apply_only_to_requested_calculations():
    question = "两种演算法的准确率差多少个百分点？"
    assert "terms" in numeric_guidance(question, "planner")
    assert "差值" in numeric_guidance("How much higher was the accuracy?", "writer")
    assert "小数完整性" in numeric_guidance(question, "critic")
    assert "同一页" in numeric_guidance(question, "verify")
    for role in ("writer", "planner", "critic", "verify"):
        assert not numeric_guidance("What limitations do the authors list?", role)


def test_calculation_and_correction_share_the_same_verification_rules():
    titles, sources, passages, draft = material()
    q = "两项准确率相差多少？"
    chat = Wire()
    adapter = LibraryAdapter(
        chat, sources, request(procedure_focus=True).model_copy(update={"question": q}), titles
    )
    review = Review(task_id="t", verdict="supported", summary="test", stop_recommendation=True)
    for role, operation in (
        ("planner", lambda: adapter.plan(q)),
        ("critic", lambda: adapter.review(q, passages)),
        ("writer", lambda: adapter.write(q, passages, review)),
        ("writer", lambda: adapter.correct_claims(q, passages, Revision(draft, {"A": "test"}))),
        ("verify", lambda: adapter.verify(draft, passages, set())),
    ):
        with pytest.raises(Captured):
            operation()
        assert numeric_guidance(q, role) in chat.instruction


class Wire:
    max_context_tokens = 32_000
    trace = SimpleNamespace(emit=lambda *_args, **_kwargs: None)

    def __init__(self, compact=False):
        self.compact = compact

    def fits(self, role, instruction, body, schema):
        return not self.compact or isinstance(body["claims"][0], list)

    def structured(self, role, instruction, body, schema, **kwargs):
        self.body = body
        self.instruction = instruction
        raise Captured


@pytest.mark.parametrize("procedure", [True, False])
def test_same_titles_have_position_even_when_retrieved_backwards(procedure):
    titles, sources, passages, draft = material()
    chat = Wire()
    adapter = LibraryAdapter(chat, sources, request(procedure_focus=procedure), titles)
    passages.reverse()
    review = Review(task_id="t", verdict="supported", summary="checked", stop_recommendation=True)
    for action in [
        lambda: adapter.plan("Which paper?"),
        lambda: adapter.review("Which paper?", passages),
        lambda: adapter.write("Which paper?", passages, review),
        lambda: adapter.correct_claims("Which paper?", passages, Revision(draft, {"A": "check"})),
        lambda: adapter.verify(draft, passages, set()),
    ]:
        with pytest.raises(Captured):
            action()
        body = chat.body
        assert body["papers"] == dict(enumerate(titles.values(), 1))
        assert not any(k in json.dumps(body) for k in titles)
        if rows := body.get("evidence") or body.get("cited_evidence"):
            assert [r["paper_index"] for r in rows] == [2, 1]
            assert [r["text"] for r in rows] == [e.exact_span for e in passages]
            assert all("title" not in r for r in rows)


def test_numbered_review_preserves_original_owner_after_omissions():
    titles, sources, passages, draft = material()
    chat = Wire(compact=True)
    adapter = LibraryAdapter(chat, sources, request(procedure_focus=True), titles)
    with pytest.raises(Captured):
        adapter.verify(draft, passages[::-1], set())
    body = chat.body
    assert [r[:2] for r in body["cited_evidence"]] == [[1, 2], [2, 1]]
    assert body["claims"][0][3] == [2] and body["claims"][1][3] == [1, 2]
    items = [
        {
            "claim_id": "B",
            "kind": "fact",
            "text": "second",
            "evidence_ids": [passages[1].evidence_id],
        }
    ]
    packed = indexed_context(items, passages[1:], sources, paper_map=titles)
    assert packed["papers"] == {2: "Same academic title"}
    assert packed["cited_evidence"][0][:2] == [1, 2]


def test_bidi_title_uses_structural_owner_and_fails_closed_on_mismatch():
    titles, sources, passages, draft = material()
    key = next(iter(titles))
    original = titles[key]
    titles[key] = "\u202e" + original
    source_id = passages[0].source_id
    sources[source_id] = sources[source_id].model_copy(update={"title": titles[key]})
    chat = Wire()
    adapter = LibraryAdapter(chat, sources, request(procedure_focus=True), titles)
    with pytest.raises(Captured):
        adapter.verify(draft, passages, set())
    assert chat.body["papers"][1] == original and titles[key].startswith("\u202e")
    assert sources[source_id].title == titles[key]
    bad = {**titles, key: "Wrong title"}
    adapter = LibraryAdapter(chat, sources, request(procedure_focus=True), bad)
    with pytest.raises(ModelError):
        adapter.review("q", passages)
    with pytest.raises(ModelError):
        adapter.verify(draft, passages, set())
    assert (
        indexed_context(
            [c.model_dump() for c in draft.iter_claims()], passages, sources, paper_map=bad
        )
        is None
    )
