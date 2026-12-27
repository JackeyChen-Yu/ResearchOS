import csv
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "examples" / "phase11"))
import blocks_report as report  # noqa: E402
from probe_blocks import control  # noqa: E402


def test_paired_counts_and_observable_prefixes() -> None:
    stats = report.analyze(report.FILE.read_bytes())["summary"]
    assert stats["direction"] == "joint_to_blocked"
    assert stats["passage_occurrences"] == 3 * stats["encoded_passages"]["standalone"] == 3237
    assert stats["different_vectors"] == 3221
    assert stats["anchor_prefix"] == {
        "joint": dict(minimum=2, maximum=32, positions=276, changed_questions=18),
        "blocked": dict(minimum=1, maximum=32, positions=279, changed_questions=0),
    }
    assert stats["candidates"] == dict(slots=640, swaps=55, changed_questions=20)
    assert stats["top5"] == dict(
        slots=100, swaps=19, changed_questions=13, order_only_questions=3, identical_questions=4
    )
    assert stats["candidate_targets"] == dict(retained=21, gained=3, lost=1)
    assert stats["top5_targets"] == dict(
        retained=11, gained=1, lost=2, outside=0, lower=0, crowded=2
    )
    assert stats["joint"]["full"] == stats["blocked"]["full"] == 7
    assert stats["full_pairs"] == dict(both=6, neither=12, gained=[9], lost=[11])
    assert (stats["joint"]["covered"], stats["blocked"]["covered"], stats["required"]) == (
        21,
        19,
        51,
    )


def test_check_prefix_projection_and_counts_independently_of_file_pin() -> None:
    old = control()["tasks"][0]
    item = json.loads(report.FILE.read_bytes())["tasks"][0]
    for changed in (
        dict(blocked_anchor_prefix_checked=0),
        dict(blocked={**item["blocked"], "ranks": [[11, 5]]}),
        dict(candidate_swaps=33),
        dict(top_order_changed=False),
        dict(different_vectors=old["documents"] + 1),
        dict(joint_to_blocked={**item["joint_to_blocked"], "gained": 1}),
    ):
        with pytest.raises(ValueError):
            report.case(old, {**item, **changed})


def test_replay_before_export_and_anonymous_csv(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    raw = report.FILE.read_bytes()
    with pytest.raises(ValueError):
        report.analyze(raw + b" ")
    report.main([])
    assert json.loads(capsys.readouterr().out)["replay_matched"] is None
    dest, replay = tmp_path / "rows.csv", tmp_path / "private.json"
    replay.write_bytes(raw + b" ")
    for path in (report.FILE, replay, tmp_path / "missing"):
        with pytest.raises(SystemExit):
            report.main(["--replay", str(path), "--csv", str(dest)])
        assert not dest.exists() and str(path) not in capsys.readouterr().err
    replay.write_bytes(raw)
    report.main(["--replay", str(replay), "--csv", str(dest)])
    output = capsys.readouterr().out
    assert "private" not in output and "orders_sha256" not in output
    assert json.loads(output)["replay_matched"] is True
    with dest.open(encoding="utf-8-sig", newline="") as stream:
        rows = list(csv.DictReader(stream))
    assert [int(r["开发题序"]) for r in rows] == list(range(1, 21))
    assert all(len(r) == 29 and all(v.isdecimal() for v in r.values()) for r in rows)
    assert sum(int(r["向量不同次数"]) for r in rows) == 3221
    assert sum(int(r["联合命中目标"]) for r in rows) == 13
    assert sum(int(r["逐篇复用命中目标"]) for r in rows) == 12
    assert sum(int(r["外篇占位挤出"]) for r in rows) == 2
    snapshot = dest.read_bytes()
    with pytest.raises(SystemExit):
        report.main(["--csv", str(dest)])
    assert dest.read_bytes() == snapshot
