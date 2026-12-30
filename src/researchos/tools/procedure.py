"""Prioritize explicit descriptions of requested measurements in scoped PDF results."""

import re
import unicodedata
from collections.abc import Iterable

from researchos.tools.component_evidence import component_terms
from researchos.tools.experimental_setup import setup_question
from researchos.tools.inference_cost import cost_question
from researchos.tools.result_rows import asks_control, target_result

STANDARD_HITS = 5
# Two direct explanations and a possible lead-in on the same page.
METHOD_HITS = STANDARD_HITS + 3
METHOD_MIN_CONTEXT = 32_000

_GOAL = re.compile(
    r"定义|计算|估计|量化|构建|如何训练|怎样训练|所需的?数据|训练.{0,10}(?:方式|流程|数据|方法|过程|语料|样本)"
    r"|\b(?:defin(?:ed?|itions?)|comput(?:ed?|ation)|calculat(?:ed?|ion)|estimat(?:ed?|ion)|"
    r"training (?:data|method|procedure|corpus|samples?)|how.{1,40}\b(?:train|measur)\w*)\b",
    re.I,
)
# A named quantity should be close to the operation that defines or estimates it.
# Avoid matches across unrelated sentences, headings and table cells.
_RELATION = re.compile(
    r"\b(?:(?:is|are)\s+(?:(?:then|typically|formally|directly)\s+)?"
    r"(?:computed|calculated|estimated|defined|measured|obtained)\s+(?:as|by|using|from|with)"
    r"|(?:allows?|enables?)\s+(?:us\s+)?to\s+(?:estimate|compute|measure|calculate)"
    r"|(?:inputs?|training data)\b[^.;:!?|]{0,54}\b(?:requires?|consists? of|includes?))\b"
    r"|计算为|定义为|计算方法为|通过.{1,16}估计",
    re.I,
)


def _normalize(text: str) -> str:
    return " ".join(
        re.sub(r"(?<=[a-z])-\s*\n(?=[a-z])", "", unicodedata.normalize("NFKC", text)).split()
    )


_ORDINARY = frozenset(
    "the our its this that these those which their from are were how what when where and for "
    "any each using data method results model paper table score metric measure".split()
)
_CLAUSE = re.compile(
    r"[.!?;|:。！？；：]|\b(?:but|whereas|instead of|rather than|except|not)\b"
    r"|\b(?:unlike|compared (?:to|with))\b[^,]{0,70},",
    re.I,
)


def _abbreviation(value: str) -> str | None:
    parts = re.split(r"[- ]+", value)
    if 3 <= len(parts) <= 6 and all(re.fullmatch("[A-Za-z]{2,}", p) for p in parts):
        return "".join(p[0] for p in parts).upper()
    return None


def procedure_terms(
    goal: str,
    phrases: Iterable[str],
    *,
    passages: Iterable[str] = (),
) -> tuple[str, ...]:
    if not _GOAL.search(goal):
        return ()
    keys: dict[str, None] = {}
    aliases: dict[str, str] = {}
    for phrase in phrases:
        value = _normalize(phrase)
        if value.casefold() in _ORDINARY and not value.isupper():
            continue
        if (
            " " in value
            or re.fullmatch(r"[A-Z][A-Za-z0-9-]{2,24}", value)
            or re.fullmatch(r"[\u3400-\u9fff]{2,20}", value)
        ):
            keys[value if value.isupper() else value.casefold()] = None
            if abbreviation := _abbreviation(value):
                aliases[value] = abbreviation
    # A plausible initialism alone is insufficient. Resolve it in this paper,
    # never borrowing a definition from another document in the same batch.
    if aliases:
        snippets = [_normalize(t) for t in passages]
        for value, alias in aliases.items():
            full = r"[- ]+".join(map(re.escape, re.split(r"[- ]+", value)))
            pattern = re.compile(r"(?i:\b" + full + r")\s*\(\s*" + alias + r"\b")
            if any(pattern.search(t) for t in snippets):
                keys[alias] = None
    return tuple(keys)


def concept_key(phrase: str) -> str:
    return _abbreviation(phrase) or phrase.casefold().upper()


def study_query_limit(
    goal: str,
    terms: tuple[str, ...],
    *,
    enabled: bool,
    context: int | None,
) -> int:
    """Reserve result slots in the plan, before any search or tool approval."""
    if (
        enabled
        and (context or 0) >= METHOD_MIN_CONTEXT
        and (
            procedure_terms(goal, terms)
            or component_terms(goal, terms)
            or setup_question(goal, terms)
            or cost_question(goal, terms)
            or target_result(goal, terms)
            or asks_control(goal, terms)
        )
    ):
        return METHOD_HITS
    return STANDARD_HITS


def mentions_procedure(text: str, phrases: tuple[str, ...]) -> bool:
    normalized = _normalize(text)
    return any(_contains(normalized, phrase) for phrase in phrases)


def matched_phrases(text: str, terms: tuple[str, ...]) -> int:
    """Count distinct complete phrases, ignoring punctuation-only and generic terms."""
    names = {
        value
        for term in terms
        if len(value := _normalize(term).casefold()) >= 3
        and value not in _ORDINARY
        and any(c.isalnum() for c in value)
    }
    clean = _normalize(text)
    return sum(_contains(clean, name) for name in names)


def _contains(text: str, phrase: str) -> bool:
    where = text if phrase.isupper() else text.casefold()
    if phrase not in where:
        return False
    return not phrase.isascii() or bool(
        re.search(r"(?<![A-Za-z0-9])" + re.escape(phrase) + r"(?![A-Za-z0-9])", where)
    )


def procedure_matches(text: str, phrases: tuple[str, ...]) -> tuple[str, ...]:
    if not phrases:
        return ()
    clean = _normalize(text)
    matches: dict[str, None] = {}
    for match in _RELATION.finditer(clean):
        prefix = clean[max(0, match.start() - 75) : match.end()]
        context = _CLAUSE.split(prefix)[-1]
        for phrase in phrases:
            if _contains(context, phrase):
                matches[phrase] = None
    return tuple(matches)


_FORMULA_GOAL = re.compile(
    r"定义|计算|估计|加权|公式|度量|量化|得分|评分方法"
    r"|\b(?:equations?|formulas?|weighting|defin(?:ed?|itions?)|calculat(?:e[ds]?|ion)"
    r"|comput(?:e[ds]?|ation)|estimat(?:e[ds]?|ion)|scoring)\b",
    re.I,
)
_EQUAL = re.compile(r"(?<![=<>!])=(?!=)")
_DEFINITION = re.compile(r"\bwhere\b|其中|式中", re.I)
_END_SENTENCE = re.compile(r"[。！？!?;；]|\.(?!\d)")
_EXPLICIT_MATH = re.compile(r"[∑∏∫√]|\b(?:log|exp)\s*[(\d]", re.I)
_NOTATION = re.compile(
    r"(?:[a-zα-ω]\s*\(|[∑∏∫√]|[|‖].{1,15}[|‖]|[+−×÷/]|[a-z]\s*[-*]\s*[a-z])", re.I
)


def formula_terms(goal: str, terms: Iterable[str]) -> tuple[str, ...]:
    """Accept a single named quantity only with a nearby explained formula."""
    if not _FORMULA_GOAL.search(goal):
        return ()
    result: dict[str, None] = {}
    for term in terms:
        normalized = _normalize(term).casefold()
        if normalized in _ORDINARY or normalized in {"input", "output", "reference", "candidate"}:
            continue
        if " " in normalized or re.fullmatch(r"[a-z]{4,32}|[\u3400-\u9fff]{2,20}", normalized):
            result[normalized] = None
    return tuple(result)


def explains_formula(text: str, names: tuple[str, ...]) -> bool:
    if not names or "=" not in text:
        return False
    clean = _normalize(text)
    for match in _EQUAL.finditer(clean):
        before = clean[max(0, match.start() - 140) : match.start()]
        after = _END_SENTENCE.split(clean[match.end() : match.end() + 160], maxsplit=1)[0]
        definition = _DEFINITION.search(after)
        rhs = after[: definition.start()] if definition else after
        if "=" in rhs and not _NOTATION.search(rhs.split("=", 1)[0]):
            continue
        if not (definition or _EXPLICIT_MATH.search(rhs)) or not _NOTATION.search(rhs):
            continue
        # Bind the name to the left side. A later sentence with the search
        # phrase, or an unrelated numeric result, is insufficient.
        clause = _CLAUSE.split(before)[-1]
        if any(_contains(clause, name) for name in names):
            return True
    return False
