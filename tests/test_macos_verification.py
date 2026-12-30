"""Exercise the shared verification workflow with two independent local ASGI apps."""

import json
import os
import runpy
import sqlite3
import subprocess
import sys
from contextlib import closing, contextmanager
from hashlib import sha256
from pathlib import Path
from unittest.mock import patch

import httpx
import pytest
from fastapi.testclient import TestClient
from test_package_audit import sample_web

from researchos.api.app import create_app
from researchos.api.preferences import CONNECTION_FILE, FileConnectionStore
from researchos.config import Settings

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
with patch.object(sys, "path", [str(SCRIPTS), *sys.path]):
    VERIFY = runpy.run_path(str(SCRIPTS / "verify_macos.py"))
pytestmark = pytest.mark.allow_hosts(["127.0.0.1"], allow_unix_socket=True)


def test_build_checks_clean_install_before_optional_external_models():
    script = SCRIPTS / "build_macos.sh"
    raw = script.read_bytes()
    assert b"\r" not in raw
    plain = b'"$python" scripts/verify_macos.py "$work/image/ResearchOS.app"'
    assert raw.index(plain + b"\n") < raw.index(b'if [[ -n "$models" ]]')
    assert raw.index(plain + b' --models "$models"') < raw.index(b"hdiutil create")
    for package in (b"numpy", b"onnxruntime", b"tokenizers"):
        assert b"--copy-metadata " + package + b" " in raw
    if os.name == "posix":
        subprocess.run(["bash", "-n", script], check=True)


@pytest.mark.parametrize(
    ("asset", "response_type", "valid"),
    [
        ("index-a.js", "application/javascript; charset=UTF-8", True),
        ("index-a.js", "application/x-javascript", True),
        ("main-a.css", "Text/CSS; charset=utf-8", True),
        ("pdf.worker-f.mjs", "text/javascript", True),
        ("pdf.worker-f.mjs", "text/plain", False),
        ("mod-a.mjs", "text/html", False),
        ("main-a.css", "application/octet-stream", False),
    ],
)
def test_web_probes_validate_scripts_and_styles(tmp_path, asset, response_type, valid):
    sample_web(tmp_path)
    seen = set()

    def reply(request):
        assert request.url.host == "127.0.0.1" and not request.url.query
        path = request.url.path.removeprefix("/")
        seen.add(path)
        media = "text/css" if path.endswith(".css") else "text/javascript"
        if path == "assets/" + asset:
            media = response_type
        return httpx.Response(
            200, headers={"Content-Type": media}, content=(tmp_path / path).read_bytes()
        )

    html = (tmp_path / "index.html").read_text(encoding="utf-8")
    with httpx.Client(base_url="http://127.0.0.1", transport=httpx.MockTransport(reply)) as client:
        if valid:
            VERIFY["check_web"](client, tmp_path, html)
            assert "assets/" + asset in seen and "assets/pdfjs/wasm/openjpeg.wasm" in seen
        else:
            with pytest.raises(ValueError, match="MIME type"):
                VERIFY["check_web"](client, tmp_path, html)


def test_invalid_html_never_causes_external_fetch(tmp_path):
    sample_web(tmp_path)
    html = (tmp_path / "index.html").read_text(encoding="utf-8")
    html += "<script src='//example.org/assets/index.js'></script>"
    transport = httpx.MockTransport(lambda _: pytest.fail("invalid HTML caused an HTTP probe"))
    with httpx.Client(base_url="http://127.0.0.1", transport=transport) as client:
        with pytest.raises(ValueError, match="asset path"):
            VERIFY["check_web"](client, tmp_path, html)


def test_verification_does_not_inherit_personal_settings(tmp_path, monkeypatch):
    for name in (
        "LLM_API_KEY",
        "LLM_BASE_URL",
        "LLM_MODEL",
        "OPENALEX_API_KEY",
        "TAVILY_API_KEY",
        "HOME",
        "HTTPS_PROXY",
        "LANGSMITH_API_KEY",
        "LANGSMITH_TRACING",
        "PYTHONPATH",
        "EMBEDDING_MODEL_DIR",
        "RERANKER_MODEL_DIR",
        "RESEARCHOS_DATA_DIR",
    ):
        monkeypatch.setenv(name, "do-not-inherit")
    environment = VERIFY["verification_environment"](tmp_path)
    assert "do-not-inherit" not in environment.values()
    assert environment["HOME"] == environment["TMPDIR"] == str(tmp_path)
    assert environment["RESEARCHOS_DATA_DIR"] == str(tmp_path)
    assert environment["RESEARCHOS_MODE"] == "offline"
    assert environment["LANGSMITH_TRACING"] == "false"
    assert "EMBEDDING_MODEL_DIR" not in environment and "RERANKER_MODEL_DIR" not in environment
    local = VERIFY["verification_environment"](tmp_path, tmp_path / "models")
    assert Path(local["EMBEDDING_MODEL_DIR"]) == tmp_path / "models/multilingual-e5-small"
    assert Path(local["RERANKER_MODEL_DIR"]) == tmp_path / "models/mmarco-minilm"
    assert "do-not-inherit" not in local.values()


def test_verification_refuses_existing_data_before_launch(tmp_path):
    sentinel = tmp_path / "existing"
    sentinel.write_bytes(b"keep this file")
    with pytest.raises(ValueError, match="empty data directory"):
        VERIFY["check_workflows"](tmp_path, lambda: pytest.fail("unexpected engine launch"))
    assert list(tmp_path.iterdir()) == [sentinel]
    assert sentinel.read_bytes() == b"keep this file"


@pytest.mark.parametrize("failure", ["stale", "missing", "silent"])
def test_unavailable_pdf_needs_specific_error_and_no_cached_hits(failure):
    def reply(request):
        assert request.url.host == "127.0.0.1"
        if request.method == "GET":
            return httpx.Response(409, json={"detail": "PDF 已更换"})
        problem = {
            "stale": (409, {"detail": "PDF 已更换", "hits": ["old text"]}),
            "missing": (404, {"detail": "缺少 PDF"}),
            "silent": (409, {"detail": "error"}),
        }[failure]
        return httpx.Response(problem[0], json=problem[1])

    with httpx.Client(base_url="http://127.0.0.1", transport=httpx.MockTransport(reply)) as client:
        with pytest.raises(AssertionError):
            VERIFY["check_unavailable"](client, "a" * 32, "b" * 64, missing=False)


def test_missing_records_probe_rejects_exposed_paths_and_restores_files(tmp_path):
    folder = VERIFY["archived_pdf"](tmp_path, "a" * 32, "b" * 64)
    original = {file.name: file.read_bytes() for file in folder.iterdir()}

    def reply(request):
        if not (folder / "snapshots.jsonl").exists():
            return httpx.Response(200, json={"verified": False})
        if not (folder / "evidence.jsonl").exists():
            return httpx.Response(404, json={"detail": "证据尚不可用"})
        if not (folder / "sources.jsonl").exists():
            return httpx.Response(404, json={"detail": f"证据文件缺失 {folder}/sources.jsonl"})
        return httpx.Response(200, json={"verified": True})

    with httpx.Client(base_url="http://127.0.0.1", transport=httpx.MockTransport(reply)) as client:
        with pytest.raises(AssertionError):
            VERIFY["check_missing_records"](client, folder, "/citation")
    assert {file.name: file.read_bytes() for file in folder.iterdir()} == original


def test_legacy_pdf_probe_checks_references_but_never_grants_permission(tmp_path):
    paper_id = "a" * 32
    digest = sha256(VERIFY["two_page_pdf"]()).hexdigest()
    folder = VERIFY["archived_pdf"](tmp_path, paper_id, digest)
    settings = Settings(_env_file=None, researchos_data_dir=tmp_path)
    app = create_app(settings, tmp_path / "runs")
    url = f"/api/runs/{folder.name}"
    with TestClient(app, base_url="http://127.0.0.1") as client:
        VERIFY["check_archive"](client, folder, paper_id, digest)
        denied = client.post(
            url + "/conversation",
            json={"allow_external": True, "question": "What is this?", "revision": "0"},
        )
        assert denied.status_code == 409 and "仅供阅读" in denied.text
        assert not (folder / "run.sqlite3").exists()
        for name, update in (
            ("report.json", {"summary_claims": []}),
            ("manifest.json", {"run_id": "another-run"}),
        ):
            path = folder / name
            original = path.read_bytes()
            path.write_text(json.dumps(json.loads(original) | update), encoding="utf-8")
            assert client.get(url + "/report").status_code == 409
            path.write_bytes(original)
        VERIFY["check_archive"](client, folder, paper_id, digest)


def test_verify_desktop_workflows_across_restart(tmp_path):
    data = tmp_path / "data"
    data.mkdir()
    web = tmp_path / "web"
    sample_web(web)
    starts = 0
    transfers = []

    def record_transfer(response):
        request = response.request
        path = request.url.path
        if path == "/api/library/export" and request.url.params.get("format") == "backup":
            assert request.url.params["revision"]
        elif path in ("/api/library/restore/preview", "/api/library/restore"):
            assert request.headers["content-type"] == "application/zip"
            assert ("x-researchos-backup" in request.headers) == path.endswith("/restore")
        else:
            return
        transfers.append((starts, path, response.status_code))

    @contextmanager
    def start():
        nonlocal starts
        starts += 1
        if starts == 2:
            reports = list((data / "runs").glob("*/report.json"))
            (report,) = (path for path in reports if path.with_name("run.sqlite3").exists())
            (archive,) = (path for path in reports if path != report)
            request = report.with_name("request.json")
            assert "comparison" not in json.loads(report.read_bytes())
            assert "retrieval" not in json.loads(request.read_bytes())
            (ref,) = json.loads(archive.read_bytes())["references"]
            assert ref["source"]["content_hash"] == sha256(VERIFY["two_page_pdf"]()).hexdigest()
            assert ref["evidence"]["exact_span"] == VERIFY["ORIGINAL"]
            with closing(sqlite3.connect(data / "library.sqlite3")) as db:
                assert not db.execute(
                    "SELECT 1 FROM sqlite_master WHERE name='pdf_text'"
                ).fetchall()
                (current,) = db.execute("SELECT id,digest,data FROM pdfs").fetchall()
                replacement = VERIFY["two_page_pdf"](VERIFY["REPLACEMENT"])
                assert current == (
                    ref["source"]["library_id"],
                    sha256(replacement).hexdigest(),
                    replacement,
                )
                (metadata,) = db.execute("SELECT metadata FROM papers").fetchone()
                paper = json.loads(metadata)
                assert paper["page"] == 2 and paper["notes"] == "本机验收笔记 · 第 2 页"
        with patch.dict(os.environ, VERIFY["verification_environment"](data), clear=True):
            settings = Settings(_env_file=None)
        token = f"verification-token-{starts}"
        app = create_app(
            settings,
            data / "runs",
            web,
            allowed_hosts=frozenset({"127.0.0.1"}),
            desktop_token=token,
            connection_store=FileConnectionStore(data / CONNECTION_FILE),
        )
        with TestClient(app, base_url="http://127.0.0.1:1234") as client:
            VERIFY["bootstrap"](client, token, web)
            client.event_hooks["response"].append(record_transfer)
            yield client

    VERIFY["check_workflows"](data, start)
    assert starts == 2
    assert transfers == [
        (1, "/api/library/export", 409),
        (1, "/api/library/export", 200),
        (2, "/api/library/restore/preview", 200),
        (2, "/api/library/restore", 409),
        (2, "/api/library/restore/preview", 200),
        (2, "/api/library/restore", 200),
        (2, "/api/library/restore/preview", 200),
    ]
    with closing(sqlite3.connect(data / "library.sqlite3")) as db:
        assert db.execute("SELECT count(*) FROM pdfs").fetchone() == (0,)
        assert db.execute("SELECT count(*) FROM pdf_text").fetchone() == (0,)
    assert not any(web.rglob("*.pdf"))
    assert not any(web.rglob("*.sqlite3"))
    assert not any(tmp_path.rglob("*.zip"))


def test_restore_check_rejects_an_engine_that_accepts_stale_approval(tmp_path):
    data = tmp_path / "data"
    with patch.dict(os.environ, VERIFY["verification_environment"](data), clear=True):
        settings = Settings(_env_file=None)
    app = create_app(settings, data / "runs")
    pdf = VERIFY["two_page_pdf"]()
    with TestClient(app, base_url="http://127.0.0.1") as client:
        response = client.post(
            "/api/library/import",
            content=pdf,
            headers={"Content-Type": "application/pdf"},
            params={"title": "Temporary"},
        )
        ident = response.raise_for_status().json()["id"]
        raw = VERIFY["download_library_backup"](client, ident, pdf)
        statuses = []

        def mask_stale_response(response):
            if response.request.url.path == "/api/library/restore":
                statuses.append(response.status_code)
                response.status_code = 200

        client.event_hooks["response"].append(mask_stale_response)
        with pytest.raises(AssertionError):
            VERIFY["restore_library_backup"](client, ident, pdf, raw)
        assert statuses == [409]
        assert client.get(f"/api/library/{ident}").status_code == 404
