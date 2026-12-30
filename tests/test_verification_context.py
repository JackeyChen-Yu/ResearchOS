"""Local contract tests. No transport, generation, or evaluation scores."""

import json
from contextlib import closing
from types import SimpleNamespace

import pytest
from pydantic import ValidationError
from test_phase2_live import settings

from researchos.contracts import Claim, PaperStudy, ReportDraft, Request, SearchArgs
from researchos.evidence.ledger import Ledger
from researchos.evidence.report import discard_invalid
from researchos.persistence.library import page_documents
from researchos.persistence.run import RunStore
from researchos.providers.library import LibraryAdapter
from researchos.providers.papers import SemanticReview, Verdict
from researchos.providers.verification_context import indexed_context
from researchos.service import initialize_study, reserve_run_directory
from researchos.tools.pdf_index import PDFIndex


def material():
    ledger = Ledger()
    titles = {letter * 32: "Same academic title" for letter in "ab"}
    docs = tuple(
        doc
        for i, (key, title) in enumerate(titles.items())
        for doc in page_documents(key, title, str(i) * 64, [f"Definition {i}. Results."])
    )
    index = PDFIndex(docs)
    passages = []
    for key in titles:
        result = index.search_ranked(SearchArgs(terms=("Definition",), limit=1), paper_ids=(key,))
        evidence_id = ledger.register_pdf("t", result.hits[0])
        passages.append(ledger.evidence[evidence_id])
    first, second = (e.evidence_id for e in passages)
    draft = ReportDraft(
        summary_claims=(
            Claim(claim_id="A", kind="fact", text="First", evidence_ids=(first,)),
            Claim(claim_id="B", kind="inference", text="Both", evidence_ids=(second, first)),
        )
    )
    return titles, ledger.sources, passages, draft


def request(**kwargs):
    return Request(
        question="Definitions?",
        mode="live",
        paper_study=PaperStudy(identifiers=("2401.00001", "2401.00002"), **kwargs),
    )


@pytest.mark.parametrize("cap, expected", [(None, 32_000), (24_000, 24_000), (64_000, 64_000)])
def test_new_context_is_persisted_without_changing_overall_budget(tmp_path, cap, expected):
    original = request(max_context_tokens=cap)
    directory = reserve_run_directory(tmp_path)
    with closing(RunStore(directory / "run.sqlite3")) as store:
        initialize_study(directory, store, original, settings())
        exported = json.loads((directory / "request.json").read_bytes())
        assert json.loads(store.get("request")) == exported
    assert exported["paper_study"]["max_context_tokens"] == expected
    assert exported["max_model_calls"] == original.max_model_calls
    assert exported["max_estimated_tokens"] == original.max_estimated_tokens


def test_numbering_keeps_full_text_identity_and_claim_order():
    _, sources, passages, draft = material()
    items = [row.model_dump() for row in draft.iter_claims()]
    packed = indexed_context(items, passages, sources)
    assert packed["papers"] == {1: "Same academic title", 2: "Same academic title"}
    assert packed["claims"] == [
        ["A", "fact", "First", [1], None],
        ["B", "inference", "Both", [2, 1], None],
    ]
    for i, entry in enumerate(passages, 1):
        row = packed["cited_evidence"][i - 1]
        assert row == [i, i, 1, entry.locator.start, entry.locator.section, entry.exact_span]
    assert indexed_context(items, passages[:1], sources) is None
    assert indexed_context(items, passages * 2, sources) is None
    table = passages[1].locator.model_copy(update={"table_index": 1})
    mixed = [passages[0], passages[1].model_copy(update={"locator": table})]
    assert indexed_context(items, mixed, sources) is None


class RestrictedChat:
    max_context_tokens = 24_000

    def __init__(self, *, compact, capacity):
        self.compact, self.capacity = compact, capacity
        self.events = []
        self.sent = []
        self.trace = SimpleNamespace(emit=self.emit)

    def emit(self, *args, details):
        self.events.append(details)

    def fits(self, role, instruction, context, schema):
        if isinstance(context["claims"][0], list):
            return self.compact
        return len(context["claims"]) <= self.capacity

    def structured(self, role, instruction, context, schema, *, repair):
        assert not repair and self.fits(role, instruction, context, schema)
        self.sent.append(context)
        # Even an unsolicited verdict for an unsubmitted claim must be ignored.
        return SemanticReview(
            items=tuple(
                Verdict(claim_id=key, verdict="supported", reason="transport fixture")
                for key in ("A", "B")
            )
        )


@pytest.mark.parametrize("compact,capacity", [(True, 1), (False, 1), (False, 0), (True, 2)])
def test_fit_or_explain_without_extra_calls_or_unbound_verdicts(compact, capacity):
    titles, sources, passages, draft = material()
    chat = RestrictedChat(compact=compact, capacity=capacity)
    result = LibraryAdapter(chat, sources, request(), titles).verify(draft, passages, set())
    assert len(chat.sent) == int(capacity > 0)
    if compact and capacity < 2:
        assert chat.events[0]["original_fit"] == capacity
        assert len(chat.sent[0]["claims"]) == 2
        assert not result._not_sent
    elif capacity == 2:
        assert chat.sent[0]["papers"] == dict(enumerate(titles.values(), 1))
        assert [e["paper_index"] for e in chat.sent[0]["cited_evidence"]] == [1, 2]
    else:
        assert len(result.items) == capacity
        assert len(result._not_sent) == 2 - capacity
        assert "未送审" in discard_invalid(draft, result._not_sent).limitations[-1].text
        assert not set(result._not_sent) & {item.claim_id for item in result.items}
    assert "_not_sent" not in result.model_dump()
    with pytest.raises(ValidationError):
        SemanticReview.model_validate({"items": [], "_not_sent": {"A": "injected"}})
