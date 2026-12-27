"""One admission per client token for the life of this local engine."""

from collections.abc import Callable
from threading import Lock
from typing import Annotated

from fastapi import Header, HTTPException

HEADER = "X-ResearchOS-Submission"
SubmissionKey = Annotated[str | None, Header(alias=HEADER, pattern=r"^[a-f0-9]{32}$")]


class Submissions:
    """Keep only random IDs. A lost response must never force another POST."""

    def __init__(self) -> None:
        self.lock = Lock()
        self.accepted: dict[str, str] = {}
        self.pending: set[str] = set()
        self.uncertain: set[str] = set()

    def submit(self, key: str | None, action: Callable[[], dict[str, str]]) -> dict[str, str]:
        if key is None:  # Clients predating receipt support.
            return action()
        with self.lock:
            if key in self.pending or key in self.accepted or key in self.uncertain:
                raise HTTPException(
                    409,
                    "本次提交编号已使用，请先查询提交结果。",
                    headers={"X-ResearchOS-Submission-Used": "1"},
                )
            self.pending.add(key)
        # Never hold the lock while extracting a PDF or scheduling a job. An
        # unexpected error may occur after scheduling, so keep that key spent.
        try:
            result = action()
            run_id = result["run_id"]
        except Exception as exc:
            with self.lock:
                self.pending.remove(key)
                if not isinstance(exc, HTTPException) or not 400 <= exc.status_code < 500:
                    self.uncertain.add(key)
            raise
        with self.lock:
            self.pending.remove(key)
            self.accepted[key] = run_id
        return result

    def receipt(self, key: str) -> dict[str, str]:
        with self.lock:
            if key in self.pending:
                return {"status": "pending"}
            if key in self.accepted:
                return {"status": "accepted", "run_id": self.accepted[key]}
            return {"status": "unknown"}
