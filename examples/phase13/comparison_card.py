"""Render recorded ResNet / DenseNet assessments locally. No inference or grading."""

import argparse
import json
from hashlib import sha256
from html import escape
from pathlib import Path
from typing import Any

type Row = dict[str, Any]
ROOT = Path(__file__).parent
# Each digest also binds the registration, report files, index and usage to this review.
AUDITS = {
    "v8": "f3e4adfab1c419e3d8e129c3186104627118f4d3f5ae2ea2c72bdd7ebe28f622",
    "v9": "48c9355b6bc88f9764d73da35c492b27f81b0ba880618c04ea00cac1f72546d4",
    "v10": "ae5f70508c242bd566f4a2d26c344709ff77900641dc44eeab2109416c419fbe",
    "v11": "fe0a25d03267c32841a0c820b67aaf2a025c4c8f511d51659c740f7a1df9c150",
}
# One decision and its rationale per preregistered item, in registration order.
REVIEWS = {
    "default": (
        (False, "C1 只引用了 DenseNet 对残差连接的转述。"),
        (True, "C2 引用 DenseNet 的特征图拼接公式。"),
        (True, "C4 对应批大小、初始学习率和平台期降速。"),
        (True, "C5 给出批大小、初值和两次降速的轮次。"),
        (True, "C7 从表 3 取出 10-crop 的两项错误率。"),
        (False, "C8 列对了数值，摘要 S3 和正文 C9 却把两种裁剪协议写反。"),
        (True, "C11、C12 说明两篇论文的训练日程不同，无法单独归因。"),
    ),
    "v8": (
        (False, "M1 只有训练细节，缺少残差相加的方法依据。"),
        (False, "M2 讨论显存开销，未说明如何拼接前层特征。"),
        (True, "T1 给出三项设置，并说明误差进入平台期才降速。"),
        (True, "T2 的训练设置与原文相符。"),
        (False, "R2 明确说明缺少 ResNet-50 的 10-crop 结果。"),
        (True, "R1 区分了单裁剪与 10-crop 的两组错误率。"),
        (True, "C2、C4 指出降速时机不同，不能作单变量推断。"),
    ),
    "v9": (
        (True, "C1 直接引用 ResNet 的残差映射和逐元素相加。"),
        (True, "C2、C3 给出拼接公式和稠密块边界。"),
        (True, "C4 按原文区分平台期触发和固定轮次。"),
        (True, "C5 给出批大小、初值和两次降速的轮次。"),
        (True, "C7 正确读取表 3。另有一处题外错误，C9 把表 4 的单模型误称为单裁剪。"),
        (False, "C8 列出原表后又把协议写反，摘要 S3 也沿用反向解释。"),
        (True, "C10 和局限 L1 指出训练日程不同，缺少受控对照。"),
    ),
    "v10": (
        (True, "C1 明确说明残差分支的输出与输入逐元素相加。"),
        (True, "C3 依据原文公式说明每层接收此前各层特征图的拼接。"),
        (True, "C5 给出批大小、初值和误差平台期的调整规则。"),
        (True, "C6 给出批大小、初值和第 30、60 轮的调整规则。"),
        (True, "C9 对应表 3 的 10-crop 行，C11 另列出表 4 的单模型结果。"),
        (True, "C10 正确区分两种裁剪协议，摘要 S3 与正文一致。"),
        (True, "C12 引用两篇原文的降速时机差异，已足以说明不能单独归因。"),
    ),
    "v11": (
        (True, "study-fact-1 引用基本块公式，说明输入与残差逐元素相加。"),
        (True, "study-fact-2 用原文公式解释如何拼接所有前层的特征图。"),
        (True, "study-fact-3 列出批大小、初值和误差进入平台期时的调整规则。"),
        (True, "study-fact-4 对应 ImageNet 的批大小、初值和第 30、60 轮的调整规则。"),
        (True, "study-fact-5 从表 3 读取 ResNet-50 的两项 10-crop 错误率。"),
        (True, "study-fact-6 按表注区分单裁剪与 10-crop，四个数值均相符。"),
        (
            True,
            "study-comparison-2 指出两篇论文调整学习率的时机不同，足以说明不能单独归因。"
            "同一句还称 ImageNet 的 dropout 设置不同，所引 DenseNet 第 5 页片段无法支持这一点。",
        ),
    ),
}
NOTES = {
    "v9": (
        "补齐两篇论文的方法和 ResNet-50 的结果，仍把 DenseNet-121 的单裁剪与 10-crop 错误率写反。"
    ),
    "v10": (
        "七项都有依据，仍未通过完整验收。摘要 S4 断言数据增强和测试裁剪也有差异，"
        "正文 C8 却指出相关证据不足。第 7 项只依据 C12 的训练日程比较计入。"
    ),
    "v11": (
        "系统标记为已完成，仍未通过完整验收。第 7 项的学习率比较有依据，"
        "额外声称的 dropout 差异缺少依据。若要求第 7 项整句均有证据，则为 6 / 7。"
    ),
}
# (paper index, PDF page). The last item needs training evidence from both sources.
PAGES = (((0, 3),), ((1, 3),), ((0, 4),), ((1, 5),), ((0, 6),), ((1, 6),), ((0, 4), (1, 5)))
STATUS = {"completed": "已完成", "partial": "部分完成"}
STOP = {
    "evidence_sufficient": "流程判定证据充分",
    "round_limit": "达到轮次上限",
    "unresolved_requirements": "流程仍有未覆盖的要求",
}

STYLE = """
*{box-sizing:border-box}
body{margin:0;background:#f5f6f8;color:#172738;font:16px/1.6 system-ui,-apple-system,
"Microsoft YaHei",sans-serif;font-variant-numeric:tabular-nums;overflow-wrap:anywhere}
main{margin:36px auto;max-width:min(1030px,92%)}a{color:#155b97;text-underline-offset:3px}
h1{font-size:clamp(28px,4.1vw,44px);line-height:1.22;letter-spacing:-.035em;margin:10px 0}
h2{font-size:22px;margin:0}h3{font-size:17px;margin:0}
p,summary{margin:8px 0}summary{color:#155b97;cursor:pointer}
small,footer{font-size:14px;color:#485b6d}header>small{font-weight:650;letter-spacing:.04em}
section,footer{margin-top:28px}section>p{color:#485b6d}
.cards{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,360px),1fr));gap:14px}
@media(min-width:1080px){.trials{grid-template-columns:repeat(auto-fit,minmax(310px,1fr))}}
@media(max-width:1079px){.cards>article:last-child:nth-child(odd){grid-column:1/-1}}
article,li,footer{padding:20px 22px;background:white;border:1px solid #dee4ec;border-radius:18px}
article>h3,li>header{display:flex;justify-content:space-between;gap:6px;flex-wrap:wrap}
article h3 span{font-size:14px;font-weight:500;color:#485b6d}
article .note{border-top:1px solid #dee4ec;padding-top:12px;margin:12px 0 0;font-size:15px}
strong{font-size:30px;margin-right:8px;line-height:1.3;letter-spacing:-.025em}
nav{display:flex;gap:5px;margin:12px 0}
nav a{flex:1;text-align:center;text-decoration:none;font-weight:650;border-radius:6px;
padding:4px 0}nav a:hover,nav a:focus{outline:2px solid #145589}
nav a.yes:after{content:" ✓"}nav a.no:after{content:" ×"}
.yes{background:#ddf4ed;color:#00584a}.no{background:#ffefdc;color:#8a410d}
ol{padding:0;list-style:none}li{margin:10px 0;scroll-margin-top:10px}
li:target{outline:2px solid #155b97}li a{display:inline-block;font-size:14px;margin-left:10px}
li p{display:grid;grid-template-columns:7.1em 1fr;align-items:start;gap:12px}
li b{font-size:14px;font-weight:600;padding:2px 6px;text-align:center;border-radius:6px}
code{font-size:12px}footer p{margin:12px 0}
@media(max-width:520px){main{margin:20px auto}article,li,footer{padding:16px}
li p{display:block}li b{display:block;width:max-content;margin:10px 0 4px}li a{margin:0 8px 0 0}}
@media print{body{background:white;font-size:12px}main{margin:0;max-width:100%}
article,li{break-inside:avoid}nav{display:none}}
"""


def load_batch(root: Path, version: str, prior: Row | None = None) -> tuple[Row, Row]:
    case_file = "resnet-densenet.json" if version == "v8" else f"{version}-case.json"
    raw = (root / f"{version}-audit.json").read_bytes()
    case = (root / case_file).read_bytes()
    if sha256(raw).hexdigest() != AUDITS[version]:
        raise ValueError(f"{version} 运行摘要已改变，不能沿用逐项结论")
    audit = json.loads(raw)
    if sha256(case).hexdigest() != audit["case_sha256"]:
        raise ValueError(f"{version} 登记已改变，不能沿用逐项结论")
    plan = json.loads(case)
    runs = audit["runs"]
    expected = ["default", "v8"] if prior is None else [version]
    if prior is not None and not (
        plan["purpose"] == audit["purpose"] == "known-regression"
        and plan["parent_case_sha256"] == prior["case_sha256"]
        and runs[version]["index"] == prior["runs"]["v8"]["index"]
    ):
        raise ValueError("回归未绑定原始题目和索引")
    if not (
        list(runs) == plan["order"] == expected
        and len({run["index"] for run in runs.values()}) == 1
        and all(
            len(REVIEWS[key]) == len(plan["checks_not_for_agent"]) == len(PAGES) for key in runs
        )
        and audit["verification"]["scope"] == "registered_receipts"
        and audit["verification"]["physical_requests"]
        == sum(run["usage"]["model_calls"] for run in runs.values())
    ):
        raise ValueError("登记、核对项或请求回执不一致")
    return plan, audit


def label(arm: str) -> str:
    return "默认流程" if arm == "default" else f"动态 {arm}"


def tokens(run: Row) -> int:
    usage = run["usage"]
    return int(usage["input_tokens"] + usage["output_tokens"])


def card(arm: str, run: Row) -> str:
    usage = run["usage"]
    name = label(arm)
    review = REVIEWS[arm]
    count = sum(ok for ok, _ in review)
    note = f'<p class="note">{escape(NOTES[arm])}</p>' if arm in NOTES else ""
    links = []
    for item, (ok, _) in enumerate(review, 1):
        status = "计入" if ok else "缺项"
        links.append(
            f'<a class="{"yes" if ok else "no"}" href="#item-{item}" '
            f'aria-label="{name}第 {item} 项，{status}">{item}</a>'
        )
    return f"""<article>
    <h3>{name}<span>报告{STATUS[run["status"]]} · {STOP[run["stop"]]}</span></h3>
    <p><strong>{count} / {len(review)}</strong>个必答点有原文支持</p>
    <nav aria-label="{name}逐项依据">{"".join(links)}</nav>
    <p>{usage["model_calls"]} 次模型请求 · {tokens(run):,} Token · {usage["active_seconds"]} 秒</p>
    <small>{usage["local_tool_calls"]} 次本机检索 · {usage["rounds"]} 轮
    · {run["references_located"]} 条引用可定位</small>{note}</article>"""


def item_rows(plan: Row, arms: list[str]) -> str:
    rows = []
    for n, (check, pages) in enumerate(zip(plan["checks_not_for_agent"], PAGES, strict=True), 1):
        links = []
        for owner, page in pages:
            paper = plan["papers"][owner]["id"]
            text = ("ResNet", "DenseNet")[owner]
            links.append(
                f'<a href="https://arxiv.org/pdf/{paper}#page={page}">{text} 第 {page} 页</a>'
            )
        notes = []
        for arm in arms:
            ok, reason = REVIEWS[arm][n - 1]
            status = "计入" if ok else "缺项"
            notes.append(
                f'<p><b class="{"yes" if ok else "no"}">{label(arm)} · {status}</b>'
                f"<span>{escape(reason)}</span></p>"
            )
        rows.append(f"""<li id="item-{n}"><header><h3>第 {n} 项</h3>
        <span>{"".join(links)}</span></header>{escape(check)}{"".join(notes)}</li>""")
    return "".join(rows)


def render(root: Path = ROOT) -> str:
    plan, pair = load_batch(root, "v8")
    runs = pair["runs"]
    budgets = plan["limits"]
    comparisons = "".join(card(arm, run) for arm, run in runs.items())
    calls = pair["verification"]["physical_requests"]
    used = sum(tokens(run) for run in runs.values())
    trials = []
    receipts = []
    arms = list(runs)
    for version, digest in AUDITS.items():
        if version == "v8":
            audit = pair
        else:
            # Earlier snapshots may lack later trials. A partial registration still fails.
            if version != "v9" and not any(
                (root / f"{version}-{kind}.json").exists() for kind in ("case", "audit")
            ):
                continue
            _, audit = load_batch(root, version, pair)
            trials.append(card(version, audit["runs"][version]))
            arms.append(version)
        hashes = [
            f"{label(arm)} 报告 <code>{run['report_sha256']}</code>"
            for arm, run in audit["runs"].items()
        ]
        receipts.append(f"""<p>{version} 登记 <code>{audit["case_sha256"]}</code>
        <br>{version} 运行摘要 <code>{digest}</code><br>{"<br>".join(hashes)}</p>""")
    return f"""<!doctype html>
    <html lang="zh-CN"><head><meta charset="utf-8">
    <meta name="viewport" content="width=device-width, initial-scale=1">
    <meta name="referrer" content="no-referrer">
    <title>ResearchOS · ResNet 与 DenseNet 验收</title><style>{STYLE}</style></head>
    <body><main><header><small>ResearchOS　/　Phase 13　·　ImageNet 分类</small>
    <h1>ResNet 与 DenseNet 双论文验收</h1>
    <p>默认流程与动态 v8 均未通过完整验收。默认流程将报告标为已完成，
    却把 DenseNet 的两种裁剪结果写反。v8 区分了裁剪协议，但漏掉了两篇论文的方法和
    ResNet-50 的测试结果。</p>
    <details><summary>查看事前登记的原题和每组预算</summary>
    <p>{escape(plan["question"])}</p><p>{escape(plan["success"])}</p>
    <p>每组最多 {budgets["max_model_calls"]} 次模型请求、{budgets["max_tools"]} 次本机检索、
    {budgets["max_rounds"]} 轮、{budgets["max_estimated_tokens"]:,} 估算 Token、
    {budgets["max_active_seconds"]} 秒。DeepSeek Flash，温度 {plan["temperature"]}，
    使用同一份原生 PDF 的 BM25 索引。</p></details></header>
    <section><h2>独立题 · 同预算对照</h2>
    <p>事先登记，两组各跑一次，共 {calls} 次模型请求、{used:,} Token。点击数字查阅依据。</p>
    <div class="cards">{comparisons}</div></section>
    <section><h2>已知题 · 单组回归</h2>
    <p>改动后用同一题检查具体缺陷。各次回归仅运行动态组，未重跑默认组。
    结果单列，不计入独立题验收。</p>
    <div class="cards trials">{"".join(trials)}</div></section>
    <section><h2>逐项核对</h2>
    <p>每项须完整回答并引用各自论文原文。S、C 等编号对应各报告中的主张。
    论文链接指向 PDF 文件页码。</p>
    <ol>{item_rows(plan, arms)}</ol></section>
    <footer>由执行助手对照原文核对，未做人工盲审或独立模型裁判。
    本页仅展示记录，不自动判分。单题单次运行无法证明总体效果。
    用量按实际回执和 Token 记录列出，金额以服务商账单为准。
    <details><summary>查看登记、运行摘要和报告的 SHA-256</summary>
    {"".join(receipts)}</details></footer></main></body></html>"""


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, type=Path, help="新建 HTML 文件")
    args = parser.parse_args()
    try:
        page = render()
        with args.output.open("x", encoding="utf-8", newline="\n") as stream:
            stream.write(page + "\n")
    except (OSError, ValueError) as error:
        parser.error(str(error))


if __name__ == "__main__":
    main()
