"""Distinguish design constraints from measured inference speed in scoped PDF search."""

import re
import unicodedata
from collections.abc import Mapping, Sequence

from researchos.tools.table_targets import Window, _joined

_VARIANT = re.compile(r"[a-z][a-z0-9_-]{1,36}-[a-z]{0,3}\d{1,4}", re.I)
_CELL = re.compile(r"\d+(?:\.\d+)?(?:[GMKB]|ms|%)?", re.I)
_TAIL = re.compile(r"^\s*\d+(?:\.\d+)?(?:[GMKB]|ms|%)?\s+\d", re.I)
_PARAMS = re.compile(r"\b(?:params?|parameters?)\b", re.I)
_WORK = re.compile(r"\b(?:flops?|macs?|mult(?:iply)?-adds)\b", re.I)
_OBJECTIVE = re.compile(
    r"\bwe (?:directly )?(?:optimi[sz]e|target|minimi[sz]e) "
    r"(?:flops?|latency|macs?) (?:rather than|instead of) (?:flops?|latency|macs?)\b",
    re.I,
)


def comparison_cost_rows(
    terms: tuple[str, ...],
    spans: Sequence[tuple[str, str, str]],
    *,
    design: bool,
) -> tuple[str, ...]:
    """Find unambiguous cost rows already retrieved for two requested model variants."""
    query = " ".join(terms)
    top = re.search(r"\btop[ -]?(\d+)\b", query, re.I)
    models = {s.casefold() for s in terms if _VARIANT.fullmatch(s)}
    if len(models) != 2 or not top or not (_PARAMS.search(query) and _WORK.search(query)):
        return ()
    metric = re.compile(r"\btop[ -]?" + top[1] + r"\b", re.I)
    rows: dict[tuple[str, str], list[str]] = {}
    objectives: dict[str, str] = {}
    for key, owner, raw in spans:
        text = unicodedata.normalize("NFKC", raw)
        lines = [line.strip() for line in text.splitlines() if line.strip()]
        for header, line in zip(lines, lines[1:], strict=False):
            if len(header) > 180 or not metric.search(header):
                continue
            if not (_PARAMS.search(header) and _WORK.search(header)):
                continue
            fields = line.split()
            name = fields[0].casefold()
            if (
                name in models
                and 5 <= len(fields) <= 18
                and sum(bool(_CELL.fullmatch(f)) for f in fields[1:]) >= 4
                and len(re.findall(r"\d[GMKB]\b", line, re.I)) >= 2
            ):
                rows.setdefault((owner, name), []).append(key)
        if design:
            flat = " ".join(re.sub(r"(?<=[a-z])-\s*\n(?=[a-z])", "", text).split())
            for match in _OBJECTIVE.finditer(flat):
                nearby = flat[max(0, match.start() - 120) : match.end() + 170]
                labels = set(re.findall(r"[a-z0-9_-]+", nearby.casefold()))
                if len(labels & models) == 1:
                    objectives.setdefault(owner, key)
    return tuple(
        dict.fromkeys([v[0] for v in rows.values() if len(v) == 1] + list(objectives.values()))
    )


def row_leads(
    terms: tuple[str, ...],
    spans: Sequence[tuple[str, str, str]],
    offsets: Mapping[str, tuple[int, int]],
    top: int,
) -> tuple[str, ...]:
    """Restore a named compact result row cut in the middle of numeric cells."""
    query = " ".join(terms)
    if not re.search(r"\btop[ -]?\d+\b", query, re.I) or not re.search(
        r"\b(?:params?|parameters?|flops?|mult(?:iply)?-adds)\b", query, re.I
    ):
        return ()
    wanted = {s.casefold() for s in terms if _VARIANT.fullmatch(s)}
    if not wanted:
        return ()
    leads = []
    for key, source, tail in spans[:top]:
        if key not in offsets or not _TAIL.match(tail):
            continue
        page, start = offsets[key]
        right = Window(key, source, tail, "", False, set(), page, start)
        matches = []
        for candidate, owner, text in spans:
            if owner != source or candidate not in offsets:
                continue
            number, at = offsets[candidate]
            if number != page or not at < start < at + len(text):
                continue
            left = Window(candidate, owner, text, "", False, set(), number, at)
            if not _joined(left, right):
                continue
            line = text[: start - at].split("\n")[-1] + tail.split("\n")[0]
            fields = unicodedata.normalize("NFKC", line).split()
            if (
                5 <= len(fields) <= 18
                and fields[0].casefold() in wanted
                and sum(bool(_CELL.fullmatch(f)) for f in fields[1:]) >= 4
                and re.search(r"\d[GMKB]\b", line, re.I)
            ):
                matches.append(candidate)
        if len(matches) == 1:
            leads.append(matches[0])
    return tuple(dict.fromkeys(leads))


_DESIGN = re.compile(
    r"网络结构|架构搜索|推理(?:成本|开销|预算)|延迟目标|"
    r"\b(?:architecture search|inference (?:cost|budget)|latency target)\b",
    re.I,
)
_TIMING = re.compile(
    r"测速|测量延迟|响应速度|实测延迟|推理速度|"
    r"\b(?:timing|benchmark latency|inference speed|measured latency)\b",
    re.I,
)
_COST = re.compile(r"\b(?:flops?|latency|macs?|inference time|multiply[- ]adds)\b", re.I)
_DEVICE = re.compile(r"\b(?:cpu|gpu|tpu|phone|device|processor|hardware)\b", re.I)
_SEARCH = re.compile(r"\b(?:architecture search|search space|compound scaling|nas)\b", re.I)
_TARGET = re.compile(
    r"\b(?:our |we set (?:the )?)(?:target (?:inference )?(?:latency|flops?|macs?)|"
    r"(?:latency|flops?|macs?) target)\s*(?:(?:is|of|as|to)\s+)?(?:[a-z]\s*)?=?\s*"
    r"[0-9]+(?:\.[0-9]+)?\s*(?:ms|[mgbt]|seconds?)\b",
    re.I,
)
_SPACE = re.compile(
    r"\bwe (?:introduce|propose|design|construct|use|adopt)\b[^.!?;]{0,60}\bsearch space\b",
    re.I,
)
_DETAILS = re.compile(r"\b(?:operations?|connections?|layers?)\b.{0,60}\bblocks?\b", re.I)
_SCALE = re.compile(
    r"\bscale (?:up |the )?(?:baseline|base) (?:network|model)\b"
    r"[^.!?;]{0,110}\b(?:obtain|produce|generate|derive)\b",
    re.I,
)
_MEASURE = re.compile(
    r"\b(?:we (?:directly )?measur(?:e|ed)|(?:inference )?latency (?:is|was) measured)"
    r"\b[^.;!?]{0,120}\b(?:devices?|cpu|gpu|tpu|processors?|phones?)\b",
    re.I,
)
_TIMES = re.compile(r"\b[0-9]+(?:\.[0-9]+)?\s*(?:ms|s|seconds?)\b", re.I)
_TABLE = re.compile(r"\btable\s+\d{1,3}\s*[.:]", re.I)


def _intent(goal: str, terms: tuple[str, ...]) -> tuple[bool, bool]:
    query = " ".join(terms)
    if not _COST.search(query):
        return False, False
    return bool(_DESIGN.search(goal) and _SEARCH.search(query)), bool(
        _TIMING.search(goal) and _DEVICE.search(query)
    )


def cost_question(goal: str, terms: tuple[str, ...]) -> bool:
    return any(_intent(goal, terms))


def design_question(goal: str, terms: tuple[str, ...]) -> bool:
    return _intent(goal, terms)[0]


def cost_choices(
    goal: str,
    terms: tuple[str, ...],
    spans: Sequence[tuple[str, str, str]],
) -> tuple[str, ...]:
    """Promote native statements only. Never infer a speed, unit or deployment device."""
    design, timing = _intent(goal, terms)
    if not design and not timing:
        return ()
    targets: dict[str, str] = {}
    spaces: dict[str, str] = {}
    specific: set[str] = set()
    scales: dict[str, str] = {}
    measured: dict[str, str] = {}
    hardware: dict[str, str] = {}
    for key, owner, span in spans:
        clean = unicodedata.normalize("NFKC", span)
        text = " ".join(re.sub(r"(?<=[a-z])-\s*\n(?=[a-z])", "", clean).split())
        if design:
            if _TARGET.search(text):
                targets.setdefault(owner, key)
            if match := _SPACE.search(text):
                spaces.setdefault(owner, key)
                if owner not in specific and _DETAILS.search(text[match.end() : match.end() + 200]):
                    spaces[owner] = key
                    specific.add(owner)
            if _SCALE.search(text):
                scales.setdefault(owner, key)
        if timing:
            for match in _MEASURE.finditer(text):
                if match[0].casefold().startswith("we "):
                    measured.setdefault(owner, key)
            for caption in _TABLE.finditer(text):
                block = text[caption.start() : caption.start() + 490]
                if next_table := _TABLE.search(block, 1):
                    block = block[: next_table.start()]
                if (
                    _DEVICE.search(block)
                    and re.search(r"\blatency\b", block, re.I)
                    and _MEASURE.search(block)
                    and len(_TIMES.findall(block)) >= 2
                ):
                    hardware.setdefault(owner, key)
                    break
    return tuple(
        dict.fromkeys(
            key for group in (targets, hardware, measured, spaces, scales) for key in group.values()
        )
    )
