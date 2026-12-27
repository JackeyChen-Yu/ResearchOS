"""Local one-use launch claims. Call only after verifying the plan and explicit consent."""

import json
import os
import re
import stat
from hashlib import sha256
from pathlib import Path
from uuid import uuid4

_DAMAGED = "启动记录不完整或存在链接，无法核实。请保留原记录并核查已有批次用量。"
_IO = "无法安全读写启动记录。请核查计划目录权限、剩余空间及已有批次用量。"
_ID = re.compile(r"[0-9a-f]{12}4[0-9a-f]{3}[89ab][0-9a-f]{15}")


def _directory(plan: Path, digest: str) -> Path:
    if not isinstance(digest, str) or not re.fullmatch("[0-9a-f]{64}", digest):
        raise ValueError("预算摘要格式错误，请重新核对计划")
    if not _regular(plan) or plan.parent.is_symlink() or plan.parent.is_junction():
        raise ValueError("请使用原始预算文件及其所在目录，不能使用链接")
    return plan.parent / f".researchos-launch-{digest}"


def _regular(path: Path) -> bool:
    info = path.lstat()
    return stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and not path.is_junction()


def _record(digest: str, previous: str | None, current: str) -> bytes:
    fields = {"plan_sha256": digest, "retry_after": previous, "launch_id": current}
    fields["record_sha256"] = sha256(json.dumps(fields, sort_keys=True).encode()).hexdigest()
    return (json.dumps(fields, sort_keys=True) + "\n").encode()


def _history(directory: Path, digest: str) -> list[str]:
    try:
        info = directory.lstat()
    except FileNotFoundError:
        return []
    if not stat.S_ISDIR(info.st_mode) or directory.is_junction():
        raise ValueError(_DAMAGED)
    entries = sorted(directory.iterdir())
    if not entries:
        raise ValueError(_DAMAGED)
    ids: list[str] = []
    for index, path in enumerate(entries, 1):
        if path.name != f"{index:08d}.json" or not _regular(path) or path.stat().st_size > 512:
            raise ValueError(_DAMAGED)
        raw = path.read_bytes()
        try:
            current = json.loads(raw)["launch_id"]
        except (ValueError, TypeError, KeyError):
            raise ValueError(_DAMAGED) from None
        # Check the exact canonical bytes, including the checksum and parent.
        if (
            not isinstance(current, str)
            or not _ID.fullmatch(current)
            or current in ids
            or raw != _record(digest, ids[-1] if ids else None, current)
        ):
            raise ValueError(_DAMAGED)
        ids.append(current)
    return ids


def _duplicate(latest: str) -> ValueError:
    return ValueError(
        f"这份预算已启动，最新启动号为 {latest}。请先核查已有批次用量并重新确认预算，"
        f"确需重试时指定 --retry-after {latest}。"
    )


def _retry(history: list[str], retry_after: str) -> None:
    if not isinstance(retry_after, str) or not _ID.fullmatch(retry_after):
        raise ValueError("重试需要 32 位小写的 UUID4 启动号，请核对原记录")
    if not history:
        raise ValueError("当前目录没有该预算的启动记录，请核对原计划和启动号")
    if retry_after != history[-1]:
        raise _duplicate(history[-1])


def launch_history(plan: Path, digest: str) -> tuple[str, ...]:
    """Read the validated claim chain, oldest first, without claiming a launch."""
    try:
        return tuple(_history(_directory(plan, digest), digest))
    except OSError:
        raise ValueError(_IO) from None


def check_available(plan: Path, digest: str) -> None:
    """Reject an already consumed first launch before expensive local setup."""
    history = launch_history(plan, digest)
    if history:
        raise _duplicate(history[-1])


def check_retry(plan: Path, digest: str, retry_after: str) -> None:
    """Read-only preflight. The paid path must still obtain its own atomic claim."""
    try:
        _retry(_history(_directory(plan, digest), digest), retry_after)
    except OSError:
        raise ValueError(_IO) from None


def claim_launch(plan: Path, digest: str, *, retry_after: str | None = None) -> str:
    """Consume the first launch or exactly one retry after the last confirmed UUID."""
    try:
        directory = _directory(plan, digest)
        history = _history(directory, digest)
        if retry_after is not None:
            _retry(history, retry_after)
        elif history:
            raise _duplicate(history[-1])
        current = uuid4().hex
        path = directory / f"{len(history) + 1:08d}.json"
        try:
            if not history:
                directory.mkdir(mode=0o700)
            # Concurrent claimants of the same predecessor target the same
            # exclusive file. Never remove it on interruption or provider failure.
            with path.open("xb") as stream:
                stream.write(_record(digest, retry_after, current))
                stream.flush()
                os.fsync(stream.fileno())
        except FileExistsError:
            latest = _history(directory, digest)
            if latest:
                raise _duplicate(latest[-1]) from None
            raise ValueError(_DAMAGED) from None
        return current
    except OSError:
        raise ValueError(_IO) from None
