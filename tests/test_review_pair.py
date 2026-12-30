"""Reconciliation examples below are synthetic validation inputs, never human judgements."""

import json
import runpy
from hashlib import sha256
from pathlib import Path

import pytest
from test_review_draft import materials

from researchos.review_draft import refresh_review

SCRIPT = Path(__file__).resolve().parents[1] / "examples/phase15/review_pair.py"
main = runpy.run_path(str(SCRIPT))["main"]


def obj(path):
    return json.loads(path.read_bytes())


def save(path, value):
    path.write_text(json.dumps(value), encoding="utf-8")


def draft(root, name, *, question="研究问题", title="讨论"):
    run = materials(root / (name + "-sources"), question=question)
    folder = root / name
    refresh_review(run, folder, outline_only=True)
    outline = obj(folder / "outline.json")
    outline["title"] = "private-source-" + name
    outline["sections"][1]["title"] = title
    save(folder / "outline.json", outline)
    refresh_review(run, folder)
    return folder


def prepare(left, right, pair):
    return main(["prepare", "--first", str(left), "--second", str(right), "--output", str(pair)])


@pytest.fixture
def packets(tmp_path):
    left = draft(tmp_path, "first")
    right = draft(tmp_path, "second", title="补充讨论")
    pair = tmp_path / "pair"
    assert prepare(left, right, pair) == 0
    x, y = (pair / "packets").iterdir()
    return pair, x, y


def collect(pair, x, y, target):
    return main(
        ["collect", "--pair", str(pair), "--returned", str(x), str(y), "--output", str(target)]
    )


def fixture_response(packet, code, **selections):
    path = packet / "ballot.json"
    ballot = obj(path)
    ballot.update(
        reviewer=code,
        evidence_note="仅供合成测试，参考两稿 [1]",
        reason="合成测试理由",
        work_A="甲例待改",
        work_B="乙例待改",
        choices=dict.fromkeys(ballot["choices"], "tie") | selections,
    )
    save(path, ballot)


def test_anonymous_swapped_packets_no_default_judgements_or_writes(packets, tmp_path, capsys):
    pair, x, y = packets
    key = obj(pair / "private/key.json")
    for folder in (x, y):
        assert {p.name for p in folder.iterdir()} == {"README.md", "ballot.json", "A.md", "B.md"}
        form = obj(folder / "ballot.json")
        assert form["packet"] == folder.name
        assert all(v == "" for v in form["choices"].values())
        assert not any(form[k] for k in ("reviewer", "reason", "evidence_note", "work_A", "work_B"))
        doc = (folder / "A.md").read_bytes()
        assert "合成证据" in doc.decode() and "[[1]](#ref-1)" in doc.decode()
        for marker in ("private-source", "原报告模式", "来源摘要", "snap-", "ev-", str(tmp_path)):
            assert marker not in doc.decode()
        side = key["A"][folder.name]
        assert key["drafts"][side]["public"] == sha256(doc).hexdigest()
        original = (tmp_path / side / "review.md").read_bytes()
        assert key["drafts"][side]["review"] == sha256(original).hexdigest()
    assert (x / "A.md").read_bytes() == (y / "B.md").read_bytes()
    assert (x / "B.md").read_bytes() == (y / "A.md").read_bytes()
    target = pair / "private/result.json"
    assert collect(pair, x, y, target) == 2 and not target.exists()
    assert prepare(tmp_path / "first", tmp_path / "second", pair) == 2
    assert key == obj(pair / "private/key.json")
    assert "请完整填写" in capsys.readouterr().err


def test_refuse_wrong_question_identical_or_sensitive_drafts(tmp_path, capsys):
    left = draft(tmp_path, "first")
    output = tmp_path / "pair"
    assert prepare(left, draft(tmp_path, "other", question="不同问题"), output) == 2
    assert prepare(left, draft(tmp_path, "same"), output) == 2
    secret = draft(tmp_path, "redact", title="password=hidden-input")
    assert prepare(left, secret, output) == 2
    assert not output.exists()
    err = capsys.readouterr().err
    assert "hidden-input" not in err and str(tmp_path) not in err


@pytest.mark.parametrize(
    "title",
    [
        r"请看C:\Users\sample\synthetic-private.pdf",
        "请看/Users/sample/synthetic-private.pdf",
        "请看/home/sample/synthetic-private.pdf",
        "文件 file:///Users/sample/synthetic-private.pdf",
        "文件 file%3A%2F%2F%2Ftmp%2Fsynthetic-private.pdf",
        'password="synthetic-private"',
        '"api_key": "synthetic-private"',
        "access_token = 'synthetic-private'",
        "password：‘synthetic-private’",
    ],
)
def test_sensitive_text_blocks_both_packets_before_writing(tmp_path, capsys, title):
    left = draft(tmp_path, "first")
    right = draft(tmp_path, "second", title=title)
    output = tmp_path / "pair"
    assert prepare(left, right, output) == 2 and not output.exists()
    captured = capsys.readouterr()
    assert "稿件疑含" in captured.err
    assert "synthetic-private" not in captured.out + captured.err


def test_packet_scan_keeps_public_urls_and_credentials_discussion_unchanged(tmp_path):
    title = "密码研究 password protection · https://example.org/home/papers"
    left = draft(tmp_path, "first")
    right = draft(tmp_path, "second", title=title)
    output = tmp_path / "pair"
    assert prepare(left, right, output) == 0
    assert (
        sum(title in path.read_text(encoding="utf8") for path in output.glob("packets/*/A.md")) == 1
    )


@pytest.mark.parametrize(
    "file",
    ["review.md", "sections/summary.md", "review-checks.json", "review-checks.md", "claims.json"],
)
def test_stale_compilation_or_manually_changed_inputs_never_export(tmp_path, file):
    left = draft(tmp_path, "first")
    right = draft(tmp_path, "right", title="新稿")
    with (right / file).open("ab") as stream:
        stream.write(b" ")
    output = tmp_path / "pair"
    assert prepare(left, right, output) == 2 and not output.exists()


def test_uncompiled_outline_and_blocked_compilation_rejected(tmp_path):
    left = draft(tmp_path, "first")
    right = draft(tmp_path, "second", title="新稿")
    outline = obj(right / "outline.json")
    outline["sections"][0]["title"] = "待更新"
    save(right / "outline.json", outline)
    output = tmp_path / "pair"
    assert prepare(left, right, output) == 2
    (right / "sections/summary.md").write_text("manual edit", encoding="utf-8")
    result = refresh_review(tmp_path / "second-sources", right)
    assert result["checks"]["blocked_compilation"]
    assert prepare(left, right, output) == 2 and not output.exists()


def test_normalize_both_orders_without_scores_or_copying_private_notes(packets):
    pair, x, y = packets
    fixture_response(x, "R1", facts="A", overall="A", readability="A", coverage="defer")
    fixture_response(y, "R2", facts="B", overall="B", readability="A", coverage="defer")
    target = pair / "private/result.json"
    assert collect(pair, y, x, target) == 0
    result = obj(target)
    expected = obj(pair / "private/key.json")["A"][x.name]
    assert result["order_disagreements"] == ["readability"]
    assert result["deferred"] == ["coverage"]
    for packet in (x, y):
        row = result["responses"][packet.name]
        assert row["choices"]["overall"] == expected
        assert row["ballot_sha256"] == sha256((packet / "ballot.json").read_bytes()).hexdigest()
    for marker in ("score", "winner", "R1", "R2", "合成测试理由"):
        assert marker not in target.read_text(encoding="utf-8")
    assert collect(pair, x, y, target) == 2 and obj(target) == result
    assert collect(pair, x, y, x / "result.json") == 2
    assert not (x / "result.json").exists()


@pytest.mark.parametrize(
    "change",
    [
        {"facts": "A", "overall": "B", "readability": "B"},
        {"citations": "B", "overall": "tie"},
        {"facts": "defer", "overall": "B"},
        {"facts": "B", "citations": "A", "overall": "B"},
        {"extra": "tie"},
        {"coverage": ""},
    ],
)
def test_reject_incomplete_or_factually_inconsistent_choices(packets, change):
    pair, x, y = packets
    fixture_response(x, "R1", **change)
    fixture_response(y, "R2")
    target = pair / "private/result.json"
    assert collect(pair, x, y, target) == 2 and not target.exists()


def test_grounding_conflict_must_be_deferred_and_order_disagreement_visible(packets):
    pair, x, y = packets
    fixture_response(x, "R1", facts="A", citations="B", overall="defer")
    fixture_response(y, "R2", facts="A", overall="A")
    target = pair / "private/result.json"
    assert collect(pair, x, y, target) == 0
    assert obj(target)["deferred"] == ["overall"]
    assert obj(target)["order_disagreements"] == ["facts", "citations", "overall"]


@pytest.mark.parametrize("change", ["same", "foreign", "reviewer", "swapped", "edited", "missing"])
def test_refuse_mixed_or_duplicate_packets(packets, tmp_path, change):
    pair, x, y = packets
    fixture_response(x, "R1")
    fixture_response(y, "r1" if change == "reviewer" else "R2")
    if change == "same":
        y = x
    elif change == "foreign":
        other = tmp_path / "other"
        assert prepare(tmp_path / "first", tmp_path / "second", other) == 0
        y = next((other / "packets").iterdir())
        fixture_response(y, "R2")
    elif change == "swapped":
        (y / "ballot.json").write_bytes((x / "ballot.json").read_bytes())
        x, y = y, x
    elif change == "edited":
        (x / "B.md").write_text("unapproved edit", encoding="utf-8")
    elif change == "missing":
        form = obj(x / "ballot.json")
        form["reason"] = " "
        save(x / "ballot.json", form)
    target = pair / "private/result.json"
    assert collect(pair, x, y, target) == 2 and not target.exists()
