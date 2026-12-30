"""Bounded open-topic discovery over the existing, permissioned paper tools."""

import re
from collections.abc import Mapping, Sequence
from datetime import date
from typing import Self

from pydantic import Field, field_validator, model_validator

from researchos.contracts import (
    Contract,
    Evidence,
    Gap,
    PaperAction,
    PaperSearchArgs,
    PaperTool,
    Plan,
    Request,
    Review,
    SearchArgs,
    SearchIntent,
    Source,
    Task,
    TaskResult,
)
from researchos.providers.chat import ChatClient, ModelError
from researchos.providers.papers import PAPER_TOOLS, LiveAdapter, evidence_payload

TOPIC_POLICY = "topic-search-v8"
_QUERY_RULES = (
    "每条只查一个方法或一个现象，按重要性写 2–5 个英文单词，核心术语与区别条件放最前。"
    "所有词必须同时命中，连字符会拆词。只写全称或缩写之一，不列同义词、候选方法清单、"
    "original paper、年份、日期或检索语法。发表时间由系统单独过滤。"
)
_CALENDAR_DATE = r"(?:18\d{2}|19\d{2}|20\d{2}|2100)(?:[-/]\d{1,2}[-/]\d{1,2})?"
_PUBLICATION_WINDOW = re.compile(
    r"\bsubmittedDate\s*:\s*\[\s*\d{8,12}\s+TO\s+\d{8,12}\s*\]"
    r"|\b(?<![a-z]-)(?:(?:in|from|between|during|since|after|before)\s+"
    rf"|(?:from|to)_publication_date\s*:\s*)?{_CALENDAR_DATE}"
    rf"(?:\s*(?:[-–—~至]|to|through|and)\s*{_CALENDAR_DATE})?\b",
    re.IGNORECASE,
)
_TERM_LIMIT = 5
_EVALUATION_TERMS = frozenset(
    "accuracy benchmark benchmarks performance evaluation evaluations effectiveness "
    "faithfulness factuality reliability errors reduction metrics validation".split()
)
_ORIGINAL_REQUEST = re.compile(
    r"原作|原始(?:论文|文献|工作)|首创|奠基|最早提出|"
    r"\b(?:original|seminal|foundational|pioneering)\s+(?:work|stud(?:y|ies)|papers?|articles?)\b",
    re.IGNORECASE,
)
_RESTRICTED_QUERY = re.compile(
    r"只查|只检索|仅|限定|关键词|精确|排除|禁止|不要|不需要|无需|不必|"
    r"\b(?:only|exact|keywords?|not|without|exclude)\b",
    re.IGNORECASE,
)


def topic_query(text: str) -> SearchArgs:
    # arXiv joins words with AND. Canonicalize both initial and follow-up searches
    # before scheduling so case, punctuation and term order cannot repeat a query.
    if len(text) > 500:
        raise ValueError("主题查询不得超过 500 个字符")
    text = _PUBLICATION_WINDOW.sub(" ", text)
    words = tuple(dict.fromkeys(re.findall(r"[^\W_]+", text.casefold())))
    if len(words) > _TERM_LIMIT:
        # Preserve the planner's priority order. Avoid spending slots on generic
        # search instructions or on a leading acronym's repeated expansion.
        filler = {"a", "an", "and", "the", "of", "on", "for", "original", "paper", "papers"}
        words = tuple(word for word in words if word not in filler)
        if words and 3 <= (size := len(words[0])) <= 5:
            for index in range(1, len(words) - size + 1):
                if words[0] == "".join(word[0] for word in words[index : index + size]):
                    words = words[:index] + words[index + size :]
                    break
    terms = words[:_TERM_LIMIT]
    if not terms or len(" ".join(terms)) > 500:
        raise ValueError("主题查询需要有效的主题词，合计不超过 500 个字符")
    return SearchArgs(terms=terms, limit=3)


class TopicSearch(Contract):
    intent: SearchIntent
    objective: str = Field(min_length=1, max_length=240)
    acceptance: str = Field(min_length=1, max_length=320)
    query: str = Field(min_length=1, max_length=500)


class TopicPlan(Contract):
    searches: tuple[TopicSearch, ...] = Field(min_length=1, max_length=3)

    @model_validator(mode="before")
    @classmethod
    def discard_envelope_echo(cls, data: object) -> object:
        # Some responses echo the format marker or scope note next to searches.
        # Neither reaches a worker. Keep the task schema and all other fields strict.
        if isinstance(data, dict):
            if isinstance(data.get("note"), str):
                data = {k: v for k, v in data.items() if k != "note"}
            marker = data.get("type")
            if isinstance(marker, str) and marker in ("json_object", "object"):
                data = {k: v for k, v in data.items() if k != "type"}
        return data

    @model_validator(mode="after")
    def distinct_actions(self) -> Self:
        intents = {item.intent for item in self.searches}
        queries = {topic_query(item.query).signature for item in self.searches}
        if (
            self.searches[0].intent != "explore"
            or len(intents) != len(self.searches)
            or len(queries) != len(self.searches)
        ):
            raise ValueError("首项应为主题探索，目的和检索词均不能重复")
        return self


class TopicGap(Gap):
    evidence_type: SearchIntent
    description: str = Field(min_length=1, max_length=240)
    acceptance: str = Field(min_length=1, max_length=320)

    @field_validator("suggested_query")
    @classmethod
    def canonical_query(cls, value: SearchArgs) -> SearchArgs:
        return topic_query(" ".join(value.terms))


class TopicReview(Review):
    gap: TopicGap | None = None


def _original_prefix(
    question: str, gap: Gap, plans: Sequence[Plan], results: Mapping[str, TaskResult]
) -> SearchArgs | None:
    """Recover a common subject when a repeat or another evaluation filter obscures it."""
    if (
        len(plans) != 1
        or gap.evidence_type != "original"
        or not _ORIGINAL_REQUEST.search(question)
        or _RESTRICTED_QUERY.search(question)
    ):
        return None
    tasks = plans[0].tasks
    queries = {
        task.search_intent: task.query
        for task in tasks
        if (result := results.get(task.id)) and result.status == "completed"
    }
    explore, original = queries.get("explore"), queries.get("original")
    if not explore or not original:
        return None
    prefix: list[str] = []
    for left, right in zip(explore.terms, original.terms, strict=False):
        if left != right:
            break
        prefix.append(left)
    # Avoid general one- and two-word searches. Don't recursively strip terms
    # or drop another word when the common phrase has already been tried.
    if len(prefix) < 3:
        return None
    if gap.suggested_query.signature not in {explore.signature, original.signature}:
        # Three initial searches using the same subject plus different
        # qualifications can all miss its original paper. Only simplify a
        # fourth such search. Preserve distinct methods and author/title cues.
        counter = queries.get("counterexample")
        suggested = gap.suggested_query.terms
        if (
            not counter
            or len(prefix) >= min(len(q.terms) for q in (explore, original, counter))
            or counter.terms[: len(prefix)] != tuple(prefix)
            or suggested[: len(prefix)] != tuple(prefix)
            or not suggested[len(prefix) :]
            or not set(suggested[len(prefix) :]) <= _EVALUATION_TERMS
        ):
            return None
    candidate = SearchArgs(terms=tuple(prefix), limit=gap.suggested_query.limit)
    if candidate.signature in {task.query.signature for task in tasks}:
        return None
    return candidate


def _title_phrase(query: SearchArgs, used: Sequence[SearchArgs]) -> SearchArgs:
    # Strip a generic search instruction before the query is approved.
    # Never change a persisted query at dispatch or repeat an existing task.
    if len(query.terms) >= 4 and query.terms[-2:] in {
        ("original", "method"),
        ("original", "paper"),
        ("original", "work"),
        ("seminal", "paper"),
        ("original", "study"),
    }:
        shorter = query.model_copy(update={"terms": query.terms[:-2]})
        if all(shorter.signature != previous.signature for previous in used):
            return shorter
    return query


class TopicAdapter(LiveAdapter):
    """Plan once, review each round and select the search tool locally."""

    def __init__(
        self,
        chat: ChatClient,
        sources: Mapping[str, Source],
        hints: tuple[str, ...],
        request: Request,
        preferred: PaperTool,
    ) -> None:
        super().__init__(chat, sources, hints, request=request)
        self.topic = request
        # Resolve the user's provider scope before planning. The plan and the
        # dispatched task must agree on whether arXiv title rules apply.
        allowed = request.paper_sources or PAPER_TOOLS
        self.preferred = preferred if preferred in allowed else allowed[0]

    def research_scope(self) -> dict[str, object]:
        return {
            **super().research_scope(),
            "交付物": "按研究方向组织，列出代表工作、适用条件、反例和待查全文的缺口。",
            "材料范围": "仅检索论文索引与摘要。未发现反例不能证明普遍成立。",
        }

    def plan(self, question: str) -> tuple[Task, ...]:
        capacity = min(3, self.topic.max_tools)
        outline = self.chat.structured(
            "planner",
            f"按优先级生成 1–{capacity} 个独立检索。第一项 explore 探索技术路线。"
            "若问题需要，在额度内用 original 找具体方法或数据集的原作，"
            "这项优先使用原论文标题的独特短语，避免重复探索检索中的效果、评估或下游场景。"
            "用 counterexample 找失败案例、负面结果或不同实验条件。各目的最多一次。"
            "简单问题可省略不必要的检索。每项明确子问题、摘要可核对的完成条件，"
            "历史提示仅作线索。只输出计划的 JSON 实例，顶层只能有 searches 一个字段。"
            "不要回显 JSON Schema、响应格式或 type 字段，不要添加包装层、附注或解释。"
            + _QUERY_RULES,
            {"question": question, "optional_search_hints": self.hints, **self.research_scope()},
            TopicPlan,
        )
        terms = [topic_query(item.query) for item in outline.searches[:capacity]]
        for i, item in enumerate(outline.searches[:capacity]):
            if self._title_search(item.intent, terms[i], self.preferred):
                terms[i] = _title_phrase(terms[i], terms)
        return tuple(
            Task(
                id=f"topic-{item.intent}",
                search_intent=item.intent,
                objective=item.objective,
                acceptance=item.acceptance,
                priority=5 - i,
                allowed_tools=self.topic.paper_sources or PAPER_TOOLS,
                query=terms[i],
            )
            for i, item in enumerate(outline.searches[:capacity])
        )

    def _title_search(self, intent: SearchIntent, query: SearchArgs, tool: PaperTool) -> bool:
        return (
            tool == "search_arxiv"
            and intent == "original"
            and self.topic.paper_sort == "relevance"
            and len(query.terms) >= 2
            and bool(_ORIGINAL_REQUEST.search(self.topic.question))
            and not _RESTRICTED_QUERY.search(self.topic.question)
        )

    def choose(self, task: Task, dependencies: Sequence[Evidence]) -> PaperAction:
        # The model proposes the query once. Tool permissions, date range and
        # ordering are taken exclusively from the saved user request.
        allowed = tuple(
            tool for tool in self.topic.paper_sources or PAPER_TOOLS if tool in task.allowed_tools
        )
        if not allowed or not task.search_intent:
            raise ModelError("no_allowed_tools")
        dates = self.topic.publication_dates
        if not dates and self.topic.publication_years:
            # PaperTools applies exact dates locally before caching provider results.
            first, last = self.topic.publication_years
            dates = (date(first, 1, 1), date(last, 12, 31))
        tool = self.preferred if self.preferred in allowed else allowed[0]
        return PaperAction(
            tool=tool,
            args=PaperSearchArgs(
                query=" ".join(task.query.terms),
                title_only=self._title_search(task.search_intent, task.query, tool),
                limit=min(task.query.limit, 3),
                date_range=dates,
                sort=self.topic.paper_sort,
            ),
        )

    def review_topic(
        self,
        evidence: Sequence[Evidence],
        plans: Sequence[Plan],
        results: Mapping[str, TaskResult],
        tool_count: int,
    ) -> Review:
        visible = {item.evidence_id for item in evidence}
        progress = [
            {
                "intent": task.search_intent,
                "objective": task.objective,
                "acceptance": task.acceptance,
                "query": task.query.terms,
                "status": result.status,
                "reason": result.reason,
                "source_count": len(result.source_ids),
                "evidence_ids": [key for key in result.evidence_ids if key in visible],
            }
            for plan in plans
            for task in plan.tasks
            if (result := results.get(task.id))
        ]
        materials = evidence_payload(evidence, self.sources)
        for item, entry in zip(evidence, materials, strict=True):
            source = self.sources[item.source_id]
            entry.update(doi=source.doi, arxiv_id=source.arxiv_id)
        decision = self.chat.structured(
            "critic",
            "按子问题核对代表性、原作身份、发表日期与相反结果。只能使用提供的 evidence_id。"
            "检索目的不代表实际立场，按摘要内容区分支持与反例，条件不同要说明。"
            "不要把只有元数据的来源当作证据。task_id 使用 topic。"
            "若材料仍缺且可继续，给出一个未试过的 gap，evidence_type 选 explore、original "
            "或 counterexample，stop_recommendation 为 false。需要全文才能确认的细节留待核对，"
            "不虚构。补检前将 gap.suggested_query.terms 与 used_queries 逐项核对。"
            "换目的、换序、修改大小写、标点、年份或条数都算重复。找原作时优先用方法名，"
            "去掉下游评价条件。若没有新查询或没有剩余轮次和工具，停止补检并说明缺口。"
            "仅在 gap 内填写 suggested_query。" + _QUERY_RULES,
            {
                "question": self.topic.question,
                "searches": progress,
                "used_queries": [" ".join(task.query.terms) for p in plans for task in p.tasks],
                "remaining_tools": max(0, self.topic.max_tools - tool_count),
                "remaining_rounds": max(0, self.topic.max_rounds - len(plans)),
                "evidence": materials,
                **self.research_scope(),
            },
            TopicReview,
        )
        # Persist only the standard graph contracts, including across approval pauses.
        review = Review.model_validate(decision.model_dump())
        review = self.checked_abstract_review(review, evidence)
        if review.gap and review.verdict == "supported":
            review = review.model_copy(update={"verdict": "insufficient"})
        gap = review.gap
        if (
            gap
            and review.verdict == "insufficient"
            and not review.stop_recommendation
            and tool_count < self.topic.max_tools
            and len(plans) < self.topic.max_rounds
            and self.chat.remaining_calls() > self.chat.reserve_for_later("critic")
            and (query := _original_prefix(self.topic.question, gap, plans, results))
        ):
            # Only propose a query. The graph still checks time, budget and
            # approval before a worker uses the original saved source/date scope.
            self.chat.trace.emit(
                "critic",
                "topic_query_refined",
                "原作补检重复或仍包含下游评价条件，改用已检索过的共同主题词",
                details={"proposed": gap.suggested_query.terms, "effective": query.terms},
                once=f"topic-prefix:{len(plans)}",
            )
            gap = gap.model_copy(update={"suggested_query": query})
        # Keep the writer's top-level hint consistent with the approved gap.
        return review.model_copy(
            update={"gap": gap, "suggested_query": gap.suggested_query if gap else None}
        )
