"""Offline acceptance cards must keep recorded judgements tied to their source reports."""

import json
import re
import runpy
import sys
from hashlib import sha256
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1] / "examples" / "phase13"
MODULE = runpy.run_path(str(ROOT / "comparison_card.py"))
render = MODULE["render"]
FILES = [
    name
    for version in MODULE["AUDITS"]
    for name in (
        "resnet-densenet.json" if version == "v8" else f"{version}-case.json",
        f"{version}-audit.json",
    )
]


def test_comparison_keeps_registered_pair_separate_from_known_regressions():
    page = render()
    pair, rest = page.split("已知题 · 单组回归")
    trials, items = rest.split("<h2>逐项核对</h2>")
    assert "独立题 · 同预算对照" in pair
    assert "共 9 次模型请求、46,260 Token" in pair
    assert "4 次模型请求 · 17,727 Token · 14.609 秒" in pair
    assert "5 次模型请求 · 28,533 Token · 17.828 秒" in pair
    assert all(f"动态 {arm}" not in pair for arm in ("v9", "v10", "v11"))
    assert "6 次模型请求 · 32,936 Token · 20.844 秒" in trials
    assert "6 次模型请求 · 36,142 Token · 22.359 秒" in trials
    assert "七项都有依据，仍未通过完整验收" in trials
    assert "摘要 S4" in trials and "正文 C8" in trials and "C12" in trials
    assert trials.count("报告部分完成") == 2
    assert "不计入独立题验收" in trials and "动态 v8" not in trials
    assert "执行助手" in items and "未做人工盲审" in items and "不自动判分" in items
    assert "金额以服务商账单为准" in page
    assert "单裁剪为 25.02% / 7.71%" in items and "23.61% / 6.66%" in items
    assert "C8" in items and "S3" in items
    assert "表 4 的单模型误称为单裁剪" in items


def test_v11_separates_item_coverage_from_full_claim_support():
    page = render()
    card = page.split("<h3>动态 v11<span>")[1].split("</article>")[0]
    assert "报告已完成" in card and "仍未通过完整验收" in card
    assert "7 / 7</strong>个必答点有原文支持" in card
    assert "若要求第 7 项整句均有证据，则为 6 / 7" in card
    assert "6 次模型请求 · 28,576 Token · 13.782 秒" in card
    assert "4 次本机检索 · 1 轮" in card and "6 条引用可定位" in card
    for n in range(1, 7):
        item = page.split(f'<li id="item-{n}">')[1].split("</li>")[0]
        assert f"study-fact-{n}" in item
    seventh = page.split('<li id="item-7">')[1].split("</li>")[0]
    assert "study-comparison-2" in seventh and "调整学习率的时机不同" in seventh
    assert "dropout" in seventh and "DenseNet 第 5 页片段无法支持" in seventh


@pytest.mark.parametrize(
    ("arm", "credited"),
    [
        ("默认流程", {2, 3, 4, 5, 7}),
        ("动态 v8", {3, 4, 6, 7}),
        ("动态 v9", {1, 2, 3, 4, 5, 7}),
        ("动态 v10", {1, 2, 3, 4, 5, 6, 7}),
        ("动态 v11", {1, 2, 3, 4, 5, 6, 7}),
    ],
)
def test_each_card_links_its_decisions_to_the_exact_review_items(arm, credited):
    page = render()
    card = page.split(f"<h3>{arm}<span>")[1].split("</article>")[0]
    assert f"<strong>{len(credited)} / 7</strong>" in card
    for n in range(1, 8):
        expected = "计入" if n in credited else "缺项"
        assert f'aria-label="{arm}第 {n} 项，{expected}"' in card
        assert f'href="#item-{n}"' in card
        item = page.split(f'<li id="item-{n}">')[1].split("</li>")[0]
        assert f"{arm} · {expected}</b>" in item


def test_paper_links_are_versioned_and_no_remote_resources_load_on_open():
    page = render()
    assert not re.search(r"<(?:script|img|iframe|link|object)\b|@import|url\(", page, re.I)
    external = re.findall(r'href="(https?://[^"]+)"', page)
    expected = [
        ("1512.03385v1", 3),
        ("1608.06993v5", 3),
        ("1512.03385v1", 4),
        ("1608.06993v5", 5),
        ("1512.03385v1", 6),
        ("1608.06993v5", 6),
        ("1512.03385v1", 4),
        ("1608.06993v5", 5),
    ]
    assert external == [f"https://arxiv.org/pdf/{key}#page={n}" for key, n in expected]
    for name in FILES:
        raw = (ROOT / name).read_bytes()
        assert sha256(raw).hexdigest() in page
        for run in json.loads(raw).get("runs", {}).values():
            assert run["report_sha256"] in page


@pytest.mark.parametrize("changed", FILES)
def test_modified_input_cannot_inherit_recorded_verdict(tmp_path, changed):
    for name in FILES:
        raw = (ROOT / name).read_bytes()
        (tmp_path / name).write_bytes(raw + (b" " if name == changed else b""))
    with pytest.raises(ValueError, match="逐项结论"):
        render(tmp_path)


@pytest.mark.parametrize("last", [9, 10])
def test_earlier_snapshot_does_not_infer_any_later_regression(tmp_path, last):
    for name in FILES:
        if not name.startswith(tuple(f"v{i}-" for i in range(last + 1, 12))):
            (tmp_path / name).write_bytes((ROOT / name).read_bytes())
    page = render(tmp_path)
    assert f"动态 v{last}" in page and f"v{last + 1}" not in page
    assert ("7 / 7" in page) == (last == 10)
    assert "dropout" not in page and "study-comparison-2" not in page
    partial = f"v{last + 1}-case.json"
    (tmp_path / partial).write_bytes((ROOT / partial).read_bytes())
    with pytest.raises(FileNotFoundError):
        render(tmp_path)


@pytest.mark.parametrize("field", ["parent_case_sha256", "usage", "scope", "index"])
def test_even_a_reanchored_batch_must_agree_with_registration(tmp_path, monkeypatch, field):
    for name in FILES:
        (tmp_path / name).write_bytes((ROOT / name).read_bytes())
    path = tmp_path / "v9-audit.json"
    audit = json.loads(path.read_bytes())
    if field == "parent_case_sha256":
        case_file = tmp_path / "v9-case.json"
        case = json.loads(case_file.read_bytes())
        case[field] = "changed"
        case_file.write_text(json.dumps(case), encoding="utf-8")
        audit["case_sha256"] = sha256(case_file.read_bytes()).hexdigest()
    elif field == "scope":
        audit["verification"]["scope"] = "logs_only"
    elif field == "usage":
        audit["runs"]["v9"]["usage"]["model_calls"] += 1
    else:
        audit["runs"]["v9"]["index"] = "other"
    path.write_text(json.dumps(audit), encoding="utf-8")
    monkeypatch.setitem(MODULE["AUDITS"], "v9", sha256(path.read_bytes()).hexdigest())
    with pytest.raises(ValueError, match="回归|回执"):
        render(tmp_path)


def test_cli_builds_deterministic_html_without_overwriting(tmp_path, monkeypatch):
    target = tmp_path / "报告.html"
    monkeypatch.setattr(sys, "argv", ["comparison_card", "--output", str(target)])
    MODULE["main"]()
    assert target.read_text(encoding="utf-8") == render() + "\n"
    target.write_bytes(b"keep")
    with pytest.raises(SystemExit) as error:
        MODULE["main"]()
    assert error.value.code == 2
    assert target.read_bytes() == b"keep"
