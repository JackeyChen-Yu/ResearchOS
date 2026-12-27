import csv
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "examples" / "phase11"))
import pool_report as report  # noqa: E402


def test_anonymous_control_records_and_balances() -> None:
    records = report.analyze(report.FILE.read_bytes())["methods"]
    for name, (before, after, hits, lost) in {
        "bm25": (6, 5, 5, (0, 0, 3)),
        "embedding": (12, 7, 13, (1, 2, 4)),
        "rrf": (10, 6, 9, (0, 1, 5)),
        "rerank": (10, 9, 14, (2, 1, 3)),
    }.items():
        data = records[name]
        stats = data["summary"]
        assert stats["original"]["full"] == before
        assert stats["three_papers"]["full"] == after
        assert stats["three_papers"]["hits"] == hits
        assert tuple(stats[k] for k in report.MOVES[1:]) == lost
        assert stats["gained"] == 0
        assert sum(r["required"] for r in data["rows"]) == 51
        assert sum(r["targets"] for r in data["rows"]) == 39
        assert all(r["original"]["slots"] == r["three_papers"]["slots"] == 5 for r in data["rows"])


def test_mutated_aggregate_and_self_comparison_fail_closed(tmp_path: Path) -> None:
    raw = report.FILE.read_bytes()
    data = json.loads(raw)
    data["tasks"][0]["methods"]["rerank"]["three_papers"]["covered"] += 1
    with pytest.raises(ValueError):
        report.analyze(json.dumps(data).encode())
    dest = tmp_path / "results.csv"
    replay = tmp_path / "replay.json"
    replay.write_bytes(raw + b" ")
    for src in (replay, report.FILE):
        with pytest.raises(SystemExit):
            report.main(["--replay", str(src), "--csv", str(dest)])
        assert not dest.exists()
    replay.write_bytes(raw)
    report.main(["--replay", str(replay), "--csv", str(dest)])
    with dest.open(encoding="utf-8-sig", newline="") as f:
        rows = list(csv.reader(f))
    assert len(rows) == 81 and all(len(row) == 20 for row in rows)
    with pytest.raises(SystemExit):
        report.main(["--csv", str(dest)])


def test_pair_attribution_does_not_net_gains_against_losses() -> None:
    assert report.transitions(
        {"ranks": [[1, 1], [2, 2], [3, 3], None]}, {"ranks": [None, [7, 6], [6, 5], [1, 1]]}
    ) == dict(gained=1, outside=1, lower=1, crowded=1)


@pytest.mark.parametrize("ranks", [[[2, 2]], [[1, 1]], [[6, 6]], [[7, 4]], [[5, 4], [6, 4]]])
def test_impossible_ranks_rejected(ranks: list[list[int]]) -> None:
    with pytest.raises(ValueError):
        report.occupied(
            dict(candidates=6, anchor_candidates=5, other_top=[1], covered=1, ranks=ranks), 1
        )
