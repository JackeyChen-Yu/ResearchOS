"""Synthetic PDFs through the real request serializer, captured by an offline transport."""

import json
from contextlib import closing
from hashlib import sha256
from io import BytesIO

import httpx
import pytest
from pypdf import PdfWriter
from test_adaptive_study import read_request
from test_paper_study import ALPHA, BETA, study
from test_pdf_research import model_contract
from test_phase2_live import output
from test_procedure_policy import fixture
from test_row_alignment import _pdf

from researchos import service
from researchos.api.views import citation_export
from researchos.contracts import Claim, ReportDraft
from researchos.evidence.ledger import Ledger
from researchos.evidence.row_context import RowContext
from researchos.persistence.library import LibraryPaper, page_documents
from researchos.persistence.run import RunStore
from researchos.providers.chat import ChatClient, ModelError
from researchos.providers.library import LibraryAdapter
from researchos.providers.study_conditions import CHECK_CONDITIONS, CONDITIONS, WRITE_CONDITIONS
from researchos.storage import Trace, write_json
from researchos.tools.pdf_index import extract_pages

CAP = 12_000
HINT = {"line": "without pooling 0.8", "above": "Pool model 0.9"}


def capture(http):
    data = json.loads(http.content)
    role, body = read_request(http)
    size = len(json.dumps(data, sort_keys=True, ensure_ascii=False).encode())
    assert size + data["max_tokens"] <= CAP
    return role, data["messages"][0]["content"], body


def store_pdf(library):
    paper = library.add(LibraryPaper(title="Alpha", arxiv_id=ALPHA + "v1"))
    return library.put_pdf(_pdf(), paper_id=paper.id)


def respond_to_plan():
    return output({"queries": [{"objective": "Find results", "terms": ["pooling"]}]})


@pytest.mark.parametrize("enabled", [True, False])
def test_wire_hints_are_versioned_and_only_delivered_for_enabled_studies(tmp_path, enabled):
    config, library = fixture(tmp_path)
    store_pdf(library)
    roles = []
    ordinary = model_contract(roles, supplement=True)
    sent = []

    def offline(http):
        role, instruction, body = capture(http)
        if role == "planner":
            roles.append(role)
            assert "indented_rows" not in str(body)
            return respond_to_plan()
        assert (CONDITIONS in instruction) == enabled
        if role == "writer":
            assert (WRITE_CONDITIONS in instruction) == enabled
        if role == "verify":
            assert (CHECK_CONDITIONS in instruction) == enabled
        (row,) = body["cited_evidence" if role == "verify" else "evidence"]
        assert row["page"] == 2 and row["text"] == extract_pages(_pdf())[1]
        assert row.get("indented_rows") == ([HINT] if enabled else None)
        sent.append(row["evidence_id"])
        return ordinary(http)

    request = study(
        ALPHA, sources=(), max_model_calls=5, procedure_focus=enabled, max_context_tokens=CAP
    ).model_copy(update={"require_approval": True})
    with httpx.Client(transport=httpx.MockTransport(offline)) as client:
        run = service.execute(request, tmp_path / "runs", settings=config, client=client)
        assert run.report is None and roles == ["planner", "critic"]
        manifest = run.directory / "manifest.json"
        original = json.loads(manifest.read_bytes())
        assert original.get("condition_check") == (
            service.CONDITION_CHECK_POLICY if enabled else None
        )

        def approve():
            return service.resume_run(
                run.run_id, run.directory.parent, config, decision="approve", client=client
            )

        changed = [original | {"condition_check": "older"}]
        if enabled:
            changed.append({k: v for k, v in original.items() if k != "condition_check"})
        for metadata in changed:
            write_json(manifest, metadata)
            with pytest.raises(service.ProcedurePolicyError):
                approve()
            assert roles == ["planner", "critic"] and json.loads(manifest.read_bytes()) == metadata
            with closing(RunStore(run.directory / "run.sqlite3")) as store:
                assert store.get("approval_decision") is None and store.count("model") == 2
        write_json(manifest, original)
        finished = approve()
    assert roles == ["planner", "critic", "critic", "writer", "verify"]
    assert finished.report.status == "completed"
    (ref,) = finished.report.references
    assert sent == [ref.evidence.evidence_id] * 4
    assert ref.evidence.exact_span == extract_pages(_pdf())[1]
    assert b"indented_rows" not in (run.directory / "report.json").read_bytes()
    usage = json.loads((run.directory / "usage.json").read_bytes())
    assert (usage["local_tool_calls"], usage["external_tool_calls"], usage["model_calls"]) == (
        2,
        0,
        5,
    )


def test_preplan_checkpoint_can_start_but_old_plan_cannot_gain_new_prompt_policy(tmp_path):
    request = study(ALPHA, sources=(), procedure_focus=True)
    meta = {"context_policy": service.PROCEDURE_CONTEXT_POLICY, "retrieval": "library_pdf"}
    with closing(RunStore(tmp_path / "run.sqlite3")) as store:
        store.put("procedure_policy", service.PROCEDURE_CONTEXT_POLICY)
        service.check_procedure_policy(store.db, request, meta)
        store.append_event(1, "{}", "plan:1")
        with pytest.raises(service.ProcedurePolicyError):
            service.check_procedure_policy(store.db, request, meta)
        adaptive = study(ALPHA, sources=(), procedure_focus=True, adaptive=True)
        service.check_procedure_policy(store.db, adaptive, meta)


def test_historical_report_remains_readable_without_permission_to_relabel_it(tmp_path):
    config, library = fixture(tmp_path)
    store_pdf(library)
    roles = []
    ordinary = model_contract(roles)

    def offline(http):
        role, _ = read_request(http)
        if role == "planner":
            roles.append(role)
            return respond_to_plan()
        return ordinary(http)

    request = study(ALPHA, BETA, sources=(), procedure_focus=True, max_model_calls=8)
    with httpx.Client(transport=httpx.MockTransport(offline)) as client:
        run = service.execute(request, tmp_path / "runs", settings=config, client=client)
        report = (run.directory / "report.json").read_bytes()
        manifest = run.directory / "manifest.json"
        old = json.loads(manifest.read_bytes())
        del old["condition_check"]
        write_json(manifest, old)
        paper = library.add(LibraryPaper(title="Beta", arxiv_id=BETA + "v1"))
        second = library.put_pdf(_pdf(label="without attention"), paper_id=paper.id)
        with pytest.raises(service.ProcedurePolicyError):
            service.continue_study(run.directory, config, client, {paper.id: second.pdf_sha256})
        saved = service.resume_run(run.run_id, run.directory.parent, config, client=client)
    assert saved.report == run.report and roles == ["planner", "critic", "writer", "verify"]
    assert citation_export(run.directory, "json", attachment=True)[1]
    assert json.loads(manifest.read_bytes()) == old
    assert (run.directory / "report.json").read_bytes() == report


@pytest.mark.parametrize("reason", ["cancelled", "time_budget", "replaced"])
def test_lazy_pdf_read_keeps_pinned_identity_and_stops_before_parsing(tmp_path, reason):
    config, library = fixture(tmp_path)
    first = store_pdf(library)
    corpus = library.corpus((first.id,))
    ledger = Ledger()
    item = ledger.evidence[ledger.register("t", corpus.documents[0])]
    row = {"evidence_id": item.evidence_id, "text": item.exact_span}
    with closing(RunStore(tmp_path / "run.sqlite3")) as store:
        trace = Trace("test", tmp_path / "events.jsonl", store)
        context = service._row_context(corpus, config, trace, store)
        if reason == "replaced":
            library.remove_pdf(first.id)
            library.put_pdf(_pdf(label="without attention"), paper_id=first.id)
            context.annotate([item], [row])
        else:
            if reason == "cancelled":
                store.put("cancelled", True)
            else:
                trace.deadline = 0
            with pytest.raises(ModelError) as error:
                context.annotate([item], [row])
            assert error.value.code == reason
        assert not store.count("model") and not store.count("tool")
    assert "indented_rows" not in row
    assert ledger.verifies(item.evidence_id)


def test_targeted_correction_retains_same_hints_and_goes_back_to_verification(tmp_path):
    config, library = fixture(tmp_path)
    store_pdf(library)
    roles = []
    ordinary = model_contract(roles, assign_facts=True)
    contexts = []

    def offline(http):
        role, instruction, body = capture(http)
        if role == "planner":
            roles.append(role)
            return respond_to_plan()
        if role in ("writer", "verify"):
            (row,) = body["cited_evidence" if role == "verify" else "evidence"]
            assert row["indented_rows"] == [HINT] and CONDITIONS in instruction
            contexts.append(row)
        if "issues" in body:
            assert role == "writer" and WRITE_CONDITIONS in instruction
            roles.append(role)
            return output({"edits": [{"claim_id": "claim", "text": "Only Alpha"}]})
        response = ordinary(http)
        if role == "verify" and roles.count("verify") == 1:
            review = json.loads(response.json()["choices"][0]["message"]["content"])
            review["items"][0].update(verdict="partial", reason="narrow scope")
            return output(review)
        return response

    request = study(
        ALPHA, sources=(), max_model_calls=6, procedure_focus=True, max_context_tokens=CAP
    )
    with httpx.Client(transport=httpx.MockTransport(offline)) as client:
        run = service.execute(request, tmp_path / "runs", settings=config, client=client)
    assert roles == ["planner", "critic", "writer", "verify", "writer", "verify"]
    assert len(contexts) == 4 and all(row == contexts[0] for row in contexts)
    assert run.report.status == "completed" and run.report.summary_claims[0].text == "Only Alpha"


@pytest.mark.parametrize("oversized", [False, True])
def test_verification_reindexes_only_valid_citations_after_writer_clipping(tmp_path, oversized):
    writer = PdfWriter()
    for i in range(7):
        writer.append(BytesIO(_pdf(label=f"without pool-{i}")))
    buffer = BytesIO()
    writer.write(buffer)
    data = buffer.getvalue()
    title = "检验论文条件" * 58
    paper = "a" * 32
    docs = list(page_documents(paper, title, sha256(data).hexdigest(), extract_pages(data)))
    ledger = Ledger()
    ids = [ledger.register("test", doc) for doc in docs]
    rows = [ledger.evidence[key] for key in ids]
    draft = ReportDraft(
        summary_claims=tuple(
            Claim(
                claim_id=f"f{i}",
                kind="fact",
                text="Long text " * CAP if oversized and i == 0 else f"Definition {i}",
                evidence_ids=(key,),
            )
            for i, key in enumerate(ids)
        )
    )
    request = study(ALPHA, sources=(), procedure_focus=True, max_context_tokens=CAP).model_copy(
        update={"library_ids": (paper,)}
    )
    sent = {}

    def offline(http):
        role, instruction, body = capture(http)
        assert role not in sent
        sent[role] = body
        if role == "verify":
            assert CHECK_CONDITIONS in instruction
            if oversized:
                return model_contract([])(http)
            return output(
                {
                    "items": [
                        {"claim_id": claim[0], "verdict": "supported", "reason": "test"}
                        for claim in body["claims"]
                    ]
                }
            )
        return model_contract([])(http)

    with httpx.Client(transport=httpx.MockTransport(offline)) as client:
        trace = Trace("row", tmp_path / "events.jsonl")
        chat = ChatClient(
            client,
            "https://api.deepseek.com",
            "deepseek-flash",
            "offline",
            6,
            trace,
            trace.deadline,
            read_timeout=70,
            max_context_tokens=CAP,
        )
        adapter = LibraryAdapter(chat, ledger.sources, request, {paper: title})
        adapter.row_context = RowContext(docs, lambda key, digest: data)
        review = adapter.review("Compare", rows)
        adapter.write("Compare", rows, review)
        checked = adapter.verify(draft, rows, {"f1"})
    assert list(sent) == ["critic", "writer", "verify"]
    for role, selected in (("critic", review.support_ids), ("writer", adapter.writer_ids)):
        payload = sent[role]["evidence"]
        assert 0 < len(payload) < len(rows)
        assert tuple(row["evidence_id"] for row in payload) == selected
        for row in payload:
            assert row["text"] == ledger.evidence[row["evidence_id"]].exact_span
            assert row["indented_rows"][0]["line"] in row["text"]
    packed = sent["verify"]
    valid = [0, 2, 3, 4, 5, 6]
    assert "without pool-1" not in str(packed)
    if oversized:
        assert "without pool-0" not in str(packed) and "f0" in checked._not_sent
        submitted = {item["claim_id"] for item in packed["claims"]}
        assert submitted == {f"f{i}" for i in valid} - checked._not_sent.keys()
        assert len(submitted) == len(packed["cited_evidence"]) > 0
        for row in packed["cited_evidence"]:
            i = ids.index(row["evidence_id"])
            assert f"f{i}" in submitted and row["text"] == rows[i].exact_span
            assert row["indented_rows"][0]["line"] == f"without pool-{i} 0.8"
        return
    assert not checked._not_sent
    assert len(packed["cited_evidence"]) == len(packed["indented_rows"]) == len(valid)
    for index, i in enumerate(valid, 1):
        row = packed["cited_evidence"][index - 1]
        assert row[:3] == [index, 1, 2 * i + 2] and row[-1] == rows[i].exact_span
        assert packed["claims"][index - 1][3] == [index]
        assert packed["indented_rows"][str(index)] == [
            {"line": f"without pool-{i} 0.8", "above": HINT["above"]}
        ]
