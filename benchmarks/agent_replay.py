"""Counterfactual retrieval. Replay validated actions, never synthesize answers."""

from collections.abc import Sequence
from math import log2
from pathlib import Path
from statistics import fmean

from agent_archive import Row, Trial

from researchos.contracts import PaperSearchArgs, SearchArgs
from researchos.evaluation.dataset import FrozenDataset, Label
from researchos.evaluation.recall import measure
from researchos.evidence.ledger import passage_evidence_id
from researchos.providers.strategies import fixed_query, lexical_query

MODES = ("baseline", "bm25", "embedding", "rrf", "rerank")
type Orders = dict[str, tuple[str, ...]]


def replay(trial: Trial, dataset: FrozenDataset, models: Path) -> list[Orders]:
    corpus = dataset.corpus_for(trial.task)
    hybrid = corpus.with_retrieval(
        "rerank", models / "multilingual-e5-small", models / "mmarco-minilm"
    )
    logged = {
        e.details["call_id"]: e.details["hits"]
        for e in trial.events
        if e.event_type == "tool_finished"
    }
    searches = []
    for event in trial.events:
        if event.event_type != "tool_started":
            continue
        args = event.details["validated_args"]
        if trial.entry.strategy == "F":
            paper = PaperSearchArgs.model_validate(args)
            query = lexical_query(paper.query, paper.limit)
        else:
            query = SearchArgs.model_validate(args)
            if query != fixed_query(trial.task.question).query:
                raise ValueError("固定检索与原题不一致")
        old = corpus.search_ranked(query)
        hits = logged[event.details["call_id"]]
        if (
            query.limit != 5
            or not isinstance(hits, list)
            or [h.document.id for h in old.hits] != [h["fixture_id"] for h in hits]
        ):
            raise ValueError("原检索返回顺序或上限无法复现")
        ranking = hybrid.search_ranked(query).ranking
        if not ranking.channels or not ranking.rerank or ranking.limit != 5:
            raise ValueError("缺少检索通道或重排记录")
        searches.append(
            {
                "baseline": old.ranking.returned_ids,
                "bm25": ranking.channels.bm25[:5],
                "embedding": ranking.channels.embedding[:5],
                "rrf": ranking.rerank.before_ids[:5],
                "rerank": ranking.returned_ids,
            }
        )
    if not searches or (trial.entry.strategy == "B0" and len(searches) != 1):
        raise ValueError("缺少可配对的检索轨迹")
    return searches


def discounted_gain(ranks: Sequence[int]) -> float:
    return sum(1 / log2(i + 1) for i in ranks)


def metrics(label: Label, ids: dict[str, str], orders: Sequence[tuple[str, ...]]) -> Row:
    targets = {ids[doc] for a in label.aspects for group in a.source_groups for doc in group}
    if not targets or not orders:
        raise ValueError("缺少标注或检索记录")
    ideal = discounted_gain(range(1, min(5, len(targets)) + 1))
    union = {key for order in orders for key in order}
    counts = measure(label, ids, union, union)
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
    traces = [
        (t, replay(t, dataset, models))
        for t in trials
        if t.group == "main" and t.entry.strategy in ("B0", "F")
    ]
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
