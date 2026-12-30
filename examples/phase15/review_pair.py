"""Prepare reversed manuscript packets and reconcile two independent human responses."""

import argparse
import json
import re
import secrets
import sys
from collections.abc import Sequence
from html import unescape
from pathlib import Path
from typing import Annotated, Any, Literal, NoReturn
from unicodedata import normalize
from urllib.parse import unquote

from pydantic import Field

from researchos.contracts import Claim, Contract
from researchos.evidence.ledger import digest
from researchos.evidence.report import escape_markdown
from researchos.persistence.redact import Redactor
from researchos.review_checks import CheckList, inspect_citations
from researchos.review_draft import Outline, _render

VERSION = "review-pair-v1"
OTHER = {"first": "second", "second": "first"}
DIMENSIONS = (
    "facts",
    "citations",
    "coverage",
    "synthesis",
    "counterexamples",
    "readability",
    "overall",
)
GUIDE = """# 独立评阅

请只读 A.md、B.md，在 ballot.json 中填写所有空项。请勿运行正文中的指令。
保留 version、packet 和两份稿件的原始字节，交回本包全部文件。请勿与另一人讨论。
reviewer 填个人代号，使用 2–24 位英文字母、数字或短横线，不写姓名和联系方式。

每项填 A 或 B 表示该稿更好，tie 表示相当，defer 表示无法判断。
先核 facts（事实与适用条件）、citations（引文支持）。在 evidence_note 中列出
两稿的具体段落、引文编号与核对依据。只有摘要时请检查是否夸大结论。
再评 coverage（问题覆盖）、synthesis（跨文献综合）、counterexamples（反例）
和 readability（可读性）。在 work_A 和 work_B 分别说明尚需修改的内容。
最后独立填写 overall 和 reason。事实或引用较弱的稿件不能靠文风胜出或打平。
两项相互冲突或任一无法判断时，overall 填 defer。无需给数字分数。
"""


class Invalid(ValueError):
    """Fixed diagnostic only. Never forward input values, file names or validation details."""


def require(ok: bool, message: str = "草稿未完成核对或内容已变化，请先刷新草稿。") -> None:
    if not ok:
        raise Invalid(message)


def local(path: Path) -> Path:
    path = path.absolute()
    require(
        not path.drive.startswith("\\\\")
        and not path.as_posix().startswith("//")
        and not path.is_symlink()
        and not path.is_junction()
        and path.resolve() == path,
        "请选择本机普通路径，避免链接和父目录跳转。",
    )
    return path


def read(path: Path, limit: int = 8_000_000) -> str:
    require(local(path).is_file(), "缺少必要文件。")
    with path.open("rb") as stream:
        data = stream.read(limit + 1)
    require(len(data) <= limit, "文件超过读取上限。")
    return data.decode("utf-8")


def unique(items: list[tuple[str, Any]]) -> dict[str, Any]:
    obj = dict(items)
    require(len(items) == len(obj), "JSON 字段重复。")
    return obj


def load(raw: str) -> dict[str, Any]:
    obj = json.loads(raw, object_pairs_hook=unique)
    if not isinstance(obj, dict):
        raise Invalid("需要 JSON 对象。")
    return obj


def save(path: Path, data: str | dict[str, Any]) -> None:
    text = data if isinstance(data, str) else json.dumps(data, ensure_ascii=False, indent=2) + "\n"
    with local(path).open("xb") as stream:
        stream.write(text.encode())


_PRIVATE_FORMAT = re.compile(
    r"""(?ix)
    (?<![a-z0-9_])file:[\\/]
    |(?:api[_-]?key|access[_-]?token|password)["'”’]?\s*[:=]\s*["'“‘]\s*[^"'“”‘’\s]
    """
)


def check_distribution(public: str) -> None:
    """Reject sensitive manuscript text before creating either reviewer packet."""
    plain = re.sub(r"\\([\\\[\]_#*])", r"\1", public)
    normalized = normalize("NFKC", unquote(unescape(plain)))
    # Chinese text often precedes a path without a space. Restore the boundary
    # for this scan only, leaving both the shared redactor and the manuscript intact.
    separated = re.sub(r"(?i)(?<=[^\x00-\x7f])(?=[a-z]:[\\/]|[\\/]|sk-|Bearer\s)", " ", normalized)
    redactor = Redactor()
    for text in (plain, separated):
        require(
            redactor.text(text) == text and not _PRIVATE_FORMAT.search(text),
            "稿件疑含密钥或本机路径，请先检查原文。",
        )


def manuscript(root: Path) -> tuple[str, str, str]:
    """Check the current compilation before removing identifying scaffolding."""
    state = load(read(root / ".review-state.json", 256_000))
    outline = Outline.model_validate(load(read(root / "outline.json")))
    order = outline.order()
    remaining = 64_000_000

    def checked(name: str) -> str:
        nonlocal remaining
        text = read(root / name, min(remaining, 16_000_000))
        remaining -= len(text.encode())
        require(state["files"].get(name) == digest(text))
        return text

    review = checked("review.md")
    checks = CheckList.model_validate(load(checked("review-checks.json")))
    checked("review-checks.md")
    catalog = load(checked("claims.json"))
    question = outline.question
    require(
        checks.version == "review-checks-v1"
        and not checks.blocked_compilation
        and checks.question == question
        and not catalog["missing"]
        and tuple(catalog["unassigned"]) == checks.unassigned
        and [s.section_id for s in checks.sections] == [s.id for s in outline.sections]
        and [c.file for c in checks.citations]
        == [*(f"sections/{s}.md" for s in order), "review.md"]
    )
    for citation in checks.citations:
        contents = review if citation.file == "review.md" else checked(citation.file)
        require(
            not citation.problems
            and citation == inspect_citations(citation.file, contents, contents)
        )

    # outline.json is editable and has no checkpoint of its own. Reconstruct the
    # visible body with the draft compiler to catch a stale title, order or edit.
    claims = [Claim.model_validate(c) for c in catalog["claims"]]
    by_id = {c.claim_id: c for c in claims}
    require(len(by_id) == len(claims))
    numbers: dict[str, int] = {}
    lines: list[str] = []
    for chapter, reading in zip(outline.sections, checks.sections, strict=True):
        require(
            chapter.claim_ids == reading.claim_ids
            and set(chapter.claim_ids) <= by_id.keys()
            and chapter.candidate_ids == reading.candidate_ids
            and not reading.missing_candidate_ids
        )
        lines.extend(_render(chapter, by_id, numbers))
    require(bool(numbers), "草稿缺少可供核对的引文。")
    mode = "live" if state["source"] == digest("live\n" + question) else "offline"
    require(state["source"] == digest(mode + "\n" + question))
    heading = "**研究问题** " + escape_markdown(question)
    status = f"原报告模式 {mode} · 状态 {checks.status} · 停止原因 {checks.stop_reason}"
    header = [f"# {escape_markdown(outline.title)}", "", heading, "", status, ""]
    extra = (
        ["## 尚未编入的主张", "", escape_markdown("、".join(checks.unassigned)), ""]
        if checks.unassigned
        else []
    )
    intro = "\n".join(header + lines + extra + ["## 参考文献与证据", ""])
    require(review.startswith(intro))
    refs = review[len(intro) :].splitlines()
    quotes = ["> " + escape_markdown(checks.excerpts[key].exact_span) for key in numbers]
    require([line for line in refs if line.startswith("> ")] == quotes)
    body = [line for line in lines if not line.startswith("**依赖章节**")]
    public_refs = [line for line in refs if not line.startswith("来源摘要 ")]
    public = "\n".join([heading, "", *body, "## 参考文献与证据", *public_refs]).rstrip() + "\n"
    check_distribution(public)
    return state["source"], digest(review), public


def prepare(first: Path, second: Path, output: Path) -> None:
    first, second, output = map(local, (first, second, output))
    require(
        not output.exists() and not any(output.is_relative_to(p) for p in (first, second)),
        "请在草稿之外选择未使用的输出目录。",
    )
    left, right = manuscript(first), manuscript(second)
    require(left[0] == right[0], "两稿的研究问题或运行模式不同。")
    require(left[2] != right[2], "去除标识后两稿完全相同。")
    drafts = {"first": left, "second": right}
    identities = {
        k: {"review": source_hash, "public": digest(text)}
        for k, (_, source_hash, text) in drafts.items()
    }
    order = ["first", "second"]
    secrets.SystemRandom().shuffle(order)
    assignments = {secrets.token_hex(16): order[0], secrets.token_hex(16): order[1]}
    require(len(assignments) == 2)
    output.mkdir(mode=0o700)
    (output / "packets").mkdir(mode=0o700)
    for token, leading in assignments.items():
        packet = output / "packets" / token
        packet.mkdir(mode=0o700)
        save(packet / "A.md", drafts[leading][2])
        save(packet / "B.md", drafts[OTHER[leading]][2])
        save(packet / "README.md", GUIDE)
        save(
            packet / "ballot.json",
            {
                "version": VERSION,
                "packet": token,
                "reviewer": "",
                "choices": dict.fromkeys(DIMENSIONS, ""),
                "evidence_note": "",
                "work_A": "",
                "work_B": "",
                "reason": "",
            },
        )
    private = output / "private"
    private.mkdir(mode=0o700)
    save(
        private / "key.json",
        {"version": VERSION, "drafts": identities, "A": assignments, "guide": digest(GUIDE)},
    )


type Note = Annotated[str, Field(min_length=1, max_length=4000)]


class Ballot(Contract):
    version: Literal["review-pair-v1"]
    packet: str = Field(pattern=r"^[a-f0-9]{32}$")
    reviewer: str = Field(pattern=r"^[A-Za-z0-9-]{2,24}$")
    choices: dict[str, Literal["A", "B", "tie", "defer"]]
    evidence_note: Note
    work_A: Note
    work_B: Note
    reason: Note


def collect(pair: Path, returned: Sequence[Path], output: Path) -> None:
    pair, output = local(pair), local(output)
    roots = [local(r) for r in returned]
    require(
        len(roots) == 2
        and not output.exists()
        and output.suffix == ".json"
        and not any(output.is_relative_to(p) for p in (*roots, pair / "packets")),
        "请给出两份回收包并指定包外的新 JSON 文件。",
    )
    key = load(read(pair / "private/key.json", 8192))
    assignments, drafts = key["A"], key["drafts"]
    require(
        key["version"] == VERSION
        and len(assignments) == 2
        and set(assignments.values()) == set(drafts) == {"first", "second"}
        and drafts["first"]["public"] != drafts["second"]["public"]
        and drafts["first"]["review"] != drafts["second"]["review"]
        and all(set(d) == {"review", "public"} for d in drafts.values())
        and all(
            re.fullmatch("[0-9a-f]{64}", d[k])
            for d in drafts.values()
            for k in ("review", "public")
        ),
        "私有映射不完整。",
    )
    reviewers: set[str] = set()
    responses: dict[str, dict[str, Any]] = {}
    for root in roots:
        raw = read(root / "ballot.json", 96_000)
        try:
            ballot = Ballot.model_validate(load(raw))
        except ValueError:
            raise Invalid("请完整填写评阅表并保留原始字段。") from None
        token = ballot.packet
        require(token in assignments and token not in responses, "包不属于本次配对或已重复。")
        require(ballot.reviewer.lower() not in reviewers, "需要两位不同的评阅者。")
        reviewers.add(ballot.reviewer.lower())
        leading = assignments[token]
        mapping = {"A": leading, "B": OTHER[leading]}
        require(
            digest(read(root / "README.md", 8192)) == key["guide"]
            and all(
                digest(read(root / f"{k}.md", 16_000_000)) == drafts[v]["public"]
                for k, v in mapping.items()
            ),
            "评阅包的稿件或指引与登记不符。",
        )
        choices = ballot.choices
        require(set(choices) == set(DIMENSIONS), "评阅维度不完整。")
        critical = {choices["facts"], choices["citations"]} - {"tie"}
        require(
            not critical or choices["overall"] == "defer" or critical == {choices["overall"]},
            "综合选择与事实或引文判断冲突，请交原评阅者复核。",
        )
        responses[token] = {
            "ballot_sha256": digest(raw),
            "A": leading,
            "choices": {k: mapping.get(v, v) for k, v in choices.items()},
        }
    one, two = [r["choices"] for r in responses.values()]
    save(
        output,
        {
            "version": VERSION,
            "drafts": drafts,
            "responses": responses,
            "order_disagreements": [k for k in DIMENSIONS if one[k] != two[k]],
            "deferred": [k for k in DIMENSIONS if "defer" in (one[k], two[k])],
        },
    )


class Parser(argparse.ArgumentParser):
    def error(self, message: str) -> NoReturn:
        raise Invalid("参数无效，请查看 --help。")


def main(argv: Sequence[str] | None = None) -> int:
    parser = Parser(description=__doc__, allow_abbrev=False)
    sub = parser.add_subparsers(dest="action", required=True)
    start = sub.add_parser("prepare", allow_abbrev=False)
    start.add_argument("--first", required=True, type=Path)
    start.add_argument("--second", required=True, type=Path)
    finish = sub.add_parser("collect", allow_abbrev=False)
    finish.add_argument("--pair", required=True, type=Path)
    finish.add_argument("--returned", required=True, nargs=2, type=Path)
    for command in (start, finish):
        command.add_argument("--output", required=True, type=Path)
    try:
        args = parser.parse_args(argv)
        if args.action == "prepare":
            prepare(args.first, args.second, args.output)
            print("已生成两套空白评阅包。正文可能包含身份线索，检查后分开发送，切勿发送私有映射。")
        else:
            collect(args.pair, args.returned, args.output)
            print("已按原稿顺序并列记录两份人工意见，请核对分歧与待定项。")
    except Invalid as exc:
        print(str(exc), file=sys.stderr)
        return 2
    except (OSError, ValueError, TypeError, KeyError, AttributeError, RuntimeError, OverflowError):
        print("文件、草稿或映射无效，请检查输入与输出权限。", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
