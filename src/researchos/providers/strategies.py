"""Policies shared by the benchmark variants and the production graph."""

from researchos.contracts import SearchArgs, Task
from researchos.tools.local import TOKEN


def lexical_query(question: str, limit: int = 5) -> SearchArgs:
    terms = tuple(dict.fromkeys(TOKEN.findall(question.casefold())))
    return SearchArgs(terms=terms[:12] or (question,), match="any", limit=limit)


def fixed_query(question: str) -> Task:
    return Task(
        id="fixed-search",
        objective="对原始问题做一次本地语料检索",
        acceptance="保留可定位的结果",
        query=lexical_query(
            question.removeprefix("Answer in English with citations to the supplied passages. ")
        ),
    )
