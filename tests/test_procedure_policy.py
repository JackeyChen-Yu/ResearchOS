"""Procedure policy boundaries on real local graphs with offline contract transports."""

import json
from contextlib import closing

import httpx
import pytest
from test_adaptive_study import read_request, review
from test_library import app_client, intercept
from test_paper_study import ALPHA, BETA, add_alpha, study
from test_pdf_research import model_contract, pdf
from test_phase2_live import output, settings
from test_phase5_api import start, wait_state
from test_procedure_focus import GOAL, NOISE, OP, QUERY, A

from researchos import service
from researchos.api.jobs import Jobs
from researchos.api.views import citation_export
from researchos.contracts import Task
from researchos.graph import researcher
from researchos.persistence.library import Library, LibraryPaper, page_documents
from researchos.persistence.run import RunStore
from researchos.storage import Trace, write_json
from researchos.tools.local import LocalCorpus
from researchos.tools.pdf_index import PROCEDURE_CONTEXT_POLICY
from researchos.tools.procedure import METHOD_HITS, METHOD_MIN_CONTEXT, STANDARD_HITS


def fixture(tmp_path):
    config = settings().model_copy(update={"researchos_data_dir": tmp_path / "data"})
    return config, Library(config.researchos_data_dir)


def test_procedure_query_cache_tracks_the_active_policy_only_when_enabled(tmp_path, monkeypatch):
    corpus = LocalCorpus(tuple(page_documents(A, "Alpha", "a" * 64, [NOISE])))
    task = Task(
        id="q",
        objective=GOAL,
        acceptance="Check",
        library_ids=(A,),
        query=QUERY.model_copy(update={"limit": METHOD_HITS}),
    )

    def key(enabled):
        worker = researcher.Researcher(
            Trace("case", tmp_path / "trace.jsonl"),
            corpus=corpus,
            procedure_focus=enabled,
            procedure_context_tokens=METHOD_MIN_CONTEXT,
        )
        return worker.validate({"job": researcher.Job(task, 1, 1)})["call"].cache_key

    current = key(True)
    baseline = key(False)
    monkeypatch.setattr(researcher, "PROCEDURE_CONTEXT_POLICY", "changed")
    assert key(True) != current and key(False) == baseline


@pytest.mark.parametrize(
    "context, count", [(12_000, STANDARD_HITS), (METHOD_MIN_CONTEXT, METHOD_HITS)]
)
def test_model_supplied_limit_obeys_the_context_gate_in_the_graph(tmp_path, context, count):
    config, library = fixture(tmp_path)
    paper = library.add(LibraryPaper(title="Alpha", arxiv_id=ALPHA + "v1"))
    library.put_pdf(pdf(*[f"{NOISE} {n}" for n in range(11)], OP), paper_id=paper.id)
    request = study(
        ALPHA, sources=(), adaptive=True, procedure_focus=True, max_context_tokens=context
    )
    roles = []
    ordinary = model_contract(roles)

    def offline(http):
        role, body = read_request(http)
        if role == "planner":
            roles.append(role)
            return output(
                {
                    "queries": [
                        {
                            "objective": GOAL,
                            "acceptance": "Check",
                            "papers": [1],
                            "query": {"terms": QUERY.terms, "limit": METHOD_HITS, "match": "any"},
                        }
                    ]
                }
            )
        if role == "critic":
            roles.append(role)
            return output(review(body, {"kind": "write", "reason": "Done"}, verdict="supported"))
        return ordinary(http)

    with httpx.Client(transport=httpx.MockTransport(offline)) as client:
        run = service.execute(request, tmp_path / "runs", settings=config, client=client)
    assert roles == ["planner", "critic", "writer", "verify"]
    events = [json.loads(row) for row in (run.directory / "events.jsonl").read_bytes().splitlines()]
    (start,) = [e for e in events if e["event_type"] == "tool_started"]
    assert start["details"]["validated_args"]["limit"] == count
    assert {
        e["node"]: len(e["details"]["evidence_ids"])
        for e in events
        if e["event_type"] == "pdf_context_selected" and e["node"] in ("writer", "critic")
    } == {"critic": count, "writer": count}
    (search,) = json.loads((run.directory / "retrieval.json").read_bytes())["searches"]
    assert search["limit"] == len(search["returned_ids"]) == count


def test_queued_version_checked_before_lookup_and_old_unscored_queue_can_start(tmp_path):
    config, _ = fixture(tmp_path)
    request = study(ALPHA, sources=(), procedure_focus=True)
    directory = service.reserve_run_directory(tmp_path / "runs")
    write_json(directory / "manifest.json", {"status": "queued"})
    with closing(RunStore(directory / "run.sqlite3")) as store:
        service.initialize_study(directory, store, request, config)
        assert json.loads(store.get("procedure_policy")) == PROCEDURE_CONTEXT_POLICY
        store.put("procedure_policy", "changed")
    with httpx.Client(transport=httpx.MockTransport(lambda _: pytest.fail("network"))) as client:
        with pytest.raises(ValueError, match="选段策略"):
            service.execute(
                request,
                directory.parent,
                settings=config,
                client=client,
                reserved_directory=directory,
            )
        with closing(RunStore(directory / "run.sqlite3")) as store:
            assert not store.events()
            store.put_many({}, clear=("procedure_policy",))
        original = service.resume_run(directory.name, directory.parent, config, client=client)
    assert original.report.status == "insufficient_evidence"
    assert (
        json.loads((directory / "manifest.json").read_bytes())["context_policy"]
        == PROCEDURE_CONTEXT_POLICY
    )


def test_policy_drift_cannot_mix_a_paused_search_but_matching_old_label_can_resume(tmp_path):
    config, library = fixture(tmp_path)
    add_alpha(library)
    request = study(ALPHA, sources=(), procedure_focus=True, max_model_calls=5).model_copy(
        update={"require_approval": True}
    )
    roles = []
    with httpx.Client(
        transport=httpx.MockTransport(model_contract(roles, supplement=True))
    ) as client:
        run = service.execute(request, tmp_path / "runs", settings=config, client=client)
        assert run.report is None and roles == ["planner", "critic"]
        file = run.directory / "manifest.json"
        meta = json.loads(file.read_bytes())
        assert meta["context_policy"] == PROCEDURE_CONTEXT_POLICY

        def approve():
            return service.resume_run(
                run.run_id, run.directory.parent, config, decision="approve", client=client
            )

        with closing(RunStore(run.directory / "run.sqlite3")) as store:
            store.put("procedure_policy", "changed")
        with pytest.raises(ValueError, match="选段策略"):
            approve()
        with closing(RunStore(run.directory / "run.sqlite3")) as store:
            store.put_many({}, clear=("procedure_policy",))
        for altered in (
            {k: v for k, v in meta.items() if k != "context_policy"},
            meta | {"context_policy": "older"},
            meta | {"thread_id": "another"},
        ):
            write_json(file, altered)
            with pytest.raises(ValueError, match="选段策略"):
                approve()
            assert json.loads(file.read_bytes()) == altered
        assert roles == ["planner", "critic"]
        write_json(file, meta)
        result = approve()
    assert result.report.status == "completed"
    assert roles == ["planner", "critic", "critic", "writer", "verify"]
    with closing(RunStore(run.directory / "run.sqlite3")) as store:
        assert json.loads(store.get("procedure_policy")) == PROCEDURE_CONTEXT_POLICY
        assert store.count("local") == 2


def test_old_procedure_report_remains_readable_without_authorizing_a_new_policy(tmp_path):
    config, library = fixture(tmp_path)
    add_alpha(library)
    request = study(ALPHA, BETA, sources=(), max_model_calls=8, procedure_focus=True)
    roles = []
    with httpx.Client(
        transport=httpx.MockTransport(model_contract(roles, assign_facts=True))
    ) as client:
        run = service.execute(request, tmp_path / "runs", settings=config, client=client)
        assert run.report.status == "partial"
        file = run.directory / "manifest.json"
        old = json.loads(file.read_bytes()) | {"context_policy": "pdf-procedure-old"}
        write_json(file, old)
        before = (run.directory / "report.json").read_bytes()
        paper = library.add(LibraryPaper(title="Beta", arxiv_id=BETA + "v1"))
        added = library.put_pdf(pdf("Beta feedback methods"), paper_id=paper.id)
        with pytest.raises(ValueError, match="选段策略"):
            service.continue_study(run.directory, config, client, {paper.id: added.pdf_sha256})
        saved = service.resume_run(run.run_id, run.directory.parent, config, client=client)
    assert saved.report == run.report
    assert citation_export(run.directory, "json", attachment=True)[1]
    assert json.loads(file.read_bytes()) == old
    assert (run.directory / "report.json").read_bytes() == before
    assert roles == ["planner", "critic", "writer", "verify"]


@pytest.mark.allow_hosts(["127.0.0.1"], allow_unix_socket=True)
@pytest.mark.parametrize("action", ["resume", "continue-study"])
def test_desktop_checks_the_policy_before_admission_and_again_at_execution(
    tmp_path, monkeypatch, action
):
    _, library = fixture(tmp_path)
    add_alpha(library)
    paused = action == "resume"
    roles = []
    respond = model_contract(roles, supplement=paused)
    chat = False

    def offline(http):
        if chat:
            return output({"answer": "Local contract", "citations": [1]})
        return respond(http)

    with app_client(tmp_path) as api:
        intercept(monkeypatch, offline)
        url = start(
            api,
            mode="live",
            question="Compare feedback",
            allow_external=True,
            require_approval=paused,
            max_model_calls=8,
            paper_study={"identifiers": [ALPHA, BETA], "sources": [], "procedure_focus": True},
        )
        state = wait_state(api, url, {"awaiting_approval" if paused else "partial"})
        folder = tmp_path / "runs" / state["run_id"]
        file = folder / "manifest.json"
        original = json.loads(file.read_bytes())
        stale = original | {"context_policy": "pdf-procedure-old"}
        before = list(roles)
        if paused:
            data = {"decision": "approve", "allow_external": True}
        else:
            item = library.add(LibraryPaper(title="Beta", arxiv_id=BETA + "v1"))
            paper = library.put_pdf(pdf("Beta feedback methods"), paper_id=item.id)
            data = {"allow_external": True, "choices": {item.id: paper.pdf_sha256}}
        queue = []
        monkeypatch.setattr(Jobs, "_submit", lambda self, d, s, job: queue.append(job))
        headers = {"X-ResearchOS-Submission": "a" * 32}
        route = url + "/" + action
        write_json(file, stale)
        rejected = api.post(route, json=data, headers=headers)
        assert rejected.status_code == 409
        assert "已生成的报告仍可查看" in rejected.text and "原件新建研究" in rejected.text
        assert "X-ResearchOS-Submission-Used" not in rejected.headers
        assert "X-ResearchOS-Connection-Stale" not in rejected.headers
        assert not queue and roles == before
        assert api.get(url).json()["usage"]["model_calls"] == len(before)
        if not paused:
            assert api.get(url + "/report").headers["X-ResearchOS-Report-Access"] == "interactive"
            chat = True
            response = api.post(
                url + "/conversation",
                json={"question": "First reference?", "revision": "0", "allow_external": True},
            )
            assert response.status_code == 200
            chat = False
        write_json(file, original)
        assert api.post(route, json=data, headers=headers).status_code == 202
        write_json(file, stale)
        with pytest.raises(service.ProcedurePolicyError):
            queue.pop()()
        assert not queue and roles == before


@pytest.mark.allow_hosts(["127.0.0.1"], allow_unix_socket=True)
def test_no_scores_to_mix_on_first_pdf_of_an_older_acquisition(tmp_path, monkeypatch):
    _, library = fixture(tmp_path)
    roles = []
    with app_client(tmp_path) as api:
        intercept(monkeypatch, model_contract(roles))
        url = start(
            api,
            mode="live",
            question="Find feedback",
            allow_external=True,
            paper_study={"identifiers": [ALPHA], "sources": [], "procedure_focus": True},
        )
        state = wait_state(api, url, {"insufficient_evidence"})
        folder = tmp_path / "runs" / state["run_id"]
        file = folder / "manifest.json"
        old = "pdf-procedure-old"
        write_json(file, json.loads(file.read_bytes()) | {"context_policy": old})
        with closing(RunStore(folder / "run.sqlite3")) as store:
            store.put("procedure_policy", old)
        assert api.get(url + "/report").headers["X-ResearchOS-Report-Access"] == "continue-only"
        alpha = add_alpha(library)
        assert not roles
        response = api.post(
            url + "/continue-study",
            json={"allow_external": True, "choices": {alpha.id: alpha.pdf_sha256}},
        )
        assert response.status_code == 202, response.text
        wait_state(api, url, {"completed"})
        assert roles == ["planner", "critic", "writer", "verify"]
        assert json.loads(file.read_bytes())["context_policy"] == PROCEDURE_CONTEXT_POLICY


def test_first_attachment_can_resume_between_version_pin_and_graph_start(tmp_path, monkeypatch):
    config, library = fixture(tmp_path)
    request = study(ALPHA, sources=(), procedure_focus=True)
    roles = []
    with httpx.Client(transport=httpx.MockTransport(model_contract(roles))) as client:
        run = service.execute(request, tmp_path / "runs", settings=config, client=client)
        file = run.directory / "manifest.json"
        old = "pdf-procedure-old"
        write_json(file, json.loads(file.read_bytes()) | {"context_policy": old})
        with closing(RunStore(run.directory / "run.sqlite3")) as store:
            store.put("procedure_policy", old)
        alpha = add_alpha(library)

        def interrupt(*args, **kwargs):
            raise RuntimeError("before graph")

        with monkeypatch.context() as patch:
            patch.setattr(service, "drive", interrupt)
            with pytest.raises(RuntimeError, match="before graph"):
                service.continue_study(run.directory, config, client, {alpha.id: alpha.pdf_sha256})
        assert not roles
        resumed = service.resume_run(run.run_id, run.directory.parent, config, client=client)
    assert resumed.report.status == "completed"
    assert roles == ["planner", "critic", "writer", "verify"]
    assert json.loads(file.read_bytes())["context_policy"] == PROCEDURE_CONTEXT_POLICY
