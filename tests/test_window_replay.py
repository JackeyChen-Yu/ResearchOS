import json
import runpy
from hashlib import sha256
from pathlib import Path

import pytest


@pytest.fixture()
def module(monkeypatch):
    folder = Path(__file__).resolve().parents[1] / "examples/phase13"
    monkeypatch.syspath_prepend(str(folder))
    return runpy.run_path(str(folder / "window_replay.py"))


def test_replay_is_tied_to_the_original_case_and_digest(module):
    case = module["SUMMARY_CASE"]
    audit = case.with_name("summarization-audit.json").read_bytes()
    assert sha256(audit).hexdigest() == module["EXPECTED_AUDIT"]
    assert json.loads(audit)["case_sha256"] == sha256(case.read_bytes()).hexdigest()
    result = json.loads(case.with_name("window-replay.json").read_bytes())
    assert result["scope"] == "post_hoc_selection_only"
    assert result["audit_sha256"] == module["EXPECTED_AUDIT"]
    assert result["targets"] == json.loads(json.dumps(module["LOCATORS"]))
    assert set(result["stage_hits"]["cited"]) == {"decoding_a", "decoding_b"}
    assert len(result["stage_hits"]["returned"]) == 3
    assert set(result["stage_hits"]["round1_top8"]) == set(module["LOCATORS"])


def test_membership_is_checked_before_publishing_hits(module):
    labels = {label: str(i) for i, label in enumerate(module["LOCATORS"])}
    stages = {
        "candidates": set(labels.values()),
        "returned": {"1", "2"},
        "critic": {"2"},
        "writer": {"1"},
        "cited": {"1"},
        "replay_returned": {"3", "4"},
        "round1_top8": {"4"},
        "round1_pool": {"3", "4"},
    }
    summarize = module["stage_summary"]
    assert summarize(labels, stages)["cited"] == [list(labels)[1]]
    for bad in ({}, dict.fromkeys(labels, "same")):
        with pytest.raises(ValueError):
            summarize(bad, stages)
    for key in (
        "returned",
        "critic",
        "writer",
        "cited",
        "replay_returned",
        "round1_top8",
        "round1_pool",
    ):
        with pytest.raises(ValueError):
            summarize(labels, stages | {key: {"not in scope"}})
