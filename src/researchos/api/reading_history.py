"""Local, opt-in recovery of pinned citations from a comparable earlier topic run."""

import json
import re
import sqlite3
import stat
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from hashlib import sha256
from itertools import islice
from pathlib import Path

from researchos.api.views import _history_record, _regular, _reparse, recent_runs
from researchos.contracts import Contract, Request
from researchos.providers.topic import TOPIC_POLICY
from researchos.research_update import compare_archives
from researchos.topic_registry import ReadingSuggestion, reading_suggestions
from researchos.update_plan import _FILES, _Plan, _plan
from researchos.update_reading import missed_citations

_WINDOW = 200
_CHECKS = 4
HISTORY_ERRORS = (
    OSError,
    ValueError,
    TypeError,
    LookupError,
    AttributeError,
    RecursionError,
    sqlite3.Error,
    OverflowError,
)


class ReadingHistory(Contract):
    run_id: str
    current_policy: str
    limited: bool
    previous_policy: str | None = None
    previous_finished_at: datetime | None = None
    context: str | None = None
    fingerprint: str | None = None
    suggestions: tuple[ReadingSuggestion, ...] = ()
    warnings: tuple[str, ...] = ()
    unbound: int = 0


@dataclass(frozen=True)
class _Header:
    path: Path
    finished: datetime
    policy: str
    scope: Request


def _policy(value: object) -> int:
    if not isinstance(value, str) or not re.fullmatch(r"topic-search-v[1-9]\d{0,3}", value):
        raise ValueError("策略版本缺失")
    return int(value.rsplit("v", 1)[1])


def _scope(request: Request) -> Request:
    # The research day may differ. Both absolute publication filters and all permissions,
    # limits, source order and identity must agree. Never reinterpret relative dates.
    return request.model_copy(update={"research_date": None})


def _header(path: Path, active: Callable[[str], bool], scope: Request | None = None) -> _Header:
    info = path.lstat()
    if not stat.S_ISDIR(info.st_mode) or _reparse(info) or active(path.name):
        raise ValueError("运行不可用")
    request = Request.model_validate(_history_record(path / "request.json", info))
    if (
        not request.topic_study
        or request.mode != "live"
        or (request.user_id, request.project_id) != ("local", "default")
        or (scope is not None and _scope(request) != scope)
    ):
        raise ValueError("研究范围不匹配")
    meta = _history_record(path / "manifest.json", info) or {}
    policy, stamp = meta.get("topic_policy"), meta.get("finished_at")
    if (
        meta.get("run_id") != path.name
        or meta.get("status") not in ("completed", "partial", "insufficient_evidence")
        or not isinstance(policy, str)
        or policy != meta.get("prompt_version")
        or _policy(policy) > _policy(TOPIC_POLICY)
        or not isinstance(stamp, str)
    ):
        raise ValueError("研究记录不完整")
    finished = datetime.fromisoformat(stamp)
    if finished.tzinfo is None:
        raise ValueError("时间缺少时区")
    return _Header(path, finished, policy, _scope(request))


type Stamp = tuple[tuple[int, ...], ...]


def _stamp(header: _Header, active: Callable[[str], bool]) -> Stamp:
    if _header(header.path, active) != header:
        raise ValueError("读取期间研究记录已变化")
    info = header.path.lstat()
    if not stat.S_ISDIR(info.st_mode) or _reparse(info):
        raise ValueError("目录不可用")
    files = [(header.path / name).lstat() for name in (*_FILES, "run.sqlite3")]
    if (
        not all(map(_regular, files))
        or sum(f.st_size for f in files[:-1]) > 8 * 1024**2
        or files[-1].st_size > 32 * 1024**2
    ):
        raise ValueError("归档不可用或超出选读上限")
    return tuple(
        (f.st_dev, f.st_ino, f.st_size, f.st_mtime_ns, f.st_ctime_ns) for f in (info, *files)
    )


def _verified(header: _Header, active: Callable[[str], bool]) -> tuple[_Plan, Stamp]:
    stamp = _stamp(header, active)
    # Reuse the closed-ledger, request and snapshot checks. This never calls _start.
    plan = _plan(header.path, "live", "local", "default")
    if _scope(plan.request) != header.scope or stamp != _stamp(header, active):
        raise ValueError("归档核对失败")
    return plan, stamp


def _hash(payload: object) -> str:
    return sha256(
        json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode()
    ).hexdigest()


def reading_history(path: Path, active: Callable[[str], bool]) -> ReadingHistory:
    current = _header(path, active)
    plan, stamp = _verified(current, active)
    # Only bounded, local request/manifest reads until the scopes and chronology match.
    window = list(islice(recent_runs(path.parent), _WINDOW + 1))
    candidates = []
    for previous in window[:_WINDOW]:
        if previous == path:
            continue
        try:
            header = _header(previous, active, current.scope)
            if header.finished < current.finished and _policy(header.policy) <= _policy(
                current.policy
            ):
                candidates.append(header)
        except HISTORY_ERRORS:
            continue
    candidates.sort(key=lambda row: row.finished, reverse=True)
    limited = len(window) > _WINDOW or len(candidates) > _CHECKS
    empty = ReadingHistory(run_id=path.name, current_policy=current.policy, limited=limited)
    for prior in candidates[:_CHECKS]:
        try:
            old_plan, old_stamp = _verified(prior, active)
        except HISTORY_ERRORS:
            continue
        if (old_plan.identity, old_plan.preferred) != (plan.identity, plan.preferred):
            continue
        if sum(c.finished == prior.finished for c in candidates) > 1:
            raise ValueError("多份同题归档完成时间相同")
        update, old, new, _ = compare_archives(prior.path, path)
        suggestions, unbound = missed_citations(update, old, new)
        inventory = reading_suggestions(new, include_remaining=True)
        context = _hash(
            [path.name, new.question, [(p.work_id, p.title, p.identifiers) for p in inventory]]
        )
        fingerprint = _hash([old_plan.preview["fingerprint"], plan.preview["fingerprint"]])
        if old_stamp != _stamp(prior, active) or stamp != _stamp(current, active):
            raise ValueError("选读期间归档已变化")
        return ReadingHistory(
            run_id=path.name,
            current_policy=current.policy,
            limited=limited,
            previous_policy=prior.policy,
            previous_finished_at=prior.finished,
            context=context,
            fingerprint=fingerprint,
            suggestions=suggestions,
            unbound=unbound,
            warnings=update.warnings,
        )
    if stamp != _stamp(current, active):
        raise ValueError("选读期间归档已变化")
    return empty
