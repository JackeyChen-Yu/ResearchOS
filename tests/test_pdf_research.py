"""Page retrieval, boundaries and LangGraph integration. No paid provider in CI."""

import json
import sqlite3
from contextlib import closing
from hashlib import sha256
from io import BytesIO

import httpx
import pytest
from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject
from test_library import HEADERS, PDF, ROOT, app_client, intercept
from test_phase2_live import output, settings
from test_phase5_api import start, wait_state

from researchos.contracts import Request, SearchArgs
from researchos.evaluation.dataset import Corpus, freeze
from researchos.evidence.ledger import Ledger
from researchos.persistence.library import Library, LibraryConflict
from researchos.service import execute, resume_run
from researchos.tools.pdf_index import WINDOW, extract_pages, terms, windows

pytestmark = pytest.mark.allow_hosts(["127.0.0.1"], allow_unix_socket=True)


def pdf(*pages, password=None):
    """Generate tiny, real PDF text streams with optional blank pages."""
    writer = PdfWriter()
    font = DictionaryObject(
        {
            NameObject("/" + k): NameObject("/" + v)
            for k, v in {"Type": "Font", "Subtype": "Type1", "BaseFont": "Helvetica"}.items()
        }
    )
    for content in pages:
        page = writer.add_blank_page(612, 792)
        if not content:
            continue
        page[NameObject("/Resources")] = DictionaryObject(
            {NameObject("/Font"): DictionaryObject({NameObject("/F1"): font})}
        )
        stream = DecodedStreamObject()
        lines = " 0 -14 Td ".join(f"({line}) Tj" for line in content.splitlines())
        stream.set_data(f"BT /F1 12 Tf 30 720 Td {lines} ET".encode("ascii"))
        page[NameObject("/Contents")] = writer._add_object(stream)
    if password:
        writer.encrypt(password)
    buf = BytesIO()
    writer.write(buf)
    return buf.getvalue()


def test_page_slots_mixed_tokens_and_overlapping_windows():
    assert extract_pages(pdf("", "1 Methods\nAgent Feedback", "")) == [
        "",
        "1 Methods\nAgent Feedback",
        "",
    ]
    assert list(terms("Ａgent记忆机制 inter-\naction 9.1")) == [
        "agent",
        "记忆",
        "忆机",
        "机制",
        "interaction",
        "9.1",
    ]
    text = "long segment " * 500
    chunks = list(windows(text, 0, len(text)))
    assert chunks[0][0] == 0 and chunks[-1][1] == len(text.rstrip())
    assert all(0 < b - a <= WINDOW for a, b in chunks)
    assert all(chunks[i][0] < chunks[i - 1][1] for i in range(1, len(chunks)))


@pytest.mark.parametrize(
    "data,error",
    [
        (PDF, "解析"),
        (pdf("", ""), "OCR"),
        (pdf("......", "------"), "OCR"),
        (pdf("Encrypted", password="abc"), "加密"),
    ],
)
def test_invalid_pdf_cannot_start_research(tmp_path, data, error):
    with app_client(tmp_path) as client:
        item = client.post(ROOT + "/import?title=Bad", headers=HEADERS, content=data).json()
        ids = [item["id"]]
        search = client.post(ROOT + "/search", json={"paper_ids": ids, "query": "example"})
        assert search.status_code == 422 and error in search.json()["detail"]
        run = client.post(
            "/api/runs",
            json={"library_ids": ids, "question": "find", "mode": "live", "allow_external": True},
        )
        assert run.status_code == 422 and client.get("/api/runs").json() == []


def test_count_indexed_pages_once_and_stop_before_billing_for_unusable_second_paper(tmp_path):
    library = Library(tmp_path / "data")
    readable = library.put_pdf(pdf("......", "feedback " * 280, "----"), title="Research")
    scanned = library.put_pdf(pdf("...", "-------"), title="Scan")
    index = library.corpus((readable.id,)).pdf_index
    assert len(index.passages) >= 2
    assert index.indexed_pages == {(readable.id, 2)} and index.searchable_pages == 1
    with app_client(tmp_path) as client:
        search = client.post(
            ROOT + "/search", json={"paper_ids": [readable.id], "query": "feedback"}
        )
        assert search.status_code == 200
        assert search.json()["pages"] == 1 and search.json()["total_pages"] == 3
        both = [readable.id, scanned.id]
        response = client.post(ROOT + "/search", json={"paper_ids": both, "query": "feedback"})
        assert response.status_code == 422 and "第 2 篇" in response.json()["detail"]
        run = client.post(
            "/api/runs",
            json={
                "library_ids": both,
                "question": "review",
                "mode": "live",
                "allow_external": True,
            },
        )
        assert run.status_code == 422 and "OCR" in run.json()["detail"]
        assert client.get("/api/runs").json() == []
        assert client.get(f"{ROOT}/{scanned.id}/pdf").status_code == 200


def test_selection_filter_preview_and_pdf_version_cache(tmp_path, monkeypatch):
    store = Library(tmp_path / "data")
    data = pdf("", "2 Methods\nFeedback", "0.42 Ounce\nMore feedback")
    a = store.put_pdf(data, title="Alpha")
    b = store.put_pdf(pdf("Feedback Beta"), title="Beta")
    c = store.put_pdf(pdf("Feedback aside"), title="Private")
    path = f"{ROOT}/{a.id}/pdf"
    with app_client(tmp_path) as client:
        search = {"paper_ids": [a.id, b.id], "query": "FEEDBACK"}
        result = client.post(ROOT + "/search", json=search).json()
        assert (result["pages"], result["total_pages"]) == (3, 4)
        assert {h["title"] for h in result["hits"][:2]} == {"Alpha", "Beta"}
        assert {h["page"] for h in result["hits"] if h["paper_id"] == a.id} == {2, 3}
        assert all("Ounce" not in (h["section"] or "") for h in result["hits"])
        digest = sha256(data).hexdigest()
        assert a.pdf_sha256 == digest
        assert store.get(a.id).pdf_sha256 == digest
        pinned = {a.id: digest, b.id: b.pdf_sha256}
        assert (
            client.post(ROOT + "/search", json={**search, "pdf_versions": pinned}).json() == result
        )
        assert client.get(path + "?sha256=" + digest).content == data
        with monkeypatch.context() as patch:
            patch.setattr(
                "researchos.persistence.library.extract_pages", lambda data: pytest.fail("reparsed")
            )
            assert client.post(ROOT + "/search", json=search).json() == result
        for ids in ([], [a.id] * 2, [a.id, b.id, c.id, a.id], ["../paper"], ["f" * 32]):
            denied = client.post(ROOT + "/search", json={**search, "paper_ids": ids})
            assert denied.status_code in (404, 409, 422)
        assert client.post(ROOT + "/search", json={**search, "query": " "}).status_code == 422
        assert client.delete(path).status_code == 200
        with closing(sqlite3.connect(store.path)) as db:
            assert db.execute("SELECT COUNT(*) FROM pdf_text WHERE id=?", (a.id,)).fetchone() == (
                0,
            )
        assert client.post(ROOT + "/search", json=search).status_code == 404
        store.put_pdf(pdf("replacement"), paper_id=a.id)
        assert client.get(path + "?sha256=" + digest).status_code == 409
        assert (
            client.post(ROOT + "/search", json={**search, "pdf_versions": pinned}).status_code
            == 409
        )
        denied = client.post(
            "/api/runs",
            json={
                "question": "compare",
                "mode": "live",
                "allow_external": True,
                "library_ids": [a.id, b.id],
                "pdf_versions": pinned,
            },
        )
        assert denied.status_code == 409 and client.get("/api/runs").json() == []
        hits = client.post(ROOT + "/search", json=search).json()["hits"]
        assert [h["paper_id"] for h in hits] == [b.id]


def test_index_is_not_written_against_replacement(tmp_path, monkeypatch):
    store = Library(tmp_path)
    item = store.put_pdf(pdf("old"), title="Paper")

    def replace(data, *, check=None):
        store.remove_pdf(item.id)
        store.put_pdf(pdf("new"), paper_id=item.id)
        return extract_pages(data, check=check)

    monkeypatch.setattr("researchos.persistence.library.extract_pages", replace)
    with pytest.raises(LibraryConflict, match="更换"):
        store.corpus((item.id,))


def test_multiple_spans_do_not_duplicate_sources_and_tampering_fails(tmp_path):
    store = Library(tmp_path)
    item = store.put_pdf(
        pdf("1 Methods\nFeedback here\n2 Results\nFeedback there", "Extra feedback"), title="Paper"
    )
    corpus = store.corpus((item.id,))
    hits = corpus.search(SearchArgs(terms=("feedback",)))
    ledger = Ledger()
    ids = tuple(ledger.register_pdf("task", hit) for hit in hits)
    assert len(ledger.independent(ids + ids)) == 3
    assert len(ledger.sources) == 1 and len(ledger.snapshots) == 2
    assert not corpus.search(SearchArgs(terms=("Feedback", "missing"), match="all"))
    key = ids[0]
    raw = ledger.evidence[key]
    for changes in ({"page": 9}, {"start": raw.locator.start + 1}, {"end": raw.locator.end + 1}):
        ledger.evidence[key] = raw.model_copy(
            update={"locator": raw.locator.model_copy(update=changes)}
        )
        assert not ledger.verifies(key)
    ledger.evidence[key] = raw
    source = ledger.sources[raw.source_id]
    ledger.sources[raw.source_id] = source.model_copy(update={"content_hash": "f" * 64})
    assert not ledger.verifies(key)
    with pytest.raises(ValueError, match="未明确选择"):
        execute(Request(question="why?"), tmp_path, corpus=corpus)
    with pytest.raises(ValueError, match="本机 PDF"):
        freeze(
            tmp_path / "public",
            (),
            (Corpus(id="pdf", documents=corpus.documents),),
            (),
            version="test",
        )
    assert not (tmp_path / "public").exists()


@pytest.mark.parametrize(
    "extra",
    [
        {"mode": "offline"},
        {"paper_sources": ["search_arxiv"]},
        {"paper_sort": "recent"},
        {"publication_years": [2023, 2025]},
        {"output": "literature"},
        {"max_model_calls": 3},
    ],
)
def test_no_mixing_model_pdf_and_external_search(tmp_path, extra):
    with app_client(tmp_path) as client:
        body = {
            "mode": "live",
            "question": "compare",
            "allow_external": True,
            "library_ids": ["a" * 32],
        }
        assert client.post("/api/runs", json={**body, **extra}).status_code == 422
        assert client.get("/api/runs").json() == []


def model_contract(roles, *, supplement=False, one_sided=False, assign_facts=False):
    """A transport stub to exercise structured input/output validation and budgeting."""

    def respond(request):
        assert request.url.host == "api.deepseek.com" and request.url.path == "/chat/completions"
        assert request.extensions["timeout"]["read"] == 70
        assert b"PRIVATE" not in request.content
        system, user = json.loads(request.content)["messages"]
        role = system["content"].split("的 ")[1].split("。")[0]
        data = json.loads(user["content"])
        roles.append(role)

        def paper_title(row):
            if "title" in row:
                return row["title"]
            return data["papers"][str(row["paper_index"])]

        if role == "planner":
            return output({"queries": [{"objective": "find feedback", "terms": ["feedback"]}]})
        if role == "verify":
            assert all(
                row["scope"] == "full_text" and row["page"] for row in data["cited_evidence"]
            )
            return output(
                {
                    "items": [
                        {
                            "claim_id": claim["claim_id"],
                            "verdict": "supported",
                            "reason": "contract test",
                        }
                        for claim in data["claims"]
                    ]
                }
            )
        ids = [row["evidence_id"] for row in data["evidence"]]
        assert all(row["page"] and paper_title(row) for row in data["evidence"])
        if role == "critic":
            if supplement and roles.count("critic") == 1:
                return output(
                    {
                        "task_id": "check",
                        "verdict": "insufficient",
                        "stop_recommendation": False,
                        "summary": "need other page",
                        "gap": {
                            "gap_id": "gap",
                            "description": "find protocol",
                            "acceptance": "quoted text",
                            "evidence_type": "full_text",
                            "suggested_query": {"terms": ["protocol"], "match": "any"},
                        },
                    }
                )
            return output(
                {
                    "task_id": "check",
                    "verdict": "supported",
                    "support_ids": ids,
                    "stop_recommendation": True,
                    "summary": "test review",
                }
            )
        assert role == "writer"
        if assign_facts:
            facts = [
                {
                    "claim_id": f"f{i}",
                    "kind": "fact",
                    "text": paper_title(row) + " feedback",
                    "evidence_ids": [row["evidence_id"]],
                }
                for i, row in enumerate(data["evidence"])
            ]
            return output(
                {
                    "summary_claims": [
                        {
                            "claim_id": "claim",
                            "kind": "inference",
                            "text": "Both discuss feedback",
                            "evidence_ids": ids,
                        },
                        *facts,
                    ],
                    "assignments": {fact["claim_id"]: "method" for fact in facts},
                }
            )
        return output(
            {
                "summary_claims": [
                    {
                        "claim_id": "claim",
                        "kind": "inference",
                        "text": "Test claim",
                        "evidence_ids": ids[:1] if one_sided else ids,
                    }
                ]
            }
        )

    return respond


def test_live_api_scopes_model_payload_and_keeps_citation_after_pdf_removal(tmp_path, monkeypatch):
    from researchos.contracts import Report
    from researchos.conversation import build_context

    store = Library(tmp_path / "data")
    a = store.put_pdf(pdf("PRIVATE other page", "2 Methods\nAlpha feedback"), title="Alpha")
    b = store.put_pdf(pdf("Beta feedback"), title="Beta")
    store.put_pdf(pdf("PRIVATE feedback"), title="PRIVATE unselected")
    roles = []
    with app_client(tmp_path) as client:
        client.patch(ROOT + "/" + a.id, json={"notes": "PRIVATE notes", "tags": ["PRIVATE"]})
        intercept(monkeypatch, model_contract(roles, assign_facts=True))
        url = start(
            client, mode="live", allow_external=True, library_ids=[a.id, b.id], max_model_calls=4
        )
        view = wait_state(client, url, {"completed"})
        assert roles == ["planner", "critic", "writer", "verify"]
        assert view["library_count"] == view["source_count"] == 2
        assert view["usage"]["external_tool_calls"] == 0 and view["usage"]["local_tool_calls"] == 1
        assert view["tools"] == ["search_local"]
        report = Report.model_validate(client.get(url + "/report").json())
        assert report.library_titles == ("Alpha", "Beta") and len(report.references) == 2
        md = client.get(url + "/report?format=md").text
        assert "PDF 第 2 页" in md and "2 Methods" in md and "SHA-256" in md
        context = build_context(report, (), "对比这两篇论文")
        assert any("PDF 第 2 页" in item["title"] for item in context.excerpts)
        ref = next(r for r in report.references if r.source.library_id == a.id)
        assert ref.evidence.locator.page == 2 and ref.source.canonical_url is None
        assert client.delete(ROOT + "/" + a.id).status_code == 204
        assert client.get(url + "/evidence/" + ref.evidence.evidence_id).json()["verified"]
        assert (
            client.post(
                ROOT, json={"run_id": view["run_id"], "source_id": ref.source.source_id}
            ).status_code
            == 409
        )


@pytest.mark.parametrize("change", ["keep", "remove", "replace"])
def test_supplement_approval_checks_original_file_and_resumes_graph(tmp_path, change):
    config = settings().model_copy(update={"researchos_data_dir": tmp_path / "data"})
    store = Library(config.researchos_data_dir)
    data = pdf("Feedback", "Protocol")
    a = store.put_pdf(data, title="Alpha")
    roles = []
    request = Request(
        mode="live",
        question="Review protocol",
        library_ids=(a.id,),
        max_tools=2,
        max_model_calls=5,
        require_approval=True,
    )
    runs = tmp_path / "runs"
    with httpx.Client(
        transport=httpx.MockTransport(model_contract(roles, supplement=True))
    ) as transport:
        paused = execute(
            request, runs, settings=config, client=transport, corpus=store.corpus((a.id,))
        )
        assert paused.report is None and roles == ["planner", "critic"]
        with closing(sqlite3.connect(paused.directory / "run.sqlite3")) as db:
            assert not db.execute("SELECT value FROM state WHERE key='corpus'").fetchone()
        if change != "keep":
            store.remove_pdf(a.id)
            if change == "replace":
                store.put_pdf(pdf("Different paper"), paper_id=a.id)
            with pytest.raises(ValueError, match="已移除|已更换"):
                resume_run(paused.run_id, runs, config, decision="approve", client=transport)
            assert roles == ["planner", "critic"]
            return
        resumed = resume_run(paused.run_id, runs, config, decision="approve", client=transport)
        assert roles == ["planner", "critic", "critic", "writer", "verify"]
        assert resumed.report.status == "completed" and resumed.report.title == "论文全文研究报告"
        assert {r.evidence.locator.page for r in resumed.report.references} == {1, 2}
        usage = json.loads((paused.directory / "usage.json").read_text())
        assert usage["model_calls"] == 5 and usage["external_tool_calls"] == 0
        assert usage["rounds"] == 2 and usage["local_tool_calls"] == 2
        raw = (resumed.directory / "retrieval.json").read_text(encoding="utf-8")
        assert all(word not in raw.casefold() for word in ("feedback", "protocol", "alpha"))
        trace = json.loads(raw)
        first, second = trace["searches"]
        assert first["method"] == second["method"] == "pdf_bm25"
        assert not first["supplement"] and second["supplement"]
        assert trace["drafts"][0]["selected_ids"] == second["merged_ids"] + first["merged_ids"]
        assert set(trace["published_ids"]) == {
            ref.evidence.evidence_id for ref in resumed.report.references
        }


def test_one_sided_comparison_cannot_be_completed(tmp_path):
    store = Library(tmp_path / "data")
    ids = tuple(store.put_pdf(pdf(name + " feedback"), title=name).id for name in ["Alpha", "Beta"])
    roles = []
    with httpx.Client(
        transport=httpx.MockTransport(model_contract(roles, one_sided=True))
    ) as transport:
        run = execute(
            Request(mode="live", question="Compare", library_ids=ids, max_model_calls=6),
            tmp_path / "runs",
            settings=settings(),
            client=transport,
            corpus=store.corpus(ids),
        )
    assert roles == ["planner", "critic", "writer", "verify", "writer", "verify"]
    assert run.report.status == "partial" and run.report.stop_reason == "incomplete_comparison"
    assert "缺少通过核验" in run.report.limitations[-1].text


@pytest.mark.parametrize(
    "change, expected", [("delete", 404), ("replace", 409), ("unrelated", 200)]
)
def test_check_selected_versions_after_concurrent_search(tmp_path, monkeypatch, change, expected):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    from researchos.tools.local import LocalCorpus

    store = Library(tmp_path / "data")
    paper = store.put_pdf(pdf("Feedback stale text"), title="Selected")
    other = store.put_pdf(pdf("Another"), title="Other")
    ready, finish = Event(), Event()
    original = LocalCorpus.search_ranked

    def delayed(self, *args, **kwargs):
        result = original(self, *args, **kwargs)
        ready.set()
        assert finish.wait(10)
        return result

    monkeypatch.setattr(LocalCorpus, "search_ranked", delayed)
    body = {"paper_ids": [paper.id], "query": "feedback"}
    with app_client(tmp_path) as client, ThreadPoolExecutor(max_workers=1) as pool:
        pending = pool.submit(client.post, ROOT + "/search", json=body)
        try:
            assert ready.wait(10)
            if change == "replace":
                store.remove_pdf(paper.id)
                store.put_pdf(pdf("New version"), paper_id=paper.id)
            else:
                store.delete(other.id if change == "unrelated" else paper.id)
        finally:
            finish.set()
        response = pending.result(timeout=10)
    assert response.status_code == expected
    assert ("stale text" in response.text) == (expected == 200)
