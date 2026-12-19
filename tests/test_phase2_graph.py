import json
from threading import Barrier, Lock

import pytest

from researchos.contracts import Request, SearchArgs, Task
from researchos.graph.researcher import Outcome
from researchos.graph.workflow import merge_outcomes
from researchos.providers.offline import RuleAdapter
from researchos.service import run_offline
from researchos.tools.local import LocalCorpus, default_corpus


def make_task(task_id, terms, dependencies=()):
    return Task(
        id=task_id,
        objective=task_id,
        acceptance="获取实验记录",
        depends_on=dependencies,
        query=SearchArgs(terms=terms),
    )


class DependencyPlan(RuleAdapter):
    def plan(self, question):
        return (
            make_task("independent-a", ("方法甲", "初始实验")),
            make_task("independent-b", ("方法乙", "初始实验")),
            make_task("dependent", ("方法乙", "环境X"), ("independent-a", "independent-b")),
        )


def test_s01_send_runs_independent_workers_and_waits_for_dependencies(tmp_path):
    barrier = Barrier(2, timeout=4)
    guard = Lock()
    completed = set()

    class ObservedCorpus(LocalCorpus):
        def search(self, query):
            if "初始实验" in query.terms:
                barrier.wait()
                result = super().search(query)
                with guard:
                    completed.add(query.terms[0])
                return result
            with guard:
                assert completed == {"方法甲", "方法乙"}
            return super().search(query)

    corpus = ObservedCorpus(list(LocalCorpus.load(default_corpus()).documents))
    run = run_offline(
        Request(question="方法甲和方法乙如何比较？"), corpus, tmp_path, DependencyPlan()
    )
    rows = [json.loads(line) for line in (run.directory / "events.jsonl").read_text().splitlines()]
    starts = [row for row in rows if row["event_type"] == "worker_started"]
    finishes = [
        row
        for row in rows
        if row["event_type"] == "worker_finished" and row["task_id"] != "dependent"
    ]
    assert {row["task_id"] for row in starts[:2]} == {"independent-a", "independent-b"}
    assert starts[-1]["task_id"] == "dependent"
    assert all(row["event_id"] < starts[-1]["event_id"] for row in finishes)
    assert [
        row["details"]["task_ids"] for row in rows if row["event_type"] == "wave_dispatched"
    ] == [
        ["independent-a", "independent-b"],
        ["dependent"],
    ]
    assert run.report.status == "completed"


def test_s01_skips_downstream_if_dependency_returns_no_evidence(tmp_path):
    documents = LocalCorpus.load(default_corpus()).documents
    run = run_offline(
        Request(question="方法甲和方法乙怎样比较？", max_rounds=1),
        LocalCorpus([documents[0], documents[2]]),
        tmp_path,
        DependencyPlan(),
    )
    results = json.loads((run.directory / "task_results.json").read_text())
    assert results["independent-a"]["status"] == "completed"
    assert results["independent-b"]["status"] == "empty"
    assert results["dependent"]["reason"] == "dependency_incomplete"


def test_outcome_reducer_preserves_and_sorts_outputs_and_rejects_conflicts():
    first, second = Outcome("a"), Outcome("b")
    assert tuple(merge_outcomes({"b": second}, {"a": first})) == ("a", "b")
    assert merge_outcomes({"a": first}, {"a": first}) == {"a": first}
    with pytest.raises(ValueError, match="结果冲突"):
        merge_outcomes({"a": first}, {"a": Outcome("a", error="changed")})
