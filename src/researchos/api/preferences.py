import json
import subprocess
from pathlib import Path
from threading import RLock
from typing import Literal, Protocol

import httpx
from fastapi import APIRouter, HTTPException
from pydantic import Field, SecretStr, ValidationError

from researchos.config import Settings
from researchos.contracts import Contract, PaperSearchArgs, PaperTool
from researchos.tools.papers import PaperTools, query_parameters


class ConnectionFields(Contract):
    provider: Literal["deepseek", "compatible"] = "deepseek"
    base_url: str = Field("https://api.deepseek.com", min_length=1, max_length=2000)
    model: str = Field("deepseek-flash", min_length=1, max_length=240)
    openalex_enabled: bool = False


class Connection(ConnectionFields):
    api_key: SecretStr = SecretStr("")
    openalex_key: SecretStr = SecretStr("")


class UpdateConnection(ConnectionFields):
    api_key: SecretStr | None = None
    openalex_key: SecretStr | None = None


class Vault(Protocol):
    def read(self) -> Connection | None: ...
    def write(self, value: Connection) -> None: ...


class KeychainVault:
    def __init__(self, launcher: Path, account: str) -> None:
        self.launcher = launcher
        self.account = account

    def call(self, action: str, data: str = "") -> str:
        try:
            response = subprocess.run(
                [str(self.launcher), "--keychain", action, self.account],
                input=data,
                text=True,
                capture_output=True,
                check=False,
                timeout=60,
            )
        except (OSError, subprocess.TimeoutExpired):
            raise RuntimeError("无法访问 macOS 钥匙串") from None
        if response.returncode:
            raise RuntimeError("无法访问 macOS 钥匙串，请检查系统钥匙串授权")
        return response.stdout

    def read(self) -> Connection | None:
        response = self.call("read")
        try:
            return Connection.model_validate_json(response) if response else None
        except ValidationError:
            raise RuntimeError("无法读取已保存的连接配置") from None

    def write(self, value: Connection) -> None:
        data = value.model_dump(exclude={"api_key", "openalex_key"})
        data["api_key"] = value.api_key.get_secret_value()
        data["openalex_key"] = value.openalex_key.get_secret_value()
        self.call("write", json.dumps(data))


def working_settings(base: Settings, profile: Connection) -> Settings:
    return base.model_copy(
        update={
            "llm_base_url": profile.base_url.rstrip("/"),
            "llm_model": profile.model,
            "llm_api_key": profile.api_key,
            "openalex_api_key": profile.openalex_key if profile.openalex_enabled else SecretStr(""),
        }
    )


class Preferences:
    def __init__(self, base: Settings, vault: Vault | None) -> None:
        self.base = base
        self.vault = vault
        self.lock = RLock()
        self.legacy = Connection(
            provider="deepseek"
            if base.llm_base_url.rstrip("/") in ("", "https://api.deepseek.com")
            else "compatible",
            base_url=base.llm_base_url or "https://api.deepseek.com",
            model=base.llm_model or "deepseek-flash",
            api_key=base.llm_api_key,
            openalex_enabled=bool(base.openalex_api_key.get_secret_value()),
            openalex_key=base.openalex_api_key,
        )
        self.profile: Connection | None = None
        self.load_error: str | None = None
        if vault is not None:
            try:
                self.profile = vault.read()
            except RuntimeError as exc:
                self.load_error = str(exc)

    def current(self) -> Connection:
        with self.lock:
            return self.profile or (Connection() if self.vault else self.legacy)

    def settings(self, profile: Connection | None = None) -> Settings:
        return working_settings(self.base, profile or self.current())

    def public(self) -> dict[str, object]:
        with self.lock:
            profile = self.current()
            return {
                **profile.model_dump(exclude={"api_key", "openalex_key"}),
                "has_key": bool(profile.api_key.get_secret_value()),
                "has_openalex_key": bool(profile.openalex_key.get_secret_value()),
                "legacy_available": bool(
                    self.vault and not self.profile and self.legacy.api_key.get_secret_value()
                ),
                "editable": self.vault is not None,
                "storage_error": self.load_error,
            }

    def save(self, profile: Connection) -> None:
        if self.vault is None:
            raise HTTPException(403, "请在 macOS 客户端保存配置")
        # Validate the address even when the user is removing a key.
        candidate = self.settings(profile).model_copy(update={"llm_api_key": SecretStr("probe")})
        try:
            candidate.check_mode("live")
            self.vault.write(profile)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from None
        except RuntimeError as exc:
            raise HTTPException(503, str(exc)) from None
        self.profile = profile
        self.load_error = None


def check_response(response: httpx.Response) -> None:
    if response.is_success:
        return
    reason = {
        401: "API Key 验证失败",
        402: "账户余额不足",
        403: "当前密钥无权访问此服务或模型",
        404: "接口地址或模型 ID 不可用",
        429: "服务已限流，请稍后重试",
    }.get(response.status_code, f"服务返回 HTTP {response.status_code}")
    raise HTTPException(422, reason)


def connection_routes(preferences: Preferences) -> APIRouter:
    router = APIRouter(prefix="/api/preferences")

    @router.get("")
    def read() -> dict[str, object]:
        return preferences.public()

    @router.put("")
    def save(update: UpdateConnection) -> dict[str, object]:
        with preferences.lock:
            current = preferences.current()
            same_endpoint = (
                update.base_url.rstrip("/") == current.base_url.rstrip("/")
                and update.provider == current.provider
            )
            preferences.save(
                Connection(
                    provider=update.provider,
                    base_url=update.base_url.rstrip("/"),
                    model=update.model,
                    api_key=update.api_key
                    if update.api_key is not None
                    else (current.api_key if same_endpoint else SecretStr("")),
                    openalex_enabled=update.openalex_enabled,
                    openalex_key=update.openalex_key
                    if update.openalex_key is not None
                    else current.openalex_key,
                )
            )
            return preferences.public()

    @router.post("/import")
    def migrate() -> dict[str, object]:
        with preferences.lock:
            if not preferences.public()["legacy_available"]:
                raise HTTPException(409, "当前没有可导入的旧配置")
            preferences.save(preferences.legacy)
            return preferences.public()

    @router.post("/check/{kind}")
    def check(kind: Literal["models", "research", "arxiv", "openalex"]) -> dict[str, object]:
        profile = preferences.current()
        try:
            with httpx.Client(timeout=12, follow_redirects=False, trust_env=False) as client:
                if kind in ("arxiv", "openalex"):
                    tool: PaperTool = "search_arxiv" if kind == "arxiv" else "search_openalex"
                    params = query_parameters(
                        tool, PaperSearchArgs(query="language model", limit=1)
                    )
                    if kind == "openalex" and profile.openalex_key.get_secret_value():
                        params["api_key"] = profile.openalex_key.get_secret_value()
                    check_response(client.get(PaperTools.ENDPOINTS[tool], params=params))
                    return {"message": f"{'arXiv' if kind == 'arxiv' else 'OpenAlex'} 连接成功"}
                preferences.settings(profile).check_mode("live")
                headers = {"Authorization": f"Bearer {profile.api_key.get_secret_value()}"}
                base_url = profile.base_url.rstrip("/")
                if kind == "models":
                    response = client.get(base_url + "/models", headers=headers)
                    check_response(response)
                    models = [
                        item["id"]
                        for item in response.json()["data"]
                        if isinstance(item.get("id"), str)
                    ]
                    return {"message": "模型接口已连接", "models": models}
                response = client.post(
                    base_url + "/chat/completions",
                    headers=headers,
                    json={
                        "model": profile.model,
                        "messages": [
                            {"role": "user", "content": 'Return the JSON object {"ready": true}.'}
                        ],
                        "max_tokens": 64,
                        "response_format": {"type": "json_object"},
                        **(
                            {"thinking": {"type": "disabled"}}
                            if profile.provider == "deepseek"
                            else {}
                        ),
                    },
                )
                check_response(response)
                output = json.loads(response.json()["choices"][0]["message"]["content"])
                if not isinstance(output, dict) or output.get("ready") is not True:
                    raise HTTPException(422, "模型已连接，但未通过结构化响应检查")
                return {"message": "模型已通过结构化响应检查"}
        except httpx.TimeoutException:
            raise HTTPException(504, "连接超时，请检查网络或服务地址") from None
        except httpx.HTTPError:
            raise HTTPException(502, "连接失败，请检查网络或服务地址") from None
        except (ValueError, KeyError, IndexError, AttributeError, TypeError):
            raise HTTPException(422, "请检查模型配置与服务端响应格式") from None

    return router
