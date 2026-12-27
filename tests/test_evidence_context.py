"""Local citation context is a projection of a verified page in the run ledger."""

import json
import sqlite3
from contextlib import closing
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from researchos.api.app import create_app
from researchos.api.views import evidence_view
from researchos.config import Settings
from researchos.evidence.ledger import Ledger
from researchos.persistence.library import page_documents
from researchos.tools.local import Fixture, Hit

pytestmark = pytest.mark.allow_hosts(["127.0.0.1"], allow_unix_socket=True)
QUOTE = "摘录\n原文"


def citation(before="上文", after="下文"):
    pages = ["上一页", before + QUOTE + after, "下一页"]
    _, page, _ = page_documents("a" * 32, "论文", "b" * 64, pages)
    ledger = Ledger()
    hit = Hit(
        document=page,
        start=len(before),
        end=len(before) + len(QUOTE),
        matched_terms=(),
        score=1,
    )
    return ledger, ledger.register_pdf("task", hit)


def persist(directory, state):
    with closing(sqlite3.connect(directory / "run.sqlite3")) as database, database:
        database.execute("CREATE TABLE state(key TEXT PRIMARY KEY, value TEXT)")
        database.execute("INSERT INTO state VALUES ('ledger', ?)", (json.dumps(state),))


def test_request_only_context_uses_saved_page_and_preserves_unicode_offsets(tmp_path):
    before = "截断" + "𠮷" * 899 + "\n"
    after = " " + "甲" * 899 + "截断"
    ledger, key = citation(before, after)
    root = tmp_path / "runs"
    directory = root / str(uuid4())
    directory.mkdir(parents=True)
    persist(directory, ledger.snapshot())
    settings = Settings(_env_file=None, researchos_data_dir=tmp_path / "data")
    url = f"/api/runs/{directory.name}/evidence/{key}"
    with TestClient(create_app(settings, root), base_url="http://127.0.0.1") as client:
        card = client.get(url).json()
        assert card["verified"] and card["context_available"] and "context" not in card
        assert card["evidence"]["exact_span"] == QUOTE
        assert "𠮷" not in str(card) and "甲" not in str(card)
        response = client.get(url + "?context=true")
        assert response.headers["cache-control"] == "no-store"
        assert response.json() == {
            **card,
            "context": {"before": before[-900:], "after": after[:900]},
        }
        assert client.get(url).json() == card
        assert (
            client.get(url + "?context=true", headers={"Origin": "https://x.invalid"}).status_code
            == 403
        )
        assert client.get(url + "bad?context=true").status_code == 404


@pytest.mark.parametrize(("before", "after"), [("", "下一行"), ("上一行", ""), ("", "")])
def test_legacy_jsonl_page_edges_and_missing_snapshot(tmp_path, before, after):
    ledger, key = citation(before, after)
    for name in ("evidence", "sources", "snapshots"):
        records = getattr(ledger, name)
        (tmp_path / f"{name}.jsonl").write_text(
            "\n".join(row.model_dump_json() for row in records.values()), encoding="utf-8"
        )
    card = evidence_view(tmp_path, key, context=True)
    assert card["verified"]
    if before or after:
        assert card["context"] == {"before": before, "after": after}
    else:
        assert "context_available" not in card and "context" not in card
    (tmp_path / "snapshots.jsonl").unlink()
    missing = evidence_view(tmp_path, key, context=True)
    assert (
        not missing["verified"] and "context" not in missing and "context_available" not in missing
    )


@pytest.mark.parametrize(
    ("table", "field", "value"),
    [
        ("sources", "source_type", "fictitious"),
        ("sources", "content_hash", "c" * 64),
        ("snapshots", "version", "pdf-page-3"),
        ("snapshots", "text", "改动" + QUOTE + "下文"),
        ("evidence", "scope", "abstract"),
        ("evidence", "exact_span", "错误的引文"),
    ],
)
def test_inconsistent_role_version_or_page_never_exposes_surroundings(
    tmp_path, table, field, value
):
    ledger, key = citation()
    state = ledger.snapshot()
    next(iter(state[table].values()))[field] = value
    persist(tmp_path, state)
    card = evidence_view(tmp_path, key, context=True)
    assert not card["verified"]
    assert "context" not in card and "context_available" not in card
    assert "上文" not in str(card) and "下文" not in str(card)


def test_verified_non_pdf_card_has_no_context(tmp_path):
    ledger = Ledger()
    key = ledger.register("task", Fixture(id="example", title="Example", text="Text", tags=()))
    persist(tmp_path, ledger.snapshot())
    card = evidence_view(tmp_path, key, context=True)
    assert card["verified"] and "context" not in card and "context_available" not in card
