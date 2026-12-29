"""Page-local PDF passages. Offsets always refer to the stored extracted page."""

import re
import unicodedata
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from io import BytesIO

from researchos.contracts import Evidence, SearchArgs, Task, TaskResult
from researchos.evidence.ledger import pdf_page_identity, span_evidence_id
from researchos.tools.fulltext import FullTextError, validate_pdf
from researchos.tools.local import Fixture, Hit, RankedSearch, Ranking
from researchos.tools.ranking import BM25

EXTRACTION_VERSION = 1
CONTEXT_POLICY = "pdf-rank-then-coverage-v2"
STUDY_CONTEXT_POLICY = "pdf-task-and-table-coverage-v1"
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
_QUANTITATIVE_GOAL = re.compile(
    r"数值|资源|预算|准确率|得分|指标|(?:\b(?:accuracy|score|budget|compute|"
    r"measurements?|metrics?|throughput|latency|resources?|numeric(?:al)?)\b)",
    re.IGNORECASE,
)
_TABLE = re.compile(r"(?:\btable\s+|表\s*)[A-Z]?\d+\b", re.IGNORECASE)
_MEASUREMENT = re.compile(r"\d+\.\d+|\d+\s*%|±\s*\d")
_RESOURCE = re.compile(r"\b(?:core|gpu|tpu)[\s-]*(?:hours?|days?)\b", re.IGNORECASE)
_TEST_RESULT = re.compile(r"测试集|\btest[ -](?:sets?|scores?|results?)\b", re.IGNORECASE)
_DEV_RESULT = re.compile(r"开发集|\b(?:dev(?:elopment)?|validation)[ -]sets?\b", re.IGNORECASE)
_METHOD_TARGET = re.compile(r"如何|机制|原理|方法|\b(?:how|mechanisms?|methods?)\b", re.IGNORECASE)
_METHOD_SECTION = re.compile(
    r"^(?:\d+(?:\.\d+)*\.?\s+)?(?:(?:our|the|proposed)\s+)?"
    r"(?:models?|methods?|methodology|model architecture|approach|方法)(?:\s|$)",
    re.IGNORECASE,
)
_TRAINING_TARGET = re.compile(
    r"训练(?:时)?(?:考虑|使用|所用|检索)[^。；，]{0,22}(?:片段|文档|段落)"
    r"|(?:训练|微调)[^。；，]{0,18}(?:显存|硬件)"
    r"|\btrain(?:ing)?\b[^.;]{0,36}\b(?:memory|vram|hardware|passages?|documents?)\b",
    re.IGNORECASE,
)
_TRAINING_SETUP = re.compile(
    r"(?:\b(?:during training|at training time|for training|training memory|vram|gpu memory)\b)"
    r".{0,160}(?:\btop[ -]*k\b|\bk\s*[∈=]|\d[\d.]*\s*(?:GB|TB)\b|\d+\s+(?:passages?|documents?)\b)"
    r"|\b(?:finetun\w+|fine-tun\w+)\b.{0,90}\b\d+[\d.]*\s*(?:GB|TB)\s+GPU\b",
    re.IGNORECASE,
)


@contextmanager
def _parsing() -> Iterator[None]:
    # Keep cancellation checks outside the parser error boundary.
    try:
        yield
    except FullTextError:
        raise
    except Exception:
        raise FullTextError("无法解析 PDF，请确认文件完整且包含可复制的文字") from None


def extract_pages(data: bytes, *, check: Callable[[], None] | None = None) -> list[str]:
    """Keep empty page slots so that the visible page numbers never shift."""
    from pypdf import PdfReader

    if check:
        check()
    validate_pdf(data)
    with _parsing():
        reader = PdfReader(BytesIO(data))
        if reader.is_encrypted:
            raise FullTextError("PDF 已加密，请先导入解密后的副本")
        count = len(reader.pages)
        if count > MAX_PAGES:
            raise FullTextError(f"全文研究暂支持每篇最多 {MAX_PAGES} 页，请拆分 PDF")
    pages: list[str] = []
    size = 0
    for index in range(count):
        if check:
            check()
        with _parsing():
            text = (reader.pages[index].extract_text() or "").replace("\x00", "").strip()
        size += len(text)
        if len(text) > 50_000 or size > MAX_TEXT:
            raise FullTextError("PDF 文字过多，请拆分文件后再试")
        pages.append(text)
    if check:
        check()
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


def query_terms(text: str) -> tuple[str, ...]:
    """Use the first 48 distinct PDF terms in their actual scoring order."""
    return tuple(dict.fromkeys(terms(text)))[:48]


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
    evidence_id: str


def cover_papers(
    order: Sequence[int],
    passages: Sequence[Passage],
    *,
    matched: Mapping[int, list[str]] | None = None,
) -> list[int]:
    """Keep an initial result per paper, then a table with strong term coverage where available."""
    first: dict[str, int] = {}
    others: list[int] = []
    tables: dict[str, int] = {}
    native: dict[tuple[str, int, int], int] = {}
    for i in order:
        pdf = passages[i].doc.pdf
        assert pdf
        if pdf.paper_id not in first:
            first[pdf.paper_id] = i
            continue
        others.append(i)
        if not matched or pdf.table_index is None:
            continue
        top = first[pdf.paper_id]
        top_page = passages[top].doc.pdf
        assert top_page
        count = len(matched.get(i, ()))
        if count < max(2, min(3, len(matched.get(top, ())))):
            continue
        if pdf.native_table_text:
            key = (pdf.paper_id, pdf.page, pdf.table_index)
            previous = native.get(key)
            if previous is None or count > len(matched.get(previous, ())):
                native[key] = i
        if top_page.table_index is not None:
            continue
        previous = tables.get(pdf.paper_id)
        if previous is None or count > len(matched.get(previous, ())):
            tables[pdf.paper_id] = i
    promoted: set[int] = set()
    if matched:
        for paper, top in first.items():
            best = tables.get(paper, top)
            pdf = passages[best].doc.pdf
            assert pdf
            if pdf.table_index is None or (best == top and pdf.native_table_text):
                continue
            original = native.get((paper, pdf.page, pdf.table_index))
            if original is not None and len(matched.get(original, ())) >= len(
                matched.get(best, ())
            ):
                best = original
            promoted.add(best)
    return [
        *first.values(),
        *[i for i in others if i in promoted],
        *[i for i in others if i not in promoted],
    ]


def cover_study_requirements(
    ordered: list[int], passages: Sequence[Passage], matched: Mapping[int, list[str]], goal: str
) -> list[int]:
    """Reserve matches for explicit study goals within the same search budget."""
    wants_test = bool(_TEST_RESULT.search(goal))
    wants_training = bool(_TRAINING_TARGET.search(goal))
    wants_method = bool(_METHOD_TARGET.search(goal))
    if not (wants_test or wants_training or wants_method):
        return ordered
    papers: set[str] = set()
    test: dict[str, int] = {}
    training: dict[str, int] = {}
    methods: dict[str, int] = {}
    for index in ordered:
        span = passages[index]
        pdf = span.doc.pdf
        assert pdf
        paper = pdf.paper_id
        papers.add(paper)
        if len(matched.get(index, ())) < 2:
            continue
        text = span.doc.text[span.start : span.end]
        if wants_test and pdf.table_index is not None and is_test_result_table(text):
            test.setdefault(paper, index)
        elif pdf.table_index is None:
            if wants_training and _TRAINING_SETUP.search(" ".join(text.split())):
                training.setdefault(paper, index)
            if wants_method and _METHOD_SECTION.search(span.section or ""):
                methods.setdefault(paper, index)
    first = ordered[: len(papers)]
    return list(
        dict.fromkeys((*first, *test.values(), *training.values(), *methods.values(), *ordered))
    )


def is_test_result_table(text: str) -> bool:
    opening = " ".join(text.splitlines()[:2])
    return bool(_TEST_RESULT.search(opening) and not _DEV_RESULT.search(opening))


def pdf_context_limit(paper_count: int) -> int:
    return 12 if paper_count == 3 else 8


def select_pdf_evidence(
    entries: Sequence[Evidence],
    results: Sequence[TaskResult],
    limit: int,
    *,
    preferred: Sequence[str] = (),
) -> tuple[Evidence, ...]:
    by_id = {item.evidence_id: item for item in entries}
    owners = {item.evidence_id: item.source_id for item in entries}
    return tuple(by_id[key] for key in select_pdf_ids(owners, results, limit, preferred=preferred))


def study_context_priorities(
    entries: Sequence[Evidence],
    tasks: Sequence[tuple[Task, TaskResult]],
    *,
    structured_only: bool = False,
    prefer_requirements: bool = False,
) -> tuple[str, ...]:
    """Reserve returned evidence per task, including measurable results where requested."""
    by_id = {item.evidence_id: item for item in entries}
    tables: dict[str, int] = {}
    for item in entries:
        span = item.exact_span
        values = len(_MEASUREMENT.findall(span))
        if item.locator.table_index is not None:
            tables[item.evidence_id] = 8 + min(values, 6) + 2 * bool(_RESOURCE.search(span))
        elif not structured_only and values >= 2 and _TABLE.search(span):
            tables[item.evidence_id] = min(values, 6) + 2 * bool(_RESOURCE.search(span))

    representatives: list[str] = []
    measurements: list[str] = []
    requirements: list[str] = []
    for task, result in tasks:
        groups: dict[str, list[str]] = {}
        for key in result.evidence_ids:
            if excerpt := by_id.get(key):
                groups.setdefault(excerpt.source_id, []).append(key)
        goal = f"{task.objective} {task.acceptance}"
        quantitative = _QUANTITATIVE_GOAL.search(goal) is not None or (
            structured_only and ("结果" in goal or "result" in goal.casefold())
        )
        wants_test = prefer_requirements and bool(_TEST_RESULT.search(goal))
        wants_dev = wants_test and bool(_DEV_RESULT.search(goal))
        wants_method = prefer_requirements and bool(_METHOD_TARGET.search(task.objective))
        for hits in groups.values():
            representatives.append(hits[0])
            if wants_test:
                test = next(
                    (
                        key
                        for key in hits
                        if by_id[key].locator.table_index is not None
                        and is_test_result_table(by_id[key].exact_span)
                    ),
                    None,
                )
                if test:
                    requirements.append(test)
                    if wants_dev:
                        other_table = next(
                            (
                                key
                                for key in hits
                                if by_id[key].locator.table_index is not None
                                and not is_test_result_table(by_id[key].exact_span)
                            ),
                            None,
                        )
                        if other_table:
                            requirements.append(other_table)
            if prefer_requirements and _TRAINING_TARGET.search(goal):
                training = next(
                    (
                        key
                        for key in hits
                        if by_id[key].locator.table_index is None
                        and _TRAINING_SETUP.search(" ".join(by_id[key].exact_span.split()))
                    ),
                    None,
                )
                if training:
                    requirements.append(training)
            if wants_method:
                method = next(
                    (
                        key
                        for key in hits
                        if _METHOD_SECTION.search(by_id[key].locator.section or "")
                    ),
                    None,
                )
                if method:
                    requirements.append(method)
            if quantitative:
                winner = max(hits, key=lambda key: tables.get(key, 0))
                if winner in tables:
                    measurements.append(winner)
    if structured_only and not (requirements or measurements):
        return ()
    return tuple(dict.fromkeys((*requirements, *measurements, *representatives)))


def select_pdf_ids(
    owners: Mapping[str, str],
    results: Sequence[TaskResult],
    limit: int,
    *,
    preferred: Sequence[str] = (),
) -> tuple[str, ...]:
    """Interleave by rank across queries, reserving document coverage once per context."""
    if limit <= 0:
        return ()
    active = [result for result in results if result.evidence_ids]
    # A cached or resumed run can lack pre-promotion ranks. Use its original
    # interleaving for the entire set instead of mixing two ranking policies.
    ranked = all(result.relevance_ranks for result in active)
    positions = []
    for task, result in enumerate(active):
        for i, key in enumerate(result.evidence_ids):
            if key in owners:
                rank = result.relevance_ranks[i] if ranked else i + 1
                positions.append((rank, task, key))
    order = dict.fromkeys(key for _, _, key in sorted(positions))
    if preferred:
        order = dict.fromkeys((*(key for key in preferred if key in order), *order))
    first: dict[str, str] = {}
    for key in order:
        first.setdefault(owners[key], key)
    kept = set(first.values())
    for key in order:
        if len(kept) >= limit:
            break
        kept.add(key)
    return tuple(key for key in order if key in kept)[:limit]


class PDFIndex:
    """Read-only BM25 index shared by all research workers of one run."""

    def __init__(self, documents: Sequence[Fixture], *, check: Callable[[], None] | None = None):
        self.versions: dict[str, str] = {}
        self.titles: dict[str, str] = {}
        self.passages: list[Passage] = []
        self.bm25 = BM25()
        self.postings = self.bm25.postings
        headings: dict[str, str | None] = {}
        for doc in documents:
            if check:
                check()
            if not doc.pdf:
                raise ValueError("全文检索不能混入其他类型语料")
            key = doc.pdf.paper_id
            if self.versions.setdefault(key, doc.pdf.sha256) != doc.pdf.sha256:
                raise ValueError("同篇论文有多个 PDF 版本")
            self.titles[key] = doc.title
            # Windows share one immutable page snapshot, even across concurrent searches.
            _, _, snapshot_id = pdf_page_identity(doc)
            if doc.pdf.table_index is not None:
                label = (
                    "PDF 表格 · 原生文字" if doc.pdf.native_table_text else "PDF 表格 · 版面重建"
                )
                self._add(doc, snapshot_id, 0, len(doc.text), label, check)
                continue
            section = headings.get(key)
            left = 0
            for match in _HEADING.finditer(doc.text):
                if left < match.start():
                    self._add(doc, snapshot_id, left, match.start(), section, check)
                left, section = match.start(), match.group()
            headings[key] = section
            self._add(doc, snapshot_id, left, len(doc.text), section, check)
        self.average = self.bm25.average

    def _add(
        self,
        doc: Fixture,
        snapshot_id: str,
        left: int,
        stop: int,
        section: str | None,
        check: Callable[[], None] | None,
    ) -> None:
        spans = (
            ((left, stop),)
            if doc.pdf and doc.pdf.table_index is not None
            else windows(doc.text, left, stop)
        )
        for start, end in spans:
            if check:
                check()
            tokens = list(terms(doc.text[start:end]))
            if not tokens:
                continue
            self.bm25.add(tokens)
            self.passages.append(
                Passage(
                    doc,
                    start,
                    end,
                    section,
                    len(tokens),
                    span_evidence_id(snapshot_id, start, end),
                )
            )

    def search(self, query: SearchArgs) -> tuple[Hit, ...]:
        return self.search_ranked(query).hits

    def search_ranked(
        self,
        query: SearchArgs,
        *,
        check: Callable[[], None] | None = None,
        paper_ids: tuple[str, ...] | None = None,
        study_goal: str = "",
    ) -> RankedSearch:
        words = query_terms(" ".join(query.terms))
        scores, matched = self.bm25.search_with_matches(
            words, require_all=query.match == "all", check=check
        )
        raw = sorted(scores, key=lambda j: (-scores[j], j))
        if paper_ids is not None:
            raw = [
                i for i in raw if (pdf := self.passages[i].doc.pdf) and pdf.paper_id in paper_ids
            ]
        ranks = {idx: pos for pos, idx in enumerate(raw, 1)} if len(self.versions) > 1 else {}
        ordered = cover_papers(raw, self.passages, matched=matched)
        if study_goal:
            ordered = cover_study_requirements(ordered, self.passages, matched, study_goal)
        ids = tuple(self.passages[i].evidence_id for i in ordered)
        hits = tuple(
            Hit(
                document=p.doc,
                start=p.start,
                end=p.end,
                section=p.section,
                matched_terms=tuple(matched[i]),
                score=round(scores[i] * 1000),
                relevance_rank=ranks.get(i),
            )
            for i in ordered[: query.limit]
            for p in (self.passages[i],)
        )
        return RankedSearch(
            hits=hits,
            ranking=Ranking(
                method="pdf_bm25",
                candidate_ids=ids,
                returned_ids=ids[: query.limit],
                relevance_ranks=tuple(ranks[i] for i in ordered[: query.limit]) if ranks else (),
                limit=query.limit,
            ),
        )
