"""Bounded, report-local context shared by model and extractive follow-ups."""

import json
import re
from dataclasses import dataclass
from typing import Annotated, TypedDict

from pydantic import Field

from researchos.contracts import Contract, Report
from researchos.evidence.display_labels import PDFLabels
from researchos.tools.local import TOKEN

CONTEXT_BYTES = 30 * 1024
REFERENCE = re.compile(
    r"(?:\[|【|引用|文献|来源|证据|reference|source)\s*#?\s*(\d{1,6})(?!\d)", re.I
)
LIMITS = re.compile(r"局限|限制|不足|缺陷|风险|不确定|limitation|weakness|caveat|risk", re.I)
SUMMARY = re.compile(r"总结|概括|结论|对比|更好|summary|summari[sz]e|conclusion|compare", re.I)
PINNED = re.compile(r"固定(?:的|那|轮|问|回|对话)|置顶|\bpinned\b", re.I)
FOLLOW_UP = re.compile(
    r"它|这|那|上[文面一]|继续|为什么|依据|原文|证据|来源|\b(it|that|them|why|evidence|source)\b",
    re.I,
)


FollowupReceipt = Annotated[str, Field(pattern=r"^[0-9a-f]{32}$")]


class Turn(Contract):
    question: str = Field(min_length=1, max_length=2000)
    answer: str = Field(min_length=1, max_length=8000)
    citations: tuple[int, ...] = Field(max_length=24)
    context_turns: int = Field(ge=0, le=6)
    model: str | None
    # A window can reconcile a lost POST response with the saved turn. This
    # opaque identifier stays out of build_context and the provider request.
    receipt: FollowupReceipt | None = Field(default=None, exclude_if=lambda value: value is None)
    input_tokens: int | None = Field(
        default=None, strict=True, ge=0, exclude_if=lambda value: value is None
    )
    output_tokens: int | None = Field(
        default=None, strict=True, ge=0, exclude_if=lambda value: value is None
    )


class _Excerpt(TypedDict):
    number: int
    title: str
    scope: str
    excerpt: str


class _Statement(TypedDict):
    section: str
    kind: str
    text: str
    citations: tuple[int, ...]


@dataclass(frozen=True)
class Context:
    messages: list[dict[str, str]]
    question: str
    excerpts: list[_Excerpt]
    statements: list[_Statement]
    previous: tuple[int, ...]

    @property
    def references(self) -> tuple[int, ...]:
        return tuple(item["number"] for item in self.excerpts)

    @property
    def context_turns(self) -> int:
        return len(self.messages) // 2


def _terms(text: str) -> set[str]:
    """Match English words and overlapping Chinese bigrams without a segmenter."""
    result: set[str] = set()
    for word in TOKEN.findall(text.casefold()):
        if word.isascii():
            if word not in {"a", "the", "and", "of", "for", "in", "is", "it", "what", "how"}:
                result.add(word)
        else:
            result.update(word[i : i + 2] for i in range(len(word) - 1))
    return result


def _clip(text: str, length: int) -> str:
    return text if len(text) <= length else text[:length] + "…"


def _excerpt(text: str, query: set[str]) -> str:
    """A match near the end of an abstract should survive the context budget."""
    if len(text) <= 900:
        return text
    offsets = [*range(0, len(text) - 900, 450), len(text) - 900]
    start = max(offsets, key=lambda i: len(query & _terms(text[i : i + 900])))
    return ("…" if start else "") + _clip(text[start:], 900)


def _json(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def _size(value: object) -> int:
    return len(json.dumps(value, ensure_ascii=False).encode())


def _history(
    turns: tuple[Turn, ...], limit: int, pinned: int | None, budget: int
) -> dict[int, list[dict[str, str]]]:
    """Pack the pinned pair first, then prefer recent pairs. Keys are 1-based."""
    if not limit:
        return {}
    newest = len(turns)
    recent = range(newest, max(0, newest - limit), -1)
    order = [n for n in recent if n != pinned]
    if pinned is not None:
        if not 1 <= pinned <= newest:
            raise ValueError("固定的对话轮次不存在")
        order.insert(0, pinned)

    selected: dict[int, list[dict[str, str]]] = {}
    for n in order[:limit]:
        turn = turns[n - 1]
        # A large pin must leave room for the latest exchange. Older pairs are optional.
        allowance = budget // 2 if n == pinned and n != newest and limit > 1 else budget
        for scale in (1, 2, 4, 8) if n in (pinned, newest) else (1,):
            reply: dict[str, object] = {
                "answer": _clip(turn.answer, 720 // scale),
                "citations": turn.citations,
            }
            if n == pinned:
                reply["pinned"] = True
            pair = [
                {"role": "user", "content": _clip(turn.question, 400 // scale)},
                {"role": "assistant", "content": _json(reply)},
            ]
            cost = _size(pair)
            if cost <= allowance:
                selected[n] = pair
                budget -= cost
                break
        else:
            break
    return selected


def build_context(
    report: Report,
    turns: tuple[Turn, ...],
    question: str,
    history_limit: int = 6,
    pinned_turn: int | None = None,
) -> Context:
    if not 0 <= history_limit <= 6 or not 1 <= len(question) <= 2000:
        raise ValueError("追问长度或上下文轮数超出范围")
    excerpts: list[_Excerpt] = []
    statements: list[_Statement] = []
    material: dict[str, object] = {
        "question": _clip(report.question, 600),
        "status": report.status,
        "claims": statements,
        "references": excerpts,
    }
    if report.research_date:
        material["research_date"] = report.research_date.isoformat()
    if report.publication_dates:
        material["publication_dates"] = [day.isoformat() for day in report.publication_dates]

    def current() -> dict[str, str]:
        return {"role": "user", "content": _json({"question": question, "report": material})}

    # Keep the full question and reserve room for evidence before adding recent pairs.
    available = CONTEXT_BYTES - _size([current()])
    history_budget = min(CONTEXT_BYTES // 3, available // 2)
    selected = _history(turns, history_limit, pinned_turn, history_budget)
    history = [message for n in sorted(selected) for message in selected[n]]

    explicit = {int(n) for n in REFERENCE.findall(question)}
    pin = pinned_turn if pinned_turn is not None and pinned_turn in selected else None
    focus = pin if PINNED.search(question) else max(selected, default=None)
    previous = turns[focus - 1].citations if focus else ()
    pinned = turns[pin - 1].citations if pin else ()
    query = _terms(question)
    prior = _terms(selected[focus][0]["content"]) if focus else set()
    limits = bool(LIMITS.search(question))
    by_id = {ref.evidence.evidence_id: ref.number for ref in report.references}

    def score(text: str, ids: tuple[int, ...]) -> tuple[bool, int, bool, bool, int]:
        terms = _terms(text)
        return (
            bool(explicit.intersection(ids)),
            len(terms & query),
            any(number in previous for number in ids),
            any(number in pinned for number in ids),
            len(terms & prior),
        )

    sections = [
        ("结论摘要", report.summary_claims),
        *((section.title, section.claims) for section in report.sections),
        ("局限与未解决问题", report.limitations),
    ]
    candidates = [
        _Statement(
            section=_clip(section, 100),
            kind=claim.kind,
            text=_clip(claim.text, 500),
            citations=tuple(by_id[key] for key in claim.evidence_ids),
        )
        for section, group in sections
        for claim in group
        if all(key in by_id for key in claim.evidence_ids)
    ]
    candidates.sort(
        key=lambda c: (
            limits and c["kind"] == "limitation",
            score(c["section"] + " " + c["text"], c["citations"]),
        ),
        reverse=True,
    )
    # A Chinese claim may be supported by an English abstract with no shared terms.
    linked = {number for claim in candidates[:2] for number in claim["citations"]}
    ranked = sorted(
        report.references,
        key=lambda ref: (
            score(f"{ref.source.title} {ref.evidence.exact_span}", (ref.number,)),
            ref.number in linked,
        ),
        reverse=True,
    )
    # Account for the second round of escaping when JSON is embedded in message content.
    available -= _size(history)
    reserve = available // 3
    labels = PDFLabels(report, clip=160)
    for ref in ranked[:12]:
        source = ref.source
        title = labels.title(source.title, source.library_id, source.content_hash)
        item = _Excerpt(
            number=ref.number,
            title=_clip(title, 160)
            + (f" · PDF 第 {ref.evidence.locator.page} 页" if ref.evidence.locator.page else ""),
            scope=ref.evidence.scope,
            excerpt=_excerpt(ref.evidence.exact_span, query or prior),
        )
        cost = _size(_json(item)) + 1
        if cost <= available and (not excerpts or available - cost >= reserve):
            excerpts.append(item)
            available -= cost
    references = {item["number"] for item in excerpts}
    for entry in candidates:
        if not references.issuperset(entry["citations"]):
            continue
        cost = _size(_json(entry)) + 1
        if cost <= available:
            statements.append(entry)
            available -= cost
            if len(statements) == 16:
                break
    return Context([*history, current()], question, excerpts, statements, previous)


def offline_reply(context: Context) -> Turn:
    """Extract only from the report. Prior answers can direct a lookup."""
    question = context.question
    explicit = {int(n) for n in REFERENCE.findall(question)}
    query = _terms(question)
    lines: list[str] = []
    citations: list[int] = []
    limits = LIMITS.search(question)
    follow_up = FOLLOW_UP.search(question) or PINNED.search(question)
    focus = explicit or (context.previous if not limits and follow_up else ())
    if focus:
        if explicit.difference(context.references):
            lines.append("部分引用编号在当前材料中未找到，请核对报告的参考来源。")
        for item in context.excerpts:
            if item["number"] in focus:
                lines.append(f"《{item['title']}》\n{item['excerpt']}")
                citations.append(item["number"])
                if len(citations) == 4:
                    break
    else:
        for claim in context.statements:
            if limits:
                relevant = claim["kind"] == "limitation"
            elif SUMMARY.search(question):
                relevant = claim["section"] == "结论摘要"
            else:
                relevant = bool(query & _terms(claim["text"] + " " + claim["section"]))
            if relevant:
                lines.append(claim["text"])
                citations.extend(claim["citations"])
                if len(lines) == 2:
                    break
        if not lines and not limits:
            for ref in context.excerpts:
                if query & _terms(f"{ref['title']} {ref['excerpt']}") or re.search(
                    "依据|证据|来源|evidence|source", question, re.I
                ):
                    lines.append(ref["excerpt"])
                    citations.append(ref["number"])
                    if len(lines) == 2:
                        break
    return Turn(
        question=question,
        answer="\n\n".join(lines) or "当前报告未找到匹配材料。可尝试询问结论、局限或指定引用编号。",
        citations=tuple(dict.fromkeys(citations)),
        context_turns=context.context_turns,
        model=None,
    )
