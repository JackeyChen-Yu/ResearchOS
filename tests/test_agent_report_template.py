"""Exercise the local report with synthetic v1 records only, without a browser."""

import json
import shutil
import subprocess
from importlib import import_module
from pathlib import Path

import pytest

DATA = '<script type="application/json" id="data">'
PROBE = "</script><img src=x onerror=alert(1)>&\""


@pytest.fixture
def render(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "benchmarks"))
    return import_module("agent_benchmark").render_html


def test_json_slot_is_inert_and_text_survives_round_trip(render):
    record = {"schema": "researchos-agent-v1", "live": {"model": PROBE}}
    html = render(record)
    assert html.count(DATA) == 1 and "__RESULTS__" not in html
    assert PROBE not in html
    assert json.loads(html.split(DATA)[1].split("</script>")[0]) == record
    assert "default-src 'none'" in html
    assert "innerHTML" not in html


# A text-only DOM stub captures the cells written by the template itself.
# It has no navigation, network, layout engine, or third-party dependencies.
HARNESS = r"""
const {payload, script} = JSON.parse(require('fs').readFileSync(0, 'utf8'))
function element(tag) {
  return {
    tag, children: [], textContent: '', selectedIndex: 0,
    set innerHTML(_) { throw Error('HTML injection') },
    setAttribute(k, v) { this[k] = v },
    append(child) { this.children.push(child) },
    replaceChildren() { this.children = [] },
  }
}
const ids = ['data', 'panel', 'other', 'tabs', 'footer']
const roots = Object.fromEntries(ids.map(id => [id, element(id)]))
roots.data.textContent = payload
const document = {getElementById: id => roots[id], createElement: element}
require('vm').runInNewContext(script, {document}, {timeout: 3000})
function snapshot(root) {
  const content = [], tables = {}
  function visit(el) {
    if (el.textContent) content.push(el.textContent)
    if (el.role === 'region') {
      tables[el['aria-label']] = el.children[0].children.flatMap(group =>
        group.children.map(row => row.children.map(cell => cell.textContent)))
    }
    el.children.forEach(visit)
  }
  visit(root)
  return {content, tables}
}
const tabs = roots.tabs.children.map(b => { b.onclick(); return snapshot(roots.panel) })
console.log(JSON.stringify({tabs, other:snapshot(roots.other), footer:roots.footer.textContent}))
"""


def snapshot(html):
    node = shutil.which("node")
    if not node:
        pytest.skip("Node.js is optional for the template rendering checks")
    data = {
        "payload": html.split(DATA)[1].split("</script>")[0],
        "script": html.split("<script>")[1].split("</script>")[0],
    }
    result = subprocess.run(
        [node, "-e", HARNESS],
        input=json.dumps(data).encode(),
        capture_output=True,
        check=True,
        timeout=10,
    )
    return json.loads(result.stdout)


def test_read_only_archive_identifies_the_actual_batch_and_missing_counts(render):
    live = {
        "batch": {
            "dataset": "sample-v1",
            "suite": "test-split",
            "tasks": 2,
            "categories": {"custom": 2},
            "repeats": 1,
            "strategies": ["Z"],
            "max_model_requests": 28,
            "max_judge_requests": 4,
            "max_total_model_requests": 32,
        },
        "status": {
            "known_model_requests": 3,
            "unknown_request_counts": 1,
            "new_model_requests": None,
            "shared_prefix_requests": 2,
            "judge_requests": 1,
            "total_model_requests": None,
        },
        "task_limits": {"max_models": [11, 17], "max_seconds": [77]},
        "labels": ["human_reviewed"],
        "model": PROBE,
        "board": {
            "Z": {
                "attempts": 2,
                "strict": 1,
                "complete": 1,
                "complete_known": 1,
                "judge_calls": 1,
                "shared_model_calls": 2,
            }
        },
        "rows": [
            {
                "task": "x",
                "category": "custom",
                "strategy": "Z",
                "strict": True,
                "trajectory": [[1, "fixture", PROBE, 3]],
            },
            {"task": "y", "category": "custom", "strategy": "Z", "strict": False},
        ],
    }
    result = snapshot(render({"protocol": "fixture-v1", "live": live}))
    assert "fixture-v1" in result["footer"]
    assert not result["other"]["content"]
    panel = result["tabs"][0]
    assert {"sample-v1", "test-split", "human_reviewed", PROBE} <= set(panel["content"])
    assert "已知候选请求 3 次，候选请求数未知的尝试 1 次" in "".join(panel["content"])
    tables = panel["tables"]
    calls = tables["批次模型用量"]
    assert [row[1:3] for row in calls[1:]] == [
        ["N/A", "28"],
        ["1", "4"],
        ["N/A", "32"],
        ["2", "N/A"],
    ]
    assert tables["单题预算"][1][1:] == ["11、17", "N/A", "N/A", "77", "N/A"]
    assert tables["规则评分"][0][-1] == "custom"
    assert tables["规则评分"][1][-1] == "1/2"
    assert tables["计划、取证与引用"][1][3:5] == ["1/1", "1"]
    assert tables["候选用量与延迟"][1][1:4] == ["N/A", "1", "2"]
    assert tables["事件记录"][1][2] == PROBE


@pytest.mark.parametrize("suite, label", [("m9-dev", "开发集"), ("m9-holdout", "独立留出集")])
def test_report_distinguishes_protocol_cohorts_and_uses_standard_denominators(render, suite, label):
    field = "strict_success"
    data = {
        "suite": suite,
        "primary": field,
        "live": {"batch": {"suite": "frozen"}, "board": {"F": {}}},
        "metrics": [
            {"strategy": "F", "name": field, "value": 0.5, "numerator": 1, "denominator": 2}
        ],
    }
    panel = snapshot(render(data))["tabs"][0]
    assert any(x.startswith(label) for x in panel["content"])
    assert panel["tables"]["主指标与证据诊断"][1][:4] == ["F", "50.0%", "1/2", "N/A"]


def test_v1_history_replay_and_offline_panels_stay_separate(render):
    row = {"queries": 3, "hits": 2, "targets": 5, "recall": 0.75}
    modes = {
        "baseline": row,
        "bm25": row,
        "embedding": row,
        "rrf": {"targets": 0},
        "rerank": row,
    }
    history = {
        "main": {"board": {"F": {"strict": 1, "attempts": 2, "complete": 1}}},
        "replay": {"results": {"F": {"modes": modes}}},
    }
    trial = {"case": "mock", "title": "fixture", "passed": False, "checks": 1}
    data = {"schema": "researchos-agent-v1", "history": history, "offline": {"trials": [trial]}}
    result = snapshot(render(data))
    assert result["tabs"][0]["tables"]["计划、取证与引用"][1][3] == "N/A"
    other = result["other"]["tables"]
    assert [r[0] for r in other["F 查询"][1:]] == list(modes)
    assert other["F 查询"][1][2:5] == ["75.0%", "40.0%", "2/5"]
    assert other["F 查询"][4][2:5] == ["N/A", "N/A", "N/A"]
    assert other["按场景汇总"][1] == ["mock", "fixture", "0/1", "1"]
