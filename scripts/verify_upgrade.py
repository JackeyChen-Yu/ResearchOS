"""Upgrade a disposable profile made by the pinned 0.4.1 desktop service.

Requires the trusted local project Git history and an already built workbench.
Neither a profile path nor a user-selected revision is accepted.
"""

import argparse
import inspect
import json
import os
import shutil
import subprocess
import sys
from dataclasses import dataclass
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any
from uuid import UUID
from zipfile import BadZipFile, ZipFile

import httpx
import verify_macos as desktop
from audit_package import ROOT, audit_app, audit_web, project_version

COMMIT = "2b9a9ff771cc5e9942b5bc36f52ff37d9e1f69ba"
APPLICATION = "be00da7a0a92f964d967e8833f09569269345f00b09599e8f71cdb0275ed82db"
CORPUS = "fixtures/synthetic/corpus.json"
# All imports after the source path is installed belong to the old local application.
ENTRY = """import sys
from pathlib import Path
src = Path(sys.argv.pop(1))
sys.path.insert(0,str(src))
from researchos import desktop
if Path(desktop.__file__).resolve() != src / 'researchos' / 'desktop.py':
    raise RuntimeError('Imported a different desktop service')
sys.exit(desktop.main())
"""


def inputs(raw: bytes) -> dict[str, bytes]:
    """Verify filenames and contents before writing or importing any historical code."""
    with ZipFile(BytesIO(raw)) as archive:
        selected = {}
        for info in archive.infolist():
            key = info.orig_filename
            if key != CORPUS and not (
                key.startswith("src/researchos/")
                and key.endswith(".py")
                and not key.startswith("src/researchos/evaluation/")
                and not key.endswith("/cli.py")
            ):
                continue
            if (
                key in selected
                or any(p in ("", ".", "..") for p in key.split("/"))
                or "\\" in key
                or ":" in key
            ):
                raise ValueError("Invalid historical path")
            selected[key] = archive.read(info).replace(b"\r\n", b"\n")
    digest = sha256(
        b"".join(k.encode() + b"\0" + sha256(v).digest() for k, v in sorted(selected.items()))
    )
    if digest.hexdigest() != APPLICATION:
        raise ValueError("The local 0.4.1 application does not match the pinned snapshot")
    return selected


def historical_files(repo: Path) -> dict[str, bytes]:
    """Do not fetch missing history in a partial clone."""
    raw = subprocess.run(
        [
            "git",
            "--no-replace-objects",
            "-c",
            "core.autocrlf=false",
            "archive",
            "--format=zip",
            COMMIT,
            "src/researchos",
            CORPUS,
        ],
        cwd=repo,
        capture_output=True,
        timeout=40,
        check=True,
        env={**os.environ, "GIT_NO_LAZY_FETCH": "1", "GIT_TERMINAL_PROMPT": "0"},
    ).stdout
    return inputs(raw)


def windows_port(files: dict[str, bytes]) -> None:
    """Adapt OS calls in memory only. Keep the old schema, graph and serialization."""
    from researchos.persistence.run import exclusive_run

    key = "src/researchos/persistence/run.py"
    run = files[key].decode()
    first = run.index("@contextmanager\ndef exclusive_run")
    end = run.index("@dataclass", first)
    head = run[:first].replace(
        "from fcntl import LOCK_EX, LOCK_NB, LOCK_UN, flock", "import os,sys"
    )
    files[key] = (head + inspect.getsource(exclusive_run) + "\n\n" + run[end:]).encode()
    key = "src/researchos/storage.py"
    files[key] = (
        files[key]
        .replace(b"stream.flush()", b"stream.close()")
        .replace(b'encoding="utf-8", dir=path', b'encoding="utf-8",newline="\\n", dir=path')
    )
    key = "src/researchos/desktop.py"
    files[key] = files[key].replace(
        b"connection_store=FileConnectionStore(data / CONNECTION_FILE)", b"connection_store=None"
    )


@dataclass(frozen=True)
class Records:
    paper: str
    completed: str
    paused: str
    pinned: dict[str, Any]


def seed(client: httpx.Client) -> Records:
    root = "/api/library"
    assert client.get(root).raise_for_status().json() == []
    assert client.get("/api/runs").raise_for_status().json() == []
    pref = client.get("/api/preferences").raise_for_status().json()
    assert not pref["has_key"] and not pref["has_openalex_key"]
    ident = (
        client.post(
            root + "/import",
            params={"title": desktop.TITLE},
            content=desktop.two_page_pdf(),
            headers={"Content-Type": "application/pdf"},
        )
        .raise_for_status()
        .json()["id"]
    )
    client.patch(
        root + "/" + ident, json={"title": desktop.TITLE, **desktop.SAVED_EDITS}
    ).raise_for_status()
    job = {"mode": "offline", "question": desktop.QUESTION}
    run_id = client.post("/api/runs", json=job).raise_for_status().json()["run_id"]
    desktop.wait_for(client, run_id, "completed")
    discussion = f"/api/runs/{run_id}/conversation"
    reply = (
        client.post(
            discussion, json={"revision": "0", "question": "依据是什么？", "allow_external": False}
        )
        .raise_for_status()
        .json()
    )
    pinned = (
        client.patch(discussion, json={"revision": reply["revision"], "pinned_turn": 1})
        .raise_for_status()
        .json()
    )
    assert pinned["pinned_turn"] == 1 and len(pinned["turns"]) == 1
    pending = (
        client.post("/api/runs", json={**job, "require_approval": True})
        .raise_for_status()
        .json()["run_id"]
    )
    desktop.wait_for(client, pending, "awaiting_approval")
    return Records(ident, str(UUID(run_id)), str(UUID(pending)), pinned)


def history_check(client: httpx.Client, records: Records, *, first: bool) -> None:
    ident, old, paused = records.paper, records.completed, records.paused
    (paper,) = client.get("/api/library").raise_for_status().json()
    assert paper["title"] == desktop.TITLE
    assert all(paper[k] == v for k, v in desktop.SAVED_EDITS.items())
    pdf = desktop.two_page_pdf()
    desktop.check_library(
        client, ident, pdf, desktop.ORIGINAL, desktop.two_page_pdf(desktop.REPLACEMENT)
    )
    rows = client.get("/api/runs").raise_for_status().json()
    assert len(rows) == 2 and {row["run_id"]: row["status"] for row in rows} == {
        old: "completed",
        paused: "awaiting_approval" if first else "completed",
    }
    assert all(row["mode"] == "offline" for row in rows)
    desktop.check_report(client, old)
    current = client.get(f"/api/runs/{old}/conversation").raise_for_status().json()
    assert current == records.pinned
    if first:
        result = client.post(f"/api/runs/{paused}/resume", json={"decision": "approve"})
        assert result.status_code == 202
    desktop.check_report(client, paused)
    # Export the migrated notes and physical page from exactly the observed catalog.
    rev = sha256(f"{paper['revision']}:{paper['page']}".encode("ascii")).hexdigest()
    for fmt in ("ris", "md"):
        response = client.get("/api/library/export", params={"format": fmt, "revision": rev})
        assert str(desktop.SAVED_EDITS["notes"]) in response.raise_for_status().text
    assert client.get("/api/library/backup").raise_for_status().json()["pdf_bytes"] == len(pdf)


def snapshot(root: Path) -> dict[str, str]:
    return {
        p.relative_to(root).as_posix(): sha256(p.read_bytes()).hexdigest()
        for p in root.rglob("*")
        if p.is_file()
    }


def check(repo: Path, app: Path | None) -> dict[str, Any]:
    if not __debug__:
        raise RuntimeError("Enable Python assertions for verification")
    version = project_version(ROOT)
    if app:
        audit_app(app, version)
        web = app / "Contents/Resources/web"
    else:
        web = ROOT / "web/dist"
        audit_web(web, version, ROOT / "web")
        # A development checkout elsewhere on PYTHONPATH must not impersonate the target.
        import researchos

        if Path(researchos.__file__).resolve().parent != ROOT / "src/researchos":
            raise ValueError("Use the installed project environment from this checkout")
    files = historical_files(repo)
    if sys.platform == "win32":
        windows_port(files)
    with TemporaryDirectory(prefix="researchos-upgrade-") as tmp:
        root = Path(tmp).resolve()
        old = root / "historical"
        for name, content in files.items():
            out = old / name
            out.parent.mkdir(exist_ok=True, parents=True)
            with out.open("xb") as stream:
                stream.write(content)
        data = root / "original"
        data.mkdir()
        # The old API only needs a local index to set the desktop session cookie.
        # No JavaScript is executed by the probe.
        cmd = [sys.executable, "-I", "-B", "-c", ENTRY, str(old / "src")]
        with desktop.desktop_process(cmd, data, web) as (client, token):
            assert client.get("/api/config").status_code == 403
            client.get("/", headers={"X-ResearchOS-Desktop": token}).raise_for_status()
            records = seed(client)
        original = snapshot(data)
        copied = shutil.copytree(data, root / "copy")
        completed = copied / "runs" / records.completed
        baseline = snapshot(completed)
        assert {"report.json", "request.json", "conversation.json"} <= baseline.keys()
        for first in (True, False):
            with desktop.launch(app, copied) as client:
                history_check(client, records, first=first)
            assert snapshot(completed) == baseline
            assert snapshot(data) == original
    return {
        "schema": "researchos-upgrade-v1",
        "from_version": "0.4.1",
        "source_commit": COMMIT,
        "application_sha256": APPLICATION,
        "current_version": version,
        "legacy_engine": "source",
        "current_engine": "bundled" if app else "source",
        "platform": sys.platform,
        "windows_adaptations": ["file_lock", "temporary_replace", "no_connection_store"]
        if sys.platform == "win32"
        else [],
        "fixture": "synthetic",
        "new_starts": 2,
        "legacy_untouched": True,
        "completed_unchanged": True,
        "checks": [
            "saved_notes_and_page",
            "pdf_search",
            "report_evidence",
            "pinned_followup",
            "resume_offline_approval",
            "export_ris_md",
            "backup_preview",
        ],
        "external_requests": 0,
        "native_window_verified": False,
    }


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument(
        "--repository", type=Path, default=ROOT, help="Trusted local Git checkout containing 0.4.1"
    )
    parser.add_argument(
        "--app", type=Path, help="Check a trusted locally built macOS bundle as the target"
    )
    parser.add_argument("--output", type=Path, help="New JSON receipt path")
    args = parser.parse_args(argv)
    if args.output and (
        args.output.exists() or args.output.is_symlink() or not args.output.parent.is_dir()
    ):
        parser.error("Choose a new receipt file in an existing directory")
    if args.app and sys.platform != "darwin":
        parser.error("A bundled application requires a Mac")
    try:
        data = check(args.repository, args.app.resolve(strict=True) if args.app else None)
        encoded = json.dumps(data, allow_nan=False, indent=2)
        if args.output:
            with args.output.open("x", encoding="utf8", newline="\n") as stream:
                stream.write(encoded + "\n")
        print(encoded)
    except subprocess.CalledProcessError:
        parser.error(
            "Missing local 0.4.1 Git history. Use --repository with a trusted complete checkout."
        )
    except (
        OSError,
        RuntimeError,
        ValueError,
        KeyError,
        BadZipFile,
        subprocess.TimeoutExpired,
        httpx.HTTPError,
        AssertionError,
    ) as exc:
        parser.error(
            f"Upgrade check failed ({type(exc).__name__}). "
            "Check the build, local history and profile compatibility."
        )


if __name__ == "__main__":
    main()
