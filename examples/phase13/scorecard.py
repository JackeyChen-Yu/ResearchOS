"""Render the published pair only. The item assessments are recorded judgements, not a grader."""

import argparse
import json
from hashlib import sha256
from html import escape
from pathlib import Path

ROOT = Path(__file__).parent
AUDIT = "638027fc29699d5c4d92e0d5af0f62bd94d427fe770d57213df20a87fd0843a5"
# Labels, supporting page, and the two report assessments in registration order.
ITEMS = (
    ("BERT 的 MLM 与 NSP", 0, 4, "转述支持", "转述支持，出处误标"),
    ("动态掩码与移除 NSP", 1, 4, "缺动态掩码依据", "方法不完整"),
    ("BERT · 256 条序列 × 100 万步", 0, 13, "转述支持", "转述支持"),
    ("RoBERTa · 8K 条序列 × 500K 步", 1, 7, "附录支持", "缺最长配置"),
    ("BERT-Large · 测试集 86.7%", 0, 6, "缺数值", "缺数值"),
    ("RoBERTa · 开发集 90.2% 与集成测试集 90.8%", 1, 8, "仅开发集", "两项均缺"),
    ("不能把差距单独归因于移除 NSP", 1, 5, "指出批大小和步数也变化", "缺有效条件"),
)
ARMS = (("default", "默认流程", {1, 3, 4, 7}), ("v7", "动态 v7", {1, 3}))

STYLE = """
*{box-sizing:border-box}body{margin:0;background:#f4f6f8;color:#162b40;
font:16px/1.65 system-ui,-apple-system,"Microsoft YaHei",sans-serif;
font-variant-numeric:tabular-nums}
main{width:min(1040px,94%);margin:32px auto}header{padding:8px 4px}
h1{font-size:clamp(28px,5vw,44px);letter-spacing:-.03em;line-height:1.25;margin:14px 0}
h2{font-size:21px;margin:0 0 12px}p{margin:10px 0}small,footer,summary{color:#435971}
section,article{border-radius:18px;background:white;padding:22px;margin:12px 0;
border:1px solid #dbe2ea}article{margin:0}b{color:#006557}strong{font-size:32px}
div{display:grid;grid-template-columns:1fr 1fr;gap:12px;margin-top:12px}
h2 span{float:right;font-size:14px;color:#954310}summary{cursor:pointer}
table{border-collapse:collapse;width:100%;font-size:15px;table-layout:fixed}
th,td{text-align:left;padding:11px 8px;vertical-align:top;border-bottom:1px solid #e2e8ee}
th:first-child{width:43%}a{color:#145589;text-underline-offset:3px}
em{font-style:normal;color:#96410a}i{font-style:normal;color:#52677a}
meter{display:block;width:100%;height:16px;accent-color:#006557}
footer{font-size:14px;overflow-wrap:anywhere;padding:10px}code{font-size:12px}
@media(max-width:650px){div{grid-template-columns:1fr}section,article{padding:14px}
table{font-size:13px}th,td{padding:9px 3px}th:first-child{width:40%}}
@media print{body{background:white;font-size:12px}main{margin:0;width:100%}
section,article,tr{break-inside:avoid}table{font-size:12px}}
"""


def render(root: Path = ROOT) -> str:
    raw = (root / "pair-audit.json").read_bytes()
    case = (root / "bert-roberta.json").read_bytes()
    if (
        sha256(raw).hexdigest() != AUDIT
        or sha256(case).hexdigest() != json.loads(raw)["case_sha256"]
    ):
        raise ValueError("题目或运行摘要已改变，不能沿用此次逐项结论")
    data = json.loads(raw)
    plan = json.loads(case)
    cards = []
    tokens = 0
    for key, name, covered in ARMS:
        result = data["runs"][key]
        usage = result["usage"]
        total = usage["input_tokens"] + usage["output_tokens"]
        tokens += total
        cards.append(f"""<article><h2>{name} <span>部分完成</span></h2>
        <strong>{len(covered)} / 7</strong> 项有依据
        <meter min="0" max="7" value="{len(covered)}" aria-label="{name}覆盖"></meter>
        <p>{usage["model_calls"]} 次模型请求 · {total:,} Token · {usage["active_seconds"]} 秒</p>
        <small>{usage["local_tool_calls"]} 次检索 · {result["references_located"]} 条引用可定位
        · {result["stop"]}</small></article>""")
    rows = []
    for n, (label, paper, page, *reasons) in enumerate(ITEMS, 1):
        url = f"https://arxiv.org/pdf/{plan['papers'][paper]['id']}#page={page}"
        cells = []
        for (_, _, covered), reason in zip(ARMS, reasons, strict=True):
            item = f"<b>计入</b> {reason}" if n in covered else f"<i>缺项</i> {reason}"
            cells.append(f"<td>{item}</td>")
        rows.append(f'<tr><td>{n}　<a href="{url}">{label}</a></td>{"".join(cells)}</tr>')
    hits = data["runs"]["v7"]["stage_hits"]
    return f"""<!doctype html><html lang="zh-CN"><meta charset="utf-8">
    <meta name="viewport" content="width=device-width, initial-scale=1">
    <meta name="referrer" content="no-referrer">
    <title>ResearchOS · 双论文独立验收</title><style>{STYLE}</style>
    <main><header><small>ResearchOS　/　Phase 13　·　2026-12-29 UTC　·　{plan["code"][:7]}</small>
    <h1>BERT 与 RoBERTa 同预算验收</h1>
    <p><em>两组均未通过完整交付验收。</em> 动态 v7 多用一次请求，少覆盖两项。
    两组都漏掉了关键测试集成绩，保留默认流程。</p>
    <details><summary>展开事前登记的原题与预算</summary><p>{escape(plan["question"])}</p>
    <p>各组仅一次，最多 8 次请求、8 次本机检索、2 轮、10 万估算 Token、120 秒。
    DeepSeek Flash，温度 0。使用同一份 BM25 索引和 29 页原生 PDF。</p></details></header>
    <div>{"".join(cards)}</div>
    <section><h2>逐项核对</h2><p>点击第一列可查阅对应论文原页。只计有证据支撑的完整项目。</p>
    <table><thead><tr><th>必答项</th><th>默认流程</th><th>动态 v7</th></tr></thead>
    <tbody>{"".join(rows)}</tbody></table>
    <p><small>第 1、3 项接受 RoBERTa 对 BERT 的明确转述。只认各自论文的直接依据时，
    默认组为 2 / 7，v7 为 0 / 7。14 条引用均可定位，
    仍有把 BERT 消融表误当作 RoBERTa 表格的问题。</small></p>
    </section><section><h2>v8 选段回放 · 未调用模型</h2>
    <p>从 v7 相同的五次查询中，事后标记四段关键表格和训练设置。
    v7 返回 {len(hits["returned"])} 段，v8 返回 {len(hits["native_replay_returned"])} 段，
    其中 {len(hits["native_replay_round1_top8"])} 段进入首轮八段预选池。
    这只验证了选段，v8 的真实回答质量仍未知。</p></section>
    <footer>共 {data["verification"]["physical_requests"]} / 16 次请求，{tokens:,} Token。
    单题各跑一次，由执行助手核对，无独立裁判或人工盲审。费用以服务商账单为准。
    <br>验收摘要 SHA-256　<code>{AUDIT}</code></footer></main></html>"""


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    page = render()
    with args.output.open("x", encoding="utf-8", newline="\n") as stream:
        stream.write(page + "\n")
