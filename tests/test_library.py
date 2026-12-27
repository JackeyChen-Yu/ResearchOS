import json
import stat
import sys
from pathlib import Path
from uuid import uuid4

import httpx
import pytest
from fastapi.testclient import TestClient

from researchos.api.app import create_app
from researchos.config import Settings
from researchos.storage import write_json

pytestmark = pytest.mark.allow_hosts(["127.0.0.1"], allow_unix_socket=True)
ROOT = "/api/library"
PDF = b"%PDF-1.7\n1 0 obj\n<<>>\nendobj\n%%EOF\n"
HEADERS = {"Content-Type": "application/pdf"}
KEY = "fixture-secret-123"


def app_client(path):
    config = Settings(
        _env_file=None,
        researchos_data_dir=path / "data",
        llm_base_url="https://api.deepseek.com",
        llm_model="test-model",
        llm_api_key=KEY,
    )
    return TestClient(create_app(config, path / "runs"), base_url="http://127.0.0.1")


def intercept(monkeypatch, handler):
    original = httpx.Client

    def client(**kwargs):
        assert not kwargs["trust_env"] and not kwargs["follow_redirects"]
        return original(transport=httpx.MockTransport(handler), **kwargs)

    monkeypatch.setattr(httpx, "Client", client)


def test_library_edit_and_aliases_preserve_notes(tmp_path):
    with app_client(tmp_path) as client:
        assert client.get(ROOT).json() == []
        data = {"identifier": "https://arxiv.org/pdf/2401.00789v2.pdf", "title": "研究"}
        item = client.post(ROOT, json=data).json()
        assert item["arxiv_id"] == "2401.00789v2" and not item["has_pdf"]
        path = f"{ROOT}/{item['id']}"
        value = {"tags": ["模型", "模型", "论文"], "status": "reading", "notes": "我的笔记"}
        assert client.patch(path, json=value).json()["tags"] == ["模型", "论文"]
        assert client.patch(path, json={"page": 3}).json()["title"] == "研究"
        for ref in ["2401.00789", "10.48550/arXiv.2401.00789", "arXiv:2401.00789v2"]:
            saved = client.post(ROOT, json={"identifier": ref}).json()
            assert saved["id"] == item["id"] and saved["notes"] == value["notes"]
        for changes in ({"page": 0}, {"pdf_bytes": 8}, {"title": " "}, {"tags": ["x" * 41]}):
            assert client.patch(path, json=changes).status_code == 422
        for ref in ["https://example.org/reader", "file:///tmp/a.pdf", "../x", "   "]:
            assert client.post(ROOT, json={"identifier": ref}).status_code == 422
    mode = (tmp_path / "data/library.sqlite3").lstat().st_mode
    assert stat.S_ISREG(mode)
    if sys.platform != "win32":
        assert stat.S_IMODE(mode) == 0o600
    with app_client(tmp_path) as client:
        assert client.get(ROOT).json() == [saved]
        assert saved["page"] == 3 and saved["status"] == "reading"
        assert client.delete(path).status_code == 204
        assert client.delete(path).status_code == 404


def test_import_attach_export_removal_and_duplicate_files(tmp_path, monkeypatch):
    with app_client(tmp_path) as client:
        url = ROOT + "/import?title=sample"
        assert client.post(url, content=PDF).status_code == 415
        assert client.post(url, headers=HEADERS, content=b"<html>").status_code == 422
        assert client.get(ROOT).json() == []
        imported = client.post(url, headers=HEADERS, content=PDF).json()
        assert imported["has_pdf"] and imported["pdf_bytes"] == len(PDF)
        assert client.post(url, headers=HEADERS, content=PDF).json() == imported
        path = f"{ROOT}/{imported['id']}"
        other = client.post(ROOT, json={"identifier": "10.1234/EfG"}).json()
        assert other["doi"] == "10.1234/efg"
        attach = f"{ROOT}/{other['id']}/pdf"
        assert client.post(attach, headers=HEADERS, content=PDF).status_code == 409
        assert client.get(attach).status_code == 404
        export = client.get(path + "/pdf?download=true")
        assert export.content == PDF and export.headers["content-type"] == "application/pdf"
        assert "attachment" in export.headers["content-disposition"]
        assert "sandbox" in export.headers["content-security-policy"]
        client.patch(path, json={"page": 5, "notes": "preserve"})
        detached = client.delete(path + "/pdf").json()
        assert detached["notes"] == "preserve" and detached["page"] == 1
        assert not detached["has_pdf"] and client.get(path + "/pdf").status_code == 404
        assert client.post(attach, headers=HEADERS, content=PDF).json()["has_pdf"]
        assert client.delete(f"{ROOT}/{other['id']}").status_code == 204
        assert client.get(attach).status_code == 404
        monkeypatch.setattr("researchos.api.library.MAX_PDF_BYTES", 8)
        assert client.post(url, headers=HEADERS, content=PDF).status_code == 413
        assert client.get(ROOT).json() == [detached]


def test_save_reference_or_lead_survives_run_deletion(tmp_path):
    base = Path(__file__).parent / "fixtures/conversation_report.json"
    run = tmp_path / "runs" / str(uuid4())
    run.mkdir(parents=True)
    report = json.loads(base.read_bytes())
    ref = report["references"][0]
    ref["source"].update(
        authors=["李明", "Jane Doe"],
        source_type="paper",
        arxiv_id="2401.12345",
        canonical_url="https://arxiv.org/abs/2401.12345",
    )
    ref["evidence"]["scope"] = "abstract"
    lead = {
        **ref["source"],
        "source_id": "lead",
        "arxiv_id": None,
        "canonical_url": "https://openalex.org/W111",
    }
    report["leads"] = [lead]
    write_json(run / "report.json", report)
    with app_client(tmp_path) as client:

        def save(source_id):
            return client.post(ROOT, json={"run_id": run.name, "source_id": source_id})

        assert save("unknown").status_code == 404
        assert save(report["references"][1]["source"]["source_id"]).status_code == 404
        manual = client.post(ROOT, json={"identifier": "2401.12345"}).json()
        saved = save(ref["source"]["source_id"]).json()
        assert saved["id"] == manual["id"] and saved["authors"] == ["李明", "Jane Doe"]
        assert saved["title"] == ref["source"]["title"]
        assert "AU  - 李明\r\nAU  - Jane Doe" in client.get(ROOT + "/export").text
        assert saved["abstract"] == ref["evidence"]["exact_span"]
        assert save("lead").json()["canonical_url"] == "https://openalex.org/W111"
        assert client.delete("/api/runs/" + run.name).status_code == 204
        assert len(client.get(ROOT).json()) == 2
        assert save("lead").status_code == 404


def test_export_library_as_ris_or_markdown(tmp_path):
    with app_client(tmp_path) as client:
        export = ROOT + "/export"
        assert client.get(export).content == b""
        assert client.get(export + "?format=html").status_code == 422
        paper = client.post(ROOT, json={"identifier": "10.1234/export", "title": "论文"}).json()
        data = {
            "tags": ["对比"],
            "notes": "原文\nTY  - GEN\r\n<img src=x>",
            "status": "read",
            "authors": ["王明", "Lee, Alex"],
        }
        client.patch(f"{ROOT}/{paper['id']}", json=data)
        ris = client.get(export + "?format=ris")
        assert "no-store" in ris.headers["cache-control"]
        assert 'filename="ResearchOS-library.ris"' in ris.headers["content-disposition"]
        assert ris.text.startswith(
            "TY  - GEN\r\nTI  - 论文\r\nAU  - 王明\r\nAU  - Lee, Alex\r\nDO  - 10.1234/export"
        )
        assert "KW  - 对比\r\nN1  - 原文 TY  - GEN <img src=x>\r\nER  - " in ris.text
        md = client.get(export + "?format=md")
        assert 'filename="ResearchOS-library.md"' in md.headers["content-disposition"]
        assert "## 论文" in md.text and "已读" in md.text
        assert "王明、Lee, Alex" in md.text
        assert "> 原文\n> TY  - GEN\n> &lt;img src=x&gt;" in md.text


def test_download_cache_and_private_page_explanation(tmp_path, monkeypatch):
    sent = []

    def respond(request):
        sent.append(request.url.host)
        if request.url.host == "arxiv.org":
            assert "authorization" not in request.headers
            return httpx.Response(200, content=PDF, headers=HEADERS)
        assert request.headers["authorization"] == "Bearer " + KEY
        assert b"private-note" not in request.content and KEY.encode() not in request.content
        payload = json.loads(request.content)
        user = json.loads(payload["messages"][-1]["content"])
        assert user == {"page": 2, "question": "解释", "text": "sample [REDACTED]"}
        return httpx.Response(
            200,
            json={"choices": [{"finish_reason": "stop", "message": {"content": "结果 " + KEY}}]},
        )

    intercept(monkeypatch, respond)
    with app_client(tmp_path) as client:
        record = client.post(ROOT, json={"identifier": "2401.00001"}).json()
        path = f"{ROOT}/{record['id']}"
        client.patch(path, json={"notes": "private-note"})
        data = {"text": f"sample {KEY}", "question": "解释", "page": 2}
        assert client.post(path + "/download", json={}).status_code == 400
        assert client.post(path + "/explain", json=data).status_code == 400
        assert not sent
        for _ in range(2):
            reply = client.post(path + "/download", json={"allow_external": True}).json()
            assert reply["has_pdf"] and reply["notes"] == "private-note"
        assert sent == ["arxiv.org"]
        data["allow_external"] = True
        result = client.post(path + "/explain", json=data)
        assert result.json() == {"answer": "结果 [REDACTED]", "model": "test-model"}
        assert sent == ["arxiv.org", "api.deepseek.com"]
        assert client.get(ROOT).json() == [reply]


def test_no_partial_record_after_failed_download(tmp_path, monkeypatch):
    intercept(monkeypatch, lambda request: httpx.Response(200, text="<html>log in</html>"))
    with app_client(tmp_path) as client:
        saved = client.post(ROOT, json={"identifier": "2401.00001"}).json()
        path = f"{ROOT}/{saved['id']}/download"
        assert client.post(path, json={"allow_external": True}).status_code == 422
        assert client.get(ROOT).json() == [saved]
