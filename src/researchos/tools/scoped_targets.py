"""Complementary, task-local PDF evidence. Only reorder existing BM25 matches."""

import re
from collections.abc import Sequence
from unicodedata import normalize

from researchos.tools.table_targets import Window, table_targets

_NUMBER = r"([a-z]?\.?\d{1,3}(?:\.\d+)?)(?![a-z0-9]|\.\d)"
_TABLE = re.compile(rf"(?:\btable\s+|表\s*){_NUMBER}")
_CAPTION = re.compile(rf"^(?:table\s+|表\s*){_NUMBER}\s*[.:：。]")
_TWO_CELLS = re.compile(r"(?<![\w.])\d+(?:\.\d+)?%?\s*[|± ]\s*\d+(?:\.\d+)?%?[†*| ]*$")
_DURATION = re.compile(r"\b(?:epochs?|iterations?|steps?)\b|轮数|训练轮|迭代次数|步数")
_BEAM = re.compile(r"\bbeam[ -]*(?:size|width)\b|束宽|束大小")
_TRAIN = re.compile(
    r"(?:\b(?:pre[ -]?)?train(?:ed|ing)?\b|训练)[^.!?。；;]{0,90}"
    r"\d[\d,.]*[km]?\s*(?:training\s+)?(?:epochs?\b|steps?\b|iterations?\b|个?轮|步)"
)
_SECONDARY = re.compile(
    r"\b(?:classifier|linear (?:head|probe)|fine[ -]?tun\w*|downstream|warm[ -]?up)\b"
    r"|微调|分类器|下游|预热"
)
_PRETRAIN = re.compile(r"\bpre[ -]?train\w*|预训练")
_PAIR = re.compile(r"\bpositive (?:pairs?|examples?|samples?)\b|正(?:样本|例)对?")
_ORIGIN = re.compile(
    r"\bsame (?:\w+ ){0,2}(?:examples?|samples?|instances?|sources?|inputs?|images?|"
    r"documents?|sentences?|signals?|sequences?|records?|observations?|objects?)\b|同一|同个"
)
_NEGATIVE = re.compile(r"\bnegative(?:s| (?:examples?|samples?|pairs?))?\b|负样本|负例")
_FORMULA = re.compile(r"(?:\d|\b\w)\s*(?:[×*/+−-]\s*[\w(]|\(\s*[a-z]\s*[+−-])")
_POOL = re.compile(r"\b(?:mini[ -]?)?batch(?:es)?\b|\b(?:other|remaining|rest)\b|批次|其余")
_QUEUE = re.compile(r"\b(?:queue|dictionary|buffer|memory bank)\b|队列|字典|缓存|缓冲区")
_INSERT = re.compile(r"\b(?:enqueue|insert|append|push|add)\w*\b|入队|加入|插入")
_REMOVE = re.compile(r"\b(?:dequeue|oldest|evict|remove|pop|discard)\w*\b|出队|最旧|删除")
_INDEPENDENT = re.compile(r"\b(?:decoupl|independen)\w*|独立|解耦")
_UPDATE = re.compile(r"\b(?:updates?|updating|momentum|moving average)\b|更新|动量|滑动平均")
_ASSIGNMENT = re.compile(r"[\w)]\s*(?:←|<-|:=|=)\s*[^.;。]{1,60}[+−-]\s*[\w(]")
_UNRELATED = re.compile(r"\b(?:related work|references|prior work)\b|相关工作|参考文献")
_OVERVIEW = re.compile(r"\b(?:introduction|abstract|conclusions?)\b|摘要|引言|结论")
_MAIN = re.compile(
    r"\b(?:for (?:the )?main|to compare|by default|for comparison)\b|主实验|默认|为了比较"
)
_ABLATION = re.compile(r"\b(?:ablations?|sensitivity|pilot)\b|消融|敏感性")
_FIGURE = re.compile(r"(?m)^\s*(?:fig(?:ure)?\.?\s+|图\s*)\d+")
_DURATION_HEADER = re.compile(r"(?m)^[^\n.]{0,48}(?:\bepochs?\b|轮数)[^\n.]{0,120}$")


def _normalize(text: str) -> str:
    return re.sub(r"(?<=[a-z])-[ \t]*\r?\n(?=[a-z])", "", normalize("NFKC", text).casefold())


def _compact_table(text: str, tables: set[str]) -> bool:
    """Two numeric columns can be sufficient when a caption borders repeated rows."""
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    for i, line in enumerate(lines):
        caption = _CAPTION.match(line)
        if not caption or caption[1] not in tables:
            continue
        for side in (lines[max(0, i - 14) : i][::-1], lines[i + 1 : i + 15]):
            rows = 0
            for offset, row in enumerate(side):
                if _CAPTION.match(row) or len(row) > 170 or row.endswith((".", "。")):
                    break
                if _TWO_CELLS.search(row):
                    rows += 1
                    if rows >= 2:
                        return True
                elif rows or offset >= 2:
                    break
    return False


def _schedule(
    text: str, tables: set[str], pretrain: bool, distinguish_setup: bool = False
) -> tuple[int, ...]:
    """A nearby table reference links the schedule more strongly than a page match."""
    best: tuple[int, ...] = ()
    for match in _TRAIN.finditer(text):
        prefix = text[max(0, match.start() - 90) : match.start()]
        clause = re.split(r"[.!?。；;]", prefix)[-1] + match[0]
        if pretrain and _SECONDARY.search(clause):
            continue
        nearby = text[max(0, match.start() - 180) : match.end() + 180]
        cited = set(_TABLE.findall(nearby))
        if cited and tables and tables.isdisjoint(cited):
            continue
        setup = 0
        if distinguish_setup:
            setup = int(bool(_MAIN.search(clause))) - int(bool(_ABLATION.search(clause)))
        best = max(best, (int(bool(tables & cited)), int(bool(_PRETRAIN.search(clause))), setup))
    return best


def _setting_rows(text: str) -> bool:
    """Require numeric rows below a column name, not a passing mention in prose."""
    lines = text.splitlines()
    return any(
        _BEAM.search(header)
        and not header.endswith((".", "。"))
        and all(_TWO_CELLS.search(row) for row in lines[i + 1 : i + 3])
        for i, header in enumerate(lines[:-2])
    )


def scoped_choices[T](
    goal: str,
    windows: Sequence[Window[T]],
    explicit: Sequence[T],
    *,
    mechanism_targets: bool = False,
    deferred: list[T] | None = None,
) -> list[T]:
    """Choose each requested relation at most once for this task and paper."""
    goal = _normalize(goal)
    tables = set(_TABLE.findall(goal))
    duration = bool(_DURATION.search(goal))
    beam = bool(_BEAM.search(goal))
    pretrain = bool(_PRETRAIN.search(goal))
    distinguish_setup = mechanism_targets and bool(tables) and not _ABLATION.search(goal)
    # If one original excerpt already contains the result table and duration
    # column, a following chart alone should not displace other requested evidence.
    if deferred is not None and distinguish_setup and duration and not beam and len(explicit) == 2:
        by_key = {w.key: w for w in windows}
        first, second = (by_key[k] for k in explicit)
        if (
            _DURATION_HEADER.search(_normalize(first.text))
            and _FIGURE.search(_normalize(second.text))
            and table_targets(goal, [first])
        ):
            deferred.append(second.key)
            return [first.key]
    pair = bool(_PAIR.search(goal))
    negatives = bool(_NEGATIVE.search(goal))
    queue = bool(_QUEUE.search(goal))
    update = queue and bool(_UPDATE.search(goal))
    chosen: dict[str, tuple[tuple[int, ...], T]] = {}

    def keep(role: str, key: T, *score: int) -> None:
        if role not in chosen or score > chosen[role][0]:
            chosen[role] = score, key

    for item in windows:
        overlap = len(item.matched)
        if not overlap:
            continue
        text = _normalize(item.text)
        if tables and not explicit and overlap >= 2 and _compact_table(text, tables):
            keep("table", item.key, overlap)
        if beam and overlap >= 2 and _setting_rows(text):
            keep("setting", item.key, int(bool(tables & set(_TABLE.findall(text)))), overlap)
        if item.structured:
            continue
        flat = " ".join(text.split())
        if duration and (schedule := _schedule(flat, tables, pretrain, distinguish_setup)):
            keep("schedule", item.key, *schedule, overlap)
        heading = _normalize(item.section)
        if _UNRELATED.search(heading):
            continue
        if pair and _PAIR.search(flat) and _ORIGIN.search(flat):
            keep("pair", item.key, overlap)
        if pair and negatives and _NEGATIVE.search(flat) and _POOL.search(flat):
            keep("pool", item.key, int(bool(_FORMULA.search(flat))), overlap)
        if queue and _QUEUE.search(flat) and _INSERT.search(flat) and _REMOVE.search(flat):
            keep(
                "queue",
                item.key,
                int(bool(_INDEPENDENT.search(flat))),
                int(not _OVERVIEW.search(heading)),
                overlap,
            )
        if update and _UPDATE.search(flat) and _ASSIGNMENT.search(flat):
            keep("update", item.key, int("←" in flat), overlap)
    roles = ("table", "schedule", "setting", "pair", "pool", "queue", "update")
    return [*explicit, *(chosen[role][1] for role in roles if role in chosen)]
