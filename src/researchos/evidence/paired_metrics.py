"""Read two explicit testing protocols from self-contained classification tables.

No paper IDs, reference answers or guessed ordering. An incomplete caption or
ambiguous row yields no binding. Only the original span remains citable.
"""

import re
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass
from decimal import Decimal
from unicodedata import normalize

from researchos.contracts import Claim, Evidence

_HEADER = re.compile(r"(?:model|method|network) top[- ]?1 top[- ]?5", re.I)
_NUMBER = r"([0-9]{1,3}(?:\.[0-9]{1,8})?)"
_ROW = re.compile(
    rf"([a-zA-Z][a-zA-Z0-9._-]{{0,48}}) {_NUMBER} */ *{_NUMBER} {_NUMBER} */ *{_NUMBER}"
)
_PROTOCOL = r"(?:single|ten|[1-9][0-9]?)-crop"
_CAPTION = re.compile(
    r"table (\d{1,3})[.:] (?:the )?top-?1 and top-?5 error rates? on (?:the )?"
    r"([a-z][a-z0-9_-]{0,48}) (validation|test)(?: set)?,? (?:with|using) "
    rf"({_PROTOCOL}) */ *({_PROTOCOL}) (?:testing|evaluation)\.(?= |$)",
    re.I,
)
_QUALIFIED = re.compile(
    r"[?？]|并非|不是|不应|假设|如果|误写|有误|错误地|写反|不能|更正|纠正|相反|后者|前者|矛盾|"
    r"是否|不符|并不|不对|存疑|反例|训练集|对调|颠倒|"
    r"\b(?:not|if|wrong|incorrect|instead|reversed|swapped|former|latter|training set)\b",
    re.I,
)
_LABEL = rf"(?:{_PROTOCOL}|单裁剪|十裁剪|[1-9][0-9]?裁剪)"
_PAIR = re.compile(rf"(?<![\d.]){_NUMBER} *% */ *{_NUMBER} *%")
# Require a directly labelled pair, not two values separated by arbitrary prose.
_RESULT = re.compile(
    rf"(?<![a-z0-9-])({_LABEL}) ?(?:测试)?(?:下|时)?的? ?"
    r"(?:top-?1 ?/ ?top-?5 ?)?(?:错误率|误差率|结果|error rates?)? ?"
    r"(?:分别)?(?:为|是|:|=|were|was|are|is)? ?"
    rf"{_NUMBER} *% */ *{_NUMBER} *%",
    re.I,
)


def _count(label: str) -> int:
    value = label.lower().removesuffix("-crop").removesuffix("裁剪")
    return int(value) if value.isdigit() else 1 if value in {"single", "单"} else 10


def _clean(text: str) -> str:
    return re.sub("[‐‑–−]", "-", normalize("NFKC", text))


@dataclass(frozen=True)
class MetricRow:
    table: str
    dataset: str
    split: str
    model: str
    crops: tuple[int, int]
    values: tuple[tuple[Decimal, Decimal], tuple[Decimal, Decimal]]

    def payload(self) -> dict[str, object]:
        return {
            "table": self.table,
            "dataset": self.dataset,
            "split": self.split,
            "model": self.model,
            "error_rates": {
                f"{count}-crop": {"top-1": str(a), "top-5": str(b)}
                for count, (a, b) in zip(self.crops, self.values, strict=True)
            },
        }


def _parse(lines: list[str], start: int) -> Iterator[MetricRow]:
    rows: dict[str, tuple[Decimal, ...]] = {}
    for pos in range(start, min(start + 25, len(lines))):
        match = _ROW.fullmatch(lines[pos])
        if not match:
            caption = _CAPTION.match(" ".join(lines[pos : pos + 5]).replace("- crop", "-crop"))
            if not caption or not rows:
                return
            table, dataset, split, first, second = caption.groups()
            counts = _count(first), _count(second)
            if counts[0] == counts[1]:
                return
            for model, (a, b, c, d) in rows.items():
                yield MetricRow(table, dataset, split.lower(), model, counts, ((a, c), (b, d)))
            return
        key, *cells = match.groups()
        values = tuple(Decimal(x) for x in cells)
        if key.lower() in rows or max(values) > 100:
            return
        rows[key.lower()] = values


def metric_rows(span: str) -> tuple[MetricRow, ...]:
    lines = [" ".join(line.split()) for line in _clean(span).splitlines() if line.strip()]
    return tuple(
        row
        for index, line in enumerate(lines)
        if _HEADER.fullmatch(line)
        for row in _parse(lines, index + 1)
    )


def _mentions(sentence: str, model: str) -> bool:
    return bool(re.search(rf"(?<![a-z0-9_.-]){re.escape(model)}(?![a-z0-9_.-])", sentence, re.I))


def attach_metric_rows(excerpts: Iterable[dict[str, object]], question: str) -> None:
    """Keep derived rows inside their excerpt, so context selection drops both together."""
    for item in excerpts:
        if item.get("scope") != "full_text" or not isinstance(item.get("text"), str):
            continue
        rows = metric_rows(str(item["text"]))
        if rows:
            named = [row for row in rows if _mentions(_clean(question), row.model)]
            item["paired_metrics"] = [row.payload() for row in (named or rows)[:6]]


def _swapped(sentence: str, row: MetricRow) -> bool:
    if len(set(row.values[0] + row.values[1])) != 4:
        return False
    # Require both complete pairs, at least one explicit protocol and no unrelated
    # model between the subject and its metrics. A single shared number is inconclusive.
    start = re.search(rf"(?<![a-z0-9_.-]){re.escape(row.model)}(?![a-z0-9_.-])", sentence, re.I)
    if not start or not _mentions(sentence, row.dataset):
        return False
    subject = " ".join(sentence[start.end() :].split())
    if re.search(r"准确率|accuracy|top-?5 */ *top-?1", sentence, re.I):
        return False
    if re.search(
        r"测试集|\btest set\b" if row.split == "validation" else r"验证集|\bvalidation\b",
        sentence,
        re.I,
    ):
        return False
    subject = re.sub(
        rf"(?<![a-z0-9_.-]){re.escape(row.model)}(?![a-z0-9_.-])", "", subject, flags=re.I
    )
    if re.search(r"(?<![a-z0-9_-])(?!top-)[a-z][a-z0-9_-]*-\d+(?![a-z0-9_-])", subject, re.I):
        return False
    result_text = re.sub(
        r"top-?1 ?(错误率|误差率|error rate|) ?(?:为|:|=)? ?([\d.]+%) ?[、,] ?"
        r"top-?5 ?\1 ?(?:为|:|=)? ?([\d.]+%)",
        r"\2/\3",
        subject,
        flags=re.I,
    )
    labelled = [
        (_count(label), (Decimal(a), Decimal(b))) for label, a, b in _RESULT.findall(result_text)
    ]
    # A sentence may transcribe the table correctly, then invert its meaning.
    # Two explicitly named protocols are sufficient even with a leading table quote.
    if len(labelled) == 2:
        return dict(labelled) == dict(zip(row.crops, row.values[::-1], strict=True))
    pairs = [(Decimal(a), Decimal(b)) for a, b in _PAIR.findall(subject)]
    protocols = {_count(label) for label in re.findall(_LABEL, sentence, re.I)}
    if (
        len(labelled) != 1
        or len(pairs) != 2
        or set(pairs) != set(row.values)
        or not set(row.crops) <= protocols
    ):
        return False
    count, values = labelled[0]
    return count in row.crops and values == row.values[1 - row.crops.index(count)]


def swapped_claims(claims: Iterable[Claim], evidence: Mapping[str, Evidence]) -> dict[str, str]:
    """Reject only an explicit, complete permutation of a uniquely sourced row."""
    cache: dict[str, tuple[MetricRow, ...]] = {}
    rejected: dict[str, str] = {}
    for claim in claims:
        if (
            claim.kind not in ("fact", "inference")
            or "%" not in normalize("NFKC", claim.text)
            or re.search("[?？]", claim.text)
        ):
            continue
        rows: set[MetricRow] = set()
        for key in claim.evidence_ids:
            if key not in cache:
                item = evidence.get(key)
                cache[key] = (
                    metric_rows(item.exact_span) if item and item.scope == "full_text" else ()
                )
            rows.update(cache[key])
        for sentence in re.split(r"[。!?\n]|\.(?=\s|$)", _clean(claim.text)):
            if _QUALIFIED.search(sentence):
                continue
            matches = [row for row in rows if _mentions(sentence, row.model)]
            if len(matches) == 1 and _swapped(sentence, matches[0]):
                row = matches[0]
                rejected[claim.claim_id] = (
                    f"表 {row.table} 中 {row.model} 的两组错误率与裁剪协议对调。"
                    "请按原表注核对 paired_metrics，逐个条件列出 top-1 和 top-5。"
                )
                break
    return rejected
