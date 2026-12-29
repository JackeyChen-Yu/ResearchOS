"""Exercise the native shell's actual HTTP contract and its Foundation policy when available."""

import json
import platform
import shutil
import subprocess
import sys
from pathlib import Path
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from researchos.api.app import DESKTOP_HEADER, create_app
from researchos.config import Settings

SWIFT = shutil.which("swiftc")
NODE = shutil.which("node")
SOURCE = Path(__file__).resolve().parents[1] / "macos/ResearchOS.swift"
TOKEN = "fixture_" + "X" * 35
PORT = 37001
ROOT = f"http://127.0.0.1:{PORT}"
PDF = b"%PDF-1.7\n1 0 obj\n<<>>\nendobj\n%%EOF\n"
pytestmark = pytest.mark.allow_hosts(["127.0.0.1"], allow_unix_socket=True)


@pytest.fixture
def responses(tmp_path):
    """Use real local route responses, including the cases that must not replace the page."""
    dist = tmp_path / "web"
    (dist / "assets").mkdir(parents=True)
    (dist / "index.html").write_text("<title>ResearchOS</title>", encoding="utf-8")
    runs = tmp_path / "runs"
    run = runs / str(uuid4())
    run.mkdir(parents=True)
    settings = Settings(_env_file=None, researchos_data_dir=tmp_path / "data")
    app = create_app(settings, runs, dist, desktop_token=TOKEN)
    with TestClient(app, base_url=ROOT) as client:
        assert client.get("/").status_code == 403
        html = client.get("/", headers={DESKTOP_HEADER: TOKEN})
        assert html.status_code == 200
        assert html.headers["content-type"].partition(";")[0] == "text/html"
        item = (
            client.post(
                "/api/library/import?title=test",
                headers={"content-type": "application/pdf"},
                content=PDF,
            )
            .raise_for_status()
            .json()
        )
        pdf = f"/api/library/{item['id']}/pdf?download=true&sha256="
        report = f"/api/runs/{run.name}/report"
        missing = f"/api/runs/{uuid4()}/report?format=json&download=true"
        errors = [
            client.get(missing),
            client.get(report + "?format=md&download=true"),
            client.get(pdf + "0" * 64),
            client.get("/api/library/export?format=backup&revision=" + "0" * 64),
        ]
        assert [r.status_code for r in errors] == [404, 409, 409, 409]
        for fmt in ("md", "json"):
            (run / f"report.{fmt}").write_bytes(b"{}")
        revision = client.get("/api/library/backup").raise_for_status().json()["revision"]
        files = [
            client.get(pdf + item["pdf_sha256"]),
            client.get(report + "?format=md&download=true"),
            client.get(report + "?format=json&download=true"),
            client.get("/api/library/export?format=ris"),
            client.get("/api/library/export?format=md"),
            client.get("/api/library/export?format=backup&revision=" + revision),
        ]
        assert files[0].content == PDF
        assert files[-1].content.startswith(b"PK\x03\x04")
        return files, errors


def test_successful_exports_are_attachments_and_failures_are_json(responses):
    files, errors = responses
    for response in files:
        assert response.is_success
        name = response.headers["content-disposition"].split(";", 1)[0]
        assert name.strip().lower() == "attachment"
    for response in errors:
        assert response.headers.get("content-disposition") is None
        assert response.headers["content-type"].startswith("application/json")


@pytest.mark.skipif(NODE is None, reason="Node unavailable on this host")
def test_workbench_bridge_awaits_page_and_disconnects_without_returning_private_inputs():
    # Run the same JS bodies WebKit receives, with local event targets and no server.
    source = SOURCE.read_text(encoding="utf-8")
    scripts = {
        name: source.split(f'static let {name} = """', 1)[1].split('"""', 1)[0]
        for name in ("closeState", "disconnect")
    }
    probe = r"""
const assert = require('node:assert/strict')
const scripts = JSON.parse(require('node:fs').readFileSync(0, 'utf8'))
const AsyncFunction = (async () => {}).constructor
const check = new AsyncFunction('window', scripts.closeState)
const disconnect = new Function('window', 'document', scripts.disconnect)
const page = new EventTarget()
async function run() {
    assert.equal(await check(page), 'unknown')
    page.addEventListener('researchos:query-close', event => event.preventDefault())
    assert.equal(await check(page), 'edits')
    for (const state of ['safe', 'active', 'edits', 'both', 'unknown']) {
        page.researchOSCloseState = async () => Promise.resolve(state)
        assert.equal(await check(page), state)
    }
    for (const invalid of [true, 'private text', {note: 'private text'}, null]) {
        page.researchOSCloseState = async () => invalid
        assert.equal(await check(page), 'unknown')
    }
    page.researchOSCloseState = async () => { throw new Error('private text') }
    assert.equal(await check(page), 'unknown')
    const events = []
    page.addEventListener('researchos:disconnected', () => events.push('recover'))
    disconnect(page, {
        createElement(name) { assert.equal(name, 'meta'); return {} },
        head: { append(policy) { events.push(policy.httpEquiv, policy.content) } },
    })
    assert.deepEqual(events, [
        'Content-Security-Policy', "connect-src 'none'; form-action 'none'", 'recover',
    ])
}
run().catch(error => { console.error(error); process.exitCode = 1 })
"""
    subprocess.run(
        [NODE, "-e", probe], input=json.dumps(scripts), text=True, check=True, timeout=15
    )


@pytest.mark.skipif(SWIFT is None, reason="Swift compiler unavailable on this host")
def test_native_policy_on_real_attachment_and_error_headers(responses, tmp_path):
    files, errors = responses
    payload = {
        "session": {"port": PORT, "token": TOKEN},
        "probes": [
            {
                "url": str(r.url),
                "status": r.status_code,
                "disposition": r.headers.get("content-disposition"),
                "expected": r.is_success,
            }
            for r in files + errors
        ],
    }
    cases = tmp_path / "probes.json"
    cases.write_text(json.dumps(payload), encoding="utf-8")
    fixture = tmp_path / "Probe.swift"
    fixture.write_text(
        r"""
import Foundation

private struct Batch: Decodable {
    struct Probe: Decodable {
        let url: URL
        let status: Int
        let disposition: String?
        let expected: Bool
    }
    let session: EngineSession
    let probes: [Probe]
}

@main
struct NativeProbe {
    static func checkFailedExports(_ file: URL) {
        var exports = ExportWrites<NSObject, NSObject>()
        let first = NSObject(), second = NSObject(), save = NSObject(), other = NSObject()

        // The writer disappears during the page's asynchronous quit probe.
        precondition(exports.present(save, for: first))
        precondition(exports.select(file, in: save, for: first) == file)
        precondition(exports.finish(first, result: .failed) == nil)
        precondition(!exports.takeFailure(checkingExit: true, sheetAttached: false))
        precondition(!exports.pendingWrites && exports.failurePending)
        let blocked = exports.exitWarning(.safe)
        precondition(blocked?.detail.contains("导出失败") == true)
        precondition(!exports.failurePending && exports.exitWarning(.safe) == nil)

        // An error for A must not cancel B's sheet. Either cancelling or
        // accepting B allows the queued notice once AppKit detaches the sheet.
        for selected in [true, false] {
            precondition(exports.present(save, for: first))
            precondition(exports.select(file, in: save, for: first) == file)
            precondition(exports.present(other, for: second))
            precondition(exports.finish(first, result: .failed) == nil)
            precondition(!exports.takeFailure(checkingExit: false, sheetAttached: false))
            let destination = selected ? file : nil
            precondition(exports.select(destination, in: other, for: second) == destination)
            precondition(!exports.takeFailure(checkingExit: false, sheetAttached: true))
            precondition(exports.takeFailure(checkingExit: false, sheetAttached: false))
            precondition(!exports.takeFailure(checkingExit: false, sheetAttached: false))
            precondition(exports.pendingWrites == selected)
            precondition(exports.finish(second) == nil)
        }

        // A later failure invalidates an already visible quit decision.
        precondition(exports.present(save, for: first))
        precondition(exports.select(file, in: save, for: first) == file)
        precondition(exports.exitWarning(.edits)?.detail.contains("文件下载") == true)
        precondition(exports.finish(first, result: .failed) == nil)
        precondition(!exports.takeFailure(checkingExit: true, sheetAttached: true))
        precondition(exports.failurePending)
        let updated = exports.exitWarning(.edits)
        precondition(updated?.detail.contains("导出失败") == true)
        precondition(updated?.detail.contains("未保存") == true)
        precondition(updated?.detail.contains("文件下载") == false)
        precondition(!exports.failurePending)
        precondition(exports.exitWarning(.safe) == nil)
    }

    static func checkInterruptedDownloads(_ file: URL) {
        var exports = ExportWrites<NSObject, NSObject>()
        let download = NSObject(), panel = NSObject()

        // Closing the chooser or losing the view before selection writes nothing.
        precondition(exports.present(panel, for: download))
        precondition(exports.finish(download, result: .cancelled) === panel)
        precondition(exports.present(panel, for: download))
        precondition(exports.reset(quitting: false).panel === panel)
        precondition(exports.exitWarning(.safe) == nil)

        // WebKit may report cancellation before teardown, or its delegate may
        // already be gone. Either order must report the interrupted backup once.
        for callbackFirst in [true, false] {
            precondition(exports.present(panel, for: download))
            precondition(exports.select(file, in: panel, for: download) == file)
            if callbackFirst {
                precondition(exports.finish(download, result: .cancelled) == nil)
            }
            let stopped = exports.reset(quitting: false)
            precondition(stopped.writers.isEmpty == callbackFirst)
            if !callbackFirst {
                precondition(exports.finish(download, result: .cancelled) == nil)
            }
            precondition(!exports.pendingWrites && exports.failurePending)
            precondition(!exports.takeFailure(checkingExit: true, sheetAttached: false))
            let warning = exports.exitWarning(.unknown)
            precondition(warning?.detail.contains("不完整") == true)
            precondition(warning?.detail.contains("中断研究") == true)
            precondition(exports.exitWarning(.safe) == nil)
        }

        // Quitting after explicit consent must not trigger a second warning.
        precondition(exports.present(panel, for: download))
        precondition(exports.select(file, in: panel, for: download) == file)
        precondition(exports.exitWarning(.safe) != nil)
        precondition(exports.reset(quitting: true).writers.count == 1)
        precondition(exports.exitWarning(.safe) == nil)
    }

    static func checkDownloads(_ destination: URL) {
        var exports = ExportWrites<NSObject, NSObject>()
        let first = NSObject(), second = NSObject(), save = NSObject(), other = NSObject()
        precondition(!exports.pendingWrites && !exports.hasOpenPanel)
        precondition(exports.present(save, for: first))
        precondition(!exports.present(other, for: second))
        precondition(exports.hasOpenPanel && !exports.pendingWrites)
        // Wrong panel, cancel, and invalid destinations must never start a write.
        precondition(exports.select(destination, in: other, for: first) == nil)
        precondition(exports.hasOpenPanel)
        precondition(exports.select(nil, in: save, for: first) == nil)
        precondition(!exports.hasOpenPanel && !exports.pendingWrites)
        precondition(exports.present(save, for: first))
        let remote = URL(string: "https://example.invalid")
        precondition(exports.select(remote, in: save, for: first) == nil)
        precondition(!exports.pendingWrites)
        // A terminal callback can arrive before AppKit calls the save completion.
        precondition(exports.present(save, for: first))
        precondition(exports.finish(first) === save)
        precondition(exports.select(destination, in: save, for: first) == nil)
        precondition(!exports.pendingWrites && !exports.hasOpenPanel)

        precondition(exports.present(save, for: first))
        precondition(exports.select(destination, in: save, for: first) == destination)
        precondition(exports.pendingWrites && !exports.hasOpenPanel)
        precondition(!exports.present(save, for: first))
        for state in [CloseState.safe, .active, .edits, .both, .unknown] {
            let prompt = state.exitWarning(pendingWrites: exports.pendingWrites)
            precondition(prompt?.detail.contains("文件下载") == true)
            if let original = state.warning {
                precondition(prompt?.detail.contains(original.detail) == true)
            }
        }
        precondition(exports.present(other, for: second))
        precondition(exports.select(destination, in: other, for: second) == destination)
        precondition(exports.finish(first) == nil)
        precondition(exports.finish(first) == nil && exports.pendingWrites)
        precondition(exports.finish(second) == nil)
        precondition(CloseState.safe.exitWarning(pendingWrites: exports.pendingWrites) == nil)
        let edits = CloseState.edits.exitWarning(pendingWrites: false)
        precondition(edits?.detail == CloseState.edits.warning?.detail)

        // A renderer restart detaches both kinds of work. Late callbacks from
        // the old generation must not dismiss a new sheet or register a write.
        precondition(exports.present(save, for: first))
        precondition(exports.select(destination, in: save, for: first) == destination)
        precondition(exports.present(other, for: second))
        let old = exports.reset(quitting: false)
        precondition(old.panel === other && old.writers.count == 1 && old.writers[0] === first)
        precondition(!exports.pendingWrites && !exports.hasOpenPanel)
        precondition(exports.takeFailure(checkingExit: false, sheetAttached: false))
        precondition(!exports.takeFailure(checkingExit: false, sheetAttached: false))
        let newest = NSObject(), panel = NSObject()
        precondition(exports.present(panel, for: newest))
        precondition(exports.select(destination, in: other, for: second) == nil)
        precondition(exports.finish(first) == nil)
        precondition(exports.hasOpenPanel && !exports.pendingWrites)
        precondition(exports.select(destination, in: panel, for: newest) == destination)
        precondition(exports.finish(newest) == nil && !exports.pendingWrites)
    }

    static func main() throws {
        let file = URL(fileURLWithPath: CommandLine.arguments[1])
        checkDownloads(file.appendingPathExtension("zip"))
        checkFailedExports(file.appendingPathExtension("zip"))
        checkInterruptedDownloads(file.appendingPathExtension("zip"))
        let batch = try JSONDecoder().decode(Batch.self, from: Data(contentsOf: file))
        precondition(CloseState.safe.warning == nil)
        for state in [CloseState.active, .both] {
            let prompt = state.warning
            precondition(prompt?.detail.contains("研究") == true)
            precondition(prompt?.detail.contains("保存修改") == true)
            precondition(prompt?.detail.contains("恢复备份") == true)
        }
        precondition(CloseState.both.warning?.detail.contains("未保存") == true)
        for key in ["edits", "active", "both", "unknown"] {
            precondition(CloseState(rawValue: key)?.warning != nil)
        }
        let session = batch.session
        precondition(session.url?.absoluteString == "http://127.0.0.1:37001/")
        precondition(EngineSession(port: 0, token: session.token).url == nil)
        precondition(EngineSession(port: 65536, token: session.token).url == nil)
        precondition(EngineSession(port: 80, token: session.token + "\r\n").url == nil)
        precondition(EngineSession(port: 80, token: "short").url == nil)
        for item in batch.probes {
            precondition(session.isExport(item.url))
            let ok = session.isAttachment(
                item.url, status: item.status, disposition: item.disposition
            )
            precondition(ok == item.expected)
            precondition(!session.isAttachment(item.url, status: 409, disposition: "attachment"))
            precondition(!session.isAttachment(item.url, status: 200, disposition: "attachmentXYZ"))
            precondition(!session.isAttachment(item.url, status: 200, disposition: "inline"))
        }
        let paper = String(repeating: "a", count: 32)
        let digest = String(repeating: "b", count: 64)
        let structure = "http://127.0.0.1:37001/api/library/\(paper)/structure"
        for format in ["json", "md"] {
            let url = URL(string: "\(structure)/export?sha256=\(digest)&format=\(format)")
            precondition(session.isAttachment(url, status: 200, disposition: "attachment"))
        }
        for url in [
            "https://127.0.0.1:37001/api/library/export",
            "http://127.0.0.1:37002/api/library/export",
            "http://localhost:37001/api/library/export",
            "http://user@127.0.0.1:37001/api/library/export",
            "http://127.0.0.1:37001/api/config",
            "http://127.0.0.1:37001/api/runs/example/report?format=json",
            "http://127.0.0.1:37001/api/library/example/pdf?download=false",
            "\(structure)/export?sha256=invalid&format=json",
            "\(structure)/export?sha256=\(digest)&format=html",
            "\(structure)?sha256=\(digest)&format=json",
            "file:///tmp/example",
        ] {
            precondition(!session.isExport(URL(string: url)))
        }
        #if canImport(Darwin)
        let original = try Data(contentsOf: file)
        let logURL = file.deletingLastPathComponent().appendingPathComponent("desktop.log")
        let files = FileManager.default
        for symbolic in [true, false] {
            if symbolic { try files.createSymbolicLink(at: logURL, withDestinationURL: file) }
            else { try files.linkItem(at: file, to: logURL) }
            do {
                _ = try openDesktopLog(logURL)
                fatalError("redirected log accepted")
            } catch {}
            let unchanged = try Data(contentsOf: file)
            precondition(unchanged == original)
            try files.removeItem(at: logURL)
        }
        let log = try openDesktopLog(logURL)
        try log.close()
        let attrs = try files.attributesOfItem(atPath: logURL.path)
        precondition((attrs[.posixPermissions] as? NSNumber)?.intValue == 0o600)
        #endif
    }
}
""",
        encoding="utf-8",
    )
    binary = tmp_path / ("probe.exe" if sys.platform == "win32" else "probe")
    command = [SWIFT, "-parse-as-library", "-module-cache-path", str(tmp_path / "modules")]
    if sys.platform == "darwin":
        command += ["-target", f"{platform.machine()}-apple-macos14.0"]
        subprocess.run([*command, "-typecheck", SOURCE], check=True)
    subprocess.run(
        [*command, "-D", "RESEARCHOS_POLICY_TESTS", SOURCE, fixture, "-o", binary], check=True
    )
    subprocess.run([binary, cases], check=True, timeout=20)
