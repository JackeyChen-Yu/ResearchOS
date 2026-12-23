import json

import httpx
import pytest
from fastapi.testclient import TestClient

from researchos.api.app import create_app
from researchos.api.preferences import FileConnectionStore
from researchos.config import Settings

pytestmark = pytest.mark.allow_hosts(["127.0.0.1"], allow_unix_socket=True)


@pytest.mark.parametrize(
    ("finish_reason", "content", "status", "message"),
    [
        ("stop", '{"ready": true}', 200, "通过结构化响应检查"),
        ("stop", " \t\n ", 422, "结构化输出为空"),
        ("stop", None, 422, "结构化输出为空"),
        ("length", '{"ready"', 422, "验证输出被截断"),
        ("content_filter", None, 422, "验证输出未正常结束"),
        ("stop", "fixture-secret-service-content", 422, "文本不是有效 JSON"),
        ("stop", '{"ready": "true"}', 422, "JSON 内容不符合"),
    ],
)
def test_research_check_distinguishes_reply_failures(
    tmp_path, monkeypatch, finish_reason, content, status, message
):
    factory = httpx.Client
    requests = []

    def provider(request):
        requests.append(request)
        assert request.url == "https://api.deepseek.com/chat/completions"
        data = json.loads(request.content)
        assert data["model"] == "fixture-model"
        assert data["thinking"] == {"type": "disabled"}
        assert data["response_format"] == {"type": "json_object"}
        assert data["max_tokens"] == 128
        assert '{"ready": true}' in data["messages"][0]["content"]
        return httpx.Response(
            200,
            json={"choices": [{"finish_reason": finish_reason, "message": {"content": content}}]},
        )

    monkeypatch.setattr(
        httpx, "Client", lambda **kwargs: factory(transport=httpx.MockTransport(provider), **kwargs)
    )
    settings = Settings(_env_file=None, llm_api_key="fixture-key", llm_model="fixture-model")
    with TestClient(create_app(settings, tmp_path / "runs"), base_url="http://127.0.0.1") as client:
        reply = client.post("/api/preferences/check/research")
    assert reply.status_code == status
    assert message in next(iter(reply.json().values()))
    assert "fixture-secret-service-content" not in reply.text
    assert len(requests) == 1


@pytest.mark.parametrize(
    ("response", "status", "message"),
    [
        (httpx.Response(200, json={"data": [{"id": "deepseek-flash"}]}), 200, "模型接口已连接"),
        (httpx.Response(200, text="<html>fixture-secret</html>"), 502, "无法解析为 JSON"),
        (httpx.Response(200, json={"object": "list"}), 502, "缺少 data 列表"),
        (httpx.Response(404), 422, "模型列表接口不可用"),
        (httpx.Response(401), 422, "API Key 验证失败"),
        (httpx.Response(402), 422, "账户余额不足"),
    ],
)
def test_model_list_check_reports_transport_and_body_separately(
    tmp_path, monkeypatch, response, status, message
):
    factory = httpx.Client

    def provider(request):
        assert request.method == "GET"
        assert request.url == "https://api.deepseek.com/models"
        return response

    monkeypatch.setattr(
        httpx, "Client", lambda **kwargs: factory(transport=httpx.MockTransport(provider), **kwargs)
    )
    settings = Settings(_env_file=None, llm_api_key="fixture-key")
    with TestClient(create_app(settings, tmp_path / "runs"), base_url="http://127.0.0.1") as client:
        reply = client.post("/api/preferences/check/models")
    assert reply.status_code == status
    assert message in next(iter(reply.json().values()))
    assert "fixture-secret" not in reply.text


def test_desktop_can_list_models_before_selecting_one(tmp_path, monkeypatch):
    factory = httpx.Client
    requests = []

    def provider(request):
        requests.append(request)
        assert request.method == "GET"
        assert request.url == "https://api.deepseek.com/models"
        assert request.headers["Authorization"] == "Bearer fixture-key"
        return httpx.Response(200, json={"data": [{"id": "fixture-model"}]})

    monkeypatch.setattr(
        httpx, "Client", lambda **kwargs: factory(transport=httpx.MockTransport(provider), **kwargs)
    )
    store = FileConnectionStore(tmp_path / ".connection.json")
    settings = Settings(_env_file=None)
    app = create_app(settings, tmp_path / "runs", connection_store=store)
    with TestClient(app, base_url="http://127.0.0.1") as client:
        assert client.get("/api/preferences").json()["model"] == ""
        saved = client.put("/api/preferences", json={"api_key": "fixture-key"})
        assert saved.is_success and saved.json()["model"] == "" and saved.json()["has_key"]
        blocked = client.post("/api/preferences/check/research")
        assert blocked.status_code == 422 and "请先选择并保存模型" in blocked.json()["detail"]
        assert requests == []
        listed = client.post("/api/preferences/check/models")
        assert listed.is_success and listed.json()["models"] == ["fixture-model"]
        chosen = client.put("/api/preferences", json={"model": "fixture-model"})
        assert chosen.is_success and chosen.json()["has_key"]
        assert chosen.json()["model"] == "fixture-model"
        assert chosen.json()["arxiv_enabled"] is True
        rejected = client.put(
            "/api/preferences",
            json={"arxiv_enabled": False, "openalex_enabled": False},
        )
        assert rejected.status_code == 422
    assert store.read().model == "fixture-model"
