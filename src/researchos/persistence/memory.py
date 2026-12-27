import json
import re
import sqlite3
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
from time import time

from pydantic import BaseModel, ConfigDict, Field

from researchos.config import MAX_MODEL_CALLS, MAX_TOOL_CALLS, Mode
from researchos.persistence.sqlite_paths import sqlite_path

PREFERENCE_LIMITS = {
    "max_tools": (1, MAX_TOOL_CALLS),
    "max_rounds": (1, 3),
    "max_model_calls": (1, MAX_MODEL_CALLS),
}
DAY = 86_400


@dataclass(frozen=True)
class Scope:
    user_id: str
    project_id: str

    @property
    def key(self) -> tuple[str, str]:
        return self.user_id, self.project_id


class Experience(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    run_id: str
    mode: Mode
    topic: str
    query: str
    outcome: str
    recorded_at: float
    expires_at: float
    memory_id: int = Field(ge=1)


def keywords(text: str) -> set[str]:
    words = set(re.findall(r"[a-z0-9][a-z0-9_-]{2,}", text.casefold()))
    for chars in re.findall(r"[\u3400-\u9fff]+", text):
        words.update(chars[i : i + 2] for i in range(len(chars) - 1))
    return words


class Memory:
    def __init__(self, path: Path) -> None:
        self.path = sqlite_path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        with closing(sqlite3.connect(self.path)) as db, db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS preferences (
                    user_id TEXT, project_id TEXT, name TEXT, value INTEGER,
                    updated REAL, expires REAL, PRIMARY KEY(user_id, project_id, name)
                );
                CREATE TABLE IF NOT EXISTS experiences (
                    memory_id INTEGER PRIMARY KEY, user_id TEXT, project_id TEXT, mode TEXT,
                    run_id TEXT, payload TEXT, recorded REAL, expires REAL,
                    UNIQUE(user_id, project_id, run_id, payload)
                );
            """)

    def set_preference(
        self, scope: Scope, name: str, value: int, *, lifetime_days: int = 90
    ) -> None:
        limits = PREFERENCE_LIMITS.get(name)
        if not limits or not limits[0] <= value <= limits[1] or not 1 <= lifetime_days <= 365:
            raise ValueError("偏好取值或有效期超出支持范围")
        now = time()
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute(
                """INSERT INTO preferences VALUES (?, ?, ?, ?, ?, ?)
                   ON CONFLICT(user_id, project_id, name) DO UPDATE
                   SET value=excluded.value, updated=excluded.updated, expires=excluded.expires""",
                (*scope.key, name, value, now, now + lifetime_days * DAY),
            )

    def preferences(self, scope: Scope, *, now: float | None = None) -> dict[str, int]:
        instant = time() if now is None else now
        with closing(sqlite3.connect(self.path)) as db:
            return dict(
                db.execute(
                    """SELECT name, value FROM preferences
                   WHERE user_id=? AND project_id=? AND expires>? ORDER BY name""",
                    (*scope.key, instant),
                )
            )

    def record(
        self,
        scope: Scope,
        mode: Mode,
        run_id: str,
        topic: str,
        query: str,
        outcome: str,
        *,
        instant: float,
        lifetime_days: int = 30,
    ) -> None:
        payload = json.dumps(
            {"topic": topic, "query": query, "outcome": outcome}, ensure_ascii=False
        )
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute(
                """INSERT INTO experiences(user_id,project_id,mode,run_id,payload,recorded,expires)
                   VALUES(?,?,?,?,?,?,?) ON CONFLICT DO NOTHING""",
                (*scope.key, mode, run_id, payload, instant, instant + lifetime_days * DAY),
            )

    def experiences(self, scope: Scope, *, now: float | None = None) -> list[Experience]:
        instant = time() if now is None else now
        with closing(sqlite3.connect(self.path)) as db:
            rows = db.execute(
                """SELECT memory_id, mode, run_id, payload, recorded, expires
                   FROM experiences WHERE user_id=? AND project_id=? AND expires>?
                   ORDER BY recorded DESC, memory_id DESC LIMIT 500""",
                (*scope.key, instant),
            ).fetchall()
        return [
            Experience.model_validate(
                {
                    **json.loads(payload),
                    "memory_id": ident,
                    "mode": mode,
                    "run_id": run_id,
                    "recorded_at": recorded,
                    "expires_at": expires,
                }
            )
            for ident, mode, run_id, payload, recorded, expires in rows
        ]

    def related(
        self, scope: Scope, mode: Mode, topic: str, *, now: float | None = None
    ) -> tuple[Experience, ...]:
        instant = time() if now is None else now
        requested = keywords(topic)
        ranked = []
        for item in self.experiences(scope, now=instant):
            if item.mode != mode:
                continue
            overlap = len(requested & keywords(f"{item.topic} {item.query}"))
            if overlap:
                score = overlap / (1 + (instant - item.recorded_at) / (14 * DAY))
                ranked.append((score, item.memory_id, item))
        ranked.sort(key=lambda row: (-row[0], -row[1]))
        return tuple(item for _, _, item in ranked[:3])

    def delete(self, scope: Scope, target: str) -> bool:
        with closing(sqlite3.connect(self.path)) as db, db:
            if target in PREFERENCE_LIMITS:
                statement = "DELETE FROM preferences WHERE user_id=? AND project_id=? AND name=?"
                argument: str | int = target
            elif target.isascii() and target.isdecimal() and len(target) <= 18:
                statement = (
                    "DELETE FROM experiences WHERE user_id=? AND project_id=? AND memory_id=?"
                )
                argument = int(target)
            else:
                raise ValueError("记忆标识需要是偏好名称或正整数")
            return db.execute(statement, (*scope.key, argument)).rowcount > 0
