import json
import os
import stat
import sys
from contextlib import suppress
from pathlib import Path
from tempfile import NamedTemporaryFile
from threading import RLock
from typing import Annotated, Literal, Protocol
from urllib.parse import urlsplit
from uuid import uuid4

import httpx
from fastapi import APIRouter, Header, HTTPException
from pydantic import Field, SecretStr, ValidationError

from researchos.config import ConfigError, Settings
from researchos.contracts import Contract, PaperSearchArgs, PaperTool
from researchos.providers.chat import Completion
from researchos.tools.papers import PaperTools, query_parameters


class ConnectionFields(Contract):
    provider: Literal["deepseek", "compatible"] = "deepseek"
    base_url: str = Field("https://api.deepseek.com", min_length=1, max_length=2000)
    model: str = Field("", max_length=240)
    arxiv_enabled: bool = True
    openalex_enabled: bool = False


class Connection(ConnectionFields):
    api_key: SecretStr = SecretStr("")
    openalex_key: SecretStr = SecretStr("")


class UpdateConnection(ConnectionFields):
    api_key: SecretStr | None = None
    openalex_key: SecretStr | None = None


CONNECTION_FILE = ".connection.json"
ConnectionRevision = Annotated[
    str | None, Header(alias="X-ResearchOS-Connection", pattern=r"^[a-f0-9]{32}$")
]


class ConnectionStore(Protocol):
    def read(self) -> Connection | None: ...
    def write(self, value: Connection) -> None: ...


class FileConnectionStore:
    def __init__(self, path: Path) -> None:
        self.path = path

    def read(self) -> Connection | None:
        try:
            if sys.platform == "win32":
                # Windows has no O_NOFOLLOW. Check before opening and match the
                # opened handle to the same ordinary file before reading secrets.
                before = self.path.lstat()
                if (
                    not stat.S_ISREG(before.st_mode)
                    or before.st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT
                    or before.st_nlink != 1
                ):
                    raise OSError("拒绝通过链接读取连接配置")
                fd = os.open(self.path, os.O_RDONLY | os.O_BINARY)
            else:
                fd = os.open(self.path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
            with os.fdopen(fd, "rb") as stream:
                info = os.fstat(stream.fileno())
                if sys.platform == "win32":
                    if not os.path.samestat(before, info):
                        raise OSError("读取期间连接配置已更换")
                else:
                    if not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid():
                        raise RuntimeError("连接配置必须是当前用户拥有的普通文件")
                    if stat.S_IMODE(info.st_mode) != 0o600:
                        os.fchmod(stream.fileno(), 0o600)
                return Connection.model_validate_json(stream.read())
        except FileNotFoundError:
            return None
        except (OSError, ValidationError):
            raise RuntimeError("无法读取已保存的连接配置") from None

    def write(self, value: Connection) -> None:
        data = value.model_dump(exclude={"api_key", "openalex_key"})
        data["api_key"] = value.api_key.get_secret_value()
        data["openalex_key"] = value.openalex_key.get_secret_value()
        pending: Path | None = None
        try:
            with NamedTemporaryFile(
                mode="w",
                encoding="utf-8",
                dir=self.path.parent,
                prefix=".connection-",
                suffix=".tmp",
                delete=False,
            ) as stream:
                pending = Path(stream.name)
                if sys.platform != "win32":
                    os.fchmod(stream.fileno(), 0o600)
                json.dump(data, stream, ensure_ascii=False)
                stream.flush()
                os.fsync(stream.fileno())
            pending.replace(self.path)
        except OSError:
            raise RuntimeError("无法保存本地连接配置，请检查应用数据目录权限") from None
        finally:
            if pending is not None:
                with suppress(OSError):
                    pending.unlink(missing_ok=True)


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
    def __init__(self, base: Settings, store: ConnectionStore | None) -> None:
        self.base = base
        self.store = store
        self.lock = RLock()
        self._revision = uuid4().hex
        self.legacy = Connection(
            provider="deepseek"
            if base.llm_base_url.rstrip("/") in ("", "https://api.deepseek.com")
            else "compatible",
            base_url=base.llm_base_url or "https://api.deepseek.com",
            model=base.llm_model,
            api_key=base.llm_api_key,
            openalex_enabled=bool(base.openalex_api_key.get_secret_value()),
            openalex_key=base.openalex_api_key,
        )
        self.profile: Connection | None = None
        self.load_error: str | None = None
        if store is not None:
            try:
                self.profile = store.read()
            except RuntimeError as exc:
                self.load_error = str(exc)

    def current(self, revision: str | None = None) -> Connection:
        with self.lock:
            if revision is not None and revision != self._revision:
                raise HTTPException(
                    409,
                    "连接设置已变化，请重新载入设置后再确认。",
                    headers={"X-ResearchOS-Connection-Stale": "1"},
                )
            return self.profile or (Connection() if self.store is not None else self.legacy)

    def settings(
        self, profile: Connection | None = None, *, revision: str | None = None
    ) -> Settings:
        if profile is None or revision is not None:
            profile = self.current(revision)
        return working_settings(self.base, profile)

    def public(self, revision: str | None = None) -> dict[str, object]:
        with self.lock:
            profile = self.current(revision)
            return {
                **profile.model_dump(exclude={"api_key", "openalex_key"}),
                "revision": self._revision,
                "has_key": bool(profile.api_key.get_secret_value()),
                "has_openalex_key": bool(profile.openalex_key.get_secret_value()),
                "legacy_available": bool(
                    self.store and not self.profile and self.legacy.api_key.get_secret_value()
                ),
                "editable": self.store is not None,
                "storage_error": self.load_error,
            }

    def save(self, profile: Connection) -> None:
        if self.store is None:
            raise HTTPException(403, "请在 macOS 客户端保存配置")
        if not (profile.arxiv_enabled or profile.openalex_enabled):
            raise HTTPException(422, "请至少启用一个资料来源")
        candidate = self.settings(profile)
        try:
            candidate.check_mode("offline")
            candidate.check_model_endpoint()
            with self.lock:
                self.store.write(profile)
                self.profile = profile
                self.load_error = None
                self._revision = uuid4().hex
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from None
        except RuntimeError as exc:
            raise HTTPException(503, str(exc)) from None


def check_response(response: httpx.Response) -> None:
    if response.is_success:
        return
    reason = {
        400: "服务拒绝了请求参数，请检查接口配置",
        401: "API Key 验证失败",
        402: "账户余额不足",
        403: "当前密钥无权访问此服务或模型",
        404: "接口地址或模型 ID 不可用",
        429: "服务已限流，请稍后重试",
    }.get(response.status_code, f"服务返回 HTTP {response.status_code}")
    raise HTTPException(422, reason)


def response_json(response: httpx.Response, endpoint: str) -> object:
    try:
        return response.json()
    except ValueError:
        raise HTTPException(
            502, f"{endpoint}接口返回的内容无法解析为 JSON，请检查 API 地址"
        ) from None


def list_models(client: httpx.Client, address: str, headers: dict[str, str]) -> dict[str, object]:
    response = client.get(address + "/models", headers=headers)
    if response.status_code == 404:
        raise HTTPException(422, "模型列表接口不可用，可以手动填写模型 ID 并验证模型输出")
    check_response(response)
    body = response_json(response, "模型列表")
    if not isinstance(body, dict) or not isinstance(body.get("data"), list):
        raise HTTPException(502, "模型列表接口已响应，但缺少 data 列表，请检查 API 地址")
    models = [
        item["id"]
        for item in body["data"]
        if isinstance(item, dict) and isinstance(item.get("id"), str) and item["id"].strip()
    ]
    if body["data"] and not models:
        raise HTTPException(502, "模型列表接口已响应，但没有可读取的模型 ID")
    return {
        "message": "模型接口已连接" if models else "模型列表接口已连接，服务端返回了空列表",
        "models": list(dict.fromkeys(models)),
    }


def check_model_output(
    client: httpx.Client, profile: Connection, address: str, headers: dict[str, str]
) -> dict[str, object]:
    response = client.post(
        address + "/chat/completions",
        headers=headers,
        timeout=25,
        json={
            "model": profile.model,
            "messages": [
                {
                    "role": "system",
                    "content": 'Return only this JSON object: {"ready": true}.',
                },
                {"role": "user", "content": "Confirm readiness in JSON."},
            ],
            "temperature": 0,
            "max_tokens": 128,
            "response_format": {"type": "json_object"},
            **(
                {"thinking": {"type": "disabled"}}
                if urlsplit(address).hostname == "api.deepseek.com"
                else {}
            ),
        },
    )
    check_response(response)
    body = response_json(response, "模型输出")
    try:
        completion = Completion.model_validate(body)
    except ValidationError:
        raise HTTPException(502, "模型接口已响应，但返回了不符合聊天补全格式的数据") from None
    if not completion.choices:
        raise HTTPException(422, "模型接口已响应，但没有返回候选结果，可以重新验证")
    result = completion.choices[0]
    if result.finish_reason == "length":
        raise HTTPException(422, "模型已连接，但验证输出被截断，可以重新验证")
    if result.finish_reason != "stop":
        raise HTTPException(422, "模型已连接，但验证输出未正常结束")
    content = result.message.content
    if not content or not content.strip():
        raise HTTPException(422, "模型已连接，但这次结构化输出为空，可以重新验证")
    try:
        output = json.loads(content)
    except ValueError:
        raise HTTPException(422, "模型已连接，但这次返回的文本不是有效 JSON") from None
    if not isinstance(output, dict) or output.get("ready") is not True:
        raise HTTPException(422, "模型已连接，但 JSON 内容不符合本次验证要求")
    return {"message": "模型已通过结构化响应检查"}


def connection_routes(preferences: Preferences) -> APIRouter:
    router = APIRouter(prefix="/api/preferences")

    @router.get("")
    def read() -> dict[str, object]:
        return preferences.public()

    @router.put("")
    def save(update: UpdateConnection, revision: ConnectionRevision = None) -> dict[str, object]:
        with preferences.lock:
            current = preferences.current(revision)
            same_endpoint = (
                update.base_url.rstrip("/") == current.base_url.rstrip("/")
                and update.provider == current.provider
            )
            preferences.save(
                Connection(
                    provider=update.provider,
                    base_url=update.base_url.rstrip("/"),
                    model=update.model,
                    arxiv_enabled=update.arxiv_enabled
                    if "arxiv_enabled" in update.model_fields_set
                    else current.arxiv_enabled,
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
    def migrate(revision: ConnectionRevision = None) -> dict[str, object]:
        with preferences.lock:
            if not preferences.public(revision)["legacy_available"]:
                raise HTTPException(409, "当前没有可导入的旧配置")
            preferences.save(preferences.legacy)
            return preferences.public()

    @router.post("/check/{kind}")
    def check(
        kind: Literal["models", "research", "arxiv", "openalex"],
        revision: ConnectionRevision = None,
    ) -> dict[str, object]:
        profile = preferences.current(revision)
        if kind in ("models", "research"):
            if not profile.api_key.get_secret_value().strip():
                raise HTTPException(422, "请先保存模型 API Key")
            if kind == "research" and not profile.model:
                raise HTTPException(422, "请先选择并保存模型")
            candidate = preferences.settings(profile)
            try:
                if kind == "models":
                    candidate.check_mode("offline")
                    candidate.check_model_endpoint()
                else:
                    candidate.check_mode("live")
            except ConfigError as exc:
                raise HTTPException(422, str(exc)) from None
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
                headers = {"Authorization": f"Bearer {profile.api_key.get_secret_value().strip()}"}
                base_url = profile.base_url.rstrip("/")
                if kind == "models":
                    return list_models(client, base_url, headers)
                return check_model_output(client, profile, base_url, headers)
        except httpx.TimeoutException:
            raise HTTPException(504, "连接超时，请检查网络或服务地址") from None
        except httpx.InvalidURL:
            raise HTTPException(422, "API 地址无效，请在设置中检查并保存") from None
        except httpx.HTTPError:
            raise HTTPException(502, "连接失败，请检查网络或服务地址") from None

    return router
