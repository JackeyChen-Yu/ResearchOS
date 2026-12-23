"""Exercise the bundled engine independently of the source interpreter."""

import argparse
import http.cookiejar
import json
import os
import selectors
import stat
import subprocess
import time
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.error import HTTPError
from urllib.request import HTTPCookieProcessor, ProxyHandler, Request, build_opener


def bundled_engine(app: Path) -> Path:
    contents = app / "Contents"
    helper = contents / "Helpers" / "researchos-engine.app" / "Contents" / "MacOS"
    if helper.is_dir():
        return helper / "researchos-engine"
    return contents / "MacOS" / "researchos-engine"


def verify(app: Path, data: Path) -> None:
    engine = bundled_engine(app)
    web = app / "Contents" / "Resources" / "web"
    environment = {
        **os.environ,
        "LLM_API_KEY": "",
        "OPENALEX_API_KEY": "",
        "TAVILY_API_KEY": "",
        "RESEARCHOS_MODE": "offline",
        "ENABLE_REMOTE_TRACING": "false",
        "ENABLE_WEB": "false",
        "ENABLE_LONG_TERM_MEMORY": "false",
    }
    with (data / "engine.log").open("w+t", encoding="utf-8") as log:
        process = subprocess.Popen(
            [
                str(engine),
                "--app-data",
                str(data),
                "--web-dir",
                str(web),
            ],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=log,
            cwd=data,
            env=environment,
        )
        assert process.stdin is not None and process.stdout is not None
        try:
            with selectors.DefaultSelector() as selector:
                selector.register(process.stdout, selectors.EVENT_READ)
                if not selector.select(timeout=35):
                    raise TimeoutError("Desktop engine did not announce startup")
            session = json.loads(process.stdout.readline())
            base = f"http://127.0.0.1:{session['port']}"
            client = build_opener(ProxyHandler({}), HTTPCookieProcessor(http.cookiejar.CookieJar()))
            try:
                client.open(f"{base}/api/config", timeout=5).close()
            except HTTPError as exc:
                assert exc.code == 403
            else:
                raise AssertionError("Desktop engine admitted an unauthenticated HTTP client")

            def fetch(
                path: str, *, body: dict[str, str] | None = None, method: str | None = None
            ) -> object:
                request = Request(
                    base + path,
                    data=json.dumps(body).encode() if body is not None else None,
                    headers={"Content-Type": "application/json"} if body is not None else {},
                    method=method,
                )
                with client.open(request, timeout=5) as response:
                    return None if response.status == 204 else json.load(response)

            with client.open(
                Request(base + "/", headers={"X-ResearchOS-Desktop": session["token"]}), timeout=5
            ) as response:
                assert b"ResearchOS" in response.read()
            config = fetch("/api/config")
            assert isinstance(config, dict) and config["desktop"] is True
            assert config["default_rounds"] == 4
            preferences = fetch("/api/preferences")
            assert isinstance(preferences, dict) and preferences["editable"]
            assert preferences["has_key"] is False and "api_key" not in preferences
            assert preferences["storage_error"] is None and preferences["model"] == ""
            saved = fetch(
                "/api/preferences",
                method="PUT",
                body={
                    "base_url": "https://api.deepseek.com",
                    "api_key": "researchos-synthetic-verification",
                },
            )
            assert isinstance(saved, dict) and saved["has_key"] and "api_key" not in saved
            assert saved["model"] == ""
            chosen = fetch("/api/preferences", method="PUT", body={"model": "fixture-model"})
            assert (
                isinstance(chosen, dict)
                and chosen["has_key"]
                and chosen["model"] == "fixture-model"
            )
            record = data / ".connection.json"
            assert stat.S_IMODE(record.stat().st_mode) == 0o600
            assert json.loads(record.read_text())["api_key"] == "researchos-synthetic-verification"
            assert not (data / ".env").exists()
            start = fetch("/api/runs", body={"question": "甲和乙哪个更好？", "mode": "offline"})
            assert isinstance(start, dict)
            path = f"/api/runs/{start['run_id']}"
            deadline = time.monotonic() + 30
            while time.monotonic() < deadline:
                header = fetch(path)
                assert isinstance(header, dict)
                if header["report_ready"]:
                    assert header["status"] == "completed"
                    break
                time.sleep(0.1)
            else:
                raise TimeoutError("The bundled engine did not complete the offline research")
            report = fetch(path + "/report?format=json")
            assert isinstance(report, dict) and report["references"]
            citation = report["references"][0]["evidence"]["evidence_id"]
            evidence = fetch(f"{path}/evidence/{citation}")
            assert isinstance(evidence, dict) and evidence["verified"]
            with client.open(f"{base}{path}/report?format=md&download=true", timeout=5) as download:
                assert "attachment" in download.headers["Content-Disposition"] and download.read()
            assert fetch(path, method="DELETE") is None
            assert fetch("/api/runs") == []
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
    assert process.returncode == 0
    print("Bundled engine passed startup, settings, citation, export, deletion and shutdown.")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("app", type=Path)
    args = parser.parse_args()
    with TemporaryDirectory(prefix="researchos-macos-test-") as temp:
        verify(args.app.resolve(), Path(temp))


if __name__ == "__main__":
    main()
