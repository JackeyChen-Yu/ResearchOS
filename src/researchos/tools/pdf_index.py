"""Page-local PDF passages. Offsets always refer to the stored extracted page."""

import math
import re
import unicodedata
from collections import Counter, defaultdict
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from io import BytesIO

from researchos.contracts import SearchArgs
from researchos.tools.fulltext import FullTextError, validate_pdf
from researchos.tools.local import Fixture, Hit

EXTRACTION_VERSION = 1
MAX_PAGES = 300
MAX_TEXT = 1_200_000
WINDOW = 900
OVERLAP = 100
_WORDS = re.compile(r"[\u3400-\u9fff]+|[^\W_\u3400-\u9fff]+(?:[.]\d+)?")
_HEADING = re.compile(
    r"^(?:[1-9]\d?(?:\.\d{1,2}){0,3}\.?[ \t]+[A-Z\u3400-\u9fff].{1,70}"
    r"|(?i:abstract|introduction|related work|experiments?|results?|discussion|"
    r"limitations?|references|conclusions?|appendix|methods?|evaluation|"
    r"摘要|引言|相关工作|实验设置|方法|实验结果|讨论|结论|参考文献))$",
    re.MULTILINE,
)


def extract_pages(data: bytes) -> list[str]:
    """Keep empty page slots so that the visible page numbers never shift."""
    from pypdf import PdfReader

    validate_pdf(data)
    try:
        reader = PdfReader(BytesIO(data))
        if reader.is_encrypted:
            raise FullTextError("PDF 已加密，请先导入解密后的副本")
        if len(reader.pages) > MAX_PAGES:
            raise FullTextError(f"全文研究暂支持每篇最多 {MAX_PAGES} 页，请拆分 PDF")
        pages: list[str] = []
        size = 0
        for page in reader.pages:
            text = (page.extract_text() or "").replace("\x00", "").strip()
            size += len(text)
            if len(text) > 50_000 or size > MAX_TEXT:
                raise FullTextError("PDF 文字过多，请拆分文件后再试")
            pages.append(text)
    except FullTextError:
        raise
    except Exception:
        raise FullTextError("无法解析 PDF，请确认文件完整且包含可复制的文字") from None
    if not any(pages):
        raise FullTextError("PDF 没有可提取的文字，扫描件请先进行 OCR")
    return pages


def terms(text: str) -> Iterator[str]:
    text = unicodedata.normalize("NFKC", text).casefold()
    text = re.sub(r"(?<=[a-z])-\s*\n(?=[a-z])", "", text)
    for token in _WORDS.findall(text):
        if "\u3400" <= token[0] <= "\u9fff" and len(token) > 1:
            yield from (token[i : i + 2] for i in range(len(token) - 1))
        else:
            yield token


def windows(text: str, start: int, stop: int) -> Iterator[tuple[int, int]]:
    while start < stop:
        end = min(start + WINDOW, stop)
        if end < stop:
            split = max(text.rfind(c, start + WINDOW * 2 // 3, end) for c in ("\n", ".", "。"))
            if split < 0:
                split = text.rfind(" ", end - 60, end)
            if split >= 0:
                end = split + 1
        left = start + len(text[start:end]) - len(text[start:end].lstrip())
        right = start + len(text[start:end].rstrip())
        if left < right:
            yield left, right
        if end == stop:
            return
        start = end - OVERLAP
        # Keep English words intact without requiring spaces in CJK text.
        boundary = text.rfind(" ", start - 36, start)
        if boundary >= 0:
            start = boundary + 1


@dataclass(frozen=True)
class Passage:
    doc: Fixture
    start: int
    end: int
    section: str | None
    length: int


class PDFIndex:
    """Read-only BM25 index shared by all research workers of one run."""

    def __init__(self, documents: Sequence[Fixture]):
        self.versions: dict[str, str] = {}
        self.titles: dict[str, str] = {}
        self.passages: list[Passage] = []
        self.postings: dict[str, list[tuple[int, int]]] = defaultdict(list)
        headings: dict[str, str | None] = {}
        for doc in documents:
            if not doc.pdf:
                raise ValueError("全文检索不能混入其他类型语料")
            key = doc.pdf.paper_id
            if self.versions.setdefault(key, doc.pdf.sha256) != doc.pdf.sha256:
                raise ValueError("同篇论文有多个 PDF 版本")
            self.titles[key] = doc.title
            section = headings.get(key)
            left = 0
            for match in _HEADING.finditer(doc.text):
                if left < match.start():
                    self._add(doc, left, match.start(), section)
                left, section = match.start(), match.group()
            headings[key] = section
            self._add(doc, left, len(doc.text), section)
        self.average = sum(p.length for p in self.passages) / max(1, len(self.passages))

    def _add(self, doc: Fixture, left: int, stop: int, section: str | None) -> None:
        for start, end in windows(doc.text, left, stop):
            counts = Counter(terms(doc.text[start:end]))
            if not counts:
                continue
            index = len(self.passages)
            self.passages.append(Passage(doc, start, end, section, counts.total()))
            for word, freq in counts.items():
                self.postings[word].append((index, freq))

    def search(self, query: SearchArgs) -> tuple[Hit, ...]:
        words = tuple(dict.fromkeys(terms(" ".join(query.terms))))[:48]
        scores: dict[int, float] = defaultdict(float)
        matched: dict[int, list[str]] = defaultdict(list)
        for word in words:
            postings = self.postings.get(word, ())
            idf = math.log1p((len(self.passages) - len(postings) + 0.5) / (len(postings) + 0.5))
            for i, freq in postings:
                length = self.passages[i].length
                norm = 1.2 * (0.25 + 0.75 * length / self.average)
                scores[i] += idf * freq * 2.2 / (freq + norm)
                matched[i].append(word)
        # Give every matching paper its best passage before filling by score.
        first: dict[str, int] = {}
        others: list[int] = []
        for i in sorted(scores, key=lambda j: (-scores[j], j)):
            if query.match == "all" and len(matched[i]) != len(words):
                continue
            pdf = self.passages[i].doc.pdf
            assert pdf
            if pdf.paper_id in first:
                others.append(i)
            else:
                first[pdf.paper_id] = i
        return tuple(
            Hit(
                document=p.doc,
                start=p.start,
                end=p.end,
                section=p.section,
                matched_terms=tuple(matched[i]),
                score=round(scores[i] * 1000),
            )
            for i in [*first.values(), *others][: query.limit]
            for p in (self.passages[i],)
        )
