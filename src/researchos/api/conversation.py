"""Report-local Q&A. Only a validated question and answer are committed together."""

from collections.abc import Callable
from pathlib import Path
from typing import Annotated, Literal
from uuid import uuid4

import httpx
from fastapi import APIRouter, Header, HTTPException, Response
from pydantic import Field, StrictBool, StrictInt, ValidationError, model_validator

from researchos.api.preferences import ConnectionRevision, Preferences
from researchos.api.views import checked_materials, report_actions_allowed
from researchos.config import ConfigError, Settings
from researchos.contracts import Contract, Report
from researchos.conversation import FollowupReceipt, Turn, build_context, offline_reply
from researchos.persistence.run import RunLockedError, exclusive_run
from researchos.providers.chat import ModelError
from researchos.providers.followup import model_reply
from researchos.service import redactor_for
from researchos.storage import write_text

Revision = Annotated[str, Field(min_length=1, max_length=32)]


class FollowUp(Contract):
    revision: Revision
    question: str = Field(min_length=1, max_length=2000)
    history_limit: Literal[0, 3, 6] = 6
    allow_external: StrictBool = False


class Pin(Contract):
    revision: Revision
    pinned_turn: StrictInt | None


class Conversation(Contract):
    revision: Revision
    turns: tuple[Turn, ...]
    pinned_turn: int | None = None

    @model_validator(mode="after")
    def valid_pin(self) -> "Conversation":
        receipts = [turn.receipt for turn in self.turns if turn.receipt is not None]
        if len(set(receipts)) != len(receipts):
            raise ValueError("对话中有重复的追问回执")
        if self.pinned_turn is not None and not 1 <= self.pinned_turn <= len(self.turns):
            raise ValueError("固定的对话轮次不存在")
        return self


def load_conversation(directory: Path) -> Conversation:
    report = directory / "report.json"
    path = directory / "conversation.json"
    if not report.is_file() or report.is_symlink():
        raise HTTPException(409, "报告尚未生成或不可用")
    if path.is_symlink():
        raise HTTPException(409, "无法读取该对话文件")
    try:
        return Conversation.model_validate_json(path.read_bytes())
    except FileNotFoundError:
        return Conversation(revision="0", turns=())
    except (OSError, ValidationError):
        raise HTTPException(500, "对话记录无法读取，已保留原文件") from None


def answer(report: Report, current: Conversation, data: FollowUp, settings: Settings) -> Turn:
    if report.mode != "offline":
        if not data.allow_external:
            raise HTTPException(400, "请先确认向模型发送追问、所选历史和报告材料")
        try:
            settings.check_mode("live")
        except ConfigError as exc:
            raise HTTPException(422, str(exc)) from None
    redactor = redactor_for(settings)
    question = redactor.text(data.question)
    if len(question) > 2000:
        raise HTTPException(422, "脱敏后的追问过长，请缩短问题")
    context = build_context(
        report, current.turns, question, data.history_limit, current.pinned_turn
    )
    if report.mode == "offline":
        return offline_reply(context)
    try:
        return model_reply(context, settings, redactor)
    except httpx.TimeoutException:
        raise HTTPException(504, "追问超时，模型请求可能已计费，请核对账单") from None
    except (httpx.HTTPError, httpx.InvalidURL, UnicodeError):
        raise HTTPException(502, "无法连接模型，请检查连接设置") from None
    except ModelError as exc:
        if exc.code == "invalid_citation":
            raise HTTPException(502, "回答引用了未提供的来源，未写入对话，可能已计费") from None
        raise HTTPException(502, f"追问失败（{exc.code}），未写入对话") from None
    except ValidationError:
        raise HTTPException(502, "模型回答格式无效，未写入对话，可能已计费") from None


def conversation_routes(lookup: Callable[[str], Path], preferences: Preferences) -> APIRouter:
    router = APIRouter(prefix="/api/runs/{run_id}/conversation")

    @router.get("")
    def get(run_id: str, response: Response) -> Conversation:
        response.headers["Cache-Control"] = "no-store"
        return load_conversation(lookup(run_id))

    def update(
        run_id: str,
        revision: str,
        data: FollowUp | Pin | None,
        connection_revision: str | None = None,
        receipt: FollowupReceipt | None = None,
    ) -> Conversation:
        directory = lookup(run_id)
        try:
            # Share the run lock with deletion. Check before a potentially billable call.
            with exclusive_run(directory):
                current = load_conversation(directory)
                if current.revision != revision:
                    raise HTTPException(409, "对话已更新，请核对最新记录后重试")
                turns = current.turns
                pin = current.pinned_turn
                if isinstance(data, FollowUp):
                    if receipt and any(saved.receipt == receipt for saved in turns):
                        raise HTTPException(409, "该追问已保存，请重新读取对话")
                    try:
                        report, ledger = checked_materials(directory)
                    except (OSError, ValueError, LookupError, TypeError, RecursionError):
                        raise HTTPException(409, "缺少可核对的原始报告或引文，不能追问") from None
                    if not report_actions_allowed(directory, report, ledger):
                        raise HTTPException(409, "无法核对原始研究身份与账本，这份报告仅供阅读")
                    settings = preferences.settings(
                        revision=connection_revision if report.mode != "offline" else None
                    )
                    turn = answer(report, current, data, settings)
                    if receipt:
                        turn = turn.model_copy(update={"receipt": receipt})
                    turns = (*current.turns, turn)
                elif isinstance(data, Pin):
                    pin = data.pinned_turn
                    if pin is not None and not 1 <= pin <= len(turns):
                        raise HTTPException(422, "固定的对话轮次不存在")
                else:
                    turns, pin = (), None
                # Reset also advances the revision, invalidating drafts from before the reset.
                result = Conversation(revision=uuid4().hex, turns=turns, pinned_turn=pin)
                write_text(directory / "conversation.json", result.model_dump_json() + "\n")
                return result
        except RunLockedError:
            raise HTTPException(409, "该报告正在处理其他请求，请稍后重试") from None
        except FileNotFoundError:
            raise HTTPException(404, "未找到运行") from None
        except ValidationError:
            raise HTTPException(500, "本地报告或对话格式无效") from None
        except OSError:
            raise HTTPException(500, "读写本地对话失败，请检查文件权限与磁盘空间") from None

    @router.post("")
    def send(
        run_id: str,
        data: FollowUp,
        connection_revision: ConnectionRevision = None,
        receipt: Annotated[FollowupReceipt | None, Header(alias="X-ResearchOS-Followup")] = None,
    ) -> Conversation:
        return update(run_id, data.revision, data, connection_revision, receipt)

    @router.patch("")
    def pin(run_id: str, data: Pin) -> Conversation:
        return update(run_id, data.revision, data)

    @router.delete("")
    def clear(run_id: str, revision: Revision) -> Conversation:
        return update(run_id, revision, None)

    return router
