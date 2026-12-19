"""Exercise the bundled engine independently of the source interpreter."""

import argparse
import http.cookiejar
import json
import os
import selectors
import subprocess
import time
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.error import HTTPError
from urllib.request import HTTPCookieProcessor, Request, build_opener, urlopen


def verify(app: Path, data: Path, check_keychain: bool) -> None:
    engine = app / "Contents" / "MacOS" / "researchos-engine"
    launcher = app / "Contents" / "MacOS" / "ResearchOS"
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
                "--launcher",
                str(launcher),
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
            try:
                urlopen(f"{base}/api/config", timeout=5).close()
            except HTTPError as exc:
                assert exc.code == 403
            else:
                raise AssertionError("Desktop engine admitted an unauthenticated HTTP client")
            client = build_opener(HTTPCookieProcessor(http.cookiejar.CookieJar()))

            def fetch(
                path: str, *, body: dict[str, str] | None = None, method: str | None = None
            ) -> object:
                request = Request(
                    base + path,
                    data=json.dumps(body).encode() if body is not None else None,
                    headers={"Content-Type": "application/json"} if body is not None else {},
                    method=method,
                )
                with client.open(request, timeout=65 if check_keychain else 5) as response:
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
            assert preferences["storage_error"] is None
            if check_keychain:
                saved = fetch(
                    "/api/preferences",
                    method="PUT",
                    body={
                        "base_url": "https://api.deepseek.com",
                        "model": "deepseek-flash",
                        "api_key": "researchos-synthetic-verification",
                    },
                )
                assert isinstance(saved, dict) and saved["has_key"] and "api_key" not in saved
                account = sha256(os.fsencode(data.resolve())).hexdigest()
                record = subprocess.run(
                    [str(launcher), "--keychain", "read", account],
                    capture_output=True,
                    check=True,
                    timeout=65,
                )
                assert json.loads(record.stdout)["api_key"] == "researchos-synthetic-verification"
                assert not (data / ".env").exists()
                print("Packaged settings saved and retrieved a test credential in Keychain.")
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
            if check_keychain:
                subprocess.run(
                    [
                        "/usr/bin/security",
                        "delete-generic-password",
                        "-s",
                        "org.researchos.desktop.connection",
                        "-a",
                        sha256(os.fsencode(data.resolve())).hexdigest(),
                    ],
                    capture_output=True,
                    check=False,
                    timeout=10,
                )
    assert process.returncode == 0
    print("Bundled engine passed startup, access control, citation, export, deletion and shutdown.")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("app", type=Path)
    parser.add_argument(
        "--check-keychain", action="store_true", help="Write and remove a synthetic test record"
    )
    args = parser.parse_args()
    with TemporaryDirectory(prefix="researchos-macos-test-") as temp:
        verify(args.app.resolve(), Path(temp), args.check_keychain)


if __name__ == "__main__":
    main()
