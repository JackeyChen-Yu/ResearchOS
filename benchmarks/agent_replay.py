"""Counterfactual retrieval. Replay validated actions, never synthesize answers."""

from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from math import log2
from pathlib import Path
from statistics import fmean

from agent_archive import Row, Trial, check_manifest, search_events

from researchos.contracts import PaperSearchArgs, SearchArgs
from researchos.evaluation.dataset import FrozenDataset, Label
from researchos.evaluation.recall import measure
from researchos.evidence.ledger import passage_evidence_id
from researchos.providers.strategies import fixed_query, lexical_query
from researchos.tools.local import LocalCorpus

MODES = ("baseline", "bm25", "embedding", "rrf", "rerank")
K = 5  # Historical actions and ranking metrics are defined at this cutoff.
type Orders = dict[str, tuple[str, ...]]


@dataclass(frozen=True)
class _Prepared:
    corpus: LocalCorpus
    queries: tuple[tuple[SearchArgs, tuple[str, ...]], ...]


def _check_order(order: Sequence[str], limit: int = K) -> None:
    if (
        len(order) > limit
        or any(not isinstance(key, str) or not key.strip() for key in order)
        or len(set(order)) != len(order)
    ):
        raise ValueError("单次检索的证据编号无效、重复或超过排名上限")


def _prepare(trial: Trial, dataset: FrozenDataset) -> _Prepared:
    if trial.group != "main" or trial.entry.strategy not in ("F", "B0"):
        raise ValueError("历史检索回放仅支持主组 F 和 B0 策略")
    check_manifest("main", dataset.manifest)
    if (
        trial.task not in dataset.tasks
        or trial.entry.task_id != trial.task.id
        or trial.entry.category != trial.task.category
        or trial.entry.repeat != 1
    ):
        raise ValueError("原始任务、类别或重复号不匹配")
    pairs = search_events(trial)
    if not pairs or (trial.entry.strategy == "B0" and len(pairs) != 1):
        raise ValueError("缺少可配对的检索轨迹")
    corpus = dataset.corpus_for(trial.task)
    queries = []
    for event, finished in pairs:
        args = event.details.get("validated_args")
        tool = event.details.get("tool")
        if trial.entry.strategy == "F":
            if tool is not None and tool not in ("search_openalex", "search_arxiv"):
                raise ValueError("检索工具与 F 策略不匹配")
            paper = PaperSearchArgs.model_validate(args)
            query = lexical_query(paper.query, paper.limit)
        else:
            if tool is not None and tool != "search_local":
                raise ValueError("检索工具与 B0 策略不匹配")
            query = SearchArgs.model_validate(args)
            if query != fixed_query(trial.task.question).query:
                raise ValueError("固定检索与原题不一致")
        if query.limit != K:
            raise ValueError("历史检索必须使用 K=5")
        old = corpus.search_ranked(query)
        hits = finished.details.get("hits")
        if (
            old.ranking.method != "lexical"
            or old.ranking.limit != K
            or not isinstance(hits, list)
            or any(not isinstance(h, dict) for h in hits)
            or [h.document.id for h in old.hits] != [h.get("fixture_id") for h in hits]
        ):
            raise ValueError("原检索返回顺序或上限无法复现")
        _check_order(old.ranking.returned_ids)
        queries.append((query, old.ranking.returned_ids))
    return _Prepared(corpus, tuple(queries))


def _run(prepared: _Prepared, models: Path) -> list[Orders]:
    hybrid = prepared.corpus.with_retrieval(
        "rerank", models / "multilingual-e5-small", models / "mmarco-minilm"
    )
    searches = []
    for query, baseline in prepared.queries:
        ranking = hybrid.search_ranked(query).ranking
        if (
            ranking.method != "rerank"
            or not ranking.channels
            or not ranking.rerank
            or ranking.limit != K
        ):
            raise ValueError("缺少检索通道或重排记录")
        _check_order(ranking.channels.bm25, ranking.channels.depth)
        _check_order(ranking.channels.embedding, ranking.channels.depth)
        searches.append(
            {
                "baseline": baseline,
                "bm25": ranking.channels.bm25[:K],
                "embedding": ranking.channels.embedding[:K],
                "rrf": ranking.rerank.before_ids[:K],
                "rerank": ranking.returned_ids,
            }
        )
    return searches


def replay(trial: Trial, dataset: FrozenDataset, models: Path) -> list[Orders]:
    return _run(_prepare(trial, dataset), models)


def discounted_gain(ranks: Sequence[int]) -> float:
    if any(type(i) is not int or not 1 <= i <= K for i in ranks) or len(set(ranks)) != len(ranks):
        raise ValueError("命中名次必须是 1 到 5 之间不重复的整数")
    return sum(1 / log2(i + 1) for i in ranks)


def metrics(label: Label, ids: dict[str, str], orders: Sequence[tuple[str, ...]]) -> Row:
    for order in orders:
        _check_order(order)
    union = {key for order in orders for key in order}
    counts = measure(label, ids, union, union)
    if not counts.targets or not orders:
        raise ValueError("缺少标注或检索记录")
    targets = {ids[doc] for a in label.aspects for group in a.source_groups for doc in group}
    ideal = discounted_gain(range(1, min(K, len(targets)) + 1))
    ranks = [[i for i, key in enumerate(order, 1) if key in targets] for order in orders]
    return {
        "queries": len(orders),
        "targets": len(targets),
        "hits": counts.returned_hits,
        "covered": counts.covered,
        "required": counts.required,
        "complete": counts.covered == counts.required,
        "recall": counts.recall_at_k,
        "ranks": ranks,
        "mrr": fmean(1 / r[0] if r else 0 for r in ranks),
        "ndcg": fmean(discounted_gain(r) / ideal for r in ranks),
    }


def experiment(dataset: FrozenDataset, trials: list[Trial], models: Path) -> list[Row]:
    # The archive also contains scheduling, memory, A1 and B1 controls.
    main = [t for t in trials if t.group == "main" and t.entry.strategy not in ("A1", "B1")]
    expected = Counter((task.id, policy) for task in dataset.tasks for policy in ("F", "B0"))
    if not main or Counter((t.task.id, t.entry.strategy) for t in main) != expected:
        raise ValueError("主组每题必须恰有一份 F 和 B0 检索轨迹")
    # Preflight the entire paired batch before loading even the first local model.
    prepared = [(t, _prepare(t, dataset)) for t in main]
    traces = [(t, _run(plan, models)) for t, plan in prepared]
    # No labels are passed to the policy, encoder, reranker, or search method.
    labels = dataset.labels()
    rows = []
    for trial, searches in traces:
        task = trial.task
        ids = {d.id: passage_evidence_id(d) for d in dataset.corpora[task.corpus_id].documents}
        for mode in MODES:
            rows.append(
                {
                    "task": task.id,
                    "strategy": trial.entry.strategy,
                    "mode": mode,
                    **metrics(labels[task.id], ids, [s[mode] for s in searches]),
                }
            )
    return rows
