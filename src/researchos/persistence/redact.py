import re
from collections.abc import Iterable

CREDENTIAL = re.compile(
    r"(?i)(?:\bBearer\s+[A-Za-z0-9._~-]+|\bsk-[A-Za-z0-9_-]{12,}"
    r"|(?:api[_-]?key|access[_-]?token|password)\s*[=:]\s*[^\s,;\"'&]+)"
)
LOCAL_PATH = re.compile(r"(?<![:/\w])/(?:Users|home|private/tmp|tmp|var/folders)/[^\s\"'<>]+")
WINDOWS_PATH = re.compile(r"""(?i)(?<![\w/])(?:[a-z]:[\\/]|\\\\[^\\/ \t]+\\)[^\r\n"'<>|]*""")


class Redactor:
    def __init__(self, secrets: Iterable[str] = ()) -> None:
        self.secrets = tuple(
            sorted(
                {secret.strip() for secret in secrets if len(secret.strip()) >= 8},
                key=len,
                reverse=True,
            )
        )

    def text(self, text: str) -> str:
        for secret in self.secrets:
            text = text.replace(secret, "[REDACTED]")
        text = CREDENTIAL.sub("[REDACTED]", text)
        text = WINDOWS_PATH.sub("[LOCAL_PATH]", text)
        return LOCAL_PATH.sub("[LOCAL_PATH]", text)

    def value(self, value: object) -> object:
        if isinstance(value, str):
            return self.text(value)
        if isinstance(value, dict):
            return {
                self.text(str(key)): self.value(item)
                for key, item in value.items()
                if str(key).casefold().replace("-", "_")
                not in {
                    "authorization",
                    "api_key",
                    "llm_api_key",
                    "openalex_api_key",
                    "tavily_api_key",
                    "password",
                    "reasoning_content",
                }
            }
        if isinstance(value, (tuple, list)):
            return [self.value(item) for item in value]
        return value
