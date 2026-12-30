from pathlib import Path
from typing import Annotated, Literal
from urllib.parse import urlsplit

from pydantic import Field, SecretStr, ValidationError
from pydantic_settings import BaseSettings, SettingsConfigDict

Mode = Literal["offline", "papers", "live"]
MAX_RESEARCH_ROUNDS = 6
MAX_TOOL_CALLS = 18
MAX_MODEL_CALLS = 24
MAX_ACTIVE_SECONDS = 180
MAX_CONCURRENCY = 3
DEFAULT_TOKEN_BUDGET = 500_000
DEFAULT_STUDY_CONTEXT = 32_000
DEFAULT_ROUNDS = 3
DEFAULT_DESKTOP_ROUNDS = 4
DEFAULT_DESKTOP_SEARCHES = 12

# Inline bounds keep the JSON schemas used by existing clients unchanged.
ToolBudget = Annotated[int, Field(ge=1, le=MAX_TOOL_CALLS)]
ModelBudget = Annotated[int, Field(ge=1, le=MAX_MODEL_CALLS)]
TokenBudget = Annotated[int, Field(ge=2000, le=2_000_000)]
RoundBudget = Annotated[int, Field(ge=1, le=MAX_RESEARCH_ROUNDS)]
ActiveSeconds = Annotated[int, Field(gt=0, le=MAX_ACTIVE_SECONDS)]
Concurrency = Annotated[int, Field(ge=1, le=MAX_CONCURRENCY)]


class ConfigError(ValueError):
    """A configuration error safe to display in the CLI."""


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore", hide_input_in_errors=True)

    researchos_mode: Mode = "offline"
    researchos_data_dir: Path = Path(".researchos")
    llm_base_url: str = ""
    llm_model: str = ""
    llm_api_key: SecretStr = SecretStr("")
    openalex_api_key: SecretStr = SecretStr("")
    tavily_api_key: SecretStr = SecretStr("")
    enable_long_term_memory: bool = False
    enable_remote_tracing: bool = False
    embedding_model_dir: Path | None = None
    reranker_model_dir: Path | None = None
    docling_executable: Path | None = None
    docling_model_dir: Path | None = None
    max_tool_calls: ToolBudget = MAX_TOOL_CALLS
    max_model_calls: ModelBudget = MAX_MODEL_CALLS
    max_estimated_tokens: TokenBudget = DEFAULT_TOKEN_BUDGET
    max_rounds: RoundBudget = DEFAULT_ROUNDS
    max_active_seconds: ActiveSeconds = MAX_ACTIVE_SECONDS
    max_concurrency: Concurrency = MAX_CONCURRENCY

    def check_model_endpoint(self) -> None:
        try:
            endpoint = urlsplit(self.llm_base_url)
            allowed = endpoint.scheme == "https" or (
                endpoint.scheme == "http" and endpoint.hostname in ("localhost", "127.0.0.1", "::1")
            )
            if not allowed or not endpoint.hostname or endpoint.username or endpoint.password:
                raise ValueError
            if endpoint.port == 0 or endpoint.query or endpoint.fragment:
                raise ValueError
        except ValueError:
            raise ConfigError("LLM_BASE_URL 应为 HTTPS 服务地址或本机 HTTP 地址") from None

    def check_mode(self, mode: Mode) -> None:
        if mode == "live":
            required = {
                "LLM_BASE_URL": self.llm_base_url,
                "LLM_MODEL": self.llm_model,
                "LLM_API_KEY": self.llm_api_key.get_secret_value(),
            }
            missing = [name for name, value in required.items() if not value.strip()]
            if missing:
                raise ConfigError(
                    "live 配置缺少 " + ", ".join(missing) + "。请在 .env 或环境变量中补全模型配置"
                )
            self.check_model_endpoint()
        if self.enable_remote_tracing:
            raise ConfigError("当前阶段要求 ENABLE_REMOTE_TRACING=false")


def load_settings() -> Settings:
    try:
        return Settings()
    except ValidationError as exc:
        details = "；".join(
            f"{'.'.join(map(str, error['loc'])).upper()} {error['msg']}"
            for error in exc.errors(include_input=False, include_context=False, include_url=False)
        )
        raise ConfigError(details) from None
