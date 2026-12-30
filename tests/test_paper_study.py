"""A specified-paper run uses one ledger from metadata lookup to PDF citations."""

import json
import sqlite3
from contextlib import closing

import httpx
import pytest
from test_library import app_client, intercept
from test_pdf_research import model_contract, pdf
from test_phase2_live import settings
from test_phase5_api import wait_state

from researchos.contracts import PaperStudy, Report, Request
from researchos.evidence.report import cited_claims_digest
from researchos.persistence.library import Library, LibraryPaper
from researchos.persistence.run import RunStore
from researchos.persistence.sqlite_paths import sqlite_path
from researchos.service import execute, initialize_study, reserve_run_directory, resume_run

pytestmark = pytest.mark.allow_hosts(["127.0.0.1"], allow_unix_socket=True)
ALPHA = "2401.00001"
BETA = "2401.00002"


def atom(identifier, title):
    return (
        '<feed xmlns="http://www.w3.org/2005/Atom"><entry>'
        f"<id>https://arxiv.org/abs/{identifier}</id><title>{title}</title>"
        "</entry></feed>"
    )


def add_alpha(library):
    paper = library.add(LibraryPaper(title="Alpha", arxiv_id=ALPHA + "v1"))
    return library.put_pdf(pdf("Alpha feedback methods"), paper_id=paper.id)


def study(*ids, **options):
    return Request(
        mode="live",
        question="Compare feedback methods",
        max_model_calls=options.pop("max_model_calls", 4),
        max_tools=options.pop("max_tools", 5),
        paper_study=PaperStudy(identifiers=ids, **options),
    )


def test_exact_arxiv_aliases_and_version_conflict():
    assert PaperStudy(
        identifiers=(ALPHA, f"10.48550/arxiv.{ALPHA}", f"https://arxiv.org/pdf/{ALPHA}v2.pdf")
    ).identifiers == ("arxiv:" + ALPHA + "v2",)
    with pytest.raises(ValueError, match="不同版本"):
        PaperStudy(identifiers=(ALPHA + "v1", ALPHA + "v2"))


@pytest.mark.parametrize("bookmark", [False, True])
def test_api_reuses_one_pdf_and_downloads_only_the_missing_original(
    tmp_path, monkeypatch, bookmark
):
    library = Library(tmp_path / "data")
    alpha = add_alpha(library)
    if bookmark:
        library.add(
            LibraryPaper(
                title="Beta", arxiv_id=BETA + "v1", canonical_url=f"https://arxiv.org/abs/{BETA}v1"
            )
        )
    roles = []
    model = model_contract(roles, assign_facts=True)
    external = []

    def handler(http):
        if http.url.host == "api.deepseek.com":
            return model(http)
        assert b"Compare feedback methods" not in str(http.url).encode()
        external.append(http.url.path)
        if http.url.host == "export.arxiv.org":
            assert http.url.params["id_list"] == BETA + "v2"
            return httpx.Response(200, text=atom(BETA + "v2", "Beta"))
        if http.url.path == f"/pdf/{BETA}v2":
            return httpx.Response(302, headers={"Location": f"/pdf/{BETA}v2.pdf"})
        assert http.url.path == f"/pdf/{BETA}v2.pdf"
        return httpx.Response(200, content=pdf("", "Beta feedback methods"))

    with app_client(tmp_path) as api:
        intercept(monkeypatch, handler)
        body = study(ALPHA, BETA + "v2", allow_download=True, max_tools=4).model_dump(mode="json")
        request = {
            key: body[key]
            for key in ("mode", "question", "max_tools", "max_model_calls", "paper_study")
        }
        assert api.post("/api/runs", json=request).status_code == 400
        response = api.post("/api/runs", json={**request, "allow_external": True})
        assert response.status_code == 202, response.text
        path = "/api/runs/" + response.json()["run_id"]
        info = wait_state(api, path, {"completed", "partial", "insufficient_evidence", "failed"})
        report = api.get(path + "/report").json()
        assert info["library_count"] == 2
        assert info["remaining"]["tools"] == 0 and info["usage"]["external_tool_calls"] == 3
        assert info["usage"]["local_tool_calls"] == 1 and info["usage"]["model_calls"] == 4
        assert [p["status"] for p in report["study_papers"]] == ["local", "downloaded"]
        assert report["study_papers"][0]["library_id"] == alpha.id
        assert report["study_papers"][1]["version"] == "v2"
        beta = library.get(report["study_papers"][1]["library_id"])
        assert beta.arxiv_id == BETA + "v2"
        assert beta.canonical_url == f"https://arxiv.org/abs/{BETA}v2"
        assert {row["evidence"]["locator"]["page"] for row in report["references"]} == {1, 2}
        for row in report["references"]:
            source = row["source"]
            original = api.get(
                f"/api/library/{source['library_id']}/pdf?sha256={source['content_hash']}"
            )
            assert original.status_code == 200
        assert report["comparison"]["papers"][1]["title"] == "Beta"
    assert external == ["/api/query", f"/pdf/{BETA}v2", f"/pdf/{BETA}v2.pdf"]
    assert roles == ["planner", "critic", "writer", "verify"]


def test_partial_result_keeps_local_citations_when_lookup_returns_another_paper(tmp_path):
    config = settings().model_copy(update={"researchos_data_dir": tmp_path / "data"})
    add_alpha(Library(config.researchos_data_dir))
    roles = []
    model = model_contract(roles)

    def handler(http):
        if http.url.host == "export.arxiv.org":
            return httpx.Response(200, text=atom("2401.00999v1", "Different Work"))
        return model(http)

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        run = execute(
            study(ALPHA, BETA, allow_download=True),
            tmp_path / "runs",
            settings=config,
            client=client,
        )
    report = run.report
    assert report is not None and report.status == "partial"
    assert [p.status for p in report.study_papers] == ["local", "missing"]
    assert report.references and {ref.source.title for ref in report.references} == {"Alpha"}
    assert BETA in (run.directory / "report.md").read_text()


def test_resume_spends_no_second_request_for_an_unconfirmed_lookup(tmp_path):
    config = settings().model_copy(update={"researchos_data_dir": tmp_path / "data"})
    directory = reserve_run_directory(tmp_path / "runs")
    with closing(RunStore(directory / "run.sqlite3")) as store:
        initialize_study(directory, store, study(BETA, allow_download=True), config)
        assert store.reserve("paper-study:0:lookup", "tool", 4).status == "reserved"

    def handler(http):
        pytest.fail(f"Unexpected request to {http.url.host}")

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        run = resume_run(directory.name, directory.parent, config, client=client)
    assert run.report is not None and run.report.status == "insufficient_evidence"
    assert "未确认" in (run.report.study_papers[0].reason or "")
    usage = json.loads((directory / "usage.json").read_bytes())
    assert (usage["external_tool_calls"], usage["unknown_operations"], usage["model_calls"]) == (
        1,
        1,
        0,
    )


def test_download_redirect_cannot_spend_the_reserved_reading_slot(tmp_path):
    config = settings().model_copy(update={"researchos_data_dir": tmp_path / "data"})
    paths = []

    def handler(http):
        paths.append(http.url.path)
        if http.url.host == "export.arxiv.org":
            return httpx.Response(200, text=atom(BETA + "v2", "Beta"))
        assert http.url.path == f"/pdf/{BETA}v2"
        return httpx.Response(302, headers={"Location": "/pdf/extra-hop"})

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        run = execute(
            study(BETA, allow_download=True, max_tools=3),
            tmp_path / "runs",
            settings=config,
            client=client,
        )
    assert run.report is not None and run.report.status == "insufficient_evidence"
    assert "预算" in (run.report.study_papers[0].reason or "")
    assert paths == ["/api/query", f"/pdf/{BETA}v2"]


def test_cli_study_from_empty_library_merges_doi_and_arxiv_records(tmp_path, monkeypatch, capsys):
    from researchos.cli import main

    config = settings().model_copy(update={"researchos_data_dir": tmp_path / "data"})
    monkeypatch.setattr("researchos.cli.load_settings", lambda: config)
    roles = []
    model = model_contract(roles, assign_facts=True)
    calls = []
    doi = "10.9999/alpha"

    def handler(http):
        if http.url.host == "api.deepseek.com":
            return model(http)
        calls.append(http.url.path)
        if http.url.host == "export.arxiv.org":
            assert http.url.params["id_list"] == BETA
            return httpx.Response(200, text=atom(BETA + "v1", "Beta"))
        if http.url.host == "api.openalex.org":
            identifier = http.url.params["filter"]
            name, arxiv = ("Alpha", ALPHA) if identifier == f"doi:{doi}" else ("Beta", BETA)
            return httpx.Response(
                200,
                json={
                    "results": [
                        {
                            "id": "https://openalex.org/W123",
                            "doi": f"https://doi.org/{identifier.removeprefix('doi:')}",
                            "display_name": name,
                            "primary_location": {
                                "landing_page_url": f"https://arxiv.org/abs/{arxiv}v1"
                            },
                        }
                    ]
                },
            )
        assert http.url.host == "arxiv.org"
        return httpx.Response(
            200, content=pdf("Alpha feedback" if ALPHA in http.url.path else "Beta feedback")
        )

    original = httpx.Client

    class OfflineClient(original):
        def __init__(self, **kwargs):
            super().__init__(transport=httpx.MockTransport(handler), **kwargs)

    monkeypatch.setattr(httpx, "Client", OfflineClient)
    args = [
        "run",
        "--mode",
        "live",
        "--question",
        "Compare feedback",
        "--paper",
        doi,
        "--paper",
        BETA,
        "--paper",
        "10.9999/beta",
        "--max-models",
        "4",
        "--max-tools",
        "8",
        "--allow-open-pdf",
        "--runs-dir",
        str(tmp_path / "runs"),
    ]
    assert main([*args, "--dry-run"]) == 0
    preview = json.loads(capsys.readouterr().out)
    assert preview["max_external_requests"] == 7
    assert calls == roles == []
    assert main(args) == 0
    result = json.loads(capsys.readouterr().out)
    directory = tmp_path / "runs" / result["run_id"]
    report = json.loads((directory / "report.json").read_bytes())
    assert [p["status"] for p in report["study_papers"]] == [
        "downloaded",
        "downloaded",
        "duplicate",
    ]
    assert len(report["comparison"]["papers"]) == 2
    assert calls == ["/works", f"/pdf/{ALPHA}v1", "/api/query", f"/pdf/{BETA}v1", "/works"]
    assert roles == ["planner", "critic", "writer", "verify"]
    events = [json.loads(row) for row in (directory / "events.jsonl").read_text().splitlines()]
    scopes = {
        row["task_id"]: row["details"]["library_ids"]
        for row in events
        if row["event_type"] == "worker_started"
    }
    assert len(scopes) == 2 and all(len(ids) == 1 for ids in scopes.values())
    assert len({ids[0] for ids in scopes.values()}) == 2
    for row in events:
        if row["event_type"] == "tool_finished":
            (library_id,) = scopes[row["task_id"]]
            assert row["details"]["hits"]
            assert all(
                h["fixture_id"].startswith(f"pdf-{library_id}-") for h in row["details"]["hits"]
            )


def test_continue_in_same_run_reads_only_new_paper_and_reuses_old_evidence(tmp_path, monkeypatch):
    library = Library(tmp_path / "data")
    alpha = add_alpha(library)
    roles = []
    model = model_contract(roles, assign_facts=True)
    external = []

    def handler(http):
        if http.url.host == "api.deepseek.com":
            return model(http)
        external.append(http.url.params["id_list"])
        return httpx.Response(200, text=atom("2401.00999v1", "Wrong Work"))

    with app_client(tmp_path) as api:
        intercept(monkeypatch, handler)
        response = api.post(
            "/api/runs",
            json={
                "mode": "live",
                "question": "Compare feedback methods",
                "allow_external": True,
                "max_model_calls": 8,
                "max_tools": 7,
                "paper_study": {"identifiers": [ALPHA, BETA + "v2"], "allow_download": True},
            },
        )
        assert response.status_code == 202, response.text
        identifier = response.json()["run_id"]
        path = "/api/runs/" + identifier
        wait_state(api, path, {"partial"})
        original = api.get(path + "/report")
        before = original.json()
        assert before["references"][0]["source"]["library_id"] == alpha.id
        beta = library.add(LibraryPaper(title="Beta", arxiv_id=BETA + "v1"))
        beta = library.put_pdf(pdf("", "Beta feedback methods"), paper_id=beta.id)
        candidate = api.get(path + "/study-sources").json()[0]
        assert candidate["version"] == "v1" and candidate["version_matches"] is False
        response = api.post(
            path + "/continue-study",
            json={
                "allow_external": True,
                "choices": {beta.id: beta.pdf_sha256},
            },
        )
        assert response.status_code == 202 and response.json()["run_id"] == identifier
        after = wait_state(api, path, {"completed", "failed"})
        assert after["status"] == "completed", after
        current = api.get(path + "/report")
        report = current.json()
        previous = api.get(path + "/previous-study-report")
        assert previous.status_code == 200 and previous.json() == before
        assert report["question"] == before["question"]
        assert {row["evidence"]["evidence_id"] for row in before["references"]} <= {
            row["evidence"]["evidence_id"] for row in report["references"]
        }
        assert [p["title"] for p in report["comparison"]["papers"]] == ["Alpha", "Beta"]
        assert report["study_papers"][1]["version"] == "v1"
        assert report["study_papers"][1]["reason"] == "已确认使用论文库中的版本"
        assert after["usage"]["external_tool_calls"] == 1
        assert after["usage"]["local_tool_calls"] == 2
        assert after["usage"]["model_calls"] == 7
        directory = tmp_path / "runs" / identifier
        with closing(RunStore(directory / "run.sqlite3")) as store:
            recorded = [
                event["details"]["cited_claims_sha256"]
                for event in map(json.loads, store.events())
                if event["event_type"] == "citations_checked"
            ]
            latest = next(
                event
                for event in map(json.loads, reversed(store.events()))
                if event["event_type"] == "tool_finished"
            )
        assert len(latest["details"]["hits"]) == 1
        assert latest["details"]["hits"][0]["fixture_id"] == f"pdf-{beta.id}-2"
        assert recorded == [cited_claims_digest(Report.model_validate(d)) for d in (before, report)]
        coverage = path + "/evidence-coverage?report_sha256="
        header = "x-researchos-report-digest"
        assert api.get(coverage + original.headers[header]).status_code == 409
        response = api.get(coverage + current.headers[header])
        assert response.status_code == 200, response.text
        assert {
            paper["paper_id"]: [hit["rounds"] for hit in paper["hits"]]
            for paper in response.json()["papers"]
        } == {alpha.id: [[1]], beta.id: [[2]]}
        # Older continuations could reuse the original verification event key.
        # Keep the reduced audit trail readable, never authorize the new text with it.
        log = directory / "events.jsonl"
        events = [json.loads(row) for row in log.read_bytes().splitlines()]
        last = next(e for e in reversed(events) if e["event_type"] == "citations_checked")
        events.remove(last)
        log.write_text("".join(json.dumps(e) + "\n" for e in events), "utf8")
        with closing(sqlite3.connect(sqlite_path(directory / "run.sqlite3"))) as db, db:
            db.execute("DELETE FROM events WHERE id=?", (last["event_id"],))
        legacy = api.get(path + "/report")
        assert legacy.json() == report
        assert legacy.headers["x-researchos-report-access"] == "read-only"
        assert legacy.headers["x-researchos-citations"] == "unverified-standalone"
        assert header not in legacy.headers
        assert api.get(coverage + current.headers[header]).status_code == 409
        assert (
            api.post(
                path + "/conversation",
                json={"revision": "0", "question": "What changed?", "allow_external": True},
            ).status_code
            == 409
        )
    assert roles == ["planner", "critic", "writer", "verify", "critic", "writer", "verify"]
    assert external == [BETA + "v2"]


def test_continue_with_first_available_pdf_after_empty_report(tmp_path):
    from researchos.service import continue_study

    config = settings().model_copy(update={"researchos_data_dir": tmp_path / "data"})
    roles = []
    model = model_contract(roles)

    def request_model_only(http):
        assert http.url.host == "api.deepseek.com"
        return model(http)

    with httpx.Client(transport=httpx.MockTransport(request_model_only)) as client:
        initial = execute(
            study(ALPHA, sources=()), tmp_path / "runs", settings=config, client=client
        )
        assert initial.report.status == "insufficient_evidence" and not roles
        add_alpha(Library(config.researchos_data_dir))
        completed = continue_study(initial.directory, config, client, {})
    assert completed.run_id == initial.run_id and completed.report.references
    assert completed.report.status == "completed"
    assert roles == ["planner", "critic", "writer", "verify"]


def test_recover_continuation_after_stage_is_saved_before_graph_is_advanced(tmp_path, monkeypatch):
    from researchos.api.views import run_view
    from researchos.service import continue_study

    config = settings().model_copy(update={"researchos_data_dir": tmp_path / "data"})
    library = Library(config.researchos_data_dir)
    add_alpha(library)
    roles = []
    model = model_contract(roles, assign_facts=True)

    with httpx.Client(transport=httpx.MockTransport(model)) as client:
        initial = execute(
            study(ALPHA, BETA, sources=(), max_model_calls=8),
            tmp_path / "runs",
            settings=config,
            client=client,
        )
        assert initial.report.status == "partial"
        beta = library.add(LibraryPaper(title="Beta", arxiv_id=BETA + "v2"))
        library.put_pdf(pdf("Beta feedback methods"), paper_id=beta.id)

        def interrupted(*args, **kwargs):
            raise RuntimeError("checkpoint boundary")

        with monkeypatch.context() as patch:
            patch.setattr("researchos.service.drive", interrupted)
            with pytest.raises(RuntimeError, match="checkpoint boundary"):
                continue_study(initial.directory, config, client, {})
        header = run_view(initial.directory, False)
        assert header["status"] == "incomplete" and not header["report_ready"]
        resumed = resume_run(initial.run_id, initial.directory.parent, config, client=client)
    assert resumed.report.status == "completed"
    assert roles == ["planner", "critic", "writer", "verify", "critic", "writer", "verify"]


def test_lookup_transport_failure_remains_unconfirmed_in_report(tmp_path):
    config = settings().model_copy(update={"researchos_data_dir": tmp_path / "data"})

    def handler(http):
        assert http.url.host == "export.arxiv.org"
        raise httpx.ReadTimeout("remote response was not received")

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        run = execute(
            study(BETA, allow_download=True), tmp_path / "runs", settings=config, client=client
        )
    assert run.report.study_papers[0].reason_code == "unknown_operation"
    assert json.loads((run.directory / "usage.json").read_bytes())["unknown_operations"] == 1
