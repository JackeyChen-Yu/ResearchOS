"""Page-local PDF passages. Offsets always refer to the stored extracted page."""

import re
import unicodedata
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from io import BytesIO

from researchos.contracts import Evidence, SearchArgs, Task, TaskResult
from researchos.evidence.ledger import pdf_page_identity, span_evidence_id
from researchos.tools.component_evidence import component_choices
from researchos.tools.experimental_setup import setup_candidates
from researchos.tools.fulltext import FullTextError, validate_pdf
from researchos.tools.inference_cost import cost_choices, row_leads
from researchos.tools.local import Fixture, Hit, RankedSearch, Ranking
from researchos.tools.mechanism_targets import mechanism_choices
from researchos.tools.method_targets import method_target_score
from researchos.tools.procedure import (
    METHOD_HITS,
    STANDARD_HITS,
    concept_key,
    mentions_procedure,
    procedure_matches,
    procedure_terms,
)
from researchos.tools.ranking import BM25
from researchos.tools.result_rows import named_pair, named_result, ranked_rows, requested_captions
from researchos.tools.scoped_targets import scoped_choices
from researchos.tools.table_targets import Window as _StudySpan
from researchos.tools.table_targets import split_table_ids, table_targets
from researchos.tools.training_evidence import (
    TRAINING_DEPTH,
    corpus_lead,
    training_choices,
)

EXTRACTION_VERSION = 1
CONTEXT_POLICY = "pdf-rank-then-coverage-v2"
STUDY_CONTEXT_POLICY = "pdf-task-and-table-coverage-v1"
PROCEDURE_CONTEXT_POLICY = "pdf-procedure-cost-pair-v12"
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

# Opt-in native PDF targets. Keep these separate from the older selectors so
# resumed studies retain the evidence policy committed to by their request.
_NATIVE_TEST = re.compile(
    r"测试(?:集|结果|分数|表现|性能|数据|指标|准确率)|"
    r"\btest\b|\btest(?:ing)?[\s-]*(?:sets?|results?|scores?|data|splits?|performance|accuracy)\b",
    re.IGNORECASE,
)
_NATIVE_DEV = re.compile(
    r"开发集|验证集|\b(?:dev(?:elopment)?|validation)\b",
    re.IGNORECASE,
)
_CELL = re.compile(r"(?<![a-zA-Z0-9.])(?:\d+(?:\.\d+)?|\.\d+)%?(?![a-zA-Z0-9])")
_SEPARATOR = re.compile(r"[\s|/±,·*†−–—+-]+")
_BUDGET_HEADER = re.compile(
    r"\b(?:bsz|batch(?:[ -]*size)?)\b|批(?:次|量|处理)?(?:大小|规模|尺寸)", re.IGNORECASE
)
_SCALED_PAIR = re.compile(r"(?<!\w)\d+(?:[.,]\d+)*[kKmM]?\s+\d+(?:[.,]\d+)*[kKmM]\b")
_BATCH = (
    r"(?:\b(?:mini[\s-]?)?batch(?:es)?(?:[\s-]*sizes?)?\b|批(?:次|量|处理)?(?:大小|规模|尺寸)|每批)"
)
_STEPS = r"(?:\b(?:steps?|updates?|epochs?|iterations?)\b|步数|迭代次数|轮数|训练步)"
_BUDGET_GOAL = re.compile(
    rf"{_BATCH}|{_STEPS}|\bbsz\b|(?:训练|微调).{{0,12}}(?:预算|设置|配置|开销)|"
    r"\b(?:pre[\s-]?)?train(?:ing)?\s+(?:budget|schedule|settings?|configuration)\b",
    re.IGNORECASE,
)
_VALUE = r"\d[\d,.]*(?:[kKmM])?"
_LINK = r"\s*(?:of|was|is|=|:|为|是|设为|大小为)?\s*"
_BATCH_VALUE = re.compile(
    rf"{_BATCH}{_LINK}{_VALUE}|{_VALUE}\s+(?:tokens?|sequences?|examples?)\s+per\s+batch\b",
    re.IGNORECASE,
)
_STEP_VALUE = re.compile(
    rf"{_VALUE}\s*(?:(?:training|optimization|gradient|update|total)\s+)?"
    rf"(?:steps?|updates?|epochs?|iterations?)\b|{_VALUE}\s*(?:个)?(?:训练|优化|迭代)?(?:步|轮)"
    rf"|{_STEPS}{_LINK}{_VALUE}",
    re.IGNORECASE,
)


def _data_width(line: str) -> int:
    """Count adjacent numeric columns, ignoring a single score or a year in prose."""
    if len(line) > 240:
        return 0
    cells = list(_CELL.finditer(line))
    if len(cells) < 2 or line[cells[-1].end() :].strip(" -—–|†*"):
        return 0
    width = 1
    for left, right in reversed(list(zip(cells[:-1], cells[1:], strict=True))):
        if not _SEPARATOR.fullmatch(line[left.end() : right.start()]):
            break
        width += 1
    return width if width > 1 and cells[-width].start() <= 80 else 0


type _Score = tuple[int, ...]
type _Picks[T] = dict[str, tuple[_Score, T]]


def _retain[T](picks: _Picks[T], key: str, score: _Score, item: T) -> None:
    # Preserve original retrieval order on ties.
    if key not in picks or score > picks[key][0]:
        picks[key] = score, item


def _table_features(
    text: str, target: set[str], *, protocols: set[str] | None = None
) -> tuple[str, _Score] | None:
    """Score table headers and captions, not split names elsewhere in the paragraph."""
    text = unicodedata.normalize("NFKC", text)
    if not (_NATIVE_TEST.search(text) or _NATIVE_DEV.search(text) or protocols):
        return None
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    # A window may end with a fragment of the next table. A caption or a
    # paragraph boundary separates it from the preceding measurements.
    blocks: list[dict[int, int]] = []
    previous = -1
    for i, line in enumerate(lines):
        width = _data_width(line)
        if not width:
            continue
        if (
            not blocks
            or i - previous > 3
            or any(
                _TABLE.match(middle) or middle.endswith((".", "。"))
                for middle in lines[previous + 1 : i]
            )
        ):
            blocks.append({})
        blocks[-1][i] = width
        previous = i
    if not blocks:
        return None
    if protocols:
        return _protocol_table(lines, blocks, target, protocols)
    rows = max(blocks, key=lambda block: sum(block.values()))
    headers = set()
    for row in rows:
        for i in range(row - 1, max(-1, row - 4), -1):
            if _TABLE.match(lines[i]):
                headers.add(i)
                break
            if i in rows or len(lines[i]) > 130 or lines[i].endswith((".", "。")):
                break
            headers.add(i)
        if row + 1 < len(lines) and _TABLE.match(lines[row + 1]):
            headers.add(row + 1)
    if len(rows) < 2 and not any(_TABLE.match(lines[i]) for i in headers):
        return None
    header = " ".join(lines[i] for i in sorted(headers))
    test, dev = _NATIVE_TEST.search(header), _NATIVE_DEV.search(header)
    if not (test or dev):
        return None
    split = "mixed" if test and dev else "test" if test else "dev"
    specific = target.intersection(terms(header)) - _GENERIC_HEADINGS
    return split, (len(specific), sum(rows.values()), max(rows.values()))


_GENERIC_HEADINGS = frozenset(
    "test dev development validation set scores results the and on of for in to model models "
    "测试 开发 验证 结果 试集 发集 证集".split()
)


def _native_result_table(text: str) -> str | None:
    table = _table_features(text, set())
    return table[0] if table else None


def _native_choices[T](found: _Picks[T], wants_dev: bool, structured_test: bool) -> tuple[T, ...]:
    # A mixed table is useful to compare splits, but must not displace an
    # unambiguous test table when only test performance has been requested.
    if (
        wants_dev
        and "mixed" in found
        and ("test" not in found or found["mixed"][0] >= found["test"][0])
    ):
        return (found["mixed"][1],)
    keep = []
    if not structured_test and "test" in found:
        keep.append(found["test"][1])
    if wants_dev and "dev" in found:
        keep.append(found["dev"][1])
    return tuple(keep)


def _native_training_budget(text: str) -> bool:
    return bool(_budget_features(text, ""))


def _budget_features(text: str, goal: str) -> _Score:
    """Prefer a labelled schedule table, then quantified settings in the requested unit."""
    lines = unicodedata.normalize("NFKC", text).splitlines()
    for i, line in enumerate(lines):
        if _BUDGET_HEADER.search(line) and re.search(_STEPS, line, re.IGNORECASE):
            rows = sum(bool(_SCALED_PAIR.search(row)) for row in lines[i + 1 : i + 7])
            if rows:
                return 2, rows
    flat = " ".join(lines)
    if not (_BATCH_VALUE.search(flat) and _STEP_VALUE.search(flat)):
        return ()
    sequence = bool(re.search(r"序列|\bsequences?\b", goal, re.IGNORECASE))
    matching_unit = sequence and bool(re.search(r"\d\s*(?:个?序列|sequences?\b)", flat, re.I))
    steps = bool(re.search(r"\d[kKmM]?\s*(?:步|steps?\b|updates?\b)", flat, re.I))
    return 1, int(matching_unit), int(steps)


# Only the balanced policy scores explicit evaluation protocols and definition
# passages. In particular a paper's reference to "testing" is not a test split.
_CROPS = re.compile(
    r"\b(single|multi|center|\d+)[\s-]*crops?\b|(单|多|中心|\d+)\s*(?:次|个)?裁剪", re.I
)
_TOP_K = re.compile(r"\btop[\s-]*(\d+)\b", re.I)
_RATE_GOAL = re.compile(r"学习率|\blearning[\s-]*rate|\blr\b", re.I)
_RATE_VALUE = re.compile(r"(?:学习率|\blearning rate|\blr\b)[^\d.;。]{0,32}\d", re.I)
_SCHEDULE = re.compile(
    r"降|衰减|减小|\b(?:divid|lower|reduc|decreas|decay|anneal|drop|plateau)\w*", re.I
)
_SETUP_SECTION = re.compile(
    r"\b(?:implementation|training|setup|hyperparameters?|experimental settings?)\b"
    r"|训练|实现细节|超参数|实验设置",
    re.I,
)
_DEFINITION = re.compile(
    r"\b(?:we (?:define|propose|introduce|adopt|formulate)|defined as|denotes|formally)\b"
    r"|(?:定义为|我们提出|我们采用)|\s=\s",
    re.I,
)
_METHOD_GOAL = re.compile(r"架构|结构|连接方式|\b(?:architecture|approach|formulation)\b", re.I)
_NON_METHOD = re.compile(
    r"\b(?:references|related work|abstract|introduction|conclusions?|results?)\b"
    r"|参考文献|相关工作|摘要|引言|结论|实验结果",
    re.I,
)


def _protocols(text: str) -> set[str]:
    names = {"单": "single", "多": "multi", "中心": "center", "1": "single"}
    labels = {names.get(a or b, a or b) for a, b in _CROPS.findall(text.casefold())}
    return {f"crop-{label}" for label in labels} | {f"top-{k}" for k in _TOP_K.findall(text)}


def _protocol_matches(header: str, requested: set[str]) -> set[str]:
    observed = _protocols(header)
    if any(tag.startswith("crop-") and tag[5:].isdigit() for tag in observed):
        observed.add("crop-multi")
    matched = requested & observed
    crops = {p for p in requested if p.startswith("crop-")}
    return matched if not crops or crops & matched else set()


def _protocol_table(
    lines: list[str], blocks: list[dict[int, int]], target: set[str], protocols: set[str]
) -> tuple[str, _Score] | None:
    """Bind the metric and protocol to one block, including a wrapped caption."""
    best: tuple[str, _Score] | None = None
    for rows in blocks:
        first, last = min(rows), max(rows)
        headings: list[str] = []
        for i in range(first - 1, max(-1, first - 4), -1):
            line = lines[i]
            if _TABLE.match(line) and i and _data_width(lines[i - 1]):
                break
            # Metric abbreviations such as "err." can legitimately end headers.
            if _data_width(line) or (
                not _TABLE.match(line) and line.endswith((".", "。")) and not _protocols(line)
            ):
                break
            headings.insert(0, line)
            if _TABLE.match(line):
                break
        if last + 1 < len(lines) and _TABLE.match(lines[last + 1]):
            for line in lines[last + 1 : last + 4]:
                if _data_width(line):
                    break
                headings.append(line)
                if line.endswith((".", "。")):
                    break
        header = " ".join(headings)
        if len(rows) < 2 and not _TABLE.search(header):
            continue
        matched = _protocol_matches(header, protocols)
        if not matched:
            continue
        test, dev = _NATIVE_TEST.search(header), _NATIVE_DEV.search(header)
        split = "mixed" if test and dev else "test" if test else "dev" if dev else "unspecified"
        score = (
            len(matched),
            len((target & set(terms(header))) - _GENERIC_HEADINGS),
            sum(rows.values()),
        )
        if best is None or score > best[1]:
            best = split, score
    return best


def _interleave[T](groups: Sequence[Sequence[T]]) -> list[T]:
    """One item per nonempty queue before a second item from any queue."""
    return [
        group[i]
        for i in range(max(map(len, groups), default=0))
        for group in groups
        if i < len(group)
    ]


def _balanced_choices[T](
    goal: str,
    spans: Iterable[_StudySpan[T]],
    *,
    native: bool,
    explicit: bool = False,
    combined: bool = False,
    scoped: bool = False,
    mechanism: bool = False,
    deferred: list[T] | None = None,
) -> tuple[list[T], list[T]]:
    """Use the same target scoring for retrieval and post-retrieval selection."""
    first: dict[str, T] = {}
    picks: dict[str, _Picks[T]] = {}
    windows_by_owner: dict[str, list[_StudySpan[T]]] = {}
    targets = set(terms(goal))
    topics = {word for word in targets if len(word) > 1 and not word.isdecimal()}
    protocols = _protocols(goal)
    test, dev = bool(_NATIVE_TEST.search(goal)), bool(_NATIVE_DEV.search(goal))
    budget = bool(_BUDGET_GOAL.search(goal) or _RATE_GOAL.search(goal))
    rate = bool(_RATE_GOAL.search(goal))
    method = bool(_METHOD_TARGET.search(goal) or _METHOD_GOAL.search(goal))
    # Extract phrases from the planned objective only. Exact technical phrases
    # help distinguish a method definition from a passing mention in a caption.
    phrases = {
        phrase
        for phrase in re.findall(r"\b[a-z]{3,} +[a-z]{3,}\b", goal.casefold())
        if method and not (_BUDGET_GOAL.search(phrase) or _RATE_GOAL.search(phrase))
    }
    for item in spans:
        first.setdefault(item.owner, item.key)
        found = picks.setdefault(item.owner, {})
        if explicit and native:
            windows_by_owner.setdefault(item.owner, []).append(item)
        if len(item.matched) < 2:
            continue
        text = item.text
        if explicit and native and not item.structured:
            definition_score = method_target_score(goal, text, item.section)
            if definition_score:
                _retain(found, "objective", definition_score, item.key)
        if (test or dev or protocols) and (item.structured or native):
            table = _table_features(text, targets | item.matched, protocols=protocols)
            if item.structured and not table:
                # A parser-labelled table can be a single row or have one
                # value per line. Native-density heuristics do not apply.
                header = " ".join(text.splitlines()[:3])
                matches = _protocol_matches(header, protocols)
                is_test, is_dev = _NATIVE_TEST.search(header), _NATIVE_DEV.search(header)
                if (matches or not protocols) and (is_test or is_dev or matches):
                    kind = (
                        "mixed"
                        if is_test and is_dev
                        else "test"
                        if is_test
                        else "dev"
                        if is_dev
                        else "unspecified"
                    )
                    table = (kind, (len(matches), len(item.matched)))
            if table:
                split, score = table
                if (
                    (test and dev)
                    or (not test and not dev)
                    or (split == "test" and test)
                    or (split == "dev" and dev)
                ):
                    _retain(found, split, (int(item.structured), *score), item.key)
        flat = " ".join(unicodedata.normalize("NFKC", text).split())
        if (native or item.structured) and budget:
            score = _budget_features(text, goal)
            has_rate = bool(rate and _RATE_VALUE.search(flat))
            if score or has_rate:
                schedule = (
                    int(has_rate),
                    int(has_rate and bool(_SCHEDULE.search(flat))),
                    int(has_rate and bool(_BATCH_VALUE.search(flat))),
                )
                _retain(
                    found,
                    "budget",
                    (
                        *schedule,
                        int(item.structured),
                        *(score or (0,)),
                        int(bool(_SETUP_SECTION.search(item.section))),
                        len(topics.intersection(terms(flat))),
                    ),
                    item.key,
                )
        if item.structured:
            continue
        if _TRAINING_TARGET.search(goal) and _TRAINING_SETUP.search(flat):
            _retain(found, "training", (len(item.matched),), item.key)
        if (
            not method
            or _NON_METHOD.search(item.section)
            or _TABLE.search(text)
            and any(_data_width(line) for line in text.splitlines())
        ):
            continue
        definition = bool(_DEFINITION.search(flat))
        section = bool(_METHOD_SECTION.search(item.section))
        exact = {phrase for phrase in phrases if phrase in flat.casefold()}
        specific = not topics.isdisjoint(item.matched)
        if (section and (specific or not budget)) or exact or (definition and specific):
            score = (int(bool(exact)), int(definition), int(section), len(exact), len(item.matched))
            _retain(found, "method", score, item.key)
            if exact and not definition:
                _retain(found, "detail", score, item.key)

    groups = []
    for owner, found in picks.items():
        selected = list(_native_choices(found, dev, False))
        if not selected and "dev" in found and not test:
            selected.append(found["dev"][1])
        if not selected and "unspecified" in found:
            selected.append(found["unspecified"][1])
        selected.extend(
            found[k][1] for k in ("budget", "training", "method", "detail") if k in found
        )
        if method and not selected and not (budget or test or dev or protocols):
            selected.append(first[owner])
        if owner in windows_by_owner:
            explicit_rows = table_targets(goal, windows_by_owner[owner], include_settings=combined)
            if scoped:
                primary = scoped_choices(
                    goal,
                    windows_by_owner[owner],
                    explicit_rows,
                    mechanism_targets=mechanism,
                    deferred=deferred,
                )
                if "objective" in found:
                    primary.append(found["objective"][1])
                if mechanism and not primary:
                    primary = mechanism_choices(goal, windows_by_owner[owner], deferred=deferred)
                    if primary and deferred is None:
                        # Fill spare slots in BM25 order rather than promoting
                        # a second generic definition or an incidental diagram.
                        selected = []
                if deferred is not None and primary:
                    deferred.extend(selected)
                    selected = []
                groups.append(list(dict.fromkeys((*primary, *selected))))
                continue
            if "objective" in found:
                selected.insert(0, found["objective"][1])
            selected = [*explicit_rows, *selected]
        groups.append(list(dict.fromkeys(selected)))
    return _interleave(groups), list(first.values())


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


# Opt-in selection uses text alone. Page numbers, expected answers and publication
# identifiers are not relevance signals. Do not extend the candidate set or read more pages.
_DEFINE_GOAL = re.compile(
    r"区分|辨别|差异|区别|定义|\b(?:distinguish|define|definitions?|differences?|contrast)\b", re.I
)
_DEFINE_PHRASE = re.compile(
    r"\b(?:we (?:call|define)|definitions?(?=:)|is defined as|are defined as|we refer to)\b"
    r"|定义为|称为|我们将.{1,28}称作",
    re.I,
)
_CONTACT = re.compile(r"@[a-z0-9.-]+\.[a-z]{2,}", re.I)
_HAS_ABSTRACT = re.compile(r"\babstract\b|摘要", re.I)
_FOCUS_DEPTH = 32


def contains_contact(text: str) -> bool:
    return bool(_CONTACT.search(text))


def _definition(text: str) -> bool:
    return len(_DEFINE_PHRASE.findall(" ".join(text.split()))) >= 2


def _procedures(
    spans: Iterable[tuple[str, str, str]],
    goal: str,
    query: SearchArgs,
) -> dict[str, tuple[str, ...]]:
    if not procedure_terms(goal, query.terms):
        return {}
    rows = list(spans)
    terms = {
        owner: procedure_terms(
            goal, query.terms, passages=(t for _, src, t in rows if src == owner)
        )
        for owner in {src for _, src, _ in rows}
    }
    seen: set[tuple[str, str]] = set()
    found: dict[str, tuple[str, ...]] = {}
    for key, owner, text in rows:
        matches = procedure_matches(text, terms[owner])
        concepts = {(owner, concept_key(phrase)) for phrase in matches}
        if seen.issuperset(concepts):
            continue
        seen.update(concepts)
        found[key] = matches
        if len(found) == 2:
            break
    return found


def focus_procedures(
    ordered: list[int], passages: Sequence[Passage], goal: str, query: SearchArgs
) -> list[int]:
    """Promote distinct explanations, preserving two leaders, tables and paper coverage."""
    if not 2 < query.limit < len(ordered):
        return ordered
    expanded = query.limit == METHOD_HITS
    if query.limit == STANDARD_HITS and named_result(goal, query.terms):
        # A narrow follow-up keeps its approved five hits. Use only two tail
        # slots, and require a complete, uniquely bound match for this table.
        return _numbered_result(ordered, passages, goal, query)
    protected = STANDARD_HITS if expanded else 2
    depth = _FOCUS_DEPTH * 2 if expanded else _FOCUS_DEPTH
    positions = {
        row.evidence_id: pos
        for pos, idx in enumerate(ordered[:depth])
        if (row := passages[idx]).doc.pdf and row.doc.pdf.table_index is None
    }
    spans = (
        (key, row.doc.pdf.paper_id, row.doc.text[row.start : row.end])
        for key, pos in positions.items()
        for row in (passages[ordered[pos]],)
        if row.doc.pdf
    )
    direct = _procedures(spans, goal, query)
    choices = tuple(direct)
    rows: tuple[str, ...] = ()
    captions: tuple[str, ...] = ()
    implementations: tuple[str, ...] = ()
    costs: tuple[str, ...] = ()
    protected_owners = {
        pdf.paper_id for idx in ordered[:protected] if (pdf := passages[idx].doc.pdf)
    }
    if expanded:
        defined = {
            pdf.paper_id for key in direct if (pdf := passages[ordered[positions[key]]].doc.pdf)
        }
        for pos in range(depth, min(len(ordered), TRAINING_DEPTH)):
            row = passages[ordered[pos]]
            if row.doc.pdf and row.doc.pdf.table_index is None:
                positions[row.evidence_id] = pos
        training = training_choices(
            goal,
            query.terms,
            (
                (key, row.doc.pdf.paper_id, row.doc.text[row.start : row.end])
                for key, pos in positions.items()
                for row in (passages[ordered[pos]],)
                if row.doc.pdf and row.doc.pdf.paper_id not in defined
            ),
        )
        leads: list[str] = []
        for index in ordered[:2]:
            head = passages[index]
            if not head.doc.pdf or head.doc.pdf.table_index is not None or not head.start:
                continue
            for key, pos in positions.items():
                candidate = passages[ordered[pos]]
                if (
                    candidate.doc is head.doc
                    and candidate.start < head.start < candidate.end
                    and corpus_lead(
                        goal,
                        head.doc.text[head.start : head.end],
                        head.doc.text[candidate.start : head.start],
                    )
                ):
                    leads.append(key)
                    break
        candidates = [
            (key, row.doc.pdf.paper_id, row.doc.text[row.start : row.end])
            for key, pos in positions.items()
            for row in (passages[ordered[pos]],)
            if row.doc.pdf
        ]
        components = component_choices(goal, query.terms, candidates)
        costs = cost_choices(goal, query.terms, candidates)
        offsets = {
            key: (row.doc.pdf.page, row.start)
            for key, pos in positions.items()
            for row in (passages[ordered[pos]],)
            if row.doc.pdf
        }
        setup, implementations = setup_candidates(
            goal, query.terms, candidates, offsets, STANDARD_HITS
        )
        rows, captions = ranked_rows(goal, query.terms, candidates, offsets)
        costs = (*row_leads(query.terms, candidates, offsets, STANDARD_HITS), *costs)
        requested = requested_captions(query.terms, captions, candidates)
        choices = tuple(
            dict.fromkeys(
                (
                    *choices,
                    *leads,
                    *components,
                    *requested,
                    *costs,
                    *setup,
                    *rows,
                    *captions,
                    *training,
                )
            )
        )
    changed = ordered.copy()
    for key in choices:
        pos = positions[key]
        if pos < query.limit:
            continue
        pdf = passages[ordered[pos]].doc.pdf
        spare = None
        for slot in range(query.limit - 1, protected - 1, -1):
            row = passages[changed[slot]]
            other = row.doc.pdf
            if (
                pdf
                and other
                and pdf.paper_id == other.paper_id
                and other.table_index is None
                and row.evidence_id not in choices
            ):
                changed[slot], changed[pos] = changed[pos], changed[slot]
                break
            # A bound result, control or pair of explicit implementation
            # statements may share spare slots after both papers have coverage.
            if (
                (key in rows or key in captions or key in implementations or key in costs)
                and spare is None
                and pdf
                and other
                and pdf.paper_id in protected_owners
                and other.paper_id in protected_owners
                and other.table_index is None
                and row.evidence_id not in choices
            ):
                spare = slot
        else:
            if spare is not None:
                changed[spare], changed[pos] = changed[pos], changed[spare]
    return changed


def _numbered_result(
    ordered: list[int], passages: Sequence[Passage], goal: str, query: SearchArgs
) -> list[int]:
    pool = [
        p
        for i in ordered[:TRAINING_DEPTH]
        if (p := passages[i]).doc.pdf and p.doc.pdf.table_index is None
    ]
    spans = [
        (p.evidence_id, p.doc.pdf.paper_id, p.doc.text[p.start : p.end]) for p in pool if p.doc.pdf
    ]
    offsets = {p.evidence_id: (p.doc.pdf.page, p.start) for p in pool if p.doc.pdf}
    pair = named_pair(goal, query.terms, spans, offsets)
    if not pair:
        return ordered
    by_key = {passages[i].evidence_id: n for n, i in enumerate(ordered[:TRAINING_DEPTH])}
    protected = STANDARD_HITS - 2
    owners = {doc.paper_id for idx in ordered[:protected] if (doc := passages[idx].doc.pdf)}
    slots = [
        n
        for n in range(protected, STANDARD_HITS)
        if (row := passages[ordered[n]]).evidence_id not in pair
        and row.doc.pdf
        and row.doc.pdf.table_index is None
        and row.doc.pdf.paper_id in owners
    ]
    missing = [by_key[k] for k in pair if by_key[k] >= STANDARD_HITS]
    if len(slots) < len(missing):
        return ordered
    changed = ordered.copy()
    for slot, pos in zip(reversed(slots), missing, strict=False):
        changed[slot], changed[pos] = changed[pos], changed[slot]
    return changed


def focus_definition(
    ordered: list[int], passages: Sequence[Passage], goal: str, limit: int
) -> list[int]:
    """Exchange at most one contact block for a same-paper definition in the ranked pool."""
    if not goal or not _DEFINE_GOAL.search(goal) or not 0 < limit < len(ordered):
        return ordered
    for pos, idx in enumerate(ordered[:_FOCUS_DEPTH]):
        candidate = passages[idx]
        pdf = candidate.doc.pdf
        if not pdf or pdf.table_index is not None:
            continue
        body = candidate.doc.text[candidate.start : candidate.end]
        if not _definition(body):
            continue
        if pos < limit:
            return ordered
        for rank, current in enumerate(ordered[:limit]):
            row = passages[current]
            other = row.doc.pdf
            if not other or other.paper_id != pdf.paper_id or other.table_index is not None:
                continue
            text = row.doc.text[row.start : row.end]
            if _CONTACT.search(text) and not _HAS_ABSTRACT.search(text):
                changed = ordered.copy()
                changed[rank], changed[pos] = changed[pos], changed[rank]
                return changed
    return ordered


def cover_study_requirements(
    ordered: list[int],
    passages: Sequence[Passage],
    matched: Mapping[int, list[str]],
    goal: str,
    *,
    native_targets: bool = False,
    balanced_targets: bool = False,
    explicit_targets: bool = False,
    combined_targets: bool = False,
    scoped_targets: bool = False,
    mechanism_targets: bool = False,
) -> list[int]:
    """Reserve matches for explicit study goals within the same search budget."""
    if balanced_targets:

        def candidates() -> Iterator[_StudySpan[int]]:
            for i in ordered:
                span = passages[i]
                pdf = span.doc.pdf
                assert pdf
                yield _StudySpan(
                    i,
                    pdf.paper_id,
                    span.doc.text[span.start : span.end],
                    span.section or "",
                    pdf.table_index is not None,
                    set(matched.get(i, ())),
                    pdf.page,
                    span.start,
                )

        targets_first, representatives = _balanced_choices(
            goal,
            candidates(),
            native=native_targets,
            explicit=explicit_targets,
            combined=combined_targets,
            scoped=scoped_targets,
            mechanism=mechanism_targets,
        )
        # Keep one hit per source even if only one paper has strong targets.
        best: dict[str, int] = {}
        for i in [*targets_first, *representatives]:
            pdf = passages[i].doc.pdf
            assert pdf
            best.setdefault(pdf.paper_id, i)
        return list(dict.fromkeys((*best.values(), *targets_first, *ordered)))
    wants_test = bool(_TEST_RESULT.search(goal) or (native_targets and _NATIVE_TEST.search(goal)))
    wants_dev = native_targets and wants_test and bool(_NATIVE_DEV.search(goal))
    wants_budget = native_targets and bool(_BUDGET_GOAL.search(goal))
    wants_training = bool(_TRAINING_TARGET.search(goal))
    wants_method = bool(_METHOD_TARGET.search(goal))
    if not (wants_test or wants_training or wants_method or wants_budget):
        return ordered
    papers: set[str] = set()
    test: dict[str, int] = {}
    native: dict[str, _Picks[int]] = {}
    targets = set(terms(goal)) if native_targets else set()
    budgets: _Picks[int] = {}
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
            if (
                wants_test
                and native_targets
                and (table := _table_features(text, targets.union(matched[index])))
            ):
                _retain(native.setdefault(paper, {}), *table, index)
            if wants_budget and (score := _budget_features(text, goal)):
                _retain(budgets, paper, score, index)
            if wants_training and _TRAINING_SETUP.search(" ".join(text.split())):
                training.setdefault(paper, index)
            if wants_method and _METHOD_SECTION.search(span.section or ""):
                methods.setdefault(paper, index)
    first = ordered[: len(papers)]
    choices = [_native_choices(found, wants_dev, paper in test) for paper, found in native.items()]
    extra = [group[i] for i in (0, 1) for group in choices if i < len(group)]
    return list(
        dict.fromkeys(
            (
                *first,
                *test.values(),
                *extra,
                *(i for _, i in budgets.values()),
                *training.values(),
                *methods.values(),
                *ordered,
            )
        )
    )


def is_test_result_table(text: str) -> bool:
    opening = " ".join(text.splitlines()[:2])
    return bool(_TEST_RESULT.search(opening) and not _DEV_RESULT.search(opening))


def pdf_context_limit(paper_count: int) -> int:
    return 12 if paper_count == 3 else 8


def window_context_limit(
    paper_count: int, entries: Sequence[Evidence], preferred: Sequence[str]
) -> int:
    """Allow one extra excerpt per paper for a split table in the initial selection.

    The writer still checks the full model input and output reservation against
    max_context_tokens. Separate citations retain their own original locations.
    """
    limit = pdf_context_limit(paper_count)
    indexed = {item.evidence_id: item for item in entries}
    leaders = [indexed[key] for key in dict.fromkeys(preferred) if key in indexed][:limit]
    owners = set()
    for i, entry in enumerate(leaders):
        if not entry.locator.page or entry.locator.table_index is not None:
            continue
        for other in leaders[:i]:
            if (
                other.source_id == entry.source_id
                and other.snapshot_id == entry.snapshot_id
                and other.locator.page == entry.locator.page
                and other.locator.table_index is None
                and other.locator.start != entry.locator.start
                and min(other.locator.end, entry.locator.end)
                > max(other.locator.start, entry.locator.start)
                and (_TABLE.search(entry.exact_span) or _TABLE.search(other.exact_span))
                and any(
                    _data_width(line) >= 3
                    for e in (entry, other)
                    for line in e.exact_span.splitlines()
                )
            ):
                owners.add(entry.source_id)
                break
    return limit + min(len(owners), paper_count)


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


def retain_split_tables(
    question: str,
    entries: Sequence[Evidence],
    results: Sequence[TaskResult],
    preferred: Sequence[str],
    paper_count: int,
) -> tuple[tuple[str, ...], int]:
    """Keep the usual shortlist and restore one verified companion per source.

    A follow-up can move the second half just past the cut. Find pairs before
    truncating, but only on returned evidence and only for a retained first half.
    The model input budget still applies after this passage-count preselection.
    """
    base = pdf_context_limit(paper_count)
    leaders = select_pdf_evidence(entries, results, base, preferred=preferred)
    active = {key for result in results for key in result.evidence_ids}
    returned = [e for e in entries if e.evidence_id in active]
    adjacent: dict[str, str] = {}
    for a, b in split_table_ids(question, returned):
        adjacent[a], adjacent[b] = b, a
    owners: set[str] = set()
    promoted: list[str] = []
    for item in leaders:
        key = item.evidence_id
        promoted.append(key)
        if key in adjacent and item.source_id not in owners and len(owners) < paper_count:
            owners.add(item.source_id)
            promoted.append(adjacent[key])
    if not owners:
        return tuple(preferred), window_context_limit(paper_count, entries, preferred)
    order = tuple(dict.fromkeys((*promoted, *preferred)))
    return order, base + len(owners)


def study_context_priorities(
    entries: Sequence[Evidence],
    tasks: Sequence[tuple[Task, TaskResult]],
    *,
    structured_only: bool = False,
    prefer_requirements: bool = False,
    native_targets: bool = False,
    balanced_targets: bool = False,
    explicit_targets: bool = False,
    combined_targets: bool = False,
    scoped_targets: bool = False,
    mechanism_targets: bool = False,
) -> tuple[str, ...]:
    """Reserve returned evidence per task, including measurable results where requested."""
    by_id = {item.evidence_id: item for item in entries}
    if balanced_targets and not structured_only:
        choices = []
        fallback = []
        secondary = []
        for task, result in tasks:
            deferred: list[str] = []
            query = set(query_terms(" ".join(task.query.terms)))
            spans = (
                _StudySpan(
                    key,
                    entry.source_id,
                    entry.exact_span,
                    entry.locator.section or "",
                    entry.locator.table_index is not None,
                    query.intersection(terms(entry.exact_span)),
                    entry.locator.page,
                    entry.locator.start,
                )
                for key in result.evidence_ids
                if (entry := by_id.get(key))
            )
            selected, first = _balanced_choices(
                f"{task.objective} {task.acceptance}",
                spans,
                native=native_targets,
                explicit=explicit_targets,
                combined=combined_targets,
                scoped=scoped_targets,
                mechanism=mechanism_targets,
                deferred=deferred,
            )
            choices.append(selected or first[:1])
            secondary.append(deferred)
            fallback.append(first)
        return tuple(
            dict.fromkeys((*_interleave(choices), *_interleave(secondary), *_interleave(fallback)))
        )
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
        wants_test = prefer_requirements and bool(
            _TEST_RESULT.search(goal) or (native_targets and _NATIVE_TEST.search(goal))
        )
        wants_budget = prefer_requirements and native_targets and bool(_BUDGET_GOAL.search(goal))
        wants_dev = wants_test and bool(
            _DEV_RESULT.search(goal) or (native_targets and _NATIVE_DEV.search(goal))
        )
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
                found: _Picks[str] = {}
                if native_targets:
                    targets = set(terms(goal)).union(query_terms(" ".join(task.query.terms)))
                    for key in hits:
                        item = by_id[key]
                        if item.locator.table_index is None and (
                            table := _table_features(item.exact_span, targets)
                        ):
                            _retain(found, *table, key)
                    requirements.extend(_native_choices(found, wants_dev, bool(test)))
                if wants_dev and (test or "test" in found) and not {"dev", "mixed"} & found.keys():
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
            if wants_budget:
                options: _Picks[str] = {}
                for key in hits:
                    if by_id[key].locator.table_index is None and (
                        score := _budget_features(by_id[key].exact_span, goal)
                    ):
                        _retain(options, "budget", score, key)
                if options:
                    requirements.append(options["budget"][1])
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


def _procedure_lead(
    direct: Evidence,
    returned: Sequence[str],
    by_id: Mapping[str, Evidence],
    phrases: tuple[str, ...],
) -> str | None:
    for earlier in returned:
        lead = by_id.get(earlier)
        if not lead or lead.snapshot_id != direct.snapshot_id or lead.source_id != direct.source_id:
            continue
        # A repeated sentence in overlapping windows cannot justify a second slot.
        offset = direct.locator.start - lead.locator.start
        if (
            lead.locator.table_index is None
            and lead.locator.page == direct.locator.page
            and 0 < offset <= len(lead.exact_span)
            and mentions_procedure(lead.exact_span[:offset], phrases)
        ):
            return earlier
    return None


def procedure_context(
    entries: Sequence[Evidence],
    tasks: Sequence[tuple[Task, TaskResult]],
    preferred: Sequence[str],
    limit: int,
    *,
    extra: int,
) -> tuple[tuple[str, ...], int]:
    """Reserve spare context for returned procedure spans without evicting previous selections."""
    if extra <= 0 or limit >= len(entries):
        return tuple(preferred), limit
    by_id = {item.evidence_id: item for item in entries}
    # Extra slots may contain ordinary low-ranked hits. They must not crowd
    # earlier tasks or the first five results out of the previous context.
    previous = [
        result.model_copy(
            update={
                "evidence_ids": result.evidence_ids[:STANDARD_HITS],
                "relevance_ranks": result.relevance_ranks[:STANDARD_HITS],
            }
        )
        if task.library_ids and task.query.limit == METHOD_HITS
        else result
        for task, result in tasks
    ]
    current = select_pdf_evidence(entries, previous, limit, preferred=preferred)
    kept = [item.evidence_id for item in current]
    additions: dict[str, None] = {}
    preceding: dict[str, str] = {}
    counts: dict[str, int] = {}
    for task, result in tasks:
        if not task.library_ids:
            continue
        spans = (
            (key, item.source_id, item.exact_span)
            for key in result.evidence_ids
            if (item := by_id.get(key)) and item.locator.table_index is None
        )
        goal = f"{task.objective} {task.acceptance}"
        for key, phrases in _procedures(spans, goal, task.query).items():
            owner = by_id[key].source_id
            if key not in kept and key not in additions and counts.get(owner, 0) < 2:
                additions[key] = None
                counts[owner] = counts.get(owner, 0) + 1
            if task.query.limit == METHOD_HITS and owner not in preceding:
                direct = by_id[key]
                lead = _procedure_lead(direct, result.evidence_ids, by_id, phrases)
                if lead:
                    preceding[owner] = lead
    for earlier in preceding.values():
        if earlier not in kept and earlier not in additions:
            additions[earlier] = None
    reserve = tuple(additions)[:extra]
    return (*kept, *reserve), len(kept) + len(reserve)


def focus_context_priorities(
    entries: Sequence[Evidence],
    tasks: Sequence[tuple[Task, TaskResult]],
    latest: set[str],
    preferred: Sequence[str] = (),
) -> tuple[str, ...]:
    """Reserve a fresh gap hit only when there is one distinct new body passage."""
    by_id = {item.evidence_id: item for item in entries}
    earlier = {k for task, result in tasks if task.id not in latest for k in result.evidence_ids}
    definitions: list[str] = []
    fresh: set[str] = set()
    for task, result in tasks:
        goal = f"{task.objective} {task.acceptance}"
        seek = bool(task.library_ids and _DEFINE_GOAL.search(goal))
        for key in result.evidence_ids:
            item = by_id.get(key)
            if not item or item.locator.table_index is not None:
                continue
            if seek and _definition(item.exact_span):
                definitions.append(key)
                seek = False
            if task.id in latest and key not in earlier and not _CONTACT.search(item.exact_span):
                fresh.add(key)
    owners = {key: item.source_id for key, item in by_id.items()}
    order = select_pdf_ids(owners, [result for _, result in tasks], len(owners))
    body = (k for k in order if not _CONTACT.search(by_id[k].exact_span))
    # When several new excerpts compete, a task's arrival order is not evidence
    # that its first hit should displace a stronger passage from an earlier search.
    unique_gap = tuple(fresh) if len(fresh) == 1 else ()
    return tuple(dict.fromkeys((*preferred, *definitions, *unique_gap, *body)))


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
        self.indexed_pages = frozenset(
            (pdf.paper_id, pdf.page)
            for passage in self.passages
            if (pdf := passage.doc.pdf) is not None
        )

    @property
    def searchable_pages(self) -> int:
        """Count physical pages once, independent of sliding windows and table fragments."""
        return len(self.indexed_pages)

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
        focus_goal: str = "",
        procedure_goal: str = "",
        native_targets: bool = False,
        balanced_targets: bool = False,
        explicit_targets: bool = False,
        combined_targets: bool = False,
        scoped_targets: bool = False,
        mechanism_targets: bool = False,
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
            ordered = cover_study_requirements(
                ordered,
                self.passages,
                matched,
                study_goal,
                native_targets=native_targets,
                balanced_targets=balanced_targets,
                explicit_targets=explicit_targets,
                combined_targets=combined_targets,
                scoped_targets=scoped_targets,
                mechanism_targets=mechanism_targets,
            )
        if focus_goal:
            ordered = focus_definition(ordered, self.passages, focus_goal, query.limit)
        if procedure_goal and paper_ids:
            ordered = focus_procedures(ordered, self.passages, procedure_goal, query)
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
