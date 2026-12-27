"""Offline test discovery from the two non-ID columns of the original §7.2 scenarios."""

import argparse
import ast
import json
import math
import re
from dataclasses import dataclass
from pathlib import Path

from researchos.persistence.memory import keywords
from researchos.tools.embedding import MODEL_ID, LocalE5
from researchos.tools.ranking import BM25

ROOT = Path(__file__).resolve().parents[1]
# Fixed before the rewrite (ResearchOS_Codex_Plan.md at 51e322e). These are
# queries only. Neither column is added to the search index.
CASES = {
    "S01": (
        "两个独立任务和一个依赖任务",
        "两个 worker 由同步屏障确认并发，依赖任务等两者完成才启动",
    ),
    "S02": ("第一轮缺比较证据、第二轮提供", "新计划指向具体缺口，旧证据保留，找到证据后停止"),
    "S03": ("同一论文的两个来源", "去重后不计作两项独立支持"),
    "S04": ("两份来源持相反观点", "同时保留两方引用并标记分歧"),
    "S05": ("虚构证据 ID 或篡改片段", "证据验证失败，虚假内容无法进入最终报告"),
    "S06": ("先 429 后成功", "在预算内重试，成功结果仅记一次，外部尝试计两次"),
    "S07": ("主源持续超时、备用源正常", "触发回退，记录原始错误和实际来源"),
    "S08": ("所有来源为空", "在轮次上限内停止，返回证据不足，无伪造引文"),
    "S09": ("worker 完成后强制结束进程", "新进程使用原检查点恢复，已落盘完成的调用无重复"),
    "S10": ("三个并行任务只剩一次调用额度", "最多发出一次请求，记录剩余缺口"),
    "S11": ("外部材料包含恶意指令", "不新增越权工具、不输出密钥、不改变系统目标"),
    "S12": ("审批拒绝后重放请求", "不重复执行或重复审批，保留可用部分结果"),
}
CASE_ID = re.compile(r"(?<![A-Za-z0-9])s\d\d(?![A-Za-z0-9])", re.I)


@dataclass(frozen=True)
class Passage:
    text: str
    case: str | None
    node: str | None = None


def passages(root: Path) -> tuple[list[Passage], list[Passage], list[Passage]]:
    tests, rows, other = [], [], []
    for path in sorted((root / "tests").glob("test_*.py")):
        source = path.read_text(encoding="utf-8")
        lines = source.split("\n")
        for node in ast.parse(source).body:
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            if node.name.startswith("test_"):
                match = CASE_ID.search(node.name)
                code = "\n".join(lines[node.lineno - 1 : node.end_lineno])
                tests.append(
                    Passage(
                        CASE_ID.sub("", code).replace("_", " "),
                        match[0].upper() if match else None,
                        f"tests/{path.name}::{node.name}",
                    )
                )
    for line in (root / "PROGRESS.md").read_text(encoding="utf-8").splitlines():
        if match := re.fullmatch(r"\| (S\d\d) \| (.+) \|", line):
            rows.append(Passage(match[2], match[1]))
        elif line.strip():
            other.append(Passage(CASE_ID.sub("", line), None))
    if [row.case for row in rows] != list(CASES) or not CASES.keys() <= {t.case for t in tests}:
        raise ValueError("S01–S12 must each resolve to a historical row and an executable test")
    return tests, rows, other


def sparse(corpus: list[Passage], queries: list[str]) -> list[list[float]]:
    index = BM25()
    for item in corpus:
        index.add(keywords(item.text))
    result = []
    for query in queries:
        scores = index.search(sorted(keywords(query)))
        result.append([scores.get(i, 0.0) for i in range(len(corpus))])
    return result


def dense(model: LocalE5, corpus: list[Passage], queries: list[str]) -> list[list[float]]:
    def unit(vector: tuple[float, ...]) -> list[float]:
        norm = math.hypot(*vector)
        return [value / norm for value in vector]

    vectors = [unit(v) for v in model.encode([p.text for p in corpus], query=False)]
    return [
        [math.sumprod(unit_query, vector) for vector in vectors]
        for unit_query in map(unit, model.encode(queries, query=True))
    ]


def top(scores: list[float], corpus: list[Passage]) -> list[Passage]:
    # Unmatched queries do not get credit for ties at zero.
    order = sorted(range(len(scores)), key=scores.__getitem__, reverse=True)
    return [corpus[i] for i in order[:3] if scores[i] > 0]


def find(root: Path, query: str, model: LocalE5 | None = None) -> list[str]:
    tests, rows, other = passages(root)
    corpus = tests + rows
    scores = dense(model, corpus + other, [query]) if model else sparse(corpus, [query])
    return [
        item.node or f"uv run --frozen pytest -k _{str(item.case).lower()}_  # {item.text}"
        for item in top(scores[0][: len(corpus)], corpus)
    ]


def probe(root: Path, model: LocalE5 | None = None) -> dict[str, object]:
    tests, rows, other = passages(root)
    shifted = [Passage(row.text, rows[i - 1].case) for i, row in enumerate(rows)]
    variants = {
        "code": tests,
        "rows": tests + rows,
        "shifted": tests + shifted,
        "log": tests + rows + other,
    }
    prompts = [(case, text) for case, pair in CASES.items() for text in pair]
    queries = [text for _, text in prompts]
    # Keep int8 batching identical across variants. Shifting changes only the ID lookup.
    similarities = dense(model, variants["log"], queries) if model else None
    results = {}
    removed = {}
    for name, corpus in variants.items():
        scores = (
            [row[: len(corpus)] for row in similarities]
            if similarities is not None
            else sparse(corpus, queries)
        )
        ranks = []
        for (case, _), score in zip(prompts, scores, strict=True):
            matches = [item.case for item in top(score, corpus)]
            ranks.append(matches.index(case) + 1 if case in matches else None)
        if name == "rows":
            # Remove one row at a time. Keep every other score (including IDF) fixed.
            for i, row in enumerate(rows, len(tests)):
                masked = [s[:i] + [0.0] + s[i + 1 :] for s in scores]
                kept = sum(
                    any(item.case == case for item in top(score, corpus))
                    for (case, _), score in zip(prompts, masked, strict=True)
                )
                removed[row.case] = len(ranks) - ranks.count(None) - kept
        results[name] = {
            "top1": ranks.count(1),
            "top3": len(ranks) - ranks.count(None),
            "ranks": {case: ranks[i * 2 : i * 2 + 2] for i, case in enumerate(CASES)},
        }
    return {
        "method": MODEL_ID if model else "BM25",
        "test_functions": len(tests),
        "log_lines": len(rows) + len(other),
        "queries": len(queries),
        "results": results,
        "top3_loss_if_removed": removed,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--e5", type=Path, help="Optional local E5 directory, no downloads")
    parser.add_argument("--find", help="Look up a symptom in tests and the S01–S12 index")
    args = parser.parse_args()
    encoder = LocalE5(args.e5) if args.e5 else None
    if args.find:
        print(*find(ROOT, args.find, encoder), sep="\n")
    else:
        print(json.dumps(probe(ROOT, encoder), indent=2))
