"""Filter high-confidence restatements before a study amendment is reviewed.

Never infer support from the union of unrelated statements. A single verified
claim must cover the proposed citation set, dimension and substantive content.
The remaining claims still require independent evidence and coverage checks.
"""

import re
from collections import Counter
from unicodedata import normalize

from researchos.contracts import Claim, ReportDraft

# Keep mathematical signs, case-sensitive identifiers, units and decimal places.
# Do not apply NFKC to equations (x² and x2 are different).
_PUNCT = str.maketrans("，。；：（）％−", ",.;:()%-")
_ALIAS = {
    "α": "alpha",
    "β": "beta",
    "γ": "gamma",
    "束搜索": "beam search",
    "准确度": "准确率",
    "达到": "为",
    "达到了": "为",
    "等于": "为",
    "报告了": "",
    "指出了": "",
}
_TERMS = re.compile("|".join(sorted(_ALIAS, key=len, reverse=True)))
_SCOPE = re.compile(
    r"不|没|无|非|未|仅|只|除非|至少|至多|最多|最少|超过|低于|高于|大于|小于|"
    r"提高|下降|优于|劣于|增加|减少|提升|降低|相同|不同|相反|可能|假设|如果|"
    r"显著|约|平均|中位|训练集|验证集|测试集|开发集|百分[比点]|倍|单独|联合|"
    r"(?<![a-z])(?:not|no|only|never|without|except|if|may|might|approximately|"
    r"unless|instead|when|whereas|using|with|under|between|per|during|"
    r"above|below|before|after|increase[ds]?|decrease[ds]?|higher|lower)(?![a-z])|"
    r"[%‰=<>±≤≥≠~≈×÷^?!？]",
    re.I,
)
_VALUE = r"[+-]?(?:\d+(?:\.\d+)?|\.\d+)(?:[eE][+-]?\d+)?"
_TOKEN = re.compile(rf"{_VALUE}|[a-zA-Z]+(?:[-_][a-zA-Z0-9]+|\d+)*|[^\s,;:、.()\[\]“”‘’]")
_NUMBER = re.compile(_VALUE)
_COLUMNS = re.compile(r"[A-Z][A-Za-z0-9-]*(?:/[A-Z][A-Za-z0-9-]*){2,}")
_VALUES = re.compile(rf"{_VALUE}(?:/{_VALUE}){{2,}}")
_PHASE = re.compile(r"(预训练|微调|评估|验证|测试)(?:的?设置中|表显示)")
_PAIR = re.compile(rf"前者([^,;。]{{1,32}}?)为\s*({_VALUE}),\s*后者为\s*({_VALUE})")
_UNIT = re.compile(
    r"(?<=\d)\s*(?:秒|毫秒|分钟|小时|天|轮|次|步|个|万|亿|"
    r"(?:s|ms|h|KB|MB|GB|GiB|k|M|B|epochs?|steps?|hours?)\b)"
)


def _clean(text: str) -> str:
    cleaned = normalize("NFC", text).translate(_PUNCT)
    cleaned = re.sub(r"(?<=任务)中|还(?=在)", "", cleaned)
    cleaned = re.sub(r"(?<=\s)和(?=\s)", "与", cleaned)
    return _TERMS.sub(lambda m: _ALIAS[m[0]], cleaned)


def _aligned(new: str, old: str) -> tuple[str, str]:
    # Compound model labels are sometimes concatenated in PDF text. Split
    # only at a boundary explicitly given by the writer and seen in the prior.
    labels = set(re.findall(r"[A-Z]{3,}", new))
    for head in sorted(labels, key=lambda s: (-len(s), s)):
        if re.search(rf"(?<![A-Za-z]){head}(?![A-Za-z])", old):
            old = re.sub(rf"(?<![A-Za-z]){head}(?=[A-Z]{{3}})", head + " ", old)
    # A shared ordered header can move from a parenthesis to the front of a
    # row. Never discard an unmatched or permuted header or a single ratio.
    headers = _COLUMNS.findall(new)
    if len(headers) == 1 and headers == _COLUMNS.findall(old) and "顺序" in old:

        def rows(text: str) -> str:
            body = _COLUMNS.sub("", re.sub(r"按\s*(?=" + headers[0] + ")", "", text))
            return _VALUES.sub(lambda m: m[0].replace("/", " "), body)

        new, old = rows(new), rows(old)
    # A single phase in a heading may be repeated as an introductory clause.
    phases = _PHASE.findall(new)
    if len(phases) == 1 and phases == _PHASE.findall(old):
        new, old = _PHASE.sub("", new), _PHASE.sub("", old)
    if "分别" in old:
        # Keep both subject names and both values in their original order.
        pair = _PAIR.search(new)
        if pair and len(parts := pair[1].split()) == 2:
            prefix, parameter = parts
            if (
                parameter in {"alpha", "beta", "gamma"}
                and prefix in new[: pair.start()].split()
                and prefix in old.split()
                and re.search(rf"{parameter}\s*分别为", old)
            ):
                new = new[: pair.start(1)] + " " + parameter + " " + new[pair.end(1) :]
        new = _PAIR.sub(r"\1分别为 \2 与 \3", new)
        new = re.sub(r"(?<=\))的(?=\s+[a-z])", "", new)
    return new, old


def _contained(new: list[str], old: list[str]) -> bool:
    if new == old:
        return True
    if len(new) < 8 or 3 * len(new) < len(old) or new[0] != old[0]:
        return False
    # Never skip a numeric observation before a retained observation.
    # Numbers and labels are tokens, so 2 cannot match 12, and reordered
    # labels or changed signs cannot pass just because word sets coincide.
    pos = 0
    numeric = [n for n, t in enumerate(new) if _NUMBER.fullmatch(t)]
    consecutive = 0
    longest = 0
    for index, token in enumerate(new):
        skipped_value = False
        while pos < len(old) and old[pos] != token:
            consecutive = 0
            skipped_value |= _NUMBER.fullmatch(old[pos]) is not None
            pos += 1
        if pos == len(old):
            return False
        if skipped_value and numeric and index <= numeric[-1]:
            return False
        pos += 1
        consecutive += 1
        longest = max(longest, consecutive)
    # Scattered single-character matches are weak evidence of a restatement.
    return longest >= 5


def _restates(new: str, old: str) -> bool:
    if new == old:
        return True
    if len(new) > 1200 or len(old) > 1200:
        return False
    new, old = _clean(new), _clean(old)
    # Math punctuation and explicit contrast/correction require a reviewer.
    if re.search(
        r"[=^*+<>≤≥≠±×÷]|取代|而非|分别对应|更正|修正|反例|更准确|纠正|相反|改为"
        r"|\b(?:correction|rather than|instead of|versus|vs)\b",
        new + " " + old,
        re.I,
    ):
        return False
    if _SCOPE.findall(new) != _SCOPE.findall(old):
        return False
    if [s.strip() for s in _UNIT.findall(new)] != [s.strip() for s in _UNIT.findall(old)]:
        return False
    new, old = _aligned(new, old)
    candidate = _TOKEN.findall(new)
    if _contained(candidate, _TOKEN.findall(old)):
        return True
    # A shorter description can omit a parenthetical aside. Do not match
    # across an earlier observation assigned to another subject in the text.
    body = re.sub(r"\([^()]{1,80}\)", " ", old)
    return old != body and _contained(candidate, _TOKEN.findall(body))


def novel_additions(prior: ReportDraft, proposed: ReportDraft) -> ReportDraft:
    """Keep the original order, IDs, references and tags of surviving amendments."""
    existing = tuple(prior.iter_claims())
    reserved = {c.claim_id for c in existing}
    counts = Counter(c.claim_id for c in proposed.iter_claims())

    def redundant(item: Claim) -> bool:
        # Leave malformed IDs and unsupported claim types to normal validation.
        if (
            not item.evidence_ids
            or not all(e.strip() for e in item.evidence_ids)
            or not item.claim_id
            or item.kind not in ("fact", "inference")
            or item.claim_id in reserved
            or counts[item.claim_id] != 1
        ):
            return False
        tag = proposed.assignments.get(item.claim_id)
        if tag is not None and not item.supports_cell(tag):
            return False
        return any(
            item.kind == old.kind
            and tag == prior.assignments.get(old.claim_id)
            and set(item.evidence_ids).issubset(old.evidence_ids)
            and _restates(item.text, old.text)
            for old in existing
        )

    # Both writer contracts put additions in summary_claims. Do not silently
    # rewrite a section, a limitation or an unbound assignment during filtering.
    removed = {item.claim_id for item in proposed.summary_claims if redundant(item)}
    if not removed:
        return proposed
    return proposed.model_copy(
        update={
            "summary_claims": tuple(
                c for c in proposed.summary_claims if c.claim_id not in removed
            ),
            "assignments": {k: v for k, v in proposed.assignments.items() if k not in removed},
        }
    )
