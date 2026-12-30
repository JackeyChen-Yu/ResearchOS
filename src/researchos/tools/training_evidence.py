"""Recognize bounded, paper-local training descriptions in already ranked PDF spans."""

import re
from collections.abc import Iterable

from researchos.tools.procedure import _normalize, explains_formula

# The first 5 matches stay fixed. Inspect a bounded prefix only for the 3
# optional slots of a scoped training query without a direct definition.
TRAINING_DEPTH = 160
_REQUEST = re.compile(
    r"训练|微调|学习目标|监督信号|数据增强|\b(?:train(?:ing|ed)?|pretrain(?:ing|ed)?|"
    r"fine[ -]?tun(?:e|ing)|data augmentation|learning objectives?)\b",
    re.I,
)
_GENERIC = frozenset(
    "the our and for with use model method metric reference candidate dataset data input "
    "output test paper result evaluation training testing fine tuning".split()
)
_STEPS = re.compile(
    r"\b(?:we|our (?:method|approach|model|process|procedure))\s+(?:\w+\s+){0,3}"
    r"(?:use|uses|follow|follows|adopt|apply|consists? of|comprises?|involves?)\s+"
    r"(?:the\s+)?(?:following\s+)?(?:two|three|four|five|six|[2-9])\s+(?:\w+\s+){0,2}"
    r"(?:steps|components|stages|operations|tasks|techniques|strategies|phases|"
    r"transformations|methods|ways)\s*[:.]",
    re.I,
)
_TRAIN = re.compile(r"\b(?:training|train|fine-tun\w+|supervi\w+|augment\w+)\b", re.I)
_TARGET = re.compile(r"\b(?:loss(?:es)?|objectives?)\b", re.I)
_KIND = re.compile(
    r"\b(?:classification|regression|multiclass|binary|cross[- ]entropy|"
    r"contrastive|squared error)\b"
)
_OTHER = re.compile(
    r"\b(?:references|experimental results|related work|we compare|we evaluate|previous work)\b",
    re.I,
)
_LABEL_GOAL = re.compile(
    r"监督信号|训练信号|训练目标|标签|supervision|training signals?|labels?", re.I
)
_CAPTION = re.compile(r"\btable\s+\d+[.:]", re.I)
_OWN = re.compile(r"\b(?:we|our|combines?|contains?|consists? of)\b", re.I)


def asks_training(goal: str) -> bool:
    return bool(_REQUEST.search(goal))


_CORPUS_GOAL = re.compile(
    r"语料|训练.{0,8}(?:数据|样本)|\b(?:training (?:data|samples?|corpus)|corpora)\b",
    re.I,
)
_CORPUS_USE = re.compile(
    r"\bwe\s+(?:\w+\s+){0,2}(?:train|mix|collect|sample|use|combine|extract|construct)\b"
    r"[^.!?;]{0,125}\b(?:sentences?|samples?|texts?|pairs?|datasets?|corpus|examples?)\b"
    r"|我们.{0,10}(?:使用|混合|采样|收集|抽取).{0,40}(?:句子|语料|样本|数据集)",
    re.I,
)


def corpus_lead(goal: str, opening: str, previous: str) -> bool:
    """Restore a sentence cut before a sample count, only for corpus questions."""
    return bool(
        _CORPUS_GOAL.search(goal)
        and re.match(r"[(（]\s*\d", opening)
        and _CORPUS_USE.search(_normalize(previous))
    )


def _heads(terms: tuple[str, ...]) -> tuple[str, ...]:
    # "human ratings" can be explained in a singular "predict the rating".
    unique: dict[str, None] = {}
    for term in terms:
        words = _normalize(term).casefold().split()
        if not words or not re.fullmatch("[a-z]{4,28}", words[-1]):
            continue
        head = words[-1]
        if head.endswith("s") and not head.endswith("ss"):
            head = head[:-1]
        if head not in _GENERIC:
            unique[head] = None
    return tuple(unique)


def _lists_steps(text: str, heads: tuple[str, ...]) -> bool:
    for match in _STEPS.finditer(text):
        prefix = re.split(r"[.!?;]", text[: match.start()])[-1].strip()
        # If a separate purpose precedes the list, it must name the requested
        # subject. Otherwise allow the subject to appear in the list itself.
        scope = prefix or text[match.end() : match.end() + 180]
        words = set(re.findall("[a-z]+", scope.casefold()))
        if any(word in words or word + "s" in words for word in heads):
            return True
    return False


def training_choices(
    goal: str, terms: tuple[str, ...], spans: Iterable[tuple[str, str, str]]
) -> tuple[str, ...]:
    """Keep one example per training operation and source, breaking ties by original rank."""
    if not asks_training(goal) or not (heads := _heads(terms)):
        return ()
    labels = _LABEL_GOAL.search(goal) is not None
    picked: dict[tuple[str, str], str] = {}
    tables: set[str] = set()
    for key, owner, raw in spans:
        clean = _normalize(raw)
        if not _TRAIN.search(clean) or _OTHER.search(clean):
            continue
        lower = clean.casefold()
        words = set(re.findall("[a-z]+", lower))
        found = tuple(k for k in heads if k in words or k + "s" in words)
        if found and _lists_steps(clean, found):
            picked.setdefault((owner, "steps"), key)
        if found and "=" in clean:
            # A colon may introduce the equation immediately after its subject.
            inline = re.sub(r"(?<=\w):\s+(?=[^\s]{1,10}\s*=)", " ", clean)
            if explains_formula(inline, found):
                picked.setdefault((owner, "formula"), key)
        if (
            _TARGET.search(clean)
            and (_OWN.search(clean) or _CAPTION.search(clean))
            and len(set(_KIND.findall(lower))) >= 2
            and (found or any(term.casefold() in lower for term in terms if len(term) > 7))
        ):
            picked.setdefault((owner, "objective"), key)
            if labels and owner not in tables and _CAPTION.search(clean):
                picked[owner, "objective"] = key
                tables.add(owner)
    return tuple(dict.fromkeys(picked.values()))
