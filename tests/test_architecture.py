"""Guard the boundaries that cannot be expressed by the individual node types."""

import json
import subprocess
import sys
from pathlib import Path

import pytest

from researchos.contracts import PaperAction, PaperSearchArgs, SearchArgs, Task
from researchos.evidence.ledger import Ledger
from researchos.graph.researcher import Job, Researcher
from researchos.graph.workflow import Workflow, compile_workflow, dispatch
from researchos.providers.offline import RuleAdapter
from researchos.storage import Trace
from researchos.tools.local import LocalCorpus

ROOT = Path(__file__).resolve().parents[1]


def test_compiled_graph_has_no_shortcuts_around_validation_or_merge(tmp_path):
    trace = Trace("graph", tmp_path / "events.jsonl")
    graph = compile_workflow(Workflow(LocalCorpus([]), RuleAdapter(), Ledger(), trace))
    edges = graph.get_graph(xray=True).edges

    def predecessors(node):
        return {edge.source for edge in edges if edge.target == node}

    assert predecessors("researcher:execute") == {"researcher:validate"}
    assert predecessors("researcher:submit") == {"researcher:execute"}
    assert predecessors("merge") == {"researcher:submit"}
    assert {edge.target for edge in edges if edge.source == "writer"} == {"verify"}
    # Critic can publish excerpts directly after an unconfirmed model operation.
    assert predecessors("publish") == {"verify", "critic"}
    assert predecessors("__end__") == {"publish"}


def test_worker_receives_just_the_job_and_cannot_expand_its_permissions(tmp_path):
    task = Task(
        id="a",
        objective="query",
        acceptance="abstract",
        allowed_tools=("search_arxiv",),
        query=SearchArgs(terms=("example",)),
    )
    job = Job(task, max_attempts=1, budget_limit=1)
    (send,) = dispatch({"jobs": (job,), "results": {}, "evidence_ids": ("unrelated",)})
    assert send.node == "researcher" and send.arg == {"job": job}

    class WrongProvider:
        def choose(self, task, dependencies):
            return PaperAction(tool="search_openalex", args=PaperSearchArgs(query="example"))

    events = tmp_path / "events.jsonl"
    worker = Researcher(Trace("job", events), policy=WrongProvider())
    result = worker.compile().invoke(send.arg)
    assert result["outcomes"]["a"].error == "tool_not_allowed"
    assert "tool_started" not in events.read_text(encoding="utf-8")


@pytest.mark.parametrize(
    ("module", "statement", "blocked"),
    [
        ("api/views", "from researchos.evaluation.dataset import Label", True),
        ("graph/workflow", "from ..evaluation import scoring", True),
        ("providers/papers", "import researchos.evaluation as grader", True),
        ("evaluation/quality", "from researchos.evaluation.dataset import Label", False),
        ("cli", "from researchos.evaluation.cli import run", False),
    ],
)
def test_grading_dependency_lint(module, statement, blocked):
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "ruff",
            "check",
            "--ignore",
            "F401",
            "--output-format=json",
            "--stdin-filename",
            f"src/researchos/{module}.py",
            "-",
        ],
        cwd=ROOT,
        input=statement + "\n",
        text=True,
        capture_output=True,
    )
    assert result.returncode == int(blocked), result.stderr
    assert [item["code"] for item in json.loads(result.stdout)] == (["TID251"] if blocked else [])
