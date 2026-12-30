"""Offline synthetic regression tests for citation links across merged works."""

import json
from hashlib import sha256
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from test_topic_registry import report_for, result, task

from researchos.api.app import create_app
from researchos.api.views import evidence_view
from researchos.config import Settings
from researchos.contracts import Paper, Plan
from researchos.evidence.ledger import Ledger, paper_snapshot_id, span_evidence_id
from researchos.evidence.report import markdown
from researchos.research_update import export_bibtex
from researchos.topic_registry import build_registry, read_materials

pytestmark = pytest.mark.allow_hosts(["127.0.0.1"], allow_unix_socket=True)

DOI = "10.5555/multiple"
ARXIV = "9912.99991"
ABS = f"https://arxiv.org/abs/{ARXIV}"


def paper(version, text, *, doi=DOI, journal=False):
    return Paper(
        provider="search_openalex" if journal else "search_arxiv",
        title="Synthetic title",
        canonical_url=f"https://doi.org/{doi}" if journal else ABS + (version or ""),
        doi=doi,
        arxiv_id=None if journal else ARXIV,
        version=version,
        abstract=text,
    )


def archive(path, ledger, report):
    path.mkdir(exist_ok=True)
    for field in ("sources", "snapshots", "evidence"):
        content = "".join(x.model_dump_json() + "\n" for x in getattr(ledger, field).values())
        (path / f"{field}.jsonl").write_text(content, encoding="utf-8")
    (path / "report.json").write_text(report.model_dump_json(), encoding="utf-8")
    (path / "report.md").write_text(markdown(report, 0, 2, 3), encoding="utf-8")
    usage = {"local_tool_calls": 0, "external_tool_calls": 2, "model_calls": 3}
    (path / "usage.json").write_text(json.dumps(usage), encoding="utf-8")


def bibtex(ledger, report):
    plan = Plan(version=1, tasks=(task("find"),))
    data = build_registry(report, ledger, (plan,), {"find": result("find", *ledger.evidence)})
    return export_bibtex(data)


@pytest.mark.parametrize("order", [("v1", "v2"), ("v2", "v1")])
def test_references_and_cards_retain_each_edition_independent_of_arrival(tmp_path, order):
    ledger = Ledger()
    ids = {
        v: ledger.register_paper("find", paper(v, "Longer first abstract" if v == "v1" else "New"))
        for v in order
    }
    assert len(ledger.sources) == 1 and len(ledger.snapshots) == 2
    (selected,) = ledger.independent(tuple(ids.values()))
    assert selected.evidence_id == ids["v1"]
    report = report_for(ledger, ids["v1"], ids["v2"])
    archive(tmp_path, ledger, report)
    saved, _ = read_materials(tmp_path)
    assert saved == report
    for ref, version in zip(report.references, ("v1", "v2"), strict=True):
        assert str(ref.source.canonical_url) == ABS + version
        assert ref.source.content_hash == ledger.snapshots[ref.evidence.snapshot_id].content_hash
        card = evidence_view(tmp_path, ids[version])
        assert card["verified"] and card["source"] == ref.source.model_dump(mode="json")
        assert ABS + version in markdown(report, 0)
        assert ABS + version in bibtex(ledger, report)
    assert str(next(iter(ledger.sources.values())).canonical_url) == ABS + order[-1]


def test_late_doi_bridge_keeps_journal_and_each_preprint(tmp_path):
    ledger = Ledger()
    first = ledger.register_paper("find", paper(None, "Journal", journal=True))
    second = ledger.register_paper("find", paper("v1", "Preprint", doi=None))
    third = ledger.register_paper("find", paper("v2", "Revised"))
    assert len(ledger.independent((first, second, third))) == 1
    report = report_for(ledger, first, second, third)
    archive(tmp_path, ledger, report)
    assert [str(r.source.canonical_url) for r in report.references] == [
        f"https://doi.org/{DOI}",
        ABS + "v1",
        ABS + "v2",
    ]
    assert read_materials(tmp_path)[0] == report


@pytest.mark.parametrize("version", [None, "v0", "v9999999999", "2021"])
def test_no_observed_version_never_borrows_later_metadata(tmp_path, version):
    ledger = Ledger()
    key = ledger.register_paper("find", paper(version, "Original"))
    ledger.register_paper("find", paper("v3", None))
    report = report_for(ledger, key)
    archive(tmp_path, ledger, report)
    assert str(report.references[0].source.canonical_url) == ABS
    assert evidence_view(tmp_path, key)["source"]["canonical_url"] == ABS
    assert ABS + "v3" not in markdown(report, 0) and ABS + "v3" not in bibtex(ledger, report)


def legacy():
    ledger = Ledger()
    key = ledger.register_paper("find", paper("v1", "Earlier"))
    ledger.register_paper("find", paper("v2", None))
    row = ledger.evidence.pop(key)
    snap = ledger.snapshots.pop(row.snapshot_id)
    sid = paper_snapshot_id(snap.source_id, snap.content_hash, snap.provider, snap.version)
    old = span_evidence_id(sid, row.locator.start, row.locator.end)
    ledger.snapshots[sid] = snap.model_copy(update={"snapshot_id": sid, "origin_url": None})
    ledger.evidence[old] = row.model_copy(update={"snapshot_id": sid, "evidence_id": old})
    draft = report_for(ledger, old)
    raw = draft.references[0].model_copy(update={"source": ledger.sources[row.source_id]})
    return ledger, old, draft.model_copy(update={"references": (raw,)})


def test_read_and_download_legacy_materials_without_rewriting_the_archive(tmp_path):
    ledger, key, recorded = legacy()
    root = tmp_path / "runs"
    root.mkdir()
    path = root / str(uuid4())
    archive(path, ledger, recorded)
    assert ABS + "v2" in (path / "report.md").read_text(encoding="utf-8")
    original = {p: sha256(p.read_bytes()).digest() for p in path.iterdir()}
    config = Settings(_env_file=None, researchos_data_dir=tmp_path / "data")
    with TestClient(create_app(config, root), base_url="http://127.0.0.1") as client:
        url = f"/api/runs/{path.name}"
        card = client.get(f"{url}/evidence/{key}").raise_for_status().json()
        assert card["verified"] and card["source"]["canonical_url"] == ABS + "v1"
        for query in ("", "?format=json&download=true", "?format=md&download=true"):
            response = client.get(url + "/report" + query).raise_for_status()
            assert ABS + "v1" in response.text and ABS + "v2" not in response.text
            if query:
                assert "attachment" in response.headers["content-disposition"]
    assert all(sha256(p.read_bytes()).digest() == value for p, value in original.items())


@pytest.mark.parametrize("field", ("origin_url", "version", "snapshot_id", "text"))
def test_modified_snapshot_never_verifies(tmp_path, field):
    ledger = Ledger()
    key = ledger.register_paper("find", paper("v1", "Original"))
    report = report_for(ledger, key)
    archive(tmp_path, ledger, report)
    path = tmp_path / "snapshots.jsonl"
    data = json.loads(path.read_bytes())
    data[field] = ABS + "v2" if field == "origin_url" else "v2"
    path.write_text(json.dumps(data), encoding="utf-8")
    card = evidence_view(tmp_path, key)
    assert not card["verified"] and card["source"]["canonical_url"] is None
    with pytest.raises(ValueError):
        read_materials(tmp_path)


@pytest.mark.parametrize("old_format", [True, False])
def test_cannot_switch_the_report_link_or_downgrade_new_report_to_merged_url(tmp_path, old_format):
    if old_format:
        ledger, _, report = legacy()
    else:
        ledger = Ledger()
        key = ledger.register_paper("find", paper("v1", "Original"))
        ledger.register_paper("find", paper("v2", None))
        report = report_for(ledger, key)
    archive(tmp_path, ledger, report)
    path = tmp_path / "report.json"
    raw = json.loads(path.read_bytes())
    raw["references"][0]["source"]["canonical_url"] = ABS + ("v1" if old_format else "v2")
    path.write_text(json.dumps(raw), encoding="utf-8")
    with pytest.raises(ValueError, match="报告"):
        read_materials(tmp_path)
