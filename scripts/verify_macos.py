"""Exercise two isolated starts of the bundled macOS engine using only local fixtures."""

import argparse
import json
import os
import sqlite3
import stat
import subprocess
import sys
import time
from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, closing, contextmanager
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from queue import Empty, Queue
from tempfile import TemporaryDirectory
from threading import Thread
from urllib.parse import quote
from uuid import UUID, uuid4
from zipfile import ZipFile

import httpx
from audit_package import ROOT, audit_web, project_version, web_assets

FIXTURE_KEY = "researchos-synthetic-verification"
QUESTION = "甲和乙哪个更好？"
ORIGINAL = "zephyrneedle"
REPLACEMENT = "cobaltneedle"
TITLE = "ResearchOS verification fixture"
SECOND_PAGE = "Second page contains {} evidence."
SAVED_EDITS = {"notes": "本机验收笔记 · 第 2 页", "tags": ["复查"], "page": 2, "status": "reading"}


def bundled_engine(app: Path) -> Path:
    contents = app / "Contents"
    helper = contents / "Helpers" / "researchos-engine.app" / "Contents" / "MacOS"
    if helper.is_dir():
        return helper / "researchos-engine"
    return contents / "MacOS" / "researchos-engine"


def verification_environment(data: Path, models: Path | None = None) -> dict[str, str]:
    # Pass an allowlist. In particular, never inherit proxies, credentials, model
    # paths, tracing settings, the real home directory or a developer's PYTHONPATH.
    environment = {
        "PATH": os.defpath,
        "HOME": str(data),
        "TMPDIR": str(data),
        "PYTHONUTF8": "1",
        "LLM_API_KEY": "",
        "OPENALEX_API_KEY": "",
        "TAVILY_API_KEY": "",
        "RESEARCHOS_MODE": "offline",
        "RESEARCHOS_DATA_DIR": str(data),
        "ENABLE_REMOTE_TRACING": "false",
        "LANGSMITH_TRACING": "false",
        "LANGCHAIN_TRACING_V2": "false",
        "ENABLE_LONG_TERM_MEMORY": "false",
    }
    if os.name == "nt":
        environment.update(TEMP=str(data), TMP=str(data), USERPROFILE=str(data))
        if "SystemRoot" in os.environ:
            environment["SystemRoot"] = os.environ["SystemRoot"]
    if models is not None:
        environment["EMBEDDING_MODEL_DIR"] = str(models / "multilingual-e5-small")
        environment["RERANKER_MODEL_DIR"] = str(models / "mmarco-minilm")
    return environment


def check_web(client: httpx.Client, web: Path, html: str) -> None:
    for path in web_assets(web, html):
        response = client.get("/" + quote(path)).raise_for_status()
        media = response.headers.get("content-type", "").partition(";")[0].strip().lower()
        if path.lower().endswith((".js", ".mjs")):
            if media not in {
                "text/javascript",
                "application/javascript",
                "application/x-javascript",
                "text/ecmascript",
                "application/ecmascript",
            }:
                raise ValueError(f"Invalid JavaScript MIME type for {path}: {media}")
        elif path.lower().endswith(".css") and media != "text/css":
            raise ValueError(f"Invalid CSS MIME type for {path}: {media}")
        if response.content != (web / path).read_bytes():
            raise ValueError(f"Unexpected asset response: {path}")


def bootstrap(client: httpx.Client, token: str, web: Path, *, dense: bool = False) -> None:
    assert client.get("/api/config").status_code == 403
    page = client.get("/", headers={"X-ResearchOS-Desktop": token}).raise_for_status()
    assert b"ResearchOS" in page.content
    check_web(client, web, page.text)
    config = client.get("/api/config").raise_for_status().json()
    assert config["desktop"] is True and config["default_rounds"] == 4
    expected = ["baseline", "embedding", "rrf", "rerank"] if dense else ["baseline"]
    assert config["retrieval_modes"] == expected


@contextmanager
def launch(app: Path | None, data: Path, models: Path | None = None) -> Iterator[httpx.Client]:
    if app is None:
        command = [sys.executable, "-m", "researchos.desktop"]
        web = Path(__file__).resolve().parents[1] / "web" / "dist"
    else:
        command = [str(bundled_engine(app))]
        web = app / "Contents" / "Resources" / "web"
    with desktop_process(command, data, web, models) as (client, token):
        bootstrap(client, token, web, dense=models is not None)
        yield client


@contextmanager
def desktop_process(
    command: list[str], data: Path, web: Path, models: Path | None = None
) -> Iterator[tuple[httpx.Client, str]]:
    """Share the loopback process lifecycle with the isolated upgrade check."""
    with (data / "engine.log").open("w+t", encoding="utf-8") as log:
        process = subprocess.Popen(
            [*command, "--app-data", str(data), "--web-dir", str(web)],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=log,
            cwd=data,
            env=verification_environment(data, models),
        )
        assert process.stdin is not None and process.stdout is not None
        try:
            # Windows selectors do not accept pipe handles. Read just the startup line.
            lines: Queue[bytes] = Queue(maxsize=1)
            pipe = process.stdout
            Thread(target=lambda: lines.put(pipe.readline()), daemon=True).start()
            try:
                line = lines.get(timeout=35)
            except Empty:
                raise TimeoutError("Desktop engine did not announce startup") from None
            if not line:
                raise RuntimeError("Desktop engine exited before startup")
            session = json.loads(line)
            base = f"http://127.0.0.1:{int(session['port'])}"
            with httpx.Client(
                base_url=base, trust_env=False, follow_redirects=False, timeout=60
            ) as client:
                yield client, session["token"]
        except Exception:
            log.seek(0)
            print(log.read())
            raise
        finally:
            process.stdin.close()
            try:
                process.wait(timeout=12)
            except subprocess.TimeoutExpired:
                process.terminate()
                process.wait(timeout=8)
                raise
            finally:
                process.stdout.close()
    assert process.returncode == 0


def two_page_pdf(term: str = ORIGINAL) -> bytes:
    """Build a tiny real PDF with a single distinctive term on the second page."""
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [4 0 R 6 0 R] /Count 2 >>",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    for text in ("First page of the fixture.", SECOND_PAGE.format(term)):
        stream = f"BT /F1 12 Tf 50 700 Td ({text}) Tj ET\n".encode("ascii")
        objects.append(
            b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
            b"/Resources << /Font << /F1 3 0 R >> >> "
            + f"/Contents {len(objects) + 2} 0 R >>".encode()
        )
        objects.append(f"<< /Length {len(stream)} >>\nstream\n".encode() + stream + b"endstream")
    pdf = bytearray(b"%PDF-1.4\n")
    offsets = []
    for number, obj in enumerate(objects, 1):
        offsets.append(len(pdf))
        pdf.extend(f"{number} 0 obj\n".encode() + obj + b"\nendobj\n")
    xref = len(pdf)
    size = len(objects) + 1
    pdf.extend(f"xref\n0 {size}\n0000000000 65535 f \n".encode())
    for offset in offsets:
        pdf.extend(f"{offset:010d} 00000 n \n".encode())
    pdf.extend(f"trailer\n<< /Root 1 0 R /Size {size} >>\nstartxref\n{xref}\n%%EOF\n".encode())
    return bytes(pdf)


def check_unavailable(client: httpx.Client, paper_id: str, digest: str, *, missing: bool) -> None:
    response = client.get(f"/api/library/{paper_id}/pdf", params={"sha256": digest})
    preview = client.post(
        "/api/library/search",
        json={"paper_ids": [paper_id], "query": ORIGINAL, "pdf_versions": {paper_id: digest}},
    )
    for result in (response, preview):
        assert result.status_code == (404 if missing else 409)
        message = result.json()["detail"]
        assert "PDF" in message
        assert ("未找到" in message or "缺少" in message) if missing else "更换" in message
        assert "hits" not in result.json()


def check_library(
    client: httpx.Client, paper_id: str, pdf: bytes, term: str, previous: bytes
) -> None:
    digest = sha256(pdf).hexdigest()
    (paper,) = client.get("/api/library").raise_for_status().json()
    assert paper["id"] == paper_id and paper["has_pdf"] and paper["pdf_sha256"] == digest
    path = f"/api/library/{paper_id}/pdf"
    assert client.get(path, params={"sha256": digest}).raise_for_status().content == pdf
    check_unavailable(client, paper_id, sha256(previous).hexdigest(), missing=False)
    query = {"paper_ids": [paper_id], "query": term, "pdf_versions": {paper_id: digest}}
    search = "/api/library/search"
    other = ORIGINAL if term == REPLACEMENT else REPLACEMENT
    stale = client.post(search, json={**query, "query": other}).raise_for_status().json()
    assert stale["hits"] == [] and stale["ranking"]["pool"] == 0
    result = client.post(search, json=query)
    matches = result.raise_for_status().json()
    assert matches["pages"] == matches["total_pages"] == 2 and "encoding" not in matches
    assert "inference" not in matches
    assert matches["ranking"] == {
        "method": "pdf_bm25",
        "pool": 1,
        "limit": 8,
        "bm25_pool": 1,
        "embedding_pool": None,
        "shared_pool": None,
        "rrf_k": None,
        "rerank_ms": None,
        "coverage": False,
    }
    (hit,) = matches["hits"]
    assert hit["ranks"] == {
        "display": 1,
        "relevance": 1,
        "bm25": 1,
        "embedding": None,
        "before_rerank": None,
    }
    assert hit["paper_id"] == paper_id and hit["sha256"] == digest
    assert hit["page"] == 2 and hit["excerpt"] == SECOND_PAGE.format(term)
    if "rerank" in client.get("/api/config").raise_for_status().json()["retrieval_modes"]:
        runtime = None
        before: dict[int, int] = {}
        for mode in ("rrf", "rerank"):
            response = (
                client.post(search, json={**query, "retrieval": mode}).raise_for_status().json()
            )
            assert response["encoding"]["queries"] == 1
            assert response["encoding"]["passages"] == (2 if mode == "rrf" else 0)
            assert response["encoding"]["scored_pairs"] == (2 if mode == "rerank" else 0)
            ranking = response["ranking"]
            assert ranking["method"] == mode and not ranking["coverage"]
            assert ranking["bm25_pool"] == ranking["shared_pool"] == 1
            assert ranking["pool"] == ranking["embedding_pool"] == 2
            assert ranking["rrf_k"] == 60 and (ranking["rerank_ms"] is None) == (mode == "rrf")
            for position, item in enumerate(response["hits"], 1):
                ranks = item["ranks"]
                assert ranks["display"] == ranks["relevance"] == position
                assert ranks["bm25"] == (1 if item["page"] == 2 else None)
                assert ranks["embedding"] in (1, 2)
                assert ranks["before_rerank"] == before.get(item["page"])
                if mode == "rrf":
                    before[item["page"]] = position
            details = response["inference"]
            assert details["engine"] == "CPUExecutionProvider"
            assert details["embedding"]["batch_size"] == 8
            assert ("reranker" in details) == (mode == "rerank")
            if mode == "rerank":
                assert details["reranker"]["batch_size"] == 8
            assert set(details["runtime"]) == {"numpy", "onnxruntime", "tokenizers"}
            assert all(v and v != "unavailable" for v in details["runtime"].values())
            assert runtime is None or runtime == details["runtime"]
            runtime = details["runtime"]
            assert {item["page"] for item in response["hits"]} == {1, 2}
            assert all(item["sha256"] == digest for item in response["hits"])
            assert all(other not in item["excerpt"] for item in response["hits"])


def download_library_backup(client: httpx.Client, paper_id: str, pdf: bytes) -> bytes:
    """Export only the fixture library, with notes and a known physical page."""
    root = "/api/library"
    old = client.get(root + "/backup").raise_for_status().json()
    saved = client.patch(f"{root}/{paper_id}", json=SAVED_EDITS).raise_for_status().json()
    assert all(saved[key] == value for key, value in SAVED_EDITS.items())
    params = {"format": "backup", "revision": old["revision"]}
    assert client.get(root + "/export", params=params).status_code == 409

    latest = client.get(root + "/backup").raise_for_status().json()
    assert latest["papers"] == latest["pdfs"] == 1 and latest["pdf_bytes"] == len(pdf)
    params["revision"] = latest["revision"]
    response = client.get(root + "/export", params=params).raise_for_status()
    assert response.headers["content-type"] == "application/zip"
    assert response.headers["content-disposition"].startswith('attachment; filename="ResearchOS-')
    assert "no-store" in response.headers["cache-control"]
    raw = response.content
    assert int(response.headers["content-length"]) == len(raw)
    assert FIXTURE_KEY.encode() not in raw and b"SQLite format" not in raw
    with ZipFile(BytesIO(raw)) as archive:
        document = f"pdf/{paper_id}.pdf"
        assert sorted(archive.namelist()) == ["library.json", "library.sha256", document]
        manifest = archive.read("library.json")
        assert sha256(manifest).hexdigest() == latest["revision"]
        assert archive.read("library.sha256") == latest["revision"].encode()
        assert archive.read(document) == pdf
    return raw


def restore_library_backup(client: httpx.Client, paper_id: str, pdf: bytes, raw: bytes) -> None:
    """Round-trip the first engine's ZIP with the restarted engine, including a stale approval."""
    root = "/api/library"
    path, restore = f"{root}/{paper_id}", root + "/restore"
    headers = {"Content-Type": "application/zip"}
    expected = client.get(path).raise_for_status().json()
    assert all(expected[key] == value for key, value in SAVED_EDITS.items())
    assert client.delete(path).status_code == 204
    # This identifier is stored locally. No lookup or PDF download is requested.
    marker = client.post(root, json={"identifier": "10.1000/local-backup-check"})
    other = root + "/" + marker.raise_for_status().json()["id"]

    def preview() -> dict[str, int | str]:
        plan: dict[str, int | str] = (
            client.post(restore + "/preview", content=raw, headers=headers)
            .raise_for_status()
            .json()
        )
        assert plan["papers"] == plan["pdfs"] == 1
        assert plan["conflicts"] == plan["damaged"] == 0
        return plan

    first = preview()
    assert first["new"] == 1 and client.get(path).status_code == 404
    changed = client.patch(other, json={"notes": "预览后修改"}).raise_for_status().json()
    confirmation = {**headers, "X-ResearchOS-Backup": str(first["approval"])}
    assert client.post(restore, content=raw, headers=confirmation).status_code == 409
    assert client.get(path).status_code == 404
    assert client.get(other).raise_for_status().json() == changed

    fresh = preview()
    assert fresh["new"] == 1 and fresh["approval"] != first["approval"]
    confirmation["X-ResearchOS-Backup"] = str(fresh["approval"])
    result = client.post(restore, content=raw, headers=confirmation).raise_for_status()
    assert result.json() == fresh
    assert client.get(path).raise_for_status().json() == expected
    assert client.get(path + "/pdf").raise_for_status().content == pdf
    assert client.get(other).raise_for_status().json() == changed
    repeated = preview()
    assert repeated["new"] == 0 and repeated["identical"] == 1
    assert client.delete(other).status_code == 204


def archived_pdf(data: Path, paper_id: str, digest: str) -> Path:
    """A synthetic legacy JSONL citation, independent of the engine's current ID code."""
    folder = data / "runs" / str(uuid4())
    folder.mkdir(parents=True)
    page = SECOND_PAGE.format(ORIGINAL)
    start = page.index(ORIGINAL)
    end = start + len(ORIGINAL)
    page_hash = sha256(page.encode()).hexdigest()
    source = "src-" + sha256(f"pdf:{paper_id}:{digest}".encode()).hexdigest()[:16]
    snapshot = "snap-" + sha256(f"{source}:{page_hash}:None:pdf-page-2".encode()).hexdigest()[:16]
    citation = "ev-" + sha256(f"{snapshot}:{start}:{end}".encode()).hexdigest()[:16]
    origin = {
        "source_id": source,
        "source_type": "paper",
        "title": TITLE,
        "library_id": paper_id,
        "content_hash": digest,
        "canonical_url": None,
        "retrieved_at": "2025-01-01T00:00:00Z",
    }
    evidence = {
        "source_id": source,
        "snapshot_id": snapshot,
        "evidence_id": citation,
        "task_id": "fixture",
        "scope": "full_text",
        "exact_span": ORIGINAL,
        "locator": {"page": 2, "start": start, "end": end},
    }
    records = {
        # This is a historical PDF export. It has checked citations but no
        # execution ledger and must never acquire permission for paid actions.
        "manifest.json": {
            "run_id": folder.name,
            "mode": "live",
            "status": "partial",
            "stop_reason": "insufficient_evidence",
        },
        "request.json": {"question": TITLE, "mode": "live", "library_ids": [paper_id]},
        "report.json": {
            "title": TITLE,
            "question": TITLE,
            "mode": "live",
            "status": "partial",
            "stop_reason": "insufficient_evidence",
            "library_titles": [TITLE],
            "summary_claims": [
                {
                    "claim_id": "fixture-claim",
                    "text": ORIGINAL,
                    "kind": "fact",
                    "evidence_ids": [citation],
                }
            ],
            "references": [{"number": 1, "source": origin, "evidence": evidence}],
        },
        "sources.jsonl": origin,
        "evidence.jsonl": evidence,
        "snapshots.jsonl": {
            "snapshot_id": snapshot,
            "source_id": source,
            "content_hash": page_hash,
            "text": page,
            "version": "pdf-page-2",
        },
    }
    for name, record in records.items():
        (folder / name).write_text(json.dumps(record) + "\n", encoding="utf-8")
    return folder


def check_archive(client: httpx.Client, folder: Path, paper_id: str, digest: str) -> str:
    path = f"/api/runs/{folder.name}"
    checked = client.get(path + "/report").raise_for_status()
    assert checked.headers.get("X-ResearchOS-Citations") == "checked"
    assert checked.headers.get("X-ResearchOS-Report-Access") == "read-only"
    report = checked.json()
    (ref,) = report["references"]
    (claim,) = report["summary_claims"]
    assert claim["text"] == ORIGINAL and claim["evidence_ids"] == [ref["evidence"]["evidence_id"]]
    assert ref["source"]["library_id"] == paper_id and ref["source"]["content_hash"] == digest
    url = f"{path}/evidence/{ref['evidence']['evidence_id']}"
    card = client.get(url).raise_for_status().json()
    assert card["verified"] and card["context_available"] and "context" not in card
    assert card["source"] == ref["source"] and card["evidence"] == ref["evidence"]
    assert card["evidence"]["locator"]["page"] == 2 and card["evidence"]["exact_span"] == ORIGINAL
    context = client.get(url, params={"context": "true"}).raise_for_status().json()["context"]
    assert context["before"] + ORIGINAL + context["after"] == SECOND_PAGE.format(ORIGINAL)
    return url


def exchange_pdf(
    client: httpx.Client, paper_id: str, old: bytes, new: bytes, archive: Path, original: str
) -> None:
    path = f"/api/library/{paper_id}/pdf"
    headers = {"Content-Type": "application/pdf"}
    assert client.post(path, content=new, headers=headers).status_code == 409
    removed = client.delete(path).raise_for_status().json()
    assert not removed["has_pdf"] and removed["pdf_sha256"] is None
    db = archive.parents[1] / "library.sqlite3"
    with closing(sqlite3.connect(db.resolve().as_uri() + "?mode=ro", uri=True)) as conn:
        assert not conn.execute("SELECT 1 FROM pdf_text WHERE id=?", (paper_id,)).fetchone()
    check_unavailable(client, paper_id, sha256(old).hexdigest(), missing=True)
    check_archive(client, archive, paper_id, original)
    attached = client.post(path, content=new, headers=headers).raise_for_status().json()
    assert attached["id"] == paper_id and attached["pdf_sha256"] == sha256(new).hexdigest()


def check_missing_records(client: httpx.Client, archive: Path, url: str) -> None:
    for name in ("snapshots", "evidence", "sources"):
        path = archive / f"{name}.jsonl"
        raw = path.read_bytes()
        path.unlink()
        try:
            response = client.get(url, params={"context": "true"})
            if name == "snapshots":
                card = response.raise_for_status().json()
                assert not card["verified"] and "context" not in card
                assert "context_available" not in card
            else:
                assert response.status_code == 404
                detail = response.json()["detail"]
                assert "证据" in detail and ".jsonl" not in detail and str(archive) not in detail
        finally:
            path.write_bytes(raw)
        assert client.get(url).raise_for_status().json()["verified"]


def check_preferences(client: httpx.Client, data: Path, *, fresh: bool) -> None:
    record = data / ".connection.json"
    profile = client.get("/api/preferences").raise_for_status().json()
    assert profile["editable"] and profile["storage_error"] is None
    assert not profile["legacy_available"] and not profile["has_openalex_key"]
    assert "api_key" not in profile and "openalex_key" not in profile
    if fresh:
        assert not record.exists() and not profile["has_key"] and profile["model"] == ""
        # Persist a placeholder only. Never probe a provider or list models.
        endpoint = {"provider": "compatible", "base_url": "http://127.0.0.1:1"}
        saved = client.put("/api/preferences", json={**endpoint, "api_key": FIXTURE_KEY})
        assert saved.raise_for_status().json()["has_key"] and "api_key" not in saved.json()
        assert saved.json()["model"] == ""
        chosen = client.put("/api/preferences", json={**endpoint, "model": "fixture-model"})
        profile = chosen.raise_for_status().json()
    assert profile["has_key"] and profile["model"] == "fixture-model"
    assert FIXTURE_KEY not in json.dumps(profile)
    if os.name == "posix":
        assert stat.S_IMODE(record.stat().st_mode) == 0o600
    assert json.loads(record.read_text(encoding="utf-8"))["api_key"] == FIXTURE_KEY
    assert not (data / ".env").exists()


def wait_for(client: httpx.Client, run_id: str, status: str) -> None:
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        header = client.get(f"/api/runs/{run_id}").raise_for_status().json()
        if header["status"] == status:
            assert header["report_ready"] is (status == "completed")
            assert header["mode"] == "offline" and header["question"] == QUESTION
            assert header["usage"]["model_calls"] == header["usage"]["external_tool_calls"] == 0
            return
        if header["status"] not in ("queued", "running", "awaiting_approval"):
            raise AssertionError(f"Unexpected offline status: {header['status']}")
        time.sleep(0.1)
    raise TimeoutError(f"Offline run did not reach {status}")


def check_report(client: httpx.Client, run_id: str) -> None:
    wait_for(client, run_id, "completed")
    path = f"/api/runs/{run_id}"
    report = client.get(path + "/report?format=json").raise_for_status().json()
    citation = report["references"][0]["evidence"]["evidence_id"]
    evidence = client.get(f"{path}/evidence/{citation}").raise_for_status().json()
    assert evidence["verified"]
    download = client.get(path + "/report?format=md&download=true").raise_for_status()
    assert "attachment" in download.headers["Content-Disposition"] and download.content


def check_workflows(data: Path, start: Callable[[], AbstractContextManager[httpx.Client]]) -> None:
    """Only work with records created by this check, never an existing user profile."""
    if not __debug__:
        raise RuntimeError("Run verification with Python assertions enabled")
    if any(data.iterdir()):
        raise ValueError("Verification requires an empty data directory")
    pdf, updated = two_page_pdf(), two_page_pdf(REPLACEMENT)
    digest = sha256(pdf).hexdigest()
    with start() as client:
        assert client.get("/api/runs").raise_for_status().json() == []
        assert client.get("/api/library").raise_for_status().json() == []
        check_preferences(client, data, fresh=True)
        upload = client.post(
            "/api/library/import",
            params={"title": TITLE},
            content=pdf,
            headers={"Content-Type": "application/pdf"},
        )
        paper_id = upload.raise_for_status().json()["id"]
        check_library(client, paper_id, pdf, ORIGINAL, updated)
        archive = archived_pdf(data, paper_id, digest)
        check_archive(client, archive, paper_id, digest)
        exchange_pdf(client, paper_id, pdf, updated, archive, digest)
        check_library(client, paper_id, updated, REPLACEMENT, pdf)
        check_archive(client, archive, paper_id, digest)
        job = {"question": QUESTION, "mode": "offline"}
        finished = client.post("/api/runs", json=job).raise_for_status().json()["run_id"]
        check_report(client, finished)
        paused = client.post("/api/runs", json={**job, "require_approval": True})
        pending = paused.raise_for_status().json()["run_id"]
        wait_for(client, pending, "awaiting_approval")
        backup = download_library_backup(client, paper_id, updated)

    # Mimic older records in this disposable directory only, with the engine stopped.
    folder = data / "runs" / str(UUID(finished))
    for filename, fields in (
        ("request.json", ("retrieval", "parent_run_id")),
        ("report.json", ("comparison", "assignments")),
    ):
        path = folder / filename
        payload = json.loads(path.read_text(encoding="utf-8"))
        for key in fields:
            payload.pop(key, None)
        path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    with closing(sqlite3.connect(data / "library.sqlite3")) as db, db:
        db.execute("DROP TABLE pdf_text")  # Earlier libraries did not cache extracted pages.

    with start() as client:
        check_preferences(client, data, fresh=False)
        check_library(client, paper_id, updated, REPLACEMENT, pdf)
        check_archive(client, archive, paper_id, digest)
        restore_library_backup(client, paper_id, updated, backup)
        exchange_pdf(client, paper_id, updated, pdf, archive, digest)
        check_library(client, paper_id, pdf, ORIGINAL, updated)
        history = client.get("/api/runs").raise_for_status().json()
        assert {row["run_id"]: row["status"] for row in history} == {
            finished: "completed",
            pending: "awaiting_approval",
            archive.name: "partial",
        }
        check_report(client, finished)
        resumed = client.post(f"/api/runs/{pending}/resume", json={"decision": "approve"})
        assert resumed.status_code == 202
        check_report(client, pending)
        assert client.delete(f"/api/library/{paper_id}").status_code == 204
        check_unavailable(client, paper_id, digest, missing=True)
        url = check_archive(client, archive, paper_id, digest)
        check_missing_records(client, archive, url)
        for run_id in (finished, pending, archive.name):
            assert client.delete(f"/api/runs/{run_id}").status_code == 204
        assert client.get(url).status_code == 404
        assert client.get("/api/runs").raise_for_status().json() == []
        assert client.get("/api/library").raise_for_status().json() == []


def verify(app: Path | None, data: Path, models: Path | None = None) -> None:
    if app is None:
        audit_web(ROOT / "web/dist", project_version(ROOT), ROOT / "web")
    else:
        audit_web(app / "Contents/Resources/web", project_version(ROOT))
    check_workflows(data, lambda: launch(app, data, models))
    engine = "Bundled" if app else "Source"
    print(
        f"{engine} engine passed isolated startup, web assets, preferences, PDF replacement "
        "and restoration, search, archived citations, missing files, legacy history, "
        "approval recovery, library ZIP backup and restore, stale confirmations, "
        "export, deletion and shutdown."
    )
    if models:
        print("Local E5, cross-encoder and preview vector reuse passed on both starts.")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("app", type=Path, nargs="?")
    parser.add_argument("--source", action="store_true", help="Test the source engine and web/dist")
    parser.add_argument("--models", type=Path, help="Optional external E5 and reranker directory")
    args = parser.parse_args()
    if bool(args.app) == args.source:
        parser.error("Specify exactly one of a macOS app or --source")
    with TemporaryDirectory(prefix="researchos-macos-test-") as temp:
        verify(
            args.app.resolve() if args.app else None,
            Path(temp),
            args.models.resolve(strict=True) if args.models else None,
        )


if __name__ == "__main__":
    main()
