from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from researchos.api.app import DESKTOP_HEADER, create_app
from researchos.config import Settings

pytestmark = pytest.mark.allow_hosts(["127.0.0.1"], allow_unix_socket=True)


def test_desktop_bootstrap_protects_routes_and_exposes_bundled_archive(tmp_path):
    web = tmp_path / "web"
    (web / "assets").mkdir(parents=True)
    (web / "assets" / "test.js").write_text("console.log('ready')", encoding="utf-8")
    (web / "index.html").write_text("<title>ResearchOS</title>", encoding="utf-8")
    archive_root = Path(__file__).resolve().parents[1] / "examples" / "phase6"
    app = create_app(
        Settings(_env_file=None, researchos_data_dir=tmp_path),
        tmp_path / "runs",
        web,
        desktop_token="test-desktop-token",
        bundled_evaluations=archive_root,
    )
    with TestClient(app, base_url="http://127.0.0.1:1234") as client:
        assert client.get("/").status_code == 403
        assert client.get("/assets/test.js").status_code == 403
        assert (
            client.get("/api/config", headers={DESKTOP_HEADER: "test-desktop-token"}).status_code
            == 403
        )
        assert client.get("/", headers={DESKTOP_HEADER: "other"}).status_code == 403
        response = client.get("/", headers={DESKTOP_HEADER: "test-desktop-token"})
        assert response.status_code == 200
        assert "HttpOnly" in response.headers["Set-Cookie"]
        assert "SameSite=strict" in response.headers["Set-Cookie"]
        assert response.headers["Cache-Control"] == "no-store"
        assert client.get("/assets/test.js").status_code == 200
        assert client.get("/api/config").json()["desktop"] is True
        assert (
            client.get("/api/config", headers={"Origin": "https://example.org"}).status_code == 403
        )
        archives = client.get("/api/evaluations").json()
        assert any(item["id"] == "frozen" and item["bundled"] for item in archives)
        assert client.get("/api/evaluations/frozen").json()["manifest"]["attempts"] == 200
