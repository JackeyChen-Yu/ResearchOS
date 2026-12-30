"""Local regression tests for cross-archive reading choices."""

import json
from hashlib import sha256

import pytest
from test_research_update import archive, limited_archive

from researchos.cli import main
from researchos.update_reading import plan_reading


def hashes(root):
    return {p: sha256(p.read_bytes()).digest() for p in root.rglob("*") if p.is_file()}


def test_linked_challenge_takes_both_sides_without_copying_secrets(tmp_path, capsys):
    old = archive(tmp_path, 1)
    new = archive(tmp_path, 2, version="v2")
    baseline = hashes(tmp_path)
    assert main(["update-reading", "--before", str(old), "--after", str(new)]) == 0
    raw = capsys.readouterr().out
    doc = json.loads(raw)
    assert "Synthetic result" not in raw and str(tmp_path) not in raw
    assert doc["external_requests"] == doc["model_requests"] == 0
    assert not doc["allow_download"] and doc["paper_identifiers"] is None
    opposite, support, changed = doc["selected"]
    assert opposite["role"] == "challenge" and opposite["counter_candidate"]
    assert opposite["version_status"] == "doi" and opposite["manual_check"]
    assert support["role"] == "support" and support["change"] == "repeated"
    assert changed["role"] == "version" and changed["identifier"] == "arxiv:9912.99991v2"
    assert hashes(tmp_path) == baseline
    assert plan_reading(old, new, 2)["selected"] == [opposite, support]


def test_only_pinned_versions_can_pass_the_entire_list(tmp_path):
    old = archive(tmp_path, 1)
    new = archive(tmp_path, 2, version="v2", review=False)
    result = plan_reading(old, new, 1)
    assert result["paper_identifiers"] == ("arxiv:9912.99991v2",)
    assert not result["selected"][0]["manual_check"]
    assert plan_reading(old, new, 2)["paper_identifiers"] is None


def test_current_metadata_cannot_supply_an_earlier_snapshot_version(tmp_path):
    old = limited_archive(tmp_path, 1, [("empty", None)])
    new = archive(tmp_path, 2, version="v2", review=False, later_metadata=True)
    data = plan_reading(old, new)
    entry = next(row for row in data["selected"] if row["identifier"] == "arxiv:9912.99991v2")
    assert entry["manual_check"] and "证据快照" in entry["warning"]
    assert data["paper_identifiers"] is None


def test_previous_cited_works_remain_visible_after_failure(tmp_path):
    old = archive(tmp_path, 2)
    new = limited_archive(tmp_path, 3, [("failed", "timeout")])
    result = plan_reading(old, new)
    assert result["warnings"] and "撤稿" in result["warnings"][0]
    assert len(result["selected"]) == 3
    assert result["selected"][0]["role"] == "prior_counter"
    assert all(
        i["archive"] == "before" and i["change"] == "not_rediscovered" for i in result["selected"]
    )
    assert len({i["work_id"] for i in result["selected"]}) == 3


def test_no_implicit_reading_on_metadata_only_or_identical_archive(tmp_path):
    old = limited_archive(tmp_path, 1, [("empty", None)], metadata=True)
    new = limited_archive(tmp_path, 2, [("empty", None)], metadata=True)
    result = plan_reading(old, new)
    assert result["selected"] == [] and result["paper_identifiers"] is None
    with pytest.raises(ValueError):
        plan_reading(old, old)


@pytest.mark.parametrize("limit", [True, 0, 4, "2"])
def test_bad_limit_rejected_before_reading(tmp_path, limit):
    with pytest.raises(ValueError, match="精读名额"):
        plan_reading(tmp_path, tmp_path, limit)


def test_scope_mismatch_stops_before_selection(tmp_path):
    old = archive(tmp_path, 1)
    with pytest.raises(ValueError, match="不一致"):
        plan_reading(old, archive(tmp_path, 2, project_id="different"))
    with pytest.raises(ValueError, match="较早"):
        plan_reading(archive(tmp_path, 2), old)
