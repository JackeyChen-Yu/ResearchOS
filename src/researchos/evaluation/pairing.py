"""Group frozen tasks before scoring and resample whole groups of paired questions."""

from collections import defaultdict
from collections.abc import Mapping, Sequence
from math import ceil
from random import Random
from typing import Literal

from researchos.contracts import Contract
from researchos.evaluation.dataset import FrozenDataset, PublicTask
from researchos.tools.papers import arxiv_parts, normalize_doi

MIN_GROUPS, DRAWS = 20, 2000
type Outcomes = Mapping[tuple[str, int], bool]


def _arxiv(value: str) -> str | None:
    doi = normalize_doi(value)
    if doi and doi.startswith("10.48550/arxiv."):
        value = doi.removeprefix("10.48550/arxiv.")
    return arxiv_parts(value)[0]


def paper_groups(dataset: FrozenDataset, tasks: Sequence[PublicTask]) -> list[int]:
    """Return only first-occurrence group numbers in the selected task order."""
    parents = list(range(len(tasks)))
    owners: dict[tuple[str, str], int] = {}
    seen: set[str] = set()

    def root(i: int) -> int:
        while parents[i] != i:
            parents[i] = parents[parents[i]]
            i = parents[i]
        return i

    for i, task in enumerate(tasks):
        keys = [("topic", task.topic_group), ("corpus", task.corpus_id)]
        identities = {task.topic_group, task.corpus_id}
        if task.corpus_id not in seen:
            seen.add(task.corpus_id)
            corpus = dataset.corpus_for(task)
            keys.append(("snapshot", corpus.fingerprint()))
            identities.update(str(d.canonical_url) for d in corpus.documents if d.canonical_url)
        keys.extend(("arxiv", paper) for value in identities if (paper := _arxiv(value)))
        # A later question can bridge two previously separate components.
        for key in keys:
            left, right = root(i), root(owners.setdefault(key, i))
            parents[max(left, right)] = min(left, right)
    groups: dict[int, int] = {}
    return [groups.setdefault(root(i), len(groups) + 1) for i in range(len(tasks))]


def valid_groups(groups: object, tasks: int) -> bool:
    if not isinstance(groups, list) or len(groups) != tasks:
        return False
    largest = 0
    for group in groups:
        if type(group) is not int or not 1 <= group <= largest + 1:
            return False
        largest = max(largest, group)
    return largest > 0


def percentile(values: Sequence[float], quantile: float) -> float:
    data = sorted(values)
    position = (len(data) - 1) * quantile
    lower, upper = int(position), ceil(position)
    return data[lower] + (data[upper] - data[lower]) * (position - lower)


class PairedSuccess(Contract):
    paired_tasks: int
    paired_groups: int | None
    improved_tasks: int
    regressed_tasks: int
    tied_tasks: int
    success_delta_pp: float
    leave_one_group_out_pp: tuple[float, float] | None
    bootstrap_status: Literal["estimated", "unknown_groups", "insufficient_groups"]
    bootstrap_95_pp: tuple[float, float] | None


def paired_success(
    baseline: Outcomes, candidate: Outcomes, seed: int, groups: Mapping[str, int] | None
) -> PairedSuccess:
    """Candidate minus baseline. Each task has one vote, regardless of its group size."""
    if not baseline or baseline.keys() != candidate.keys():
        raise ValueError("配对的题目或重复序号不一致")
    repeat_ids = {repeat for _, repeat in baseline}
    repeats = len(repeat_ids)
    # Each task has exactly the same repeats. Carry the numerator of its mean
    # as an integer so opposite changes cancel exactly, even after exclusions.
    differences: dict[str, int] = defaultdict(int)
    for key in baseline:
        differences[key[0]] += candidate[key] - baseline[key]
    tasks = len(differences)
    if repeat_ids != set(range(1, repeats + 1)) or tasks * repeats != len(baseline):
        raise ValueError("配对重复序号不完整")
    counts = list(differences.values())
    total = sum(counts)

    def delta(numerator: int, n_tasks: int) -> float:
        return 100 * numerator / (n_tasks * repeats)

    clusters: dict[int, list[int]] = defaultdict(list)
    if groups is not None:
        for task, change in differences.items():
            if task not in groups or type(groups[task]) is not int or groups[task] < 1:
                raise ValueError("配对题目缺少论文分组")
            clusters[groups[task]].append(change)
    blocks = [(sum(clusters[k]), len(clusters[k])) for k in sorted(clusters)]
    sensitivity = None
    if len(blocks) >= 2:
        retained = [delta(total - change, tasks - n) for change, n in blocks]
        sensitivity = (min(retained), max(retained))
    interval = None
    if len(blocks) >= MIN_GROUPS:
        rng = Random(seed)
        draws = []
        for _ in range(DRAWS):
            selected = rng.choices(blocks, k=len(blocks))
            # Unequal groups change the number of tasks in each bootstrap sample.
            draws.append(delta(sum(change for change, _ in selected), sum(n for _, n in selected)))
        interval = (percentile(draws, 0.025), percentile(draws, 0.975))
    return PairedSuccess(
        paired_tasks=tasks,
        paired_groups=len(clusters) if groups is not None else None,
        improved_tasks=sum(x > 0 for x in counts),
        regressed_tasks=sum(x < 0 for x in counts),
        tied_tasks=counts.count(0),
        success_delta_pp=delta(total, tasks),
        leave_one_group_out_pp=sensitivity,
        bootstrap_status=(
            "estimated"
            if interval
            else "unknown_groups"
            if groups is None
            else "insufficient_groups"
        ),
        bootstrap_95_pp=interval,
    )
