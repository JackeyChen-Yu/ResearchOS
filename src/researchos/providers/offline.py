import re
from collections.abc import Sequence
from dataclasses import dataclass
from fractions import Fraction
from typing import Protocol

from researchos.contracts import (
    Claim,
    Evidence,
    Gap,
    ReportDraft,
    Review,
    SearchArgs,
    Section,
    Task,
)
from researchos.tools.local import TOKEN

METHODS = {"甲": "方法甲", "乙": "方法乙", "丙": "方法丙", "丁": "方法丁"}
ENGLISH_METHOD = re.compile(r"\bmethod\s+([a-d])\b", re.IGNORECASE)
EXPERIMENT = re.compile(
    r"(?P<method>方法[甲乙丙丁])在环境 (?P<environment>[A-Z0-9]+)、"
    r"每次最多 (?P<budget>\d+) 次工具调用、任务集 (?P<task_set>[A-Z0-9]+) 的设置下，"
    r"完成了 (?P<total>\d+) 个任务中的 (?P<done>\d+) 个。"
)


class ResearchAdapter(Protocol):
    def plan(self, question: str) -> tuple[Task, ...]: ...
    def review(self, question: str, evidence: Sequence[Evidence]) -> Review: ...
    def write(
        self,
        question: str,
        evidence: Sequence[Evidence],
        review: Review,
        feedback: tuple[str, ...] = (),
    ) -> ReportDraft: ...


def methods_in(question: str) -> tuple[str, ...]:
    labels = re.findall(r"[甲乙丙丁]", question)
    english_labels = dict(zip("abcd", METHODS, strict=True))
    labels += [english_labels[letter.lower()] for letter in ENGLISH_METHOD.findall(question)]
    return tuple(dict.fromkeys(METHODS[label] for label in labels))


@dataclass(frozen=True)
class Experiment:
    evidence_id: str
    method: str
    environment: str
    budget: int
    task_set: str
    total: int
    done: int

    @property
    def conditions(self) -> tuple[str, int, str, int]:
        return self.environment, self.budget, self.task_set, self.total

    @property
    def terms(self) -> tuple[str, ...]:
        return (
            f"环境{self.environment}",
            f"预算{self.budget}",
            f"任务集{self.task_set}",
            f"任务数{self.total}",
        )

    @property
    def completion_rate(self) -> Fraction:
        return Fraction(self.done, self.total)


def experiments(evidence: Sequence[Evidence]) -> dict[str, Experiment]:
    records: dict[str, Experiment] = {}
    for item in evidence:
        match = EXPERIMENT.fullmatch(item.exact_span)
        if not match or item.scope != "fixture":
            continue
        total, done = int(match["total"]), int(match["done"])
        if 0 <= done <= total and total > 0 and int(match["budget"]) > 0:
            records[item.evidence_id] = Experiment(
                item.evidence_id,
                match["method"],
                match["environment"],
                int(match["budget"]),
                match["task_set"],
                total,
                done,
            )
    return records


class RuleAdapter:
    """Deterministic offline policy for the documented synthetic corpus."""

    def plan(self, question: str) -> tuple[Task, ...]:
        methods = methods_in(question)
        if len(methods) == 2:
            return tuple(
                Task(
                    id=f"initial-{index}",
                    objective=f"收集{method}的初始实验",
                    acceptance="原文包含环境、预算、任务集和完成数",
                    query=SearchArgs(terms=(method, "初始实验")),
                )
                for index, method in enumerate(methods, 1)
            )
        terms = tuple(dict.fromkeys((*methods, *TOKEN.findall(question.casefold()))))[:12]
        return (
            Task(
                id="initial-search",
                objective="寻找与研究问题相关的本地材料",
                acceptance="返回相关的可定位片段",
                query=SearchArgs(terms=terms or (question,), match="any"),
            ),
        )

    def review(self, question: str, evidence: Sequence[Evidence]) -> Review:
        methods = methods_in(question)
        if len(methods) != 2:
            return Review(
                task_id="initial-search",
                verdict="insufficient",
                stop_recommendation=True,
                summary="当前离线策略只对双方法实验做条件匹配，其余问题提供本地检索片段。",
            )
        records = sorted(
            (row for row in experiments(evidence).values() if row.method in methods),
            key=lambda row: (
                row.budget,
                row.environment,
                row.task_set,
                row.total,
                methods.index(row.method),
                row.evidence_id,
            ),
        )
        for anchor in records:
            group = [row for row in records if row.conditions == anchor.conditions]
            for method in methods:
                repeats = [row for row in group if row.method == method]
                if len({row.done for row in repeats}) > 1:
                    return Review(
                        task_id="comparison",
                        verdict="conflict",
                        support_ids=(repeats[0].evidence_id,),
                        counter_ids=tuple(
                            row.evidence_id for row in repeats if row.done != repeats[0].done
                        ),
                        stop_recommendation=True,
                        summary="同一方法在记录相同条件下的完成数存在分歧。",
                    )
            other = next((row for row in group if row.method != anchor.method), None)
            if other:
                return Review(
                    task_id="comparison",
                    verdict="supported",
                    support_ids=(anchor.evidence_id, other.evidence_id),
                    stop_recommendation=True,
                    summary="找到同一环境、同一工具预算、同一任务集和相同任务数的记录。",
                )
        if not records:
            return Review(
                task_id="comparison",
                verdict="insufficient",
                stop_recommendation=True,
                summary="未找到包含实验条件和任务完成数的材料。",
            )
        anchor = records[0]
        other_method = next(method for method in methods if method != anchor.method)
        query = SearchArgs(terms=(other_method, *anchor.terms))
        others = [row for row in records if row.method == other_method]
        condition = f"环境 {anchor.environment}、预算 {anchor.budget}、任务集 {anchor.task_set}"
        differences = ("环境", "工具预算", "任务集", "任务数")
        first_other = next(iter(others), None)
        if first_other is None:
            description = f"缺少{other_method}的实验记录。"
        else:
            differing = [
                name
                for name, left, right in zip(
                    differences, anchor.conditions, first_other.conditions, strict=True
                )
                if left != right
            ]
            description = f"已发现记录的{'、'.join(differing)}不一致，无法直接比较。"
        gap = Gap(
            gap_id="comparison-controls",
            evidence_type="matched_controls",
            description=f"{description}需要补查{other_method}在{condition}的结果。",
            suggested_query=query,
            acceptance="找到同一环境、工具预算、任务集和任务数下的可定位实验结果",
        )
        return Review(
            task_id="comparison",
            verdict="insufficient",
            support_ids=(anchor.evidence_id, *(row.evidence_id for row in others)),
            gap=gap,
            suggested_query=query,
            stop_recommendation=False,
            summary=gap.description,
        )

    def write(
        self,
        question: str,
        evidence: Sequence[Evidence],
        review: Review,
        feedback: tuple[str, ...] = (),
    ) -> ReportDraft:
        records = experiments(evidence)
        summary: list[Claim] = []
        limitations = [
            Claim(
                claim_id="scope",
                text="此处的记录均为合成材料，单次实验差值无法确立统计显著性或普遍优势。",
                kind="limitation",
            )
        ]
        if review.verdict == "supported":
            first, second = (records[key] for key in review.support_ids)
            left, right = sorted(
                (first, second), key=lambda row: methods_in(question).index(row.method)
            )
            delta = (left.completion_rate - right.completion_rate) * 100
            if delta:
                higher = left.method if delta > 0 else right.method
                observation = f"{higher}高 {float(abs(delta)):.4g} 个百分点"
            else:
                observation = "两者完成率相同"
            summary.append(
                Claim(
                    claim_id="matched-comparison",
                    text=f"在此次同条件复测中，{left.method}为 {left.done}/{left.total}，"
                    f"{right.method}为 {right.done}/{right.total}，{observation}。",
                    kind="inference",
                    evidence_ids=(left.evidence_id, right.evidence_id),
                )
            )
            unmatched = tuple(
                row.evidence_id for row in records.values() if row.conditions != left.conditions
            )
            if unmatched:
                limitations.append(
                    Claim(
                        claim_id="other-conditions",
                        text="其他记录的环境、工具预算、任务集或任务数与这组复测条件不同，"
                        "因此无法纳入该差值。",
                        kind="limitation",
                        evidence_ids=(left.evidence_id, *unmatched),
                    )
                )
        else:
            text = (
                "在本次检索范围内，无法直接比较两种方法。"
                if len(methods_in(question)) == 2
                else "当前离线语料与规则未能支持可核对的综合结论。"
            )
            summary.append(Claim(claim_id="unresolved", text=text, kind="limitation"))
            limitations.append(
                Claim(
                    claim_id="review-limit",
                    text=review.summary,
                    kind="limitation",
                    evidence_ids=review.support_ids + review.counter_ids,
                )
            )
        quotes = tuple(
            Claim(
                claim_id=f"quote-{item.evidence_id}",
                text=f"原文摘录「{item.exact_span}」",
                kind="fact",
                evidence_ids=(item.evidence_id,),
            )
            for item in evidence
        )
        sections = [Section(title="实验记录与证据", claims=quotes)] if quotes else []
        if len(methods_in(question)) == 2:
            sections.append(
                Section(
                    title="研究建议",
                    claims=(
                        Claim(
                            claim_id="design",
                            text="在同一模型、环境和任务集上固定每次工具预算，"
                            "用相同工具与评分规则做配对复测，并报告重复次数和不确定性。",
                            kind="proposal",
                        ),
                    ),
                )
            )
        return ReportDraft(
            summary_claims=tuple(summary),
            sections=tuple(sections),
            limitations=tuple(limitations),
        )
