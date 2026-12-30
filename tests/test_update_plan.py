"""Update preview is local, immutable and bounded. No provider is invoked here."""

import argparse
import json
import sqlite3
from contextlib import closing
from types import SimpleNamespace
from uuid import uuid4

import pytest
from test_research_update import archive

from researchos import config, service, update_plan
from researchos.contracts import PaperStudy, Request, StudyPaper
from researchos.persistence import library
from researchos.persistence.library import page_documents
from researchos.persistence.run import RunStore
from researchos.storage import write_json
from researchos.tools.local import LocalCorpus


def read(path):
    return json.loads(path.read_bytes())


def make_run(tmp_path, policy=update_plan.TOPIC_POLICY, **kw):
    settings = dict(
        paper_sources=("search_arxiv",),
        publication_years=(2016, 2021),
        max_model_calls=5,
        max_tools=4,
        max_concurrency=1,
        max_active_seconds=60,
        max_estimated_tokens=32000,
        require_approval=True,
    )
    path = archive(tmp_path, 1, **(settings | kw))
    thread = str(uuid4())
    manifest = read(path / "manifest.json") | dict(
        tools=["search_arxiv"],
        strategy="F",
        topic_policy=policy,
        prompt_version=policy,
        thread_id=thread,
        stop_reason="evidence_sufficient",
    )
    write_json(path / "manifest.json", manifest)
    with closing(RunStore(path / "run.sqlite3")) as store:
        store.put_many(
            dict(
                thread_id=thread,
                request=read(path / "request.json"),
                model_identity="a" * 64,
                preferred_source="search_arxiv",
            )
        )
    return path


def arguments(path, *options):
    parser = argparse.ArgumentParser()
    update_plan.add_arguments(parser)
    return parser.parse_args(["--run-dir", str(path), "--mode", "live", *options])


def test_verified_preview_has_no_question_user_or_private_directory(tmp_path, monkeypatch):
    run = make_run(tmp_path, user_id="local-user", project_id="private-project")
    before = {p.name: p.read_bytes() for p in run.iterdir()}
    scope = ("--user-id", "local-user", "--project-id", "private-project")
    monkeypatch.setattr(config, "load_settings", lambda: pytest.fail("read settings"))
    monkeypatch.setattr(update_plan, "_start", lambda *_: pytest.fail("started a run"))
    result = update_plan.run_command(arguments(run, *scope))
    text = json.dumps(result)
    for private in ("Synthetic research", "local-user", "private-project", run.name, str(tmp_path)):
        assert private not in text
    assert result["action"] == "preview"
    assert result["sources"] == ["search_arxiv"]
    assert result["publication_years"] == [2016, 2021]
    assert result["require_approval"] and not result["allow_download"]
    assert result["limits"]["max_model_calls"] == 5
    checked = update_plan.run_command(arguments(run, *scope, "--verify", result["fingerprint"]))
    assert checked == result | {"action": "verified"}
    assert before == {p.name: p.read_bytes() for p in run.iterdir()}


@pytest.mark.parametrize(
    "args",
    [
        ("--user-id", "other"),
        ("--project-id", "other"),
        ("--start",),
        ("--verify", "bad"),
        ("--start", "--verify", "wrong"),
    ],
)
def test_identity_and_confirmation_rejected_before_launch(tmp_path, monkeypatch, args):
    run = make_run(tmp_path)
    monkeypatch.setattr(update_plan, "_start", lambda *_: pytest.fail("called service"))
    with pytest.raises(ValueError, match="核对失败"):
        update_plan.run_command(arguments(run, *args))


@pytest.mark.parametrize(
    "field,value",
    [
        ("mode", "papers"),
        ("paper_sources", ["search_openalex"]),
        ("max_model_calls", 10),
        ("require_approval", False),
        ("remember", True),
        ("user_id", "forged"),
        ("paper_sort", "recent"),
    ],
)
def test_scope_cannot_be_rewritten_in_export(tmp_path, field, value):
    run = make_run(tmp_path)
    original = read(run / "request.json")
    write_json(run / "request.json", original | {field: value})
    args = arguments(run, "--user-id", value if field == "user_id" else "local")
    with pytest.raises(ValueError):
        update_plan.run_command(args)


def test_approval_not_transferable_after_replacement_or_policy_change(tmp_path, monkeypatch):
    run = make_run(tmp_path, policy="topic-search-v1")
    token = update_plan.run_command(arguments(run))["fingerprint"]
    args = arguments(run, "--verify", token, "--start")
    monkeypatch.setattr(update_plan, "_start", lambda *_: pytest.fail("started a run"))
    with pytest.raises(ValueError):
        update_plan.run_command(args)
    args.accept_policy_change = True
    with (run / "report.json").open("ab") as f:
        f.write(b"\n")
    with pytest.raises(ValueError):
        update_plan.run_command(args)


def test_explicit_consent_preserves_limits_without_contacting_provider(tmp_path, monkeypatch):
    run = make_run(tmp_path, policy="topic-search-v1")
    token = update_plan.run_command(arguments(run))["fingerprint"]
    seen = []

    def launch(request, settings, parent, client, *, paper_source):
        seen.append((request, settings, parent, paper_source))
        return SimpleNamespace(run_id="new")

    monkeypatch.setattr(service, "run_online", launch)
    monkeypatch.setattr(service, "model_identity", lambda _: "a" * 64)
    monkeypatch.setattr(config.Settings, "check_mode", lambda *_: None)
    settings = config.Settings.model_construct(enable_long_term_memory=True)
    monkeypatch.setattr(config, "load_settings", lambda: settings)
    args = arguments(run, "--verify", token, "--accept-policy-change", "--start")
    assert update_plan.run_command(args)["run_id"] == "new"
    ((request, effective, parent, source),) = seen
    assert parent == run.parent and source == "search_arxiv"
    assert not effective.enable_long_term_memory
    assert not request.remember and request.require_approval
    assert request.paper_sources == (source,) and request.publication_years == (2016, 2021)
    assert request.max_estimated_tokens == 32000 and request.max_model_calls == 5
    assert request.max_active_seconds == 60 and request.max_concurrency == 1


def test_changed_ledger_and_reduced_config_are_rejected(tmp_path, monkeypatch):
    run = make_run(tmp_path)
    token = update_plan.run_command(arguments(run))["fingerprint"]
    monkeypatch.setattr(service, "run_online", lambda *_a, **_kw: pytest.fail("called provider"))
    monkeypatch.setattr(service, "model_identity", lambda _: "a" * 64)
    monkeypatch.setattr(config.Settings, "check_mode", lambda *_: None)
    settings = config.Settings.model_construct(max_tool_calls=2)
    monkeypatch.setattr(config, "load_settings", lambda: settings)
    with pytest.raises(ValueError, match="预算"):
        update_plan.run_command(arguments(run, "--start", "--verify", token))
    with closing(sqlite3.connect(run / "run.sqlite3")) as db:
        db.execute("DELETE FROM state WHERE key='model_identity'")
        db.commit()
    with pytest.raises(ValueError):
        update_plan.run_command(arguments(run, "--verify", token))


@pytest.mark.parametrize("changed", [False, True])
def test_explicit_pdf_uses_verified_local_copy_without_discovery(tmp_path, monkeypatch, changed):
    root = tmp_path / "runs"
    root.mkdir()
    old = root / str(uuid4())
    old.mkdir()
    key, digest = "f" * 32, "b" * 64
    corpus = LocalCorpus(list(page_documents(key, "Example", digest, ["synthetic page"])))
    choice = PaperStudy(identifiers=("arxiv:2301.12345v1",), sources=(), max_context_tokens=24000)
    request = Request(question="Check the protocol", mode="live", paper_study=choice)
    paper = StudyPaper(
        identifier=choice.identifiers[0], status="local", library_id=key, sha256=digest
    )
    fixed = update_plan._Plan(
        request,
        "a" * 64,
        None,
        (paper,),
        {key: digest},
        "c" * 64 if changed else corpus.pdf_index_fingerprint(),
        {},
    )
    source = SimpleNamespace(check_pdf_versions=lambda _: None, corpus=lambda *_a, **_kw: corpus)
    monkeypatch.setattr(library, "Library", lambda _root: source)
    monkeypatch.setattr(service, "model_identity", lambda _: "a" * 64)
    monkeypatch.setattr(config.Settings, "check_mode", lambda *_: None)
    monkeypatch.setattr(
        config,
        "load_settings",
        lambda: config.Settings.model_construct(researchos_data_dir=tmp_path),
    )
    monkeypatch.setattr(service, "run_online", lambda *_a, **_kw: pytest.fail("reacquired paper"))

    def drive(fresh, store, selected, **kwargs):
        assert selected.library_ids == (key,)
        assert selected.paper_study == choice
        assert kwargs["corpus"].pdf_index.versions == {key: digest}
        assert json.loads(store.get("study_papers"))[0]["library_id"] == key
        return SimpleNamespace(run_id=fresh.name)

    monkeypatch.setattr(service, "drive", drive)
    if changed:
        with pytest.raises(ValueError):
            update_plan._start(old, fixed)
        assert list(root.iterdir()) == [old]
    else:
        assert update_plan._start(old, fixed) != old.name
    assert list(old.iterdir()) == []
