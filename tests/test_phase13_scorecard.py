"""The public assessment must stay attached to its original report digests."""

import runpy
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1] / "examples" / "phase13"
render = runpy.run_path(str(ROOT / "scorecard.py"))["render"]


def test_anchored_scorecard_is_local_and_distinguishes_replay_from_generation():
    html = render()
    assert "53,405 Token" in html and "11 / 16" in html
    assert "4 / 7" in html and "2 / 7" in html
    assert "选段回放 · 未调用模型" in html
    assert html.count('href="https://arxiv.org/pdf/') == 7
    assert "<script" not in html and "<img" not in html


@pytest.mark.parametrize("changed", ["pair-audit.json", "bert-roberta.json"])
def test_review_cannot_be_applied_to_other_inputs(tmp_path, changed):
    for name in ("pair-audit.json", "bert-roberta.json"):
        data = (ROOT / name).read_bytes()
        (tmp_path / name).write_bytes(data + (b" " if name == changed else b""))
    with pytest.raises(ValueError, match="逐项结论"):
        render(tmp_path)
