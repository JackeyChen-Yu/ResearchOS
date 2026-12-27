"""Resuming must not mix old evidence with a newly parsed version of the same bytes."""

import json
import sqlite3
from contextlib import closing

import httpx
import pytest
from test_pdf_research import model_contract, pdf
from test_phase2_live import settings

from researchos.contracts import Request
from researchos.persistence import library
from researchos.persistence.library import Library, PaperEdit
from researchos.service import execute, resume_run
from researchos.tools import pdf_index


@pytest.fixture
def paused(tmp_path):
    config = settings().model_copy(update={"researchos_data_dir": tmp_path / "data"})
    store = Library(config.researchos_data_dir)
    paper = store.put_pdf(pdf("Feedback", "Protocol", "Tail " * 260), title="Alpha")
    roles = []
    request = Request(
        mode="live",
        question="Review protocol",
        library_ids=(paper.id,),
        max_tools=2,
        max_model_calls=5,
        require_approval=True,
    )
    with httpx.Client(
        transport=httpx.MockTransport(model_contract(roles, supplement=True))
    ) as transport:
        runs = tmp_path / "runs"
        run = execute(
            request, runs, settings=config, client=transport, corpus=store.corpus((paper.id,))
        )
        assert run.report is None and roles == ["planner", "critic"]

        def approve():
            return resume_run(run.run_id, runs, config, decision="approve", client=transport)

        yield run.directory, store, paper, roles, approve


def _legacy(directory, *, tuples=False):
    path = directory / "manifest.json"
    meta = json.loads(path.read_bytes())
    meta.pop("pdf_index_sha256")
    path.write_text(json.dumps(meta), encoding="utf-8")
    with closing(sqlite3.connect(directory / "run.sqlite3")) as db, db:
        db.execute("DELETE FROM state WHERE key='pdf_index_sha256'")
        if tuples:
            key, payload = db.execute(
                "SELECT key,payload FROM operations WHERE category='local'"
            ).fetchone()
            db.execute(
                "UPDATE operations SET payload=? WHERE key=?",
                (json.dumps(json.loads(payload)["hits"]), key),
            )


def _refused_without_changes(directory, roles, approve):
    path = directory / "manifest.json"
    before = path.read_bytes()
    with pytest.raises(ValueError, match="PDF") as failure:
        approve()
    assert "PRIVATE" not in str(failure.value)
    assert roles == ["planner", "critic"] and before == path.read_bytes()
    with closing(sqlite3.connect(directory / "run.sqlite3")) as db:
        assert not db.execute("SELECT 1 FROM state WHERE key='approval_decision'").fetchone()
        assert db.execute("SELECT count(*) FROM operations WHERE category='model'").fetchone() == (
            2,
        )


@pytest.mark.parametrize("change", ["pages", "unseen", "windows", "manifest", "state", "title"])
def test_pdf_index_mismatch_rejected_before_approval_or_model_use(paused, monkeypatch, change):
    directory, store, paper, roles, approve = paused
    path = directory / "manifest.json"
    meta = json.loads(path.read_bytes())
    pin = meta["pdf_index_sha256"]
    assert len(pin) == 64 and int(pin, 16)
    with closing(sqlite3.connect(directory / "run.sqlite3")) as db, db:
        state = dict(db.execute("SELECT key,value FROM state"))
        assert json.loads(state["pdf_index_sha256"]) == pin and "corpus" not in state
        if change == "state":
            db.execute("DELETE FROM state WHERE key='pdf_index_sha256'")
        elif change == "title":
            db.execute(
                "UPDATE state SET value=? WHERE key='pdf_titles'",
                (json.dumps({paper.id: "Changed"}),),
            )
    if change == "manifest":
        path.write_text(json.dumps({**meta, "pdf_index_sha256": "0" * 64}), encoding="utf-8")
    if change == "windows":
        monkeypatch.setattr(pdf_index, "WINDOW", 800)
    if change in ("pages", "unseen"):
        pages = list(doc.text for doc in store.corpus((paper.id,)).documents)
        if change == "pages":
            pages[0], pages[1] = pages[1], pages[0]
        else:
            pages[2] = "Different unobserved page"
        monkeypatch.setattr(library, "EXTRACTION_VERSION", library.EXTRACTION_VERSION + 1)
        monkeypatch.setattr(library, "extract_pages", lambda *a, **kw: pages)
    _refused_without_changes(directory, roles, approve)


@pytest.mark.parametrize("legacy", [None, "ranking", "tuple"])
def test_reparse_same_text_and_renames_allow_resume_without_upgrading_legacy(
    paused, monkeypatch, legacy
):
    directory, store, paper, roles, approve = paused
    if legacy:
        _legacy(directory, tuples=legacy == "tuple")
    # A label edit does not change the title that was originally approved.
    store.edit(paper.id, PaperEdit(title="PRIVATE rename", notes="PRIVATE"))
    monkeypatch.setattr(library, "EXTRACTION_VERSION", library.EXTRACTION_VERSION + 1)
    result = approve()
    assert result.report.status == "completed" and len(roles) == 5
    assert {r.source.title for r in result.report.references} == {"Alpha"}
    meta = json.loads((directory / "manifest.json").read_bytes())
    assert ("pdf_index_sha256" in meta) == (legacy is None)


@pytest.mark.parametrize("tuples", [False, True])
def test_legacy_cached_hits_still_require_their_original_page(paused, monkeypatch, tuples):
    directory, _, _, roles, approve = paused
    _legacy(directory, tuples=tuples)
    with monkeypatch.context() as patch:
        patch.setattr(library, "EXTRACTION_VERSION", library.EXTRACTION_VERSION + 1)
        patch.setattr(library, "extract_pages", lambda *a, **kw: ["Protocol", "Feedback", "Tail"])
        _refused_without_changes(directory, roles, approve)
    with closing(sqlite3.connect(directory / "run.sqlite3")) as db:
        assert not db.execute("SELECT 1 FROM state WHERE key='pdf_index_sha256'").fetchone()
    assert approve().report.status == "completed"


@pytest.mark.parametrize("damage", ["candidate", "payload"])
def test_bad_legacy_result_is_not_replayed_or_exposed(paused, damage):
    directory, _, _, roles, approve = paused
    _legacy(directory)
    with closing(sqlite3.connect(directory / "run.sqlite3")) as db, db:
        key, raw = db.execute(
            "SELECT key,payload FROM operations WHERE category='local'"
        ).fetchone()
        payload = json.loads(raw)
        if damage == "candidate":
            payload["ranking"]["candidate_ids"].append("ev-" + "0" * 16)
        else:
            payload["hits"][0]["document"]["text"] = {"not": "PRIVATE"}
        db.execute("UPDATE operations SET payload=? WHERE key=?", (json.dumps(payload), key))
    _refused_without_changes(directory, roles, approve)
