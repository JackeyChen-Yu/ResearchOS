"""Link explicit model and metric requests to native PDF rows without interpreting values."""

import re
import unicodedata
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from researchos.tools.table_targets import Window, _joined

_MODEL = re.compile(r"[a-z]{2,20}[a-z0-9]*[-_]\d{2,4}(?:[-_][a-z]{1,12})?", re.I)
_METRIC = re.compile(r"(?<![a-z0-9])top[ -]?([1-9]\d?)(?!\d)", re.I)
_RESULT = re.compile(
    r"准确率|对比|对照|错误率|结果|\b(?:accuracy|results?|compar\w+|error|baseline)\b", re.I
)
_CONTROL = re.compile(
    r"归因|可比|公平|混杂|受控|\b(?:attribut\w+|confound\w+|fair comparison)\b", re.I
)
_COMPARISON = re.compile(r"对照|基线|比较|消融|\b(?:comparison|ablation|baselines?)\b", re.I)
_REUSE = re.compile(
    r"\bwe (?:directly )?(?:duplicate|copy|quote|take|use|adopt) (?:the )?"
    r"(?:reported |published )?(?:numbers|scores|results)\b[^.;!?]{0,120}"
    r"\bfrom (?:the original |the published )?(?:papers?\b|stud\w+|\[\d+])",
    re.I,
)
_CAPTION = re.compile(r"(?im)^(?:table\s+|表\s*)[a-z]?\.?\d{1,3}(?:\.\d+)?(?:\s*$|\s*[:.：])")
_DIRECTION = re.compile(r"\b(?:accurac(?:y|ies)|error(?:s| rates?)?|err\.)", re.I)
_NUM = re.compile(r"(?<![\w.])\d+\.\d+%?")


def _norm(s: str) -> str:
    return unicodedata.normalize("NFKC", s).replace("‐", "-").replace("‑", "-")


@dataclass(frozen=True)
class Target:
    model: str
    metric: str
    datasets: tuple[str, ...]


def target_result(goal: str, terms: tuple[str, ...]) -> Target | None:
    if not _RESULT.search(goal):
        return None
    names = [_norm(t.strip()) for t in terms]
    task = _norm(goal)
    models = {
        x.casefold()
        for x in names
        if _MODEL.fullmatch(x)
        and re.search(r"(?<![a-z0-9_-])" + re.escape(x) + r"(?![a-z0-9_-])", task, re.I)
    }
    metrics = set(_METRIC.findall(task)) & set(_METRIC.findall(" ".join(names)))
    if len(models) != 1 or len(metrics) != 1:
        return None
    # Only a dataset context is restrictive. Mixed-case methods occur in the same query.
    datasets = tuple(
        x
        for x in names
        if re.fullmatch(r"[A-Za-z][\w-]{3,29}", x)
        and re.search(
            r"(?:在\s*|\bon (?:the )?)"
            + re.escape(x)
            + r"(?:\s*上|\s*数据集|\s+benchmark\b|\s+dataset\b)",
            task,
            re.I,
        )
        and x.casefold() not in models
        and not _METRIC.search(x)
    )
    return Target(next(iter(models)), next(iter(metrics)), datasets)


def asks_control(goal: str, terms: tuple[str, ...]) -> bool:
    return bool(_CONTROL.search(goal) and _COMPARISON.search(" ".join(terms)))


def named_result(goal: str, terms: tuple[str, ...]) -> bool:
    """An explicit numbered table plus a model and a metric, all in the approved request."""
    return bool(
        target_result(goal, terms)
        and any(
            (match := re.fullmatch(r"(?:table\s+|表\s*)(\d{1,3})", term.strip(), re.I))
            and re.search(r"(?:\btable\s+|表\s*)" + match[1] + r"(?!\d)", goal, re.I)
            for term in terms
        )
    )


def named_pair(
    goal: str,
    terms: tuple[str, ...],
    spans: Sequence[tuple[str, str, str]],
    offsets: Mapping[str, tuple[int, int]],
) -> tuple[str, ...]:
    """Resolve one unambiguous caption + row only, without inventing a new passage."""
    if not named_result(goal, terms):
        return ()
    rows, support = ranked_rows(goal, terms, spans, offsets)
    captions = requested_captions(terms, (*rows, *support), spans)
    if len(captions) != 1:
        return ()
    cap = captions[0]
    if cap in rows:
        return (cap,)
    sources = {key: owner for key, owner, _ in spans}
    matches = [r for r in rows if sources[r] == sources[cap] and offsets[r][0] == offsets[cap][0]]
    return (matches[0], cap) if len(matches) == 1 else ()


def _dense(line: str) -> bool:
    text = re.sub(r"(?<=\d)\([+-]?\d+(?:\.\d+)?\)", "", line)
    return (
        len(text) <= 220
        and len(_NUM.findall(text)) >= 2
        and bool(re.search(r"\d+\.\d+%?\s+\d+\.\d+%?\s*[*†]?$", text))
    )


def direct_result_context(
    goal: str, terms: tuple[str, ...], spans: Sequence[tuple[str, str, str]]
) -> tuple[str, ...]:
    """Keep an uncaptioned, self-labelled row for reading only, never for ranking.

    A comparison can exhaust its search slots before the second caption. Do
    not infer the table, dataset or column direction from the other paper.
    """
    target = target_result(goal, terms)
    if (
        not target
        or target.datasets
        or re.search(r"(?:\btable\s+|表\s*)[a-z]?\.?\d", " ".join((goal, *terms)), re.I)
    ):
        return ()
    labelled = re.compile(
        r"(?<![a-z0-9])top[ -]?"
        + re.escape(target.metric)
        + r"\s+(?:err\.|errors?\b|accurac(?:y|ies)\b)",
        re.I,
    )
    by_owner: dict[str, list[str]] = {}
    for key, owner, text in spans:
        text = _norm(text)
        if _CAPTION.search(text):
            continue
        lines = [line.strip() for line in text.splitlines() if line.strip()]
        for header, row in zip(lines, lines[1:], strict=False):
            metrics = set(_METRIC.findall(header))
            if (
                len(header) <= 160
                and target.metric in metrics
                and len(metrics) >= 2
                and labelled.search(header)
                and re.match(re.escape(target.model) + r"\s+(?:\[\d+\]\s+)?\d", row, re.I)
                and not re.search("[A-Za-z]", row[len(target.model) :])
                and _dense(row)
            ):
                by_owner.setdefault(owner, []).append(key)
    return tuple(keys[0] for keys in by_owner.values() if len(keys) == 1)


def _has_row(text: str, target: Target) -> bool:
    lines = [s.strip() for s in _norm(text).splitlines() if s.strip()]
    for i, header in enumerate(lines):
        metrics = set(_METRIC.findall(header))
        if len(header) > 160 or target.metric not in metrics or len(metrics) < 2:
            continue
        for j in range(i + 1, min(i + 18, len(lines))):
            line = lines[j]
            if _CAPTION.match(line):
                break
            if not re.match(re.escape(target.model) + r"(?:\s|$)", line, re.I):
                continue
            if _dense(line):
                return True
            if line.casefold() != target.model:
                continue
            # A grouped backbone heading must be immediately followed by actual rows.
            group = []
            for cell in lines[j + 1 : j + 19]:
                if _MODEL.fullmatch(cell) or _CAPTION.match(cell) or not _dense(cell):
                    break
                group.append(cell)
            if len(group) >= 2 and any(re.search("[A-Za-z]{2}", cell) for cell in group):
                return True
    return False


def _caption(row: Window[str], pool: Sequence[Window[str]], target: Target) -> str | None:
    """Use the original page overlap for matching only. Never mint merged evidence."""
    options = []
    for other in pool:
        if row.owner != other.owner or row.page is None or row.page != other.page:
            continue
        joined = row.text if row.key == other.key else _joined(row, other)
        if not joined or not _CAPTION.search(_norm(other.text)):
            continue
        clean = _norm(joined)
        captions = list(_CAPTION.finditer(clean))
        if len(captions) != 1:
            continue
        at = captions[0].start()
        tail = clean[at : at + 550]
        if not _DIRECTION.search(tail):
            continue
        if target.datasets and not any(
            re.search(r"(?<!\w)" + re.escape(d) + r"(?!\w)", tail, re.I) for d in target.datasets
        ):
            continue
        if row.key == other.key:
            return row.key
        options.append(other.key)
    return options[0] if len(options) == 1 else None


def ranked_rows(
    goal: str,
    terms: tuple[str, ...],
    spans: Sequence[tuple[str, str, str]],
    offsets: Mapping[str, tuple[int, int]],
) -> tuple[tuple[str, ...], tuple[str, ...]]:
    if not target_result(goal, terms) and not asks_control(goal, terms):
        return (), ()
    return result_choices(
        goal,
        terms,
        [
            Window(key, owner, text, "", False, set(), *offsets[key])
            for key, owner, text in spans
            if key in offsets
        ],
    )


def requested_captions(
    terms: tuple[str, ...],
    support: tuple[str, ...],
    spans: Sequence[tuple[str, str, str]],
) -> tuple[str, ...]:
    """Explicit numbered-table lookups may need the caption on a neighboring segment."""
    ids = {
        match.group(1)
        for term in terms
        if (match := re.fullmatch(r"(?:table\s+|表\s*)(\d{1,3})", term.strip(), re.I))
    }
    if not ids:
        return ()
    selected = []
    for key, _, text in spans:
        if key in support and (match := _CAPTION.search(_norm(text))):
            number = re.search(r"\d+", match[0])
            if number and number[0] in ids:
                selected.append(key)
    return tuple(selected)


def result_choices(
    goal: str, terms: tuple[str, ...], windows: Sequence[Window[str]]
) -> tuple[tuple[str, ...], tuple[str, ...]]:
    target = target_result(goal, terms)
    control = asks_control(goal, terms)
    if not (target or control):
        return (), ()
    pool = [w for w in windows if not w.structured and w.page is not None]
    bodies: dict[str, str] = {}
    captions: dict[str, str] = {}
    reused: dict[str, str] = {}
    for w in pool:
        if control and w.owner not in reused and _REUSE.search(" ".join(_norm(w.text).split())):
            reused[w.owner] = w.key
        if target and w.owner not in bodies and _has_row(w.text, target):
            caption = _caption(w, pool, target)
            if caption:
                bodies[w.owner] = w.key
                if caption != w.key:
                    captions[w.owner] = caption
    return tuple(bodies.values()), tuple(dict.fromkeys((*captions.values(), *reused.values())))
