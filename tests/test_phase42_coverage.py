"""Run with unittest or pytest, including under python -O with site packages disabled."""

import csv
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
EXAMPLE = HERE.parent / "examples" / "phase42"
DATA = EXAMPLE


class CoverageTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.script = self.root / "verify_coverage.py"
        self.script.write_bytes((EXAMPLE / self.script.name).read_bytes())
        self.summary = self.root / "summary.json"
        self.matrix = self.root / "point-matrix.csv"
        for file in (self.summary, self.matrix):
            file.write_bytes((DATA / file.name).read_bytes())

    def run_check(self, error: str = "") -> str:
        run = subprocess.run(
            [sys.executable, "-I", "-B", "-O", "-S", str(self.script)],
            cwd=self.root,
            timeout=15,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(run.returncode, int(bool(error)), run.stderr)
        if error:
            self.assertIn(error, run.stderr)
            self.assertNotIn(str(self.root), run.stderr)
            self.assertEqual(run.stdout, "")
        return run.stdout

    def test_frozen_totals(self) -> None:
        result = json.loads(self.run_check())
        total = result["total"]
        self.assertEqual(
            [total[k] for k in ("plans", "queries", "points", "slots")], [16, 68, 159, 373]
        )
        self.assertEqual(
            total["coverage"]["as_planned"], {"bm25": 101, "embedding": 72, "rrf": 85, "rerank": 75}
        )
        self.assertEqual(
            result["phase38"]["coverage"]["as_planned"],
            {"bm25": 3, "embedding": 3, "rrf": 3, "rerank": 4},
        )

    def test_csv_damage(self) -> None:
        with self.matrix.open(encoding="utf-8-sig", newline="") as f:
            rows = list(csv.reader(f))
        for column, bad_value, reason in (
            ("rrf_procedure", "-1", "non-binary"),
            ("rerank_pool", "01", "non-binary"),
            ("embedding_returned", "0", "flag mismatch"),
            ("page", "888", "coordinates"),
            ("embedding_returned_positions", "pdf-2 #9/8", "return positions"),
        ):
            with self.subTest(column=column):
                first = rows[1].copy()
                first[rows[0].index(column)] = bad_value
                with self.matrix.open("w", encoding="utf-8", newline="") as f:
                    csv.writer(f).writerows([rows[0], first, *rows[2:]])
                self.run_check(reason)

    def test_duplicate_replacing_valid_row(self) -> None:
        rows = self.matrix.read_text(encoding="utf-8-sig").splitlines()
        rows[2] = rows[1]
        self.matrix.write_text("\n".join(rows), encoding="utf-8")
        self.run_check("duplicate CSV row")

    def test_invalid_summary(self) -> None:
        original = self.summary.read_text(encoding="utf-8")
        self.summary.write_text('{"total": {},' + original[1:], encoding="utf-8")
        self.run_check("duplicate JSON key")
        info = json.loads(original)
        info["families"][-1]["scores"]["plain"]["rrf"]["lost"] += 1
        self.summary.write_text(json.dumps(info), encoding="utf-8")
        self.run_check("plain / rrf scores")

    def test_paired_edit_preserving_totals(self) -> None:
        data = json.loads(self.summary.read_text(encoding="utf-8"))
        cell = data["plans"][0]["targets"][0]["marks"]["embedding"]
        cell["returned"][0][1] = 5
        self.summary.write_text(json.dumps(data), encoding="utf-8")
        csv_text = self.matrix.read_text(encoding="utf-8-sig")
        self.matrix.write_text(csv_text.replace("pdf-2 #4/8", "pdf-2 #5/8", 1), encoding="utf-8")
        self.run_check("frozen summary checksum")


if __name__ == "__main__":
    unittest.main()
