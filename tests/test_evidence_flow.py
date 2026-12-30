import json
import runpy
from hashlib import sha256
from pathlib import Path

import pytest

FOLDER = Path(__file__).resolve().parents[1] / "examples/phase13"


@pytest.fixture()
def summarize(monkeypatch):
    monkeypatch.syspath_prepend(str(FOLDER))
    return runpy.run_path(str(FOLDER / "evidence_flow.py"))["summarize"]


def test_review_losses_and_writer_carry_forward_are_different(summarize):
    history = [
        ("critic", ("a", "b", "never_sent")),
        ("critic", ("a", "c")),
        ("writer", ("b", "c", "extra")),
        ("writer", ("a", "c")),
    ]
    result = summarize(history, ("a", "b"), {"head": "a", "row": "b"})
    assert result["timeline"][1]["removed_since_last_review"]["passages"] == 2
    assert result["timeline"][2]["from_earlier_reviews_only"] == {"passages": 1, "targets": ["row"]}
    assert result["timeline"][2]["never_in_review"]["passages"] == 1
    assert result["reviewed_never_sent_to_writer"]["passages"] == 1
    assert result["writer_input_not_cited"]["passages"] == 2
    assert result["published"]["targets"] == ["head", "row"]
    assert all(json.dumps(s) not in json.dumps(result) for s in ("never_sent", "extra"))
    assert summarize([], [], {})["published"] == {"passages": 0}
    with pytest.raises(ValueError):
        summarize(history, ["never_sent"], {})
    with pytest.raises(ValueError):
        summarize(history, [], {"head": "a", "row": "a"})
    with pytest.raises(ValueError):
        summarize([("critic", ("a", "a"))], [], {})


def test_traces_bind_each_published_case_and_each_report():
    rows = json.loads((FOLDER / "evidence-flow.json").read_bytes())
    assert [row["arm"] for row in rows] == ["v11", "v12", "v13", "v14", "v15"]
    for row in rows:
        arm = row["arm"]
        file = "summarization-audit.json" if arm == "v11" else f"{arm}-audit.json"
        name = "bart-pegasus.json" if arm == "v11" else f"{arm}-case.json"
        receipt = json.loads((FOLDER / file).read_bytes())
        run = receipt["runs"][arm]
        assert row["scope"] == "post_hoc_passage_tracking"
        assert (
            row["case_sha256"]
            == receipt["case_sha256"]
            == sha256((FOLDER / name).read_bytes()).hexdigest()
        )
        assert row["report_sha256"] == run["report_sha256"]
        assert row["published"]["passages"] == run["references_located"]
        assert row["writer_input"]["passages"] == run["passage_counts"]["writer"]
        assert row["reviewed"]["passages"] == run["passage_counts"]["critic"]
        assert set(row["published"]["targets"]) <= set(row["writer_input"]["targets"])
    assert {"row_a", "rows_b"} <= set(rows[2]["reviewed_never_sent_to_writer"]["targets"])
    assert "decoding_b" in rows[3]["reviewed_never_sent_to_writer"]["targets"]
    assert len(rows[4]["published"]["targets"]) == 8


def test_custom_target_validation_and_contrast_audit(monkeypatch):
    monkeypatch.syspath_prepend(str(FOLDER))
    parse = runpy.run_path(str(FOLDER / "evidence_flow.py"))["read_targets"]
    digest = sha256((FOLDER / "simclr-moco.json").read_bytes()).hexdigest()
    raw = (FOLDER / "contrast-targets.json").read_bytes()
    locations = parse(raw, digest)
    assert locations["simclr_positive"] == (0, 2, 1527)
    with pytest.raises(ValueError):
        parse(raw, "0" * 64)
    for malformed in (
        {},
        {"a": [False, 1, 2]},
        {"a": [0, 0, 1]},
        {"a": [1, 1, -1]},
        {"a": [2, 1, 0]},
        {"a": [1, 3, 0], "b": [1, 3, 0]},
        {"a": [1, 3]},
        {"a/b": [1, 2, 3]},
    ):
        with pytest.raises(ValueError):
            parse(json.dumps({"case_sha256": digest, "locations": malformed}).encode(), digest)
    with pytest.raises(ValueError):
        parse(b'{"case_sha256":"x","case_sha256":"y"}', digest)
    runs = json.loads((FOLDER / "contrast-audit.json").read_bytes())["runs"]
    rows = json.loads((FOLDER / "contrast-flow.json").read_bytes())
    assert [row["arm"] for row in rows] == ["default", "v15"]
    for row in rows:
        run = runs[row["arm"]]
        assert row["case_sha256"] == digest and row["report_sha256"] == run["report_sha256"]
        assert row["candidates"]["passages"] == run["passage_counts"]["candidates"]
        assert row["returned"]["passages"] == run["passage_counts"]["returned"]
        assert set(row["returned"]["targets"]) <= set(row["candidates"]["targets"])
    assert "moco_result_table" in rows[1]["returned"]["targets"]
    assert "moco_result_table" not in rows[1]["writer_input"]["targets"]
