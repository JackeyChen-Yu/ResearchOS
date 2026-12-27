"""Check a recorded live run against the same frozen paragraphs. Never call a model."""

import json
import sys
from pathlib import Path

from researchos.contracts import SearchArgs
from researchos.evaluation.dataset import FrozenDataset
from researchos.evaluation.diagnostics import Diagnostic
from researchos.evidence.ledger import passage_evidence_id
from researchos.tools.local import TOKEN


def verify(root: Path) -> None:
    saved = json.loads(Path(__file__).with_name("qasper-06.json").read_bytes())
    record = Diagnostic.model_validate(saved["diagnostic"])
    dataset = FrozenDataset.load(root)
    if saved["dataset"]["sha256"] != dataset.manifest.sha256:
        raise ValueError("冻结题集不一致")
    task = next(task for task in dataset.tasks if task.id == record.task_id)
    corpus = dataset.corpus_for(task)
    trace = record.trace
    if not trace or not trace.complete_ranking:
        raise ValueError("缺少完整检索记录")
    label = dataset.labels()[task.id]
    targets = {key for aspect in label.aspects for group in aspect.source_groups for key in group}
    docs = {doc.id: doc for doc in corpus.documents if doc.id in targets}
    if {key: passage_evidence_id(docs[key]) for key in targets} != record.target_ids:
        raise ValueError("标注与证据 ID 不一致")
    for i, (check, step) in enumerate(zip(saved["checks"], trace.searches, strict=True)):
        query = SearchArgs(terms=check["terms"], match="any", limit=step.limit)
        result = corpus.search_ranked(query)
        if (
            result.ranking.candidate_ids != step.candidate_ids
            or result.ranking.returned_ids != step.returned_ids
            or len(step.candidate_ids) != check["candidates"]
            or (step.round, step.task) != (check["round"], check["task"])
            or [hit.document.id for hit in result.hits] != check["returned"]
        ):
            raise ValueError(f"第 {step.round} 轮任务 {step.task} 的排序或返回结果已改变")
        # Recount matches independently, including the candidates beyond the cap.
        terms = set(query.terms)
        scores = {
            doc.id: len(terms.intersection(TOKEN.findall(f"{doc.title} {doc.text}".casefold())))
            for doc in corpus.documents
        }
        order = sorted(
            (key for key, score in scores.items() if score), key=lambda k: (-scores[k], k)
        )
        ranks = {key: order.index(key) + 1 if key in order else None for key in sorted(targets)}
        body = {
            key: len(terms.intersection(TOKEN.findall(doc.text.casefold())))
            for key, doc in docs.items()
        }
        if (
            ranks != {key: values[i] for key, values in record.ranks.items()}
            or {key: scores[key] for key in targets} != check["target_scores"]
            or body != check["target_body_matches"]
        ):
            raise ValueError("目标段落的排名、总分或正文命中数有变化")
        cutoff = result.hits[-1].score
        tied = sum(score == cutoff for score in scores.values())
        if tied != check["cutoff_tie_count"] or cutoff != check["cutoff_score"]:
            raise ValueError("返回边界的分数或并列数与原记录不一致")
        print(
            f"第 {step.round} 轮任务 {step.task} · {len(step.candidate_ids)} 个候选，"
            f"返回 {len(result.hits)} 段，末位 {cutoff} 分，{tied} 段同分，"
            f"目标排名 {ranks}，正文命中词数 {body}"
        )


if __name__ == "__main__":
    verify(Path(sys.argv[1]) if len(sys.argv) == 2 else Path("runs/qasper-frozen"))
