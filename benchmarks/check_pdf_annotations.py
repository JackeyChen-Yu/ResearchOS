"""Prepare manual annotations or verify their PDF anchors. No grading or model calls."""

import argparse
import json
import re
from hashlib import sha256
from pathlib import Path
from typing import Literal

from local_workspace import write_workspace
from pydantic import ConfigDict, Field, StrictBool, ValidationError
from run_pdf_comparison import AnnotationReceipt, Case

from researchos.contracts import Contract
from researchos.evidence.ledger import digest
from researchos.tools.pdf_index import EXTRACTION_VERSION, extract_pages

type Pages = dict[str, list[str]]
MAX_MATCHES = 20
WORKSPACE_HTML = Path(__file__).with_name("pdf_annotation.html")
PAYLOAD_MARKER = "__RESEARCHOS_ANNOTATION_DATA__"


class Anchor(Contract):
    # Quotes must retain whitespace exactly as extracted.
    model_config = ConfigDict(str_strip_whitespace=False)
    arxiv: str
    page: int = Field(strict=True, ge=1)
    start: int = Field(strict=True, ge=0)
    end: int = Field(strict=True, ge=1)
    excerpt_sha256: str | None = Field(None, pattern=r"^[0-9a-f]{64}$")
    quote: str | None = None

    def check(self, pages: Pages) -> str:
        text = page_text(pages, self.arxiv, self.page)
        if not self.start < self.end <= len(text):
            raise ValueError("锚点须为页内非空字符区间 [start, end)")
        excerpt = text[self.start : self.end]
        if not excerpt.strip() or (self.quote is None and self.excerpt_sha256 is None):
            raise ValueError("每个锚点须提供非空原文 quote 或 excerpt_sha256")
        checksum = digest(excerpt)
        if (self.quote is not None and self.quote != excerpt) or (
            self.excerpt_sha256 is not None and self.excerpt_sha256 != checksum
        ):
            raise ValueError("锚点原文或摘要与指定页的字符区间不一致")
        return checksum


class Fact(Contract):
    text: str = Field(min_length=1)
    evidence: tuple[Anchor, ...] = Field(min_length=1)


class Condition(Fact):
    comparable: StrictBool


class Annotations(Contract):
    case: Case
    extraction_version: int = Field(strict=True)
    status: Literal["human_reviewed"]
    reviewer_id: str = Field(min_length=1)
    facts: tuple[Fact, ...] = Field(min_length=1)
    conditions: tuple[Condition, ...] = Field(min_length=1)


def load_pages(case: Case, paths: list[Path]) -> Pages:
    if len(paths) != len(case.papers):
        raise ValueError("请按题目顺序提供每篇论文的原版 PDF")
    pages = {}
    for paper, path in zip(case.papers, paths, strict=True):
        raw = path.read_bytes()
        if sha256(raw).hexdigest() != paper.sha256:
            raise ValueError("PDF 原件摘要或顺序与题目不符")
        pages[paper.arxiv] = extract_pages(raw)
    return pages


def page_text(pages: Pages, arxiv: str, page: int) -> str:
    if arxiv not in pages or not 1 <= page <= len(pages[arxiv]):
        raise ValueError("论文标识或物理页码超出题目范围")
    return pages[arxiv][page - 1]


def show_page(text: str) -> dict[str, object]:
    """Offsets refer to extracted Unicode characters, including intervening line breaks."""
    start = 0
    lines = []
    for line in text.splitlines(keepends=True):
        quote = line.rstrip("\r\n")
        lines.append(
            {
                "start": start,
                "end": start + len(quote),
                "quote": quote,
                "excerpt_sha256": digest(quote),
            }
        )
        start += len(line)
    return {"length": len(text), "lines": lines}


def find_anchors(
    pages: Pages, arxiv: str, text: str, on_page: int | None = None
) -> dict[str, object]:
    """Match literal text on one physical page at a time, preserving original offsets."""
    if arxiv not in pages:
        raise ValueError("论文标识不在题目范围内")
    words = text.split()
    if not words:
        raise ValueError("引文不能为空或仅含空白")
    if sum(map(len, words)) < 4:
        raise ValueError("引文过短，请提供至少 4 个非空白字符")
    # Look ahead to count overlapping occurrences, even after the display limit.
    literal = r"\s+".join(map(re.escape, words))
    pattern = re.compile(f"(?=({literal}))")
    numbers = (on_page,) if on_page is not None else range(1, len(pages[arxiv]) + 1)
    matches = []
    count = 0
    for number in numbers:
        original = page_text(pages, arxiv, number)
        for match in pattern.finditer(original):
            count += 1
            if count <= MAX_MATCHES:
                start, end = match.span(1)
                anchor = Anchor(
                    arxiv=arxiv,
                    page=number,
                    start=start,
                    end=end,
                    excerpt_sha256=digest(original[start:end]),
                )
                matches.append(anchor.model_dump(exclude_none=True))
    return {
        "status": "not_found" if not count else "unique" if count == 1 else "ambiguous",
        "match_count": count,
        "truncated": count > len(matches),
        "matches": matches,
    }


def draft_template(case: Case) -> dict[str, object]:
    anchors = [
        {"arxiv": p.arxiv, "page": None, "start": None, "end": None, "excerpt_sha256": None}
        for p in case.papers
    ]
    return {
        "case": case.model_dump(mode="json"),
        "extraction_version": EXTRACTION_VERSION,
        "status": "draft",
        "reviewer_id": "",
        "facts": [{"text": "", "evidence": [a]} for a in anchors],
        "conditions": [{"text": "", "comparable": None, "evidence": anchors}],
    }


def template(case: Case, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("x", encoding="utf-8", newline="\n") as stream:
        stream.write(json.dumps(draft_template(case), ensure_ascii=False, indent=2) + "\n")


def workspace(case: Case, pages: Pages, path: Path) -> None:
    """Embed only a blank draft and extracted pages in an inert JSON script element."""
    write_workspace(
        WORKSPACE_HTML, PAYLOAD_MARKER, {"template": draft_template(case), "pages": pages}, path
    )


def check(case: Case, pages: Pages, raw: bytes) -> dict[str, object]:
    doc = Annotations.model_validate_json(raw)
    if doc.case != case or doc.extraction_version != EXTRACTION_VERSION:
        raise ValueError("题目、论文或文本提取版本与模板不一致")
    papers = {paper.arxiv for paper in case.papers}
    covered = set()
    for fact in doc.facts:
        owners = {a.arxiv for a in fact.evidence}
        if len(owners) != 1:
            raise ValueError("每条事实只能引用同一篇论文")
        covered.update(owners)
    if covered != papers:
        raise ValueError("每篇论文至少需要一条带证据的事实")
    if any({a.arxiv for a in item.evidence} != papers for item in doc.conditions):
        raise ValueError("每条可比性说明均须引用全部论文")
    checksums = [a.check(pages) for item in (*doc.facts, *doc.conditions) for a in item.evidence]
    return AnnotationReceipt(
        scope="anchors_only",
        case_sha256=case.fingerprint(),
        extraction_version=EXTRACTION_VERSION,
        annotations_sha256=sha256(raw).hexdigest(),
        papers=len(papers),
        facts=len(doc.facts),
        conditions=len(doc.conditions),
        anchors=len(checksums),
        unique_excerpts=len(set(checksums)),
    ).model_dump(mode="json")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--case", type=Path, required=True)
    parser.add_argument("--pdf", type=Path, action="append", required=True)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--template", type=Path, help="新建空白人工标注文件，不覆盖已有文件")
    mode.add_argument("--workspace", type=Path, help="新建包含论文全文的本地标注工作页 .local.html")
    mode.add_argument("--annotations", type=Path, help="仅核对标注格式和出处，不认证身份或判断结论")
    mode.add_argument("--page", nargs=2, metavar=("ARXIV", "PAGE"), help="本地显示物理页和字符区间")
    mode.add_argument(
        "--find",
        nargs=2,
        metavar=("ARXIV", "TEXT"),
        help="逐页定位引文，至少 4 个非空白字符。只返回候选锚点，不自动选择",
    )
    parser.add_argument(
        "--on-page", type=int, metavar="N", help="限定 --find 的物理页码，从 1 开始"
    )
    args = parser.parse_args(argv)
    if args.on_page is not None and not args.find:
        parser.error("--on-page 仅可与 --find 一起使用")
    try:
        case = Case.model_validate_json(args.case.read_bytes())
        pages = load_pages(case, args.pdf)
        if args.template:
            template(case, args.template)
            result: dict[str, object] = {"status": "draft", "papers": len(pages)}
        elif args.workspace:
            workspace(case, pages, args.workspace)
            result = {"status": "draft", "papers": len(pages), "local_only": True}
        elif args.find:
            arxiv, text = args.find
            result = find_anchors(pages, arxiv, text, on_page=args.on_page)
        elif args.page:
            arxiv, number = args.page
            if not number.isdecimal():
                raise ValueError("物理页码须为从 1 开始的整数")
            page = int(number)
            result = {"arxiv": arxiv, "page": page, **show_page(page_text(pages, arxiv, page))}
        else:
            result = check(case, pages, args.annotations.read_bytes())
    except ValidationError as exc:
        error = exc.errors()[0]
        field = ".".join(map(str, error["loc"]))
        parser.error(f"题目或人工标注的字段校验失败 {field} ({error['type']})")
    except FileExistsError:
        parser.error("目标文件已存在，请选择新路径")
    except OSError:
        parser.error("无法读写题目、PDF 或标注文件")
    except ValueError as exc:
        parser.error(str(exc))
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return int(bool(args.find) and result["status"] != "unique")


if __name__ == "__main__":
    raise SystemExit(main())
