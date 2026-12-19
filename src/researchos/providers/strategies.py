"""Policies shared by the benchmark variants and the production graph."""

from collections.abc import Sequence

from researchos.contracts import Evidence, SearchArgs, Task
from researchos.providers.offline import ResearchAdapter, RuleAdapter, methods_in
from researchos.providers.papers import AgentDecision
from researchos.tools.local import TOKEN


def lexical_query(question: str, limit: int = 5) -> SearchArgs:
    terms = tuple(dict.fromkeys((*methods_in(question), *TOKEN.findall(question.casefold()))))
    return SearchArgs(terms=terms[:12] or (question,), match="any", limit=limit)


def fixed_query(question: str) -> Task:
    return Task(
        id="fixed-search",
        objective="对原始问题做一次本地语料检索",
        acceptance="保留可定位的结果",
        query=lexical_query(question),
    )


def offline_step(
    adapter: ResearchAdapter,
    question: str,
    evidence: Sequence[Evidence],
    queries: Sequence[SearchArgs],
    can_search: bool,
    feedback: tuple[str, ...],
) -> AgentDecision:
    # The same rule agent selects the next action or writes against its working memory.
    review = adapter.review(question, evidence)
    attempted = {query.signature for query in queries}
    if can_search:
        # Consider the same query vocabulary as the multi-role workflow, one action at a time.
        candidates = (task.query for task in RuleAdapter().plan(question))
        initial = next((query for query in candidates if query.signature not in attempted), None)
        if initial and review.verdict not in ("supported", "conflict"):
            return AgentDecision(query=initial)
        gap = review.gap
        if (
            not review.stop_recommendation
            and gap
            and gap.suggested_query.signature not in attempted
        ):
            return AgentDecision(query=gap.suggested_query)
    return AgentDecision(
        draft=adapter.write(question, evidence, review, feedback),
        evidence_sufficient=review.verdict == "supported",
    )
