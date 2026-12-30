"""Direct implementation statements and training schedules in matched PDF paragraphs."""

import re
import unicodedata
from collections.abc import Mapping, Sequence

_PLACEMENT = re.compile(
    r"接在|什么位置|插入位置|接入位置|放在|接入方式|连接位置|插在哪|"
    r"\b(?:placement|insertion point|where .{0,45}\b(?:placed|attached|inserted|connected))\b",
    re.I,
)
_SETTING = re.compile(
    r"训练(?:\s*[A-Za-z][\w.-]{1,36}\s*的?)?(?:设置|参数|超参|配置|细节|条件|策略)|"
    r"学习率|批量大小|批大小|"
    r"\b(?:training (?:settings?|hyperparameters?|details?|schedules?|configurations?)|"
    r"learning rate|batch size)\b",
    re.I,
)
_METHOD = re.compile(r"计算|实现|生成|定义|\b(?:comput\w+|implement\w+|defined|generated)\b", re.I)
_FORM = re.compile(
    r"\b(?:(?:is|are|can be) (?:readily |efficiently |simply )?"
    r"(?:achieved|implemented|computed|realized) (?:by|using|with|via))\b",
    re.I,
)
_POSITION = re.compile(
    r"\b(?:act|placed?|insert(?:ed)?|attach(?:ed)?|appl(?:y|ied)|add(?:ed)?|position(?:ed)?|"
    r"integrat(?:e|ed)|connect(?:ed)?) (?:directly |immediately )?"
    r"(?:just )?(?:before|after|between)"
    r"\b[^.;!?]{0,64}\b(?:sum(?:mation)?|activation|branch|layers?|blocks?|modules?|"
    r"pooling|convolutions?|connections?|projections?|addition|normalization)\b"
    r"|\bwe (?:directly |simply )?(?:replace|substitute)\b[^.;!?]{1,64}\b(?:by|with|for)\b"
    r"[^.;!?]{1,70}\b(?:same|identical|original|unchanged) "
    r"(?:setup|configuration|position|architecture)\b",
    re.I,
)
_OTHER = re.compile(
    r"\b(?:prior (?:work|studies)|previous studies|references|baseline only|"
    r"ablation(?:s| study)?|related work|variant(?:s)? (?:we|of)|could|would|if we)\b",
    re.I,
)
_SETTINGS = (
    re.compile(r"\b(?:learning rate|step size|lr)\b", re.I),
    re.compile(r"\b(?:mini[ -]?)?batch size\b", re.I),
    re.compile(r"\b(?:momentum|weight decay)\b", re.I),
    re.compile(
        r"\b(?:trained for |training for |trained within )?\d+\s+(?:epochs?|iterations?)\b", re.I
    ),
)
_VALUE = re.compile(r"^(?:\s+(?:is|of|to|was|set|equal)){0,4}\s*[=:]?\s*\d")
_WORD = re.compile(r"[a-z][a-z0-9-]{1,31}")
_GENERIC = set(
    "the with and how using used was are for block blocks module modules attention step method "
    "model layer settings network size training table position insertion".split()
)


def setup_question(goal: str, terms: tuple[str, ...]) -> bool:
    """Require a structural request with a named concept, or specific requested knobs."""
    query = " ".join(terms)
    return bool(
        (_PLACEMENT.search(goal) and set(_WORD.findall(query.casefold())) - _GENERIC)
        or (_SETTING.search(goal) and any(pattern.search(query) for pattern in _SETTINGS[:3]))
    )


def _schedule(text: str) -> int:
    measures = 0
    for pattern in _SETTINGS[:3]:
        for match in pattern.finditer(text):
            if _VALUE.match(text[match.end() : match.end() + 40]):
                measures += 1
                break
    return measures + int(bool(_SETTINGS[3].search(text)))


def _lead(
    key: str,
    owner: str,
    spans: Sequence[tuple[str, str, str]],
    offsets: Mapping[str, tuple[int, int]],
) -> str | None:
    """Only associate an overlapping, earlier hit from this version and page."""
    if key not in offsets:
        return None
    page, start = offsets[key]
    for prev, source, text in spans:
        if owner != source or prev not in offsets:
            continue
        earlier, at = offsets[prev]
        if page == earlier and at < start < at + len(text):
            return prev
    return None


def setup_choices(
    goal: str,
    terms: tuple[str, ...],
    spans: Sequence[tuple[str, str, str]],
    offsets: Mapping[str, tuple[int, int]],
    top: int,
) -> tuple[str, ...]:
    return setup_candidates(goal, terms, spans, offsets, top)[0]


def setup_candidates(
    goal: str,
    terms: tuple[str, ...],
    spans: Sequence[tuple[str, str, str]],
    offsets: Mapping[str, tuple[int, int]],
    top: int,
) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """Return setup hits and the subset with an explicit implementation in each paper."""
    setting = bool(_SETTING.search(goal) and any(p.search(" ".join(terms)) for p in _SETTINGS[:3]))
    placement = bool(_PLACEMENT.search(goal))
    method = bool(_METHOD.search(goal))
    if not (setting or placement or method):
        return (), ()
    names = {term.casefold() for term in terms if " " in term and len(term) > 5}
    words = set(_WORD.findall(" ".join(terms).casefold())) - _GENERIC
    anchors = words - {"convolution", "adaptive", "kernel", "learning", "rate", "batch"}
    selected: dict[tuple[str, str], str] = {}
    best: dict[str, tuple[bool, int]] = {}
    prefixes: dict[str, str] = {}
    methods: dict[str, int] = {}
    for key, owner, span in spans:
        text = " ".join(
            re.sub(r"(?<=[a-z])-\s*\n(?=[a-z])", "", unicodedata.normalize("NFKC", span)).split()
        )
        if setting and not _OTHER.search(text) and (score := _schedule(text)) >= 2:
            lead = _lead(key, owner, spans[:top], offsets)
            strength = (bool(lead), score)
            if owner not in best or strength > best[owner]:
                best[owner] = strength
                selected[owner, "settings"] = key
                if lead:
                    prefixes[owner] = lead
        if placement and (owner, "placement") not in selected:
            for m in _POSITION.finditer(text):
                nearby = text[max(0, m.start() - 150) : m.end()]
                if not _OTHER.search(nearby) and anchors.intersection(
                    _WORD.findall(nearby.casefold())
                ):
                    selected[owner, "placement"] = key
                    break
        if method and methods.get(owner, 0) < 3:
            for m in _FORM.finditer(text):
                tail = text[m.end() : m.end() + 120].replace("i.e.", "ie")
                clause = re.split(r"[.;!?]", tail, maxsplit=1)[0].casefold()
                if _OTHER.search(text[max(0, m.start() - 52) : m.end()]):
                    continue
                names_match = any(
                    re.search(r"(?<![a-z0-9])" + re.escape(name) + r"(?![a-z0-9])", clause)
                    for name in names
                )
                # An implementation equation can use multiple individual query words
                # without literally repeating a longer name from the plan.
                equation = bool(re.search(r"\w\s*=\s*\S", clause))
                partial = equation and len(words.intersection(_WORD.findall(clause))) >= 2
                # An exact implementation with its equation outranks a prose
                # description. Original retrieval order breaks ties.
                score = 2 + int(equation) if names_match else int(partial)
                if score > methods.get(owner, 0):
                    methods[owner] = score
                    selected[owner, "method"] = key
    direct = tuple(selected[owner, "method"] for owner, score in methods.items() if score >= 2)
    hits = tuple(dict.fromkeys((*selected.values(), *prefixes.values())))
    return hits, direct if len(direct) >= 2 else ()
