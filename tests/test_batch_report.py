"""The two real batching runs are development controls, never two independent samples."""

import json
from importlib import import_module
from pathlib import Path

import pytest


@pytest.fixture(scope="module")
def archive():
    with pytest.MonkeyPatch.context() as m:
        m.syspath_prepend(str(Path(__file__).resolve().parents[1] / "examples/phase11"))
        report = import_module("query_report")
        data = report.compare(*(t.read_bytes() for t in report.TRIALS))
        a, b = (report.SOURCE.with_name("m9-batching" + s + ".json") for s in ("", "-replay"))
        yield report, data, a, b


def test_batch_identity_and_effects(archive, tmp_path):
    report, data, a, b = archive
    output = report.checked(a.read_bytes(), b.read_bytes(), data)
    assert len(output["tasks"]) == 20
    for trial in output["trials"]:
        s = trial["all"]
        assert s["questions_with_top5_change"] == 13
        assert s["questions_with_top5_position_change"] == 19
        assert s["top5_overlap"] == 87 and s["shared_targets_at_k"] == 18
        assert s["changed_scores"] == 778 and s["changed_ranks"] == 598
        assert [s["arms"][k]["score_calls"] for k in ("batch", "single")] == [106, 780]
        assert [s["arms"][k]["hits"] for k in ("batch", "single")] == [20, 19]
        assert trial["fact_check"]["pool"] + trial["synthesis"]["pool"] == 780
    target = tmp_path / "queries.html"
    report.main(["--batch-trials", str(a), str(b), "--output", str(target)])
    assert target.read_bytes() == report.render({**data, "batch": output}).encode()


@pytest.mark.parametrize(
    "bad",
    [
        lambda d: d.update(limit=4),
        lambda d: d.update(paid_requests=True),
        lambda d: d.update(batch_size=16),
        lambda d: d.update(dataset_sha256={}),
        lambda d: d["runtime"].update(numpy="0.0.0"),
        lambda d: d["warmup"].update(excluded=1),
        lambda d: d.update(pairs=780),
        lambda d: d["tasks"][0]["order"].reverse(),
        lambda d: d["tasks"][0].update(top5_overlap=6),
        lambda d: d["tasks"][0].update(changed_scores=0),
        lambda d: d["tasks"][0].update(changed_ranks=1),
        lambda d: d["tasks"][0].update(inversions=-1),
        lambda d: d["tasks"][0].update(max_abs_change=float("nan")),
        lambda d: d["tasks"][0].update(pool_ranks=[1]),
        lambda d: d["tasks"][0].update(shared_targets_at_k=2),
        lambda d: d["tasks"][0]["arms"]["single"].update(score_calls=1),
        lambda d: d["tasks"][0]["arms"]["batch"].update(ranks=[3]),
        lambda d: d["summary"]["all"].update(questions=40),
        lambda d: d["summary"]["synthesis"].update(private_text="private"),
    ],
)
def test_reject_consistent_but_invalid_replay(archive, bad):
    report, data, a, b = archive

    def change(path):
        d = json.loads(path.read_bytes())
        bad(d)
        return json.dumps(d).encode()

    with pytest.raises(ValueError):
        report.checked(change(a), change(b), data)


def test_no_duplicate_input_or_mismatched_replay(archive):
    report, data, a, b = archive
    original = a.read_bytes()
    with pytest.raises(ValueError):
        report.checked(original, original, data)
    changed = json.loads(b.read_bytes())
    task = changed["tasks"][0]
    assert task["max_abs_change"] > 0
    task["max_abs_change"] /= 2
    with pytest.raises(ValueError):
        report.checked(original, json.dumps(changed).encode(), data)
