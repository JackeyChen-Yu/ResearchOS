"""Canonical attempt records and support-aware metrics for the v1 QA track."""

from collections.abc import Callable, Sequence
from typing import Literal, Self

from agent_protocol import Arm, Case, Contract, Count, Digest, Positive, Record, Registration
from pydantic import Field, model_validator

from researchos.evaluation.acceptance import FAILURES
from researchos.evaluation.artifacts import Metric, fraction

type Budget = Literal["within_limits", "over_limit", "unknown"]


class Ratio(Contract):
    hits: Count
    total: Count

    @model_validator(mode="after")
    def bounds(self) -> Self:
        if self.hits > self.total:
            raise ValueError("指标分子不能超过分母")
        return self


class Attempt(Case):
    """One row per registered cell. Do not include free text, paths, provider IDs or prompts."""

    registration_sha256: Digest
    strategy: Arm
    repeat: Positive
    strict: bool
    normalized: bool
    answer_available: bool
    system_error: bool
    timeout: bool
    trajectory_status: Literal["complete", "incomplete", "missing"]
    failures: list[str]
    budget_status: Budget
    matched: Ratio
    candidate_recall: Ratio | None
    returned_recall: Ratio | None
    evidence_complete: bool | None
    citation_validity: Ratio | None
    rule_support: Ratio | None
    completed_tasks: Ratio | None
    nonempty_searches: Ratio | None
    supplement_attempted: bool | None
    supplement_gained: bool | None
    model_calls: Count | None
    shared_model_calls: Count | None
    judge_calls: Literal[0]
    unknown_usage: bool
    input_tokens: Count | None
    output_tokens: Count | None
    seconds: float = Field(ge=0)

    @model_validator(mode="after")
    def consistency(self) -> Self:
        if (
            not set(self.failures) <= FAILURES | {"other"}
            or self.strict != (not self.failures)
            or (self.strict and not self.normalized)
            or (self.strict and self.matched.hits != self.matched.total)
            or self.matched.total == 0
            or (self.normalized and (not self.answer_available or self.system_error))
            or (self.normalized and self.budget_status == "over_limit")
            or (self.strategy != "A1" and self.shared_model_calls)
            or (self.supplement_gained is not None and self.supplement_attempted is not True)
        ):
            raise ValueError("尝试的通过状态、共享来源或补检记录存在矛盾")
        before, after = self.candidate_recall, self.returned_recall
        if (before is None) != (after is None) or (
            before and after and (before.total != after.total or before.hits < after.hits)
        ):
            raise ValueError("候选召回与返回召回未使用同一目标集合")
        if self.rule_support and (
            not self.citation_validity or self.rule_support.total > self.citation_validity.hits
        ):
            raise ValueError("规则判断数量超过已定位引用数")
        return self


def observed(hits: int | None, total: int | None) -> Ratio | None:
    if hits is None or total is None:
        return None
    return Ratio(hits=hits, total=total)


def from_live(case: Case, row: Record, registration: str) -> Attempt:
    """Project already audited native counters. Never accept user-supplied scores via the CLI."""
    rates = row["rates"]

    def rate(name: str) -> Ratio | None:
        pair = rates.get(name)
        return observed(*pair) if pair is not None else None

    if row["category"] != case.category or row["task"] != case.task:
        raise ValueError("尝试与登记题目不一致")
    if row.get("over_five") or row["judge_calls"] != 0:
        raise ValueError("本协议不接受超出段落上限的查询或独立模型评分")
    available = row["answer_available"]
    supplemented = None if row["errors"] else row["executed"] > 0
    return Attempt(
        task=case.task,
        category=case.category,
        paper_group=case.paper_group,
        registration_sha256=registration,
        strategy=row["strategy"],
        repeat=row["repeat"],
        strict=row["strict"],
        normalized=row["normalized"],
        answer_available=available,
        system_error=row["errors"],
        timeout=row["timeout"],
        trajectory_status=row["trajectory_status"],
        failures=[f if f in FAILURES else "other" for f in row["failures"]],
        budget_status=row["budget_status"],
        matched=Ratio(hits=row["matched"], total=row["required"]),
        candidate_recall=rate("candidate_recall"),
        returned_recall=rate("returned_recall"),
        evidence_complete=row["evidence_complete"],
        citation_validity=rate("citation_validity") if available else None,
        rule_support=observed(row["supported"], row["judged"]) if available else None,
        completed_tasks=observed(row["completed"], row["planned"]),
        nonempty_searches=observed(row["nonempty"], row["searches"]),
        supplement_attempted=supplemented,
        supplement_gained=(
            row["gained"] > 0 if supplemented and row["evidence_complete"] is not None else None
        ),
        model_calls=row["model_calls"],
        shared_model_calls=row["shared_model_calls"],
        judge_calls=row["judge_calls"],
        unknown_usage=row["unknown_usage"],
        input_tokens=row["input_tokens"],
        output_tokens=row["output_tokens"],
        seconds=row["seconds"],
    )


def project(reg: Registration, rows: Sequence[Record]) -> list[Attempt]:
    """Align on the full Cartesian grid, not on row order or only successful attempts."""
    by_key = {(r["task"], r["strategy"], r["repeat"]): r for r in rows}
    if len(by_key) != len(rows) or len(rows) != reg.protocol.envelope(reg.suite)["attempts"]:
        raise ValueError("尝试数不符或存在重复记录")
    binding = reg.fingerprint()
    result = []
    for case in reg.cases:
        for arm in reg.protocol.arms:
            for repeat in range(1, reg.protocol.repeats + 1):
                row = by_key.get((case.task, arm, repeat))
                if row is None or type(row["repeat"]) is not int:
                    raise ValueError("登记矩阵中缺少题目、方案或重复序号")
                result.append(from_live(case, row, binding))
    return result


def flag(value: bool | None) -> Ratio | None:
    return None if value is None else Ratio(hits=int(value), total=1)


def coverage(row: Attempt) -> Ratio | None:
    if row.rule_support is None or row.citation_validity is None:
        return None
    return Ratio(hits=row.rule_support.total, total=row.citation_validity.hits)


# Each denominator belongs to exactly one layer. Missing observations stay missing.
RATES: dict[str, dict[str, Callable[[Attempt], Ratio | None]]] = {
    "answer": {
        "strict_success": lambda r: flag(r.strict),
        "normalized_success": lambda r: flag(r.normalized),
        "answer_available": lambda r: flag(r.answer_available),
        "matched_aspects": lambda r: r.matched,
    },
    "retrieval": {
        "candidate_recall": lambda r: r.candidate_recall,
        "returned_recall": lambda r: r.returned_recall,
        "complete_evidence": lambda r: flag(r.evidence_complete),
    },
    "citations": {
        "citation_validity": lambda r: r.citation_validity,
        "rule_coverage_of_valid": coverage,
        "support_when_judged": lambda r: r.rule_support,
    },
    "workflow": {
        "complete_trajectory": lambda r: flag(r.trajectory_status == "complete"),
        "completed_tasks": lambda r: r.completed_tasks,
        "nonempty_searches": lambda r: r.nonempty_searches,
        "supplement_attempted": lambda r: flag(r.supplement_attempted),
        "gain_given_supplement": lambda r: flag(r.supplement_gained),
    },
    "operations": {
        "timeout": lambda r: flag(r.timeout),
        "system_error": lambda r: flag(r.system_error),
        "budget_unknown": lambda r: flag(r.budget_status == "unknown"),
        "unknown_usage": lambda r: flag(r.unknown_usage),
        "budget_exceeded": lambda r: flag(r.budget_status == "over_limit"),
    },
}


def metrics(arm: Arm, attempts: Sequence[Attempt], board: Record) -> list[Metric]:
    """Micro rates carry their denominators. Pass@k and Pass^k are task averages."""
    part = [r for r in attempts if r.strategy == arm]
    if (
        not part
        or board["attempts"] != len(part)
        or board["strict"] != sum(r.strict for r in part)
    ):
        raise ValueError("标准行与原评分汇总不一致")
    output = []
    for layer, rates in RATES.items():
        for name, extract in rates.items():
            known = [x for row in part if (x := extract(row)) is not None and x.total]
            hits = sum(x.hits for x in known)
            total = sum(x.total for x in known)
            output.append(Metric(arm, name, fraction(hits, total), hits, total, len(known), layer))
    for category in ("fact_check", "synthesis"):
        outcomes = [r.strict for r in part if r.category == category]
        hits, total = sum(outcomes), len(outcomes)
        output.append(
            Metric(arm, f"strict_{category}", fraction(hits, total), hits, total, total, "answer")
        )
    questions = len({r.task for r in part})
    for name, value in board["reliability"].items():
        output.append(Metric(arm, name, value, samples=questions, layer="reliability"))
    counters = ("model_calls", "shared_model_calls", "judge_calls", "input_tokens", "output_tokens")
    for name in counters:
        values = [getattr(r, name) for r in part if getattr(r, name) is not None]
        value = sum(values) if len(values) == len(part) else None
        output.append(Metric(arm, name, value, samples=len(values), layer="operations"))
    for key in ("p50", "p95"):
        output.append(
            Metric(arm, f"{key}_seconds", board[key], samples=len(part), layer="operations")
        )
    return output
