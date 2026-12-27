from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from random import Random
from typing import Literal

import httpx
from pydantic import Field, StrictBool

from researchos.config import Settings
from researchos.contracts import Contract
from researchos.evaluation.dataset import PublicTask
from researchos.evaluation.scoring import ReviewPacket
from researchos.providers.chat import ChatClient, ModelError
from researchos.service import redactor_for
from researchos.storage import Trace

MAX_JUDGE_CALLS = 3


class PairVerdict(Contract):
    claim_id: str
    evidence_id: str
    verdict: Literal["supported", "partial", "contradicted", "insufficient"]


class PairReview(Contract):
    pairs: tuple[PairVerdict, ...]


class HumanReview(Contract):
    review_id: str = Field(min_length=1)
    success: StrictBool
    note: str = ""


@dataclass(frozen=True)
class SemanticResult:
    supported: int = 0
    judged: int = 0
    model_calls: int = 0
    error: str | None = None


def stratify(tasks: Sequence[PublicTask], seed: int) -> set[str]:
    groups: dict[str, list[str]] = defaultdict(list)
    for task in tasks:
        groups[task.category].append(task.id)
    random = Random(seed)
    return {
        key for ids in groups.values() for key in random.sample(sorted(ids), (len(ids) + 4) // 5)
    }


def judge_packet(
    blinded: ReviewPacket,
    settings: Settings,
    client: httpx.Client,
    trace_path: Path,
) -> SemanticResult:
    known = {entry.evidence_id for entry in blinded.evidence}
    allowed = {
        (item.claim_id, key) for item in blinded.claims for key in item.evidence_ids if key in known
    }
    if not allowed:
        return SemanticResult()
    chat = ChatClient(
        client,
        settings.llm_base_url,
        settings.llm_model,
        settings.llm_api_key.get_secret_value(),
        MAX_JUDGE_CALLS,
        Trace(blinded.review_id, trace_path, redactor=redactor_for(settings)),
        float("inf"),
    )
    try:
        result = chat.structured(
            "grader",
            "独立评估可定位的主张与引用对。每项返回主张和证据 ID。"
            "supported 表示片段足够支持，partial 表示只支持部分，contradicted 表示冲突，"
            "insufficient 表示无法判断。只评价输入中的证据文本。",
            {
                "question": blinded.question,
                "claims": [item.model_dump(mode="json") for item in blinded.claims],
                "evidence": [item.model_dump(mode="json") for item in blinded.evidence],
            },
            PairReview,
            repair=False,
        )
    except ModelError as exc:
        return SemanticResult(model_calls=chat.calls, error=exc.code)
    pairs: dict[tuple[str, str], PairVerdict] = {}
    for item in result.pairs:
        key = (item.claim_id, item.evidence_id)
        if key in pairs or key not in allowed:
            return SemanticResult(model_calls=chat.calls, error="invalid_judge_pairs")
        pairs[key] = item
    if pairs.keys() != allowed:
        return SemanticResult(model_calls=chat.calls, error="incomplete_judge_pairs")
    return SemanticResult(
        supported=sum(item.verdict == "supported" for item in pairs.values()),
        judged=len(pairs),
        model_calls=chat.calls,
    )
