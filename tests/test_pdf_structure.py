"""Exercise local structure import, version binding and lossless export."""

import json
import sqlite3
from contextlib import closing
from pathlib import Path

import httpx
import pytest
from test_library import HEADERS, ROOT, app_client, intercept
from test_pdf_research import model_contract, pdf
from test_phase2_live import output, settings
from test_phase5_api import wait_state

from researchos.contracts import Request
from researchos.persistence.library import Library, LibraryConflict, LibraryPaper
from researchos.service import execute, resume_run
from researchos.tools.pdf_structure import DoclingParser

pytestmark = pytest.mark.allow_hosts(["127.0.0.1"], allow_unix_socket=True)


@pytest.mark.parametrize("eol", [b"\n", b"\r\n"], ids=["lf", "crlf"])
def test_structure_is_cached_searchable_and_tied_to_the_current_pdf(tmp_path, monkeypatch, eol):
    markdown_bytes = eol.join([b"## Main results", b"", b"82.3", b""])
    calls = 0

    def run(command, *, cwd, env, **options):
        nonlocal calls
        calls += 1
        assert Path(command[2]).read_bytes() == original
        assert "--no-ocr" in command and "--no-enable-remote-services" in command
        assert env["HF_HUB_OFFLINE"] == "1" and options["check"]
        cell = {
            "text": "82.3",
            "start_row_offset_idx": 1,
            "end_row_offset_idx": 2,
            "start_col_offset_idx": 0,
            "end_col_offset_idx": 2,
            "bbox": {"l": 10, "r": 90, "t": 80, "b": 64, "coord_origin": "BOTTOMLEFT"},
        }
        doc = {
            "schema_name": "DoclingDocument",
            "pages": {"1": {}, "2": {}},
            "texts": [{"self_ref": "#/texts/0", "text": "Main results", "prov": [{"page_no": 2}]}],
            "tables": [
                {
                    "prov": [{"page_no": 2}],
                    "captions": [{"$ref": "#/texts/0"}],
                    "data": {"num_rows": 2, "num_cols": 2, "table_cells": [cell]},
                }
            ],
        }
        (cwd / "paper.json").write_text(json.dumps(doc), encoding="utf-8")
        (cwd / "paper.md").write_bytes(markdown_bytes)

    original = pdf("", "Original PDF text")
    with app_client(tmp_path) as client:
        monkeypatch.setattr(DoclingParser, "available", property(lambda _parser: True))
        monkeypatch.setattr(
            DoclingParser,
            "native_table_text",
            lambda *_: {1: [{"page_no": 2, "text": "Original row 82.4"}]},
        )
        monkeypatch.setattr("researchos.tools.pdf_structure.subprocess.run", run)
        imported = client.post(
            f"{ROOT}/import?title=Sample", headers=HEADERS, content=original
        ).json()
        path = f"{ROOT}/{imported['id']}"
        digest = imported["pdf_sha256"]
        params = {"sha256": digest}
        route = path + "/structure"
        assert client.get(route, params=params).json() == {"available": True, "result": None}
        posted = client.post(route, params=params)
        assert posted.status_code == 200
        assert posted.json()["result"]["pages_without_text"] == [1]
        assert posted.json()["result"]["tables"][0]["pages"] == [2]
        assert client.post(route, params=params).json() == posted.json()
        assert calls == 1
        filtered = client.get(route, params=params | {"query": "results 82.3"}).json()
        assert filtered["result"]["tables"][0]["caption"] == "Main results"
        native = client.get(route, params=params | {"query": "original 82.4"}).json()
        assert native["result"]["tables"][0]["caption"] == "Main results"
        missing = client.get(route, params=params | {"query": "92.3"}).json()
        assert missing["result"]["tables"] == []
        table = client.get(f"{route}/table/1", params=params).json()
        assert table["data"]["table_cells"][0]["end_col_offset_idx"] == 2
        assert table["native_text"][0]["text"] == "Original row 82.4"
        assert client.get(f"{route}/table/2", params=params).status_code == 404

        exported = client.get(f"{route}/export", params=params | {"format": "json"}).json()
        assert exported["pdf_sha256"] == digest and exported["ocr"] is False
        assert exported["document"]["tables"][0]["data"]["table_cells"][0]["bbox"]["l"] == 10
        markdown = client.get(f"{route}/export", params=params | {"format": "md"})
        assert markdown.content == markdown_bytes
        assert markdown.headers["cache-control"] == "no-store"
        assert markdown.headers["content-disposition"].startswith("attachment")
        assert Library(tmp_path / "data").corpus((imported["id"],)).documents[0].text == (
            "Original PDF text"
        )

        client.delete(path + "/pdf")
        replacement = client.post(path + "/pdf", headers=HEADERS, content=pdf("New source")).json()
        assert client.get(route, params=params).status_code == 409
        assert (
            client.get(route, params={"sha256": replacement["pdf_sha256"]}).json()["result"] is None
        )
        assert calls == 1


def test_structure_discards_results_when_pdf_changes_during_parse(tmp_path, monkeypatch):
    store = Library(tmp_path)
    paper = store.put_pdf(pdf("First"), title="Sample")

    def replace(_parser, _pdf, _digest):
        store.remove_pdf(paper.id)
        store.put_pdf(pdf("Second"), paper_id=paper.id)
        return b"{}", b"old"

    monkeypatch.setattr(DoclingParser, "parse", replace)
    parser = DoclingParser(tmp_path / "docling", tmp_path / "models")
    with pytest.raises(LibraryConflict, match="结构化解析期间"):
        store.parse_structure(paper.id, paper.pdf_sha256, parser)
    current = store.get(paper.id)
    assert store.structure(current.id, current.pdf_sha256) is None


def cache_research_table(store, paper, monkeypatch):
    def extract(_parser, _source, digest):
        def cell(row, col, text):
            return {
                "text": text,
                "start_row_offset_idx": row,
                "end_row_offset_idx": row + 1,
                "start_col_offset_idx": col,
                "end_col_offset_idx": col + 1,
                "column_header": row == 0,
            }

        payload = {
            "pdf_sha256": digest,
            "document": {
                "schema_name": "DoclingDocument",
                "pages": {"1": {}, "2": {}},
                "texts": [{"self_ref": "#/texts/0", "text": "Table 1: Main results"}],
                "tables": [
                    {
                        "prov": [{"page_no": 2}],
                        "captions": [{"$ref": "#/texts/0"}],
                        "data": {
                            "num_rows": 2,
                            "num_cols": 2,
                            "table_cells": [
                                cell(0, 0, "Model"),
                                cell(0, 1, "GSM8K accuracy (%)"),
                                cell(1, 0, "Orion V4"),
                                cell(1, 1, "73.42"),
                            ],
                        },
                    }
                ],
            },
            "native_table_text": {
                1: [{"page_no": 2, "text": "Model GSM8K accuracy (%)\nOrion V4 73.42"}]
            },
        }
        return json.dumps(payload).encode(), b"fixture"

    monkeypatch.setattr(DoclingParser, "parse", extract)
    dummy = store.path.parent / "unused"
    store.parse_structure(paper.id, paper.pdf_sha256, DoclingParser(dummy, dummy))


def table_model(roles, *, pause=False):
    fallback = model_contract(roles, supplement=pause)

    def handle(request):
        assert request.url.host == "api.deepseek.com"
        system, user = json.loads(request.content)["messages"]
        role = system["content"].split("的 ")[1].split("。")[0]
        data = json.loads(user["content"])
        if role == "planner":
            roles.append(role)
            assert "指标或资源单位查找表格" in system["content"]
            return output({"queries": [{"objective": "GSM8K result", "terms": ["Orion GSM8K"]}]})
        evidence = data["cited_evidence"] if role == "verify" else data["evidence"]
        tables = [row for row in evidence if row.get("table_index") == 1]
        assert tables and all(row["page"] == 2 for row in tables)
        item = tables[0]
        assert all(term in item["text"] for term in ("Orion V4", "GSM8K", "73.42"))
        assert "合并单元格" in system["content"]
        if role == "writer":
            roles.append(role)
            return output(
                {
                    "summary_claims": [
                        {
                            "claim_id": "accuracy",
                            "kind": "fact",
                            "text": "Orion V4 scored 73.42% on GSM8K.",
                            "evidence_ids": [item["evidence_id"]],
                        }
                    ]
                }
            )
        return fallback(request)

    return handle


@pytest.mark.parametrize("by_identifier", [False, True])
def test_pdf_research_retrieves_and_verifies_a_table_from_the_selected_source(
    tmp_path, monkeypatch, by_identifier
):
    store = Library(tmp_path / "data")
    target = store.add(LibraryPaper(title="Selected", arxiv_id="2401.01234v1"))
    target = store.put_pdf(
        pdf("Some text about protocols", "Table caption only"), paper_id=target.id
    )
    unrelated = store.put_pdf(pdf("Private unrelated original", "other table"), title="Unselected")
    for paper in (target, unrelated):
        cache_research_table(store, paper, monkeypatch)
    roles = []
    with app_client(tmp_path) as api:
        intercept(monkeypatch, table_model(roles))
        body = (
            {"paper_study": {"identifiers": [target.arxiv_id]}}
            if by_identifier
            else {"library_ids": [target.id], "pdf_versions": {target.id: target.pdf_sha256}}
        )
        response = api.post(
            "/api/runs",
            json={
                **body,
                "question": "GSM8K accuracy?",
                "allow_external": True,
                "mode": "live",
                "max_model_calls": 4,
            },
        )
        assert response.status_code == 202, response.text
        path = f"/api/runs/{response.json()['run_id']}"
        info = wait_state(api, path, {"completed", "partial", "failed", "insufficient_evidence"})
        assert info["status"] == "completed"
        report = api.get(path + "/report").json()
        assert len(report["references"]) == 1
        reference = report["references"][0]
        assert reference["source"]["library_id"] == target.id
        assert reference["source"]["content_hash"] == target.pdf_sha256
        assert reference["evidence"]["locator"]["table_index"] == 1
        assert reference["evidence"]["locator"]["page"] == 2
        assert "73.42" in reference["evidence"]["exact_span"]
    assert roles == ["planner", "critic", "writer", "verify"]


def test_paused_research_restores_original_table_after_library_cache_is_removed(
    tmp_path, monkeypatch
):
    config = settings().model_copy(update={"researchos_data_dir": tmp_path / "data"})
    store = Library(config.researchos_data_dir)
    paper = store.put_pdf(pdf("Protocol text", "Paper results"), title="Selected")
    cache_research_table(store, paper, monkeypatch)
    request = Request(
        mode="live",
        question="GSM8K accuracy?",
        library_ids=(paper.id,),
        max_tools=2,
        max_model_calls=5,
        require_approval=True,
    )
    roles = []
    runs = tmp_path / "runs"
    with httpx.Client(transport=httpx.MockTransport(table_model(roles, pause=True))) as transport:
        first = execute(
            request,
            runs,
            settings=config,
            client=transport,
            corpus=store.corpus((paper.id,), table_papers=(paper.id,)),
        )
        assert first.report is None and roles == ["planner", "critic"]
        with closing(sqlite3.connect(store.path)) as db, db:
            db.execute("DELETE FROM pdf_structure WHERE id=?", (paper.id,))
        run = resume_run(first.run_id, runs, config, decision="approve", client=transport)
    assert run.report is not None and run.report.status == "completed"
    ref = run.report.references[0]
    assert ref.evidence.locator.table_index == 1 and ref.evidence.locator.page == 2
    assert "73.42" in ref.evidence.exact_span
