import json
import signal
import sqlite3
import subprocess
import sys
from contextlib import closing
from pathlib import Path

import pytest

from researchos.config import Settings
from researchos.contracts import Request
from researchos.graph.researcher import Researcher
from researchos.persistence.run import RunStore, exclusive_run
from researchos.service import cancel_run, resume_run, run_offline
from researchos.tools.local import LocalCorpus, default_corpus

QUESTION = "甲和乙哪个更好？请检查实验条件是否一致。"
CRASH_CODE = 137 if sys.platform == "win32" else -signal.SIGKILL

CRASH_LOCAL = r"""
import os, signal, sys
from pathlib import Path
from researchos.contracts import Request
from researchos.service import run_offline
from researchos.storage import Trace
from researchos.tools.local import LocalCorpus, default_corpus
root = Path(sys.argv[1])
original = Trace.emit
search = LocalCorpus.search
def tracked(self, query):
    with (root / "calls.log").open("a") as stream:
        stream.write(" ".join(query.terms) + "\n")
    return search(self, query)
def kill(self, node, event_type, summary, **kwargs):
    original(self, node, event_type, summary, **kwargs)
    if event_type == "tool_finished" and kwargs["task_id"] == "initial-1":
        if sys.platform == "win32":
            os._exit(137)
        os.kill(os.getpid(), signal.SIGKILL)
LocalCorpus.search = tracked
Trace.emit = kill
run_offline(Request(question=sys.argv[2], max_concurrency=1),
            LocalCorpus.load(default_corpus()), root / "runs")
"""

RESUME_LOCAL = r"""
import sys
from pathlib import Path
from researchos.config import Settings
from researchos.service import resume_run
from researchos.tools.local import LocalCorpus
root = Path(sys.argv[1])
search = LocalCorpus.search
def tracked(self, query):
    with (root / "calls.log").open("a") as stream:
        stream.write(" ".join(query.terms) + "\n")
    return search(self, query)
LocalCorpus.search = tracked
result = resume_run(sys.argv[2], root / "runs", Settings(_env_file=None))
assert result.report and result.report.status == "completed"
"""

CRASH_EXTERNAL = r"""
import os, signal, sys
from pathlib import Path
import httpx
from researchos.config import Settings
from researchos.contracts import Request
from researchos.service import run_online
root = Path(sys.argv[1])
def handler(request):
    with (root / "outbound.log").open("a") as stream:
        stream.write(request.url.host + "\n")
    if sys.platform == "win32":
        os._exit(137)
    os.kill(os.getpid(), signal.SIGKILL)
with httpx.Client(transport=httpx.MockTransport(handler)) as client:
    run_online(Request(question="controlled experiment", mode="papers"),
               Settings(_env_file=None), root / "runs", client, paper_source="search_openalex")
"""

RESUME_EXTERNAL = r"""
import sys
from pathlib import Path
import httpx
from researchos.config import Settings
from researchos.service import resume_run
root = Path(sys.argv[1])
def handler(request):
    with (root / "outbound.log").open("a") as stream:
        stream.write(request.url.host + "\n")
    raise AssertionError("unknown operation replayed")
with httpx.Client(transport=httpx.MockTransport(handler)) as client:
    result = resume_run(sys.argv[2], root / "runs", Settings(_env_file=None), client=client)
assert result.report and result.report.status == "insufficient_evidence"
"""


def child(program, tmp_path, value=""):
    return subprocess.run(
        [sys.executable, "-c", program, str(tmp_path), value],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=18,
        check=False,
    )


def event_rows(directory):
    return [json.loads(line) for line in (directory / "events.jsonl").read_text().splitlines()]


def initial_thread(directory: Path):
    with sqlite3.connect(directory / "run.sqlite3") as db:
        return json.loads(db.execute("SELECT value FROM state WHERE key='thread_id'").fetchone()[0])


def test_s09_sigkill_after_tool_commit_and_resume_in_a_new_process(tmp_path):
    killed = child(CRASH_LOCAL, tmp_path, QUESTION)
    assert killed.returncode == CRASH_CODE, killed.stderr
    (directory,) = (tmp_path / "runs").iterdir()
    thread = initial_thread(directory)
    assert (tmp_path / "calls.log").read_text().splitlines() == ["方法甲 初始实验"]
    resumed = child(RESUME_LOCAL, tmp_path, directory.name)
    assert resumed.returncode == 0, resumed.stderr
    assert (tmp_path / "calls.log").read_text().splitlines() == [
        "方法甲 初始实验",
        "方法乙 初始实验",
        "方法乙 环境X 预算4 任务集T 任务数20",
    ]
    result = json.loads((directory / "manifest.json").read_text())
    assert result["thread_id"] == thread
    report = json.loads((directory / "report.json").read_text())
    assert len(report["references"]) == 3
    assert len({item["evidence"]["evidence_id"] for item in report["references"]}) == 3
    events = event_rows(directory)
    assert [event["event_id"] for event in events] == list(range(1, len(events) + 1))
    assert sum(event["event_type"] == "tool_finished" for event in events) == 3


def test_s09_uncertain_external_request_is_not_repeated_after_sigkill(tmp_path):
    killed = child(CRASH_EXTERNAL, tmp_path)
    assert killed.returncode == CRASH_CODE, killed.stderr
    (directory,) = (tmp_path / "runs").iterdir()
    resumed = child(RESUME_EXTERNAL, tmp_path, directory.name)
    assert resumed.returncode == 0, resumed.stderr
    assert (tmp_path / "outbound.log").read_text().splitlines() == ["api.openalex.org"]
    usage = json.loads((directory / "usage.json").read_text())
    assert usage["unknown_operations"] == usage["external_tool_calls"] == 1
    assert usage["cost"] is None


def test_resume_a_legacy_worker_waiting_at_observe(tmp_path, monkeypatch):
    compile_worker = Researcher.compile

    def pause_before_observe(worker, **_):
        graph = compile_worker(worker, legacy_observe=True)
        graph.interrupt_before_nodes = ["observe"]
        return graph

    with monkeypatch.context() as patch:
        patch.setattr(Researcher, "compile", pause_before_observe)
        with pytest.raises(RuntimeError, match="运行暂停"):
            run_offline(Request(question=QUESTION), LocalCorpus.load(default_corpus()), tmp_path)
    (directory,) = tmp_path.iterdir()
    with closing(RunStore(directory / "run.sqlite3")) as store:
        assert store.count("local") == 2
        store.put_many({}, clear=("worker_graph_version",))

    resumed = resume_run(directory.name, tmp_path, Settings(_env_file=None))
    assert resumed.report and resumed.report.status == "completed"
    usage = json.loads((directory / "usage.json").read_text(encoding="utf-8"))
    assert usage["local_tool_calls"] == 3
    finished = [event for event in event_rows(directory) if event["event_type"] == "tool_finished"]
    assert len({event["task_id"] for event in finished}) == len(finished) == 3


def test_s12_deny_approval_keeps_prior_evidence_and_replay_is_idempotent(tmp_path):
    request = Request(question=QUESTION, require_approval=True)
    run = run_offline(request, LocalCorpus.load(default_corpus()), tmp_path)
    assert run.report is None
    assert (
        json.loads((run.directory / "manifest.json").read_text())["status"] == "awaiting_approval"
    )
    with pytest.raises(ValueError, match="等待审批"):
        resume_run(run.run_id, tmp_path, Settings(_env_file=None))
    denied = resume_run(run.run_id, tmp_path, Settings(_env_file=None), decision="deny")
    assert denied.report and denied.report.stop_reason == "approval_denied"
    assert len(denied.report.references) == 2
    before = event_rows(run.directory)
    replay = resume_run(run.run_id, tmp_path, Settings(_env_file=None), decision="deny")
    assert replay.report == denied.report
    assert event_rows(run.directory) == before
    assert sum(event["event_type"] == "approval_requested" for event in before) == 1
    assert sum(event["event_type"] == "tool_finished" for event in before) == 2
    with pytest.raises(ValueError, match="不能改写"):
        resume_run(run.run_id, tmp_path, Settings(_env_file=None), decision="approve")


@pytest.mark.parametrize("cancel", [False, True])
def test_approval_resume_or_cooperative_cancel(tmp_path, cancel):
    run = run_offline(
        Request(question=QUESTION, require_approval=True),
        LocalCorpus.load(default_corpus()),
        tmp_path,
    )
    if cancel:
        assert cancel_run(tmp_path, run.run_id)["status"] == "cancellation_requested"
    done = resume_run(
        run.run_id,
        tmp_path,
        Settings(_env_file=None),
        decision=None if cancel else "approve",
    )
    assert done.report and done.report.stop_reason == (
        "cancelled" if cancel else "evidence_sufficient"
    )
    usage = json.loads((done.directory / "usage.json").read_text())
    assert usage["local_tool_calls"] == (2 if cancel else 3)
    assert usage["approval_wait_seconds"] >= 0


def test_duplicate_executor_is_rejected_and_atomic_token_budget(tmp_path):
    with exclusive_run(tmp_path):
        with pytest.raises(ValueError, match="另一个进程"):
            with exclusive_run(tmp_path):
                pass
    store = RunStore(tmp_path / "run.sqlite3")
    try:
        assert store.reserve("a", "model", 2, tokens=80, token_limit=100).status == "reserved"
        assert store.reserve("b", "model", 2, tokens=30, token_limit=100).status == "token_budget"
        store.finish("a", "{}", input_tokens=30, output_tokens=10)
        assert store.reserve("b", "model", 2, tokens=30, token_limit=100).status == "reserved"
        assert store.reserve("c", "model", 2, tokens=1, token_limit=100).status == "budget"
    finally:
        store.close()
