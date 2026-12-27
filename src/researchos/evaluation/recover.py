"""Finish a fully scored export. Never execute a task, call a judge, or read credentials."""

from collections import Counter
from hashlib import sha256
from pathlib import Path, PurePosixPath
from random import Random
from tempfile import TemporaryDirectory
from typing import Any
from uuid import UUID

from pydantic import TypeAdapter

from researchos.contracts import Retriever
from researchos.evaluation import quality
from researchos.evaluation.acceptance import checked_recall, matched_trace, public_counts
from researchos.evaluation.artifacts import VERSION
from researchos.evaluation.batch import (
    BUDGET_KEYS,
    REPORT_FILES,
    digest_json,
    read_plan,
    read_record,
    task_budgets,
)
from researchos.evaluation.dataset import FrozenDataset, Label, PublicTask, file_hash
from researchos.evaluation.diagnostics import Diagnostic, outcome
from researchos.evaluation.judge import stratify
from researchos.evaluation.progress import Step, batch_status, read_snapshot
from researchos.evaluation.recall import paired_recall, trace_recall
from researchos.evaluation.score_parts import part_name, payload
from researchos.evaluation.scoring import SUPPORTED_SCORING, ReviewPacket, budget_matches
from researchos.evaluation.sharing import verify_sharing
from researchos.evidence.ledger import passage_evidence_id
from researchos.storage import publish_new_file as _publish
from researchos.storage import write_json
from researchos.tools.hybrid import profile

EXPORTS = (
    "per_task.jsonl",
    "retrieval.jsonl",
    "review_packets.jsonl",
    *REPORT_FILES,
    "manifest.json",
)
_CONFLICT = "归档已存在、内容冲突或目录发生变化，请保留原文件。"
_INVALID = "评分分片、冻结数据或批次进度无法核实。未发出请求，请保留原记录。"


def _require(condition: bool) -> None:
    if not condition:
        raise ValueError(_INVALID)


def _regular(path: Path) -> None:
    _require(not path.is_symlink() and not path.is_junction() and path.is_file())


def _links(row: quality.Result) -> None:
    run = None
    for reference, name in ((row.report, "report.json"), (row.trace, "events.jsonl")):
        if reference is None:
            continue
        clean = reference.replace("\\", "/")
        parts = PurePosixPath(clean).parts
        _require(len(parts) == 6 and "/".join(parts) == clean)
        _require(parts[:4] == ("tasks", row.task_id, row.strategy, str(row.repeat)))
        _require(parts[5] == name and str(UUID(parts[4])) == parts[4])
        _require(run is None or run == parts[4])
        run = parts[4]


def _outcome(task: PublicTask, label: Label, row: quality.Result) -> None:
    # Validate saved arithmetic against the original frozen rubric and trace.
    # Never reconstruct missing answers, verdicts or model calls.
    aspects = {a.id for a in label.aspects}
    grounded = {a.id for a in label.aspects if a.source_groups}
    _require(
        row.label_status == label.status
        and row.abstention_expected == label.abstention_expected
        and row.required == len(aspects)
        and row.evidence_required == len(grounded)
        and row.success == (not row.failures)
        and row.matched == tuple(sorted(set(row.matched)))
        and row.normalized_matched == tuple(sorted(set(row.normalized_matched)))
        and set(row.matched) <= set(row.normalized_matched) <= aspects
        and set(row.initial_retrieved) <= set(row.retrieved) <= grounded
        and 0 <= row.executed <= row.proposed < task.max_rounds
        and row.added_evidence >= 0
        and 0 <= row.rule_supported <= row.rule_judged <= row.citation_valid
        and row.elapsed_seconds >= 0
    )
    if row.success:
        _require(row.normalized_success and len(row.matched) == row.required)
        _require(not row.abstention_expected or row.abstained)
    if row.normalized_success:
        _require(
            len(row.normalized_matched) == row.required
            and budget_matches(task, row.usage)
            and row.citation_valid == row.citation_total
            and not row.writer_failed
            and (row.success or not row.abstention_expected)
            and not {"结论越界", "状态错误", "超预算或缺少用量", "引用无法定位"}.intersection(
                row.failures
            )
        )


def _diagnostic(
    label: Label, row: quality.Result, d: Diagnostic, mode: Retriever, ids: dict[str, str]
) -> None:
    targets = {doc for a in label.aspects for group in a.source_groups for doc in group}
    expected = {} if "状态错误" in row.failures else {doc: ids[doc] for doc in targets}
    _require(set(d.outcomes) == targets and dict(Counter(d.outcomes.values())) == d.counts)
    _require(d.target_ids == expected)
    recall = trace_recall(label, d.target_ids, d.trace) if d.corpus_matches else None
    _require(d.recall == recall and d.rerank == paired_recall(label, d.target_ids, d.trace, recall))
    if d.trace and d.corpus_matches:
        ranks = {
            key: tuple(
                step.candidate_ids.index(ident) + 1 if ident in step.candidate_ids else None
                for step in d.trace.searches
            )
            for key, ident in d.target_ids.items()
        }
        _require(d.ranks == ranks)
    else:
        _require(not d.ranks)
    if not d.corpus_matches or not d.trace or not d.trace.complete_ranking:
        _require(
            all(stage == "unknown" for stage in d.outcomes.values())
            and d.initial_retrieved is None
            and d.retrieved is None
            and d.added_evidence is None
            and d.added_target_ids is None
            and d.gained_aspects is None
        )
        return

    trace = d.trace
    _require(
        d.recall is not None
        and matched_trace(row, d, mode) == trace
        and checked_recall(row, d, trace) == d.recall
    )
    # A1 inherits its first wave. B1's later independent searches are not
    # supplements. Only evidence merged for the first time in a gap plan is new.
    known = set(ids.values())
    initial: set[str] = set()
    merged: set[str] = set()
    for step in trace.searches:
        _require(known.issuperset(step.candidate_ids))
        merged.update(step.merged_ids)
        if not step.supplement:
            initial.update(step.merged_ids)
    added = merged - initial

    def covered(evidence: set[str]) -> tuple[str, ...]:
        return tuple(
            a.id
            for a in label.aspects
            if a.source_groups
            and all(any(ids[doc] in evidence for doc in group) for group in a.source_groups)
        )

    _require(
        row.initial_retrieved == d.initial_retrieved == covered(initial)
        and row.retrieved == d.retrieved == covered(merged)
        and row.added_evidence == d.added_evidence == len(added)
        and row.executed == sum(step.supplement for step in trace.searches)
        and d.added_target_ids == tuple(sorted(added.intersection(expected.values())))
        and d.gained_aspects == tuple(sorted(set(row.retrieved) - set(row.initial_retrieved)))
    )
    for doc, key in expected.items():
        stage = outcome(key, trace, row.stop_reason)
        # The original citation audit may withhold publication credit for a bad reference.
        _require(
            d.outcomes[doc] == stage
            or (
                stage == "published"
                and d.outcomes[doc] == "unknown"
                and "引用无法定位" in row.failures
            )
        )


def _read(
    parts: Path,
    plan: dict[str, Any],
    steps: tuple[Step, ...],
    dataset: FrozenDataset,
) -> tuple[list[quality.Result], list[ReviewPacket], list[PublicTask], str]:
    _require(parts.is_dir() and not parts.is_symlink() and not parts.is_junction())
    _require({p.name for p in parts.iterdir()} == {part_name(i) for i in range(len(steps))})
    available = {t.id: t for t in dataset.tasks if t.split == plan["suite"]}
    labels = dataset.labels()
    order = sorted(plan["strategies"], key=lambda s: s != "F")
    entries = []
    packets = []
    tasks: dict[str, PublicTask] = {}
    model = ""
    evidence: dict[str, dict[str, str]] = {}
    for i, step in enumerate(steps):
        path = parts / part_name(i)
        _regular(path)
        raw = read_record(path)
        _require(step.phase == "scored" and digest_json(raw) == step.score_sha256)
        row = quality.result_model(plan["scoring_version"]).model_validate(raw["result"])
        detail = Diagnostic.model_validate(raw["diagnostic"])
        packet = ReviewPacket.model_validate(raw["packet"]) if raw["packet"] is not None else None
        row = row.model_copy(update={"diagnostic": detail})
        _links(row)
        model = raw["model"]
        _require(sha256(model.encode()).hexdigest() == plan["model_sha256"])
        base = available[row.task_id]
        _require(set(raw["budget"]) == BUDGET_KEYS)
        task = PublicTask.model_validate({**base.model_dump(), **raw["budget"]})
        _outcome(task, labels[task.id], row)
        if task.corpus_id not in evidence:
            evidence[task.corpus_id] = {
                doc.id: passage_evidence_id(doc)
                for doc in dataset.corpora[task.corpus_id].documents
            }
        _diagnostic(
            labels[task.id], row, detail, plan["retriever"]["mode"], evidence[task.corpus_id]
        )
        _require(task == tasks.setdefault(task.id, task))
        normalized = payload(plan["batch_sha256"], i, model, task, row, packet)
        _require(digest_json(normalized) == step.score_sha256)
        counts = public_counts(row.usage)
        _require(
            row.strategy == step.strategy
            and row.category == task.category
            and row.review_id == (packet.review_id if packet else None)
            and row.semantic_calls == step.judge_calls
            and 0 <= row.semantic_supported <= row.semantic_judged
            and 0 <= row.citation_valid <= row.citation_total
            and 0 <= row.supported_facts <= row.facts
            and (not row.semantic_calls or (packet is not None and row.review_sampled is True))
            and (row.semantic_calls > 0 or not row.semantic_judged)
            and (not row.review_sampled or "状态错误" in row.failures or packet is not None)
            and (not step.execution_error or "状态错误" in row.failures)
            and counts["model_calls"] == step.model_calls
            and counts["shared_model_calls"] == step.shared_model_calls
            and row.required > 0
        )
        for field in (
            "task_id",
            "strategy",
            "repeat",
            "required",
            "elapsed_seconds",
            "usage",
            "stop_reason",
        ):
            _require(digest_json(getattr(detail, field)) == digest_json(getattr(row, field)))
        entries.append(row)
        if packet:
            packets.append(packet)
    selected = list(tasks.values())
    _require(
        len(selected) == plan["tasks"] and digest_json(list(tasks)) == plan["task_order_sha256"]
    )
    _require(digest_json(task_budgets(selected)) == plan["task_budgets_sha256"])
    sample = stratify(selected, plan["seed"])
    expected = [
        (task.id, repeat, s)
        for task in selected
        for repeat in range(1, plan["repeats"] + 1)
        for s in order
    ]
    _require(expected == [(r.task_id, r.repeat, r.strategy) for r in entries])
    _require(all(r.review_sampled == (r.task_id in sample) for r in entries))
    verify_sharing(
        (r, r.diagnostic.trace if r.diagnostic and r.diagnostic.corpus_matches else None)
        for r in entries
    )
    Random(plan["seed"]).shuffle(packets)
    return entries, packets, selected, model


def _preflight(root: Path, expected: dict[str, str]) -> list[str]:
    # Only publish absent regular files. A prior interruption may have left
    # an already valid prefix, even if there is no final manifest yet.
    missing = []
    for name, checksum in expected.items():
        dst = root / name
        if dst.is_symlink() or dst.is_junction():
            raise FileExistsError(_CONFLICT)
        if not dst.exists():
            missing.append(name)
        elif name == "manifest.json" or not dst.is_file() or checksum != file_hash(dst):
            raise FileExistsError(_CONFLICT)
    return missing


def _recover(root: Path, dataset_path: Path, dry_run: bool) -> dict[str, object]:
    _require(root.is_dir() and not root.is_symlink() and not root.is_junction())
    if (root / "manifest.json").exists() or (root / "manifest.json").is_symlink():
        raise FileExistsError(_CONFLICT)
    controls = ["batch.json", "progress.json"]
    if (root / "launch.json").exists() or (root / "launch.json").is_symlink():
        controls.append("launch.json")
    for name in controls:
        _regular(root / name)
    inputs = {name: (root / name).read_bytes() for name in controls}
    plan = read_plan(root / "batch.json")
    status = batch_status(root)
    _require(status["scored"] == plan["attempts"] == status["recorded_score_digests"])
    _require(plan["archive_version"] == VERSION and plan["scoring_version"] in SUPPORTED_SCORING)
    retrieval = TypeAdapter(Retriever).validate_python(plan["retriever"]["mode"])
    _require(digest_json(profile(retrieval)) == digest_json(plan["retriever"]))
    dataset = FrozenDataset.load(dataset_path)
    _require(digest_json(dataset.manifest.model_dump(mode="json")) == plan["dataset_sha256"])
    rows, packets, tasks, model = _read(
        root / "score-parts", plan, read_snapshot(root, plan), dataset
    )
    with TemporaryDirectory(prefix="score-export-", dir=None if dry_run else root) as tmp:
        stage = Path(tmp)
        for name, content in inputs.items():
            (stage / name).write_bytes(content)
        quality.export_quality(
            stage,
            dataset,
            rows,
            packets,
            suite=plan["suite"],
            mode=plan["mode"],
            seed=plan["seed"],
            repeats=plan["repeats"],
            strategies=plan["strategies"],
            human=(),
            model=model,
            retrieval=retrieval,
            task_budgets=task_budgets(tasks),
            plan=plan,
        )
        manifest = read_record(stage / "manifest.json")
        write_json(
            stage / "manifest.json",
            {**manifest, "recovered_from_scores": True, "recovery_model_requests": 0},
        )
        quality.load_review_archive(stage)
        batch_status(stage)
        expected = {}
        for name in EXPORTS:
            _regular(stage / name)
            expected[name] = file_hash(stage / name)
        missing = _preflight(root, expected)
        if not dry_run:
            # The manifest is the commit point. Partial attempts remain retryable.
            for name in missing:
                if name == "manifest.json":
                    _require(all((root / k).read_bytes() == v for k, v in inputs.items()))
                    _require(_preflight(root, expected) == [name])
                _publish(stage / name, root / name)
    return {
        "state": "ready" if dry_run else "exported",
        "attempts": len(rows),
        "system_errors": manifest["system_errors"],
        "missing_before_export": len(missing),
        "new_model_requests": 0,
        "new_judge_requests": 0,
    }


def recover_archive(root: Path, dataset: Path, *, dry_run: bool) -> dict[str, object]:
    try:
        return _recover(root, dataset, dry_run)
    except FileExistsError:
        raise ValueError(_CONFLICT) from None
    except OSError:
        raise ValueError(
            "无法读取或补齐归档，请检查目录权限、可用空间及文件系统。未发出请求。"
        ) from None
    except (ValueError, KeyError, TypeError, AttributeError, RecursionError, ArithmeticError):
        raise ValueError(_INVALID) from None
