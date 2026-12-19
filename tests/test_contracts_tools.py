import pytest
from pydantic import ValidationError

from researchos.contracts import Plan, Request, SearchArgs, Task
from researchos.tools.local import LocalCorpus, default_corpus


def task(task_id, depends_on=()):
    return Task(
        id=task_id,
        objective="查询",
        acceptance="片段",
        depends_on=depends_on,
        query=SearchArgs(terms=("题目",)),
    )


@pytest.mark.parametrize(
    ("tasks", "match"),
    [
        ((task("x"), task("x")), "重复"),
        ((task("x", ("z",)),), "未知"),
        ((task("x", ("x",)),), "成环"),
        ((task("x", ("y",)), task("y", ("x",))), "成环"),
    ],
)
def test_plan_rejects_invalid_dag(tasks, match):
    with pytest.raises(ValidationError, match=match):
        Plan(version=1, tasks=tasks)


def test_accepts_valid_dag_and_validates_input():
    assert Plan(version=1, tasks=(task("x", ("y",)), task("y"))).version == 1
    with pytest.raises(ValidationError):
        Request(question=" ")
    with pytest.raises(ValidationError):
        SearchArgs(terms=("test",), limit=0)
    assert Request(question="question", max_rounds=4).max_rounds == 4
    with pytest.raises(ValidationError):
        Request(question="question", max_rounds=7)


def test_search_matches_terms_with_explainable_score():
    corpus = LocalCorpus.load(default_corpus())
    initial = corpus.search(SearchArgs(terms=("方法乙", "初始实验")))
    assert [hit.document.id for hit in initial] == ["D2"]
    matched = corpus.search(SearchArgs(terms=("环境x", "方法乙", "预算4", "任务集t")))
    assert [hit.document.id for hit in matched] == ["D3"]
    assert matched[0].score == 8
    assert "预算4" in matched[0].matched_terms
    assert not corpus.search(SearchArgs(terms=("环境Z", "方法乙", "预算4")))
    assert (
        SearchArgs(terms=("ENVX", "method")).signature
        == SearchArgs(terms=("method", "envx", "method")).signature
    )


def test_duplicate_corpus_ids_are_rejected():
    corpus = LocalCorpus.load(default_corpus())
    with pytest.raises(ValueError, match="重复"):
        LocalCorpus([corpus.documents[0], corpus.documents[0]])
