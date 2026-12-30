"""Find direct evidence about the position or default state of a named component."""

import re
import unicodedata
from collections.abc import Iterable

_INTENT = re.compile(
    r"自带|保留.{0,15}(?:原有|默认|自身)|(?:加|用|施加|放|应用)在(?:何处|哪里|哪)|"
    r"施加位置|作用位置|哪些层|是否(?:禁用|移除)|默认(?:组件|配置|设置)|"
    r"\b(?:built[ -]in|retain(?:ed)?|default|(?:which|what) layers?|"
    r"where.{0,52}\b(?:appl\w+|insert\w+|add\w+|place\w+|us\w+))\b",
    re.I,
)
_TOKEN = re.compile(r"(?<![a-z0-9_-])[a-z][a-z0-9_-]{2,31}(?![a-z0-9_-])")
_SKIP = frozenset(
    "the where which and with how what add added apply applied layer layers original default "
    "setting training model data input output settings retained retain built-in used use keep "
    "their method methods named they each after before between other whether using both for "
    "paper papers from does are was that not any pretrained setup results".split()
)
_CONFIG = re.compile(
    r"\bwe (?:do not |also |specifically )?(?:keep|use|retain|remove|disable|replace|add|"
    r"omit|turn off|enable|freeze|discard)\b[^.;:!?]{0,36}\b"
    r"(?:default|original|built[ -]in|standard|additional|extra)\b",
    re.I,
)
_APPLY = re.compile(
    r"\bwe (?:randomly |then |also |only |directly )?(?:apply|drop|insert|add|mask|place|"
    r"attach|inject|zero out|perform)\b[^.;:!?]{0,72}\b(?:on|at|in|to|before|after|between)"
    r"\b[^.;:!?]{0,34}\b(?:layers?|blocks?|inputs?|activations?|outputs?|embeddings?|features?)\b",
    re.I,
)
_EXCLUDE = re.compile(
    r"\b(?:baselines?|prior work|et al|instead of|unlike|previous work|could|would|"
    r"other methods|related work|references|ablation|if we)\b|\[\d+(?:,\s*\d+)*\]",
    re.I,
)


def component_terms(goal: str, terms: Iterable[str]) -> tuple[str, ...]:
    """Only search English names explicitly shared by objective and approved keywords."""
    if not _INTENT.search(goal):
        return ()
    words = set(_TOKEN.findall(goal.casefold())) - _SKIP
    return tuple(
        dict.fromkeys(t for name in terms for t in _TOKEN.findall(name.casefold()) if t in words)
    )


def _signals(text: str, wanted: set[str]) -> tuple[bool, bool]:
    raw = unicodedata.normalize("NFKC", text)
    flat = " ".join(re.sub(r"(?<=[a-z])-\s*\n(?=[a-z])", "", raw).split())
    if not wanted.intersection(_TOKEN.findall(flat.casefold())):
        return False, False
    config = placement = False
    for match in _CONFIG.finditer(flat):
        tail = flat[match.end() : match.end() + 60]
        phrase = re.split("[.;:!?]", tail, maxsplit=1)[0]
        lead = flat[max(0, match.start() - 60) : match.start()]
        if wanted.intersection(_TOKEN.findall(phrase.casefold())) and not _EXCLUDE.search(
            lead + match[0] + phrase
        ):
            config = True
    for match in _APPLY.finditer(flat):
        # A short subsection can introduce its subject just before the operation.
        lead = flat[max(0, match.start() - 230) : match.start()]
        claim = match[0]
        if _EXCLUDE.search(lead[-45:] + claim):
            continue
        direct = wanted.intersection(_TOKEN.findall(claim.casefold()))
        local = wanted.intersection(_TOKEN.findall(lead.casefold()))
        if direct or (
            local and re.search(r"\b(?:our experiments|this setting|this approach)\b", lead, re.I)
        ):
            placement = True
    return config, placement


def component_choices(
    goal: str, terms: tuple[str, ...], spans: Iterable[tuple[str, str, str]]
) -> tuple[str, ...]:
    """One direct statement per paper and facet, breaking ties by the original rank."""
    wanted = set(component_terms(goal, terms))
    if not wanted:
        return ()
    config: dict[str, str] = {}
    locations: dict[str, str] = {}
    for key, owner, text in spans:
        if owner in config and owner in locations:
            continue
        policy, placement = _signals(text, wanted)
        if policy:
            config.setdefault(owner, key)
        if placement:
            locations.setdefault(owner, key)
    return tuple(dict.fromkeys((*config.values(), *locations.values())))
