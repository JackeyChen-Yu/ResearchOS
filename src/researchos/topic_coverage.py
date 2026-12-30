"""Measure a saved study against a separate reading list, without invoking a model."""

import json
from collections.abc import Iterable
from hashlib import sha256
from pathlib import Path
from typing import Any, Literal

from pydantic import Field, ValidationError

from researchos.contracts import Contract
from researchos.tools.papers import study_identifier
from researchos.topic_registry import TopicRegistry, read_registry, select_works


class ExpectedWork(Contract):
    identifier: str = Field(min_length=1, max_length=512)
    tier: Literal["core", "additional"]
    dispute: bool = False


class ReadingList(Contract):
    question_sha256: str = Field(pattern="[0-9a-f]{64}", min_length=64, max_length=64)
    purpose: Literal["diagnostic", "preregistered"]
    works: tuple[ExpectedWork, ...] = Field(min_length=1, max_length=500)


def _unique(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    if len(pairs) != len(dict(pairs)):
        raise ValueError("清单包含重复字段")
    return dict(pairs)


def _rank_baseline(registry: TopicRegistry, limit: int) -> list[str]:
    # Each task has a local rank. Interleave equal ranks by discovery order.
    ranked = sorted(
        (rank, order, key)
        for order, task in enumerate(registry.tasks.values())
        for rank, key in enumerate(task.work_ids, 1)
    )
    return list(dict.fromkeys(key for _, _, key in ranked))[:limit]


def _counts(rows: Iterable[set[str]]) -> dict[str, int]:
    matches = list(rows)
    return {
        "expected": len(matches),
        **{
            field: sum(field in flags for flags in matches)
            for field in (
                "candidate",
                "has_abstract",
                "shortlist",
                "evidence_shortlist",
                "rank_baseline",
                "full_text_evidence",
                "cited",
                "fact_or_inference",
                "limitations_only",
                "critic_counter",
            )
        },
    }


def coverage(registry: TopicRegistry, expected: ReadingList, limit: int = 3) -> dict[str, Any]:
    if sha256(registry.question.encode()).hexdigest() != expected.question_sha256:
        raise ValueError("清单与研究问题不一致")
    # Commit both selections before matching identifiers. Neither has access to labels.
    selected = select_works(registry, limit)
    evidence_selected = select_works(registry, limit, strategy="evidence")
    baseline = _rank_baseline(registry, limit)
    aliases = {alias: key for key, work in registry.works.items() for alias in work.identifiers}
    candidates = {k for task in registry.tasks.values() for k in task.work_ids}
    counters = {k for review in registry.reviews for k in review.counter_work_ids}
    seen: set[str] = set()
    rows = []
    groups: dict[str, list[set[str]]] = {"core": [], "additional": [], "disputes": []}
    for item in expected.works:
        canonical, version = study_identifier(item.identifier)
        if version:
            raise ValueError("清单按独立工作计数，请使用不带版本号的标识。实际版本随证据列出")
        key = aliases.get(canonical, canonical)
        if key in seen:
            raise ValueError("清单重复列入同一工作或其别名")
        seen.add(key)
        flags: set[str] = set()
        versions: set[str] = set()
        if key in candidates:
            work = registry.works[key]
            flags.add("candidate")
            if key in selected:
                flags.add("shortlist")
            if key in evidence_selected:
                flags.add("evidence_shortlist")
            if key in baseline:
                flags.add("rank_baseline")
            if key in counters:
                flags.add("critic_counter")
            for evidence_id in work.evidence_ids:
                passage = registry.evidence[evidence_id]
                if passage.scope == "abstract":
                    flags.add("has_abstract")
                if passage.scope == "full_text":
                    flags.add("full_text_evidence")
                if passage.version:
                    versions.add(passage.version)
            uses = {registry.claims[c].kind for c in work.claim_ids}
            if uses:
                flags.add("cited")
            if uses.intersection(("fact", "inference")):
                flags.add("fact_or_inference")
            if uses == {"limitation"}:
                flags.add("limitations_only")
        rows.append(
            {
                "identifier": canonical,
                "tier": item.tier,
                "dispute": item.dispute,
                "work_id": key if key in candidates else None,
                "versions": sorted(versions),
                "stages": sorted(flags),
            }
        )
        groups[item.tier].append(flags)
        if item.dispute:
            groups["disputes"].append(flags)
    return {
        "schema": "topic-coverage-v1",
        "purpose": expected.purpose,
        "question_sha256": expected.question_sha256,
        "model_requests": 0,
        "external_requests": 0,
        "scope": "work_identifiers_only",
        "shortlist_limit": limit,
        "shortlist": list(selected),
        "evidence_shortlist": list(evidence_selected),
        "rank_baseline": baseline,
        "counts": {k: _counts(v) for k, v in groups.items()},
        "works": rows,
        "outside_list": sorted(candidates - seen),
    }


def coverage_from_run(directory: Path, reference: Path, limit: int) -> dict[str, Any]:
    try:
        if not reference.is_file() or reference.is_symlink():
            raise ValueError
        with reference.open("rb") as handle:
            raw = handle.read(256 * 1024 + 1)
        if len(raw) > 256 * 1024:
            raise ValueError
        data = json.loads(raw, object_pairs_hook=_unique)
        if not isinstance(data, dict) or not isinstance(data.get("works"), list):
            raise ValueError
        data["works"] = tuple(data["works"])
        reference_list = ReadingList.model_validate(data, strict=True)
    except (OSError, ValueError, ValidationError, RecursionError):
        raise ValueError("文献清单错误，请核对 JSON 字段、类型及文件大小") from None
    registry = read_registry(directory)
    return {
        **coverage(registry, reference_list, limit),
        "reference_sha256": sha256(raw).hexdigest(),
        "registry_sha256": sha256(registry.model_dump_json().encode()).hexdigest(),
    }
