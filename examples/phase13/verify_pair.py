"""Audit a registered pair or a labelled regression without starting models or providers."""

import argparse
import json
import re
from datetime import datetime
from hashlib import file_digest, sha256
from pathlib import Path
from typing import Any, TypedDict
from unicodedata import normalize

from researchos.contracts import Event, Report, Request, SearchArgs, Task, TaskResult
from researchos.evidence.ledger import Ledger
from researchos.persistence.library import page_documents
from researchos.retrieval import DraftStep, RetrievalTrace, SearchStep
from researchos.storage import read_rows
from researchos.tools.local import PAPER_LIMIT, Fixture, LocalCorpus, Ranking
from researchos.tools.papers import ARXIV_ID
from researchos.tools.pdf_index import (
    PDFIndex,
    extract_pages,
    select_pdf_evidence,
    study_context_priorities,
)
from researchos.topic_registry import TopicRegistry, read_materials, read_registry

type Row = dict[str, Any]
CASE = Path(__file__).with_name("bert-roberta.json")
NATIVE_CASE = CASE.with_name("resnet-densenet.json")
SUMMARY_CASE = CASE.with_name("bart-pegasus.json")
CONTRAST_CASE = CASE.with_name("simclr-moco.json")
DETECTION_CASE = CASE.with_name("detr-deformable.json")
SPEECH_CASE = CASE.with_name("wav2vec-hubert.json")
REGRESSION_PARENTS = {
    NATIVE_CASE: CASE.with_name("v8-audit.json"),
    SUMMARY_CASE: CASE.with_name("summarization-audit.json"),
    CONTRAST_CASE: CASE.with_name("contrast-audit.json"),
    DETECTION_CASE: CASE.with_name("detection-audit.json"),
    SPEECH_CASE: CASE.with_name("speech-audit.json"),
}
ARMS = ("default", "v7")
MECHANISM_VARIANTS = ("v17",)
SCOPED_VARIANTS = ("v16", *MECHANISM_VARIANTS)
COMBINED_VARIANTS = ("v13", "v14", "v15", *SCOPED_VARIANTS)
EXPLICIT_VARIANTS = ("v12", *COMBINED_VARIANTS)
BALANCED_VARIANTS = ("v9", "v10", "v11", *EXPLICIT_VARIANTS)
NATIVE_VARIANTS = ("v8", *BALANCED_VARIANTS)


def require(ok: object, detail: str) -> None:
    if not ok:
        raise ValueError(detail)


def check_independence(case: Row) -> None:
    """A new policy, paper order or arXiv version cannot make a published pair new."""
    require(
        case.get("purpose") != "known-regression" and "parent_case_sha256" not in case,
        "回归题不能并入独立对照",
    )

    def question(plan: Row) -> str:
        return "".join(normalize("NFKC", plan["question"]).casefold().split())

    def works(plan: Row) -> set[str]:
        return {re.sub(r"v[0-9]+$", "", p["id"].lower()) for p in plan["papers"]}

    require(len(works(case)) == 2, "同一篇论文的不同版本不能作双篇对照")
    for path in (CASE, *REGRESSION_PARENTS):
        original = json.loads(path.read_bytes())
        if case != original:
            require(
                question(case) != question(original)
                and works(case) != works(original)
                and {p["sha256"] for p in case["papers"]}
                != {p["sha256"] for p in original["papers"]},
                "既有题目或论文组合不能重新登记为独立对照",
            )


def regression_index(case: Row) -> str:
    """Resolve a known regression by its exact registration, never the new policy name."""
    for plan_path, audit_path in REGRESSION_PARENTS.items():
        raw = plan_path.read_bytes()
        if sha256(raw).hexdigest() != case.get("parent_case_sha256"):
            continue
        original = json.loads(raw)
        require(
            case.get("purpose") == "known-regression"
            and re.fullmatch(r"[0-9a-f]{64}", case.get("base_zip_sha256", ""))
            and all(
                case.get(k) == v
                for k, v in original.items()
                if k not in {"order", "base_zip_sha256"}
            ),
            "已知题回归不得更改原问题、论文、预算或标准",
        )
        audit = json.loads(audit_path.read_bytes())
        require(
            audit["case_sha256"] == case["parent_case_sha256"]
            and set(audit["runs"]) == set(original["order"]),
            "原始对照的题目或实验组不一致",
        )
        index = audit["runs"]["default"]["index"]
        if not isinstance(index, str) or not re.fullmatch("[0-9a-f]{64}", index):
            raise ValueError("原始对照的索引摘要无效")
        require(
            all(run["index"] == index for run in audit["runs"].values()),
            "原始对照的两组索引不一致",
        )
        return index
    raise ValueError("找不到与回归登记相符的原始对照")


def case_arms(case: Row) -> tuple[str, ...]:
    """Keep the one retrospective locator diagnostic bound to its original case."""
    require(
        all(
            type(case[k]) is int and case[k] == 0
            for k in ("max_external_paper_calls", "judge_calls")
        )
        and type(case["repeats"]) is int
        and case["repeats"] == 1
        and isinstance(case["limits"], dict)
        and all(type(v) is int and v > 0 for v in case["limits"].values()),
        "预算和重复次数必须是符合约束的整数",
    )
    if case["order"] == list(ARMS):
        require(case == json.loads(CASE.read_bytes()), "旧题定位核验仅适用于原始登记")
        return ARMS
    regression = any(case["order"] == [arm] for arm in BALANCED_VARIANTS)
    if regression:
        regression_index(case)
    require(
        (regression or any(case["order"] == ["default", arm] for arm in NATIVE_VARIANTS))
        and case["inputs"] == "pypdf-native-pages-bm25"
        and len(case["papers"]) == 2
        and len({paper["id"] for paper in case["papers"]}) == 2
        and len({paper["sha256"] for paper in case["papers"]}) == 2
        and all(ARXIV_ID.fullmatch(paper["id"]) for paper in case["papers"])
        and set(case["limits"])
        == {
            "max_model_calls",
            "max_tools",
            "max_rounds",
            "max_estimated_tokens",
            "max_active_seconds",
            "max_concurrency",
        },
        "双论文登记或实验约束不符",
    )
    if not regression:
        check_independence(case)
    return tuple(case["order"])


def event_ids(value: object) -> tuple[str, ...]:
    if not isinstance(value, (list, tuple)) or not all(isinstance(v, str) and v for v in value):
        raise ValueError("事件中的标识列表无效")
    return tuple(value)


def original_pages(case: Row, report: Report, pdfs: Path) -> LocalCorpus:
    docs: list[Fixture] = []
    for paper, item in zip(case["papers"], report.study_papers, strict=True):
        key = paper["id"]
        payload = (pdfs / f"{key}.pdf").read_bytes()
        if (
            not item.library_id
            or not item.title
            or item.status != "local"
            or item.identifier != "arxiv:" + key
            or item.title != paper["title"]
            or item.sha256 != paper["sha256"]
            or item.sha256 != sha256(payload).hexdigest()
        ):
            raise ValueError("PDF 与事前登记的版本或标题不一致")
        docs.extend(
            page_documents(
                item.library_id,
                item.title,
                item.sha256,
                extract_pages(payload),
                f"https://arxiv.org/abs/{key}",
            )
        )
    return LocalCorpus(docs)


def check_budget(case: Row, usage: Row) -> None:
    for field, limit in (
        ("model_calls", "max_model_calls"),
        ("local_tool_calls", "max_tools"),
        ("rounds", "max_rounds"),
        ("token_budget_accounted", "max_estimated_tokens"),
        ("active_seconds", "max_active_seconds"),
    ):
        value = usage.get(field)
        require(
            (type(value) is int or (field == "active_seconds" and type(value) is float))
            and 0 <= value <= case["limits"][limit],
            "预算缺失或超限",
        )
    for field in (
        "external_tool_calls",
        "shared_model_calls",
        "shared_model_calls_without_usage",
        "shared_local_tool_calls",
        "model_calls_without_usage",
        "unknown_operations",
        "pending_operations",
        "pending_model_calls",
    ):
        require(type(usage.get(field)) is int and usage[field] == 0, "外部调用、复用或未确认用量")
    require(
        usage["model_calls"] > 0
        and usage["rounds"] > 0
        and usage["local_tool_calls"] > 0
        and all(
            type(usage.get(k)) is int and usage[k] > 0 for k in ("input_tokens", "output_tokens")
        )
        and usage["input_tokens"] + usage["output_tokens"] <= usage["token_budget_accounted"],
        "模型用量不完整",
    )


def check_operations(events: tuple[Event, ...], usage: Row, model: str) -> dict[str, Event]:
    """Count before indexing. Duplicate attempts must never disappear in a dict."""
    started: dict[str, Event] = {}
    call_ids: set[str] = set()
    finished: set[str] = set()
    counts = dict.fromkeys(
        ("model_calls", "input_tokens", "output_tokens", "local_tool_calls", "rounds"), 0
    )
    for event in events:
        require(
            event.event_type not in {"approval_requested", "approval_resolved"},
            "验收任务不能人工接管",
        )
        key = event.task_id or ""
        data = event.details
        if event.event_type == "model_finished":
            require(
                event.node in {"planner", "critic", "writer", "verify"}
                and data.get("model") == model
                and set(event.usage) == {"model_calls", "input_tokens", "output_tokens"}
                and event.usage["model_calls"] == 1
                and all(n > 0 for n in event.usage.values()),
                "模型事件不完整或与登记不一致",
            )
        elif event.event_type == "tool_finished":
            require(
                key in started
                and key not in finished
                and data.get("provider") == "local"
                and data.get("call_id") == started[key].details["call_id"]
                and event.usage == {"local_tool_calls": 1},
                "本地检索完成事件缺失、重复或不匹配",
            )
            finished.add(key)
        else:
            require(
                not event.usage and event.event_type not in {"model_failed", "tool_failed"},
                "存在未核销的调用",
            )
            if event.event_type == "tool_started":
                call_id = data.get("call_id")
                if not isinstance(call_id, str) or not call_id:
                    raise ValueError("检索调用标识无效")
                require(
                    key
                    and key == data.get("task_id")
                    and key not in started
                    and call_id not in call_ids
                    and data.get("tool") == "search_local"
                    and type(data.get("attempt")) is int
                    and data.get("attempt") == 1,
                    "本地检索重复、重试或工具不符",
                )
                started[key] = event
                call_ids.add(call_id)
            if event.event_type == "plan_created":
                counts["rounds"] += 1
        for field, value in event.usage.items():
            counts[field] += value
    require(
        finished == started.keys() and all(usage[k] == n for k, n in counts.items()),
        "逐笔调用、轮数和用量不一致",
    )
    return started


def check_trace(
    events: tuple[Event, ...], trace: RetrievalTrace, published: tuple[str, ...]
) -> None:
    available: set[str] = set()
    writer: tuple[str, ...] | None = None
    drafts: list[DraftStep] = []
    supported: set[str] = set()
    for event in events:
        if event.event_type == "worker_merged":
            available.update(event_ids(event.details["evidence_ids"]))
        if event.event_type == "pdf_context_selected" and event.node in {"critic", "writer"}:
            ids = event_ids(event.details["evidence_ids"])
            count = event.details.get("candidate_count", len(ids))
            require(
                type(count) is int
                and len(ids) <= count <= len(available)
                and len(set(ids)) == len(ids)
                and set(ids) <= available,
                "上下文含未合并的检索结果或重复项",
            )
            if event.node == "writer":
                require(writer is None, "写作上下文缺少对应的核验记录")
                writer = ids
        if event.event_type == "citations_checked":
            draft = DraftStep.model_validate(event.details["draft"])
            require(
                draft.attempt == len(drafts) + 1
                and set(draft.cited_ids) <= available
                and set(draft.selected_ids) <= available
                and (set(draft.rejected_ids) | set(draft.unverified_ids)) <= set(draft.cited_ids),
                "写作轮次或核验记录与已合并证据不符",
            )
            if draft.writer_error:
                # A fallback excerpt list is not a model context or a citation.
                require(not draft.cited_ids, "写作失败时不能登记模型引用")
            else:
                require(writer == draft.selected_ids, "写作上下文与核验记录不一致")
                # Amendments may carry an earlier citation outside the latest input.
                # Require selection and citation in the *same* recorded draft.
                supported.update(set(draft.selected_ids).intersection(draft.cited_ids))
            drafts.append(draft)
            writer = None
    require(
        trace.complete_ranking
        and writer is None
        and tuple(drafts) == trace.drafts
        and trace.published_ids == published
        and set(published) <= supported,
        "写作上下文、引用核对记录或发布引用不一致",
    )


def check_searches(
    registry: TopicRegistry,
    trace: RetrievalTrace,
    events: tuple[Event, ...],
    starts: dict[str, Event],
    rounds: int,
) -> dict[str, SearchArgs]:
    finished = {e.task_id: e for e in events if e.event_type == "tool_finished"}
    merged = [e for e in events if e.event_type == "worker_merged"]
    skipped = {key for key, d in registry.tasks.items() if d.result.status == "skipped"}
    skipped_events = [e.task_id for e in events if e.event_type == "task_skipped"]
    require(
        skipped == set(skipped_events)
        and len(skipped) == len(skipped_events)
        and all(not registry.tasks[key].result.evidence_ids for key in skipped)
        and registry.tasks.keys() - skipped == starts.keys() == {e.task_id for e in merged}
        and len(merged) == len(starts) == len(trace.searches)
        and {d.plan_version for d in registry.tasks.values()} == set(range(1, rounds + 1)),
        "任务、检索和合并次数不一致",
    )
    for event in merged:
        if not event.task_id:
            raise ValueError("合并事件缺少任务标识")
        require(
            finished[event.task_id].event_id < event.event_id
            and event_ids(event.details["evidence_ids"])
            == registry.tasks[event.task_id].result.evidence_ids,
            "合并与任务结果不符",
        )
    queries = {}
    position = 0
    previous = 0
    steps = iter(trace.searches)
    for discovery in registry.tasks.values():
        task, result = discovery.task, discovery.result
        position = position + 1 if previous == discovery.plan_version else 1
        previous = discovery.plan_version
        if task.id in skipped:
            continue
        step = next(steps)
        data = starts[task.id].details
        query = SearchArgs.model_validate(data["validated_args"])
        actual = Ranking.model_validate(finished[task.id].details["ranking"])
        require(
            query == task.query.model_copy(update={"limit": min(task.query.limit, PAPER_LIMIT)})
            and event_ids(data.get("library_ids", ())) == (task.library_ids or ())
            and step.round == previous
            and step.task == position
            and step.supplement == (discovery.gap_id is not None)
            and step.method == "pdf_bm25"
            and not step.shared
            and not step.reused
            and actual.model_dump() == step.model_dump(include=set(Ranking.model_fields))
            and step.relevance_ranks == result.relevance_ranks
            and step.returned_ids == step.merged_ids == result.evidence_ids,
            "任务顺序、检索参数、排序或合并结果不符",
        )
        queries[task.id] = query
    return queries


def legacy_hits(index: PDFIndex, report: Report, stages: dict[str, set[str]]) -> Row:
    """Retrospective diagnostics for the original pair only, never inputs to retrieval."""
    targets = {
        "first_test": (0, 6, ("86.7/85.9",)),
        "second_dev_test": (1, 8, ("90.8/90.2", "90.2/90.2")),
        "first_setup": (0, 13, ("256", "1,000,000")),
        "second_setup": (1, 7, ("8K", "500K")),
    }
    sets = {
        name: {
            p.evidence_id
            for p in index.passages
            if p.doc.pdf
            and p.doc.pdf.paper_id == report.study_papers[owner].library_id
            and p.doc.pdf.page == page
            and all(word in p.doc.text[p.start : p.end] for word in words)
        }
        for name, (owner, page, words) in targets.items()
    }
    require(all(sets.values()), "原文目标在当前分段中不存在")
    return {
        "stage_hits": {
            stage: [k for k, v in sets.items() if v & ids] for stage, ids in stages.items()
        }
    }


def passage_counts(index: PDFIndex, stages: dict[str, set[str]]) -> Row:
    """Count unique spans per role and document. Critics and writers are not nested."""
    by_owner: dict[str, set[str]] = {key: set() for key in index.versions}
    for passage in index.passages:
        if pdf := passage.doc.pdf:
            by_owner[pdf.paper_id].add(passage.evidence_id)
    require(
        len(by_owner) == 2
        and stages["candidates"] <= set.union(*by_owner.values())
        and stages["returned"] <= stages["candidates"]
        and (stages["critic"] | stages["writer"]) <= stages["returned"]
        and stages["cited"] <= stages["writer"],
        "选段、引用或原始检索范围不匹配",
    )
    return {
        "passage_counts": {name: len(ids) for name, ids in stages.items()},
        "by_paper": [
            {name: len(ids & owned) for name, ids in stages.items()} for owned in by_owner.values()
        ],
    }


class ReplayOptions(TypedDict, total=False):
    explicit_targets: bool
    combined_targets: bool
    scoped_targets: bool
    mechanism_targets: bool


def replay_search(
    index: PDFIndex, arm: str, task: Task, query: SearchArgs, step: SearchStep, ledger: Ledger
) -> Ranking:
    goal = f"{task.objective} {task.acceptance}" if arm != "default" and task.library_ids else ""
    options: ReplayOptions = {}
    if arm in EXPLICIT_VARIANTS:
        options["explicit_targets"] = True
    if arm in COMBINED_VARIANTS:
        options["combined_targets"] = True
    if arm in SCOPED_VARIANTS:
        options["scoped_targets"] = True
    if arm in MECHANISM_VARIANTS:
        options["mechanism_targets"] = True
    search = index.search_ranked(
        query,
        paper_ids=task.library_ids,
        study_goal=goal,
        native_targets=arm in NATIVE_VARIANTS,
        balanced_targets=arm in BALANCED_VARIANTS,
        **options,
    )
    require(
        search.ranking.model_dump() == step.model_dump(include=set(Ranking.model_fields))
        and tuple(ledger.register_pdf(task.id, hit) for hit in search.hits) == step.returned_ids,
        "原始排序或返回片段未能重现",
    )
    return search.ranking


def audit(case: Row, arm: str, run: Path, pdfs: Path) -> Row:
    arms = case_arms(case)
    require(arm in arms, "实验组与题目不符")
    meta = json.loads((run / "manifest.json").read_bytes())
    req = Request.model_validate_json((run / "request.json").read_bytes())
    registry = read_registry(run)
    report, ledger = read_materials(run)
    study = req.paper_study
    adaptive = arm != "default"
    policy = f"pdf-adaptive-{arm}" if adaptive else None
    require(
        meta["run_id"] == run.name
        and req.mode == report.mode == meta["mode"] == "live"
        and report.status == meta["status"]
        and report.stop_reason == meta["stop_reason"]
        and req.question == report.question == case["question"]
        and meta["model"] == case["model"]
        and req.strategy == meta["strategy"] == "F"
        and not req.require_approval
        and req.retrieval == meta["retriever"]["mode"] == "baseline"
        and meta["adapter"] == "LibraryAdapter"
        and meta["retrieval"] == "library_pdf"
        and meta["prompt_version"] == (policy or "pdf-comparison-v2")
        and req.model_dump(include=set(case["limits"])) == case["limits"]
        and study
        and not study.sources
        and not study.allow_download
        and study.identifiers == tuple(p.identifier for p in report.study_papers)
        and study.max_context_tokens == case["context"]
        and study.adaptive == adaptive
        and study.adaptive_revision == (int(arm[1:]) if adaptive else None)
        and meta.get("study_policy") == policy,
        "策略、题目或请求控制不匹配",
    )
    usage = json.loads((run / "usage.json").read_bytes())
    check_budget(case, usage)
    corpus = original_pages(case, report, pdfs)
    index = corpus.pdf_index
    if (
        index is None
        or meta["dataset_hash"] != corpus.fingerprint()
        or (meta["pdf_index_sha256"] != corpus.pdf_index_fingerprint())
    ):
        raise ValueError("原件与检索索引不匹配")
    pages = {(doc.pdf.paper_id, doc.pdf.page): doc.text for doc in corpus.documents if doc.pdf}
    for ref in report.references:
        ev, src = ref.evidence, ref.source
        require(
            src.library_id
            and ev.locator.page
            and index.versions[src.library_id] == src.content_hash
            and ledger.snapshots[ev.snapshot_id].text == pages[src.library_id, ev.locator.page],
            "引用与原件页码、版本或快照不一致",
        )
    events = read_rows(run / "events.jsonl", Event)
    require(
        all(event.run_id == run.name and event.event_id == n for n, event in enumerate(events, 1))
        and events
        and events[-1].event_type == "artifacts_saved",
        "事件不完整或来自其他运行",
    )
    starts = check_operations(events, usage, case["model"])
    trace = RetrievalTrace.model_validate_json((run / "retrieval.json").read_bytes())
    check_trace(events, trace, tuple(ref.evidence.evidence_id for ref in report.references))
    queries = check_searches(registry, trace, events, starts, usage["rounds"])
    stages: dict[str, set[str]] = {
        "candidates": set(),
        "returned": set(),
        "critic": {
            k
            for e in events
            if e.node == "critic" and e.event_type == "pdf_context_selected"
            for k in event_ids(e.details["evidence_ids"])
        },
        "writer": {
            k
            for e in events
            if e.node == "writer" and e.event_type == "pdf_context_selected"
            for k in event_ids(e.details["evidence_ids"])
        },
        "cited": {ref.evidence.evidence_id for ref in report.references},
    }
    actual = Ledger()
    replay = Ledger()
    first: list[tuple[Task, TaskResult]] = []
    if arm == "v7":
        stages["native_replay_returned"] = set()
    for step in trace.searches:
        tasks = [d.task for d in registry.tasks.values() if d.plan_version == step.round]
        task = tasks[step.task - 1]
        query = queries[task.id]
        rank = replay_search(index, arm, task, query, step, actual)
        stages["candidates"].update(rank.candidate_ids)
        stages["returned"].update(rank.returned_ids)
        if arm == "v7":
            goal = f"{task.objective} {task.acceptance}" if task.library_ids else ""
            new = index.search_ranked(
                query, paper_ids=task.library_ids, study_goal=goal, native_targets=True
            )
            require(set(new.ranking.candidate_ids) == set(rank.candidate_ids), "候选集改变")
            stages["native_replay_returned"].update(new.ranking.returned_ids)
            if step.round == 1:
                ids = tuple(replay.register_pdf(task.id, hit) for hit in new.hits)
                require(ids == new.ranking.returned_ids, "返回段落与回放账本不符")
                first.append(
                    (
                        task,
                        TaskResult(
                            task_id=task.id,
                            status="completed" if ids else "empty",
                            evidence_ids=ids,
                            relevance_ranks=new.ranking.relevance_ranks,
                        ),
                    )
                )
    # Identical spans can be discovered concurrently by multiple tasks.
    require(
        actual.snapshots == ledger.snapshots
        and actual.evidence.keys() == ledger.evidence.keys()
        and all(
            item.model_dump(exclude={"task_id"})
            == ledger.evidence[key].model_dump(exclude={"task_id"})
            for key, item in actual.evidence.items()
        ),
        "检索账本与原始 PDF 的回放不一致",
    )
    if arm == "v7":
        entries = replay.independent(tuple(replay.evidence))
        priority = study_context_priorities(
            entries, first, prefer_requirements=True, native_targets=True
        )
        # Standard selection before the critic can change the writer's inputs.
        # This is not a simulated critic, verification result or generated answer.
        picked = select_pdf_evidence(entries, [row for _, row in first], 8, preferred=priority)
        stages["native_replay_round1_top8"] = {e.evidence_id for e in picked}
    return {
        "status": report.status,
        "stop": report.stop_reason,
        "index": meta["pdf_index_sha256"],
        "report_sha256": sha256((run / "report.json").read_bytes()).hexdigest(),
        "references_located": len(report.references),
        "usage": {
            k: usage[k]
            for k in (
                "model_calls",
                "local_tool_calls",
                "external_tool_calls",
                "input_tokens",
                "output_tokens",
                "token_budget_accounted",
                "rounds",
                "active_seconds",
            )
        },
        **(legacy_hits(index, report, stages) if arms == ARMS else passage_counts(index, stages)),
    }


def check_artifact(path: Path, expected: str) -> None:
    with path.open("rb") as stream:
        require(file_digest(stream, "sha256").hexdigest() == expected, "脚本或源码包与登记不符")


def check_http(
    directory: Path, arm: str, count: int, events: tuple[Event, ...], end: datetime
) -> set[str]:
    """Each serial HTTP exchange must fit its model event, not just the overall run."""
    completions = [e.timestamp for e in events if e.event_type == "model_finished"]
    require(len(completions) == count, "模型完成事件与请求次数不符")
    previous = events[0].timestamp
    names = {f"{arm}.json"}
    for number, completed in enumerate(completions, 1):
        sent = f"{arm}-{number}.json"
        received = f"{arm}-response-{number}.json"
        names.update((sent, received))
        request = json.loads((directory / sent).read_bytes())
        response = json.loads((directory / received).read_bytes())
        require(
            type(request["request"]) is int
            and request["request"] == number
            and type(response["status"]) is int
            and response["status"] == 200
            and previous
            <= datetime.fromisoformat(request["utc"])
            <= datetime.fromisoformat(response["utc"])
            <= completed
            <= end,
            "请求序号、响应状态或逐笔时间与模型完成事件不符",
        )
        previous = completed
    return names


def check_receipts(directory: Path | None, raw: bytes, runs: dict[str, Path], results: Row) -> Row:
    case = json.loads(raw)
    arms = case_arms(case)
    require(
        set(runs) == set(results) == set(arms)
        and len({run.name for run in runs.values()}) == len(arms),
        "对照组运行目录不一致或重复",
    )
    if directory is None:
        return {"scope": "logs_only", "physical_requests": None}
    registration = (directory / "registration.json").read_bytes()
    record = json.loads(registration)
    design = record["design"]
    started = json.loads((directory / "started.json").read_bytes())
    previous = datetime.fromisoformat(started["utc"])
    limit = case["limits"]["max_model_calls"]
    require(
        previous.tzinfo is not None
        and started["registration"] == sha256(registration).hexdigest()
        and datetime.fromisoformat(record["utc"]) <= previous
        and design["case_sha256"] == sha256(raw).hexdigest()
        and ("base_zip_sha256" not in case or design["base_files"] == case["base_zip_sha256"])
        and design["model"] == case["model"]
        and isinstance(design["versions"], dict)
        and len(design["versions"]) == 2
        and set(design["versions"].values()) == {p["sha256"] for p in case["papers"]}
        and set(design["requests"]) == set(arms)
        and type(design["max_physical_requests"]) is int
        and design["max_physical_requests"] == limit * len(arms),
        "事前登记与启动回执不符",
    )
    check_artifact(directory / "pair.py", design["driver"])
    check_artifact(directory / "base.zip", design["base_files"])
    expected: set[str] = set()
    total = 0
    for arm in arms:
        run = runs[arm]
        receipt = json.loads((directory / f"{arm}.json").read_bytes())
        meta = json.loads((run / "manifest.json").read_bytes())
        events = read_rows(run / "events.jsonl", Event)
        end = datetime.fromisoformat(meta["finished_at"])
        count = receipt["requests"]
        require(
            events
            and previous <= events[0].timestamp <= end
            and receipt["arm"] == arm
            and receipt["id"] == run.name
            and receipt["status"] == results[arm]["status"]
            and design["dataset"] == meta["dataset_hash"]
            and design["index"] == results[arm]["index"]
            and design["requests"][arm] == json.loads((run / "request.json").read_bytes())
            and type(count) is int
            and 0 < count <= limit
            and count == results[arm]["usage"]["model_calls"],
            "实际请求、顺序或运行回执与登记不符",
        )
        expected.update(check_http(directory, arm, count, events, end))
        previous = end
        total += count
    actual = {
        p.name
        for p in directory.iterdir()
        if re.fullmatch(r"(?:default|v[0-9]+)(?:-(?:response-)?[0-9]+)?\.json", p.name, re.I)
    }
    require(actual == expected, "存在登记外的实验组或请求回执")
    require(total <= design["max_physical_requests"], "总请求超限")
    return {"scope": "registered_receipts", "physical_requests": total}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--case", type=Path, default=CASE, help="题目登记 JSON，默认原始 v7 对照")
    parser.add_argument("--pdfs", type=Path, required=True)
    parser.add_argument("--default", type=Path, help="独立对照必须带默认组，已知题单跑时省略")
    variants = parser.add_mutually_exclusive_group(required=True)
    variants.add_argument("--v7", type=Path, help="原题动态组运行目录")
    variants.add_argument("--v8", type=Path, help="与 --case 指定题目配对的动态组运行目录")
    for version in BALANCED_VARIANTS:
        variants.add_argument(f"--{version}", type=Path, help=f"分项选段 {version} 动态组运行目录")
    parser.add_argument(
        "--receipts", type=Path, help="含登记、启动、pair.py、base.zip 与逐笔请求响应的目录"
    )
    args = parser.parse_args()
    try:
        raw = args.case.read_bytes()
        case = json.loads(raw)
        arms = case_arms(case)
        regression = len(arms) == 1
        variant = arms[-1]
        other = getattr(args, variant)
        require(other is not None, "动态策略与登记不符")
        if regression:
            require(args.default is None, "已知题单组回归不可并入对照组")
            runs = {variant: other}
        else:
            require(args.default and other.name != args.default.name, "配对必须有独立默认组")
            runs = {"default": args.default, variant: other}
        result = {arm: audit(case, arm, runs[arm], args.pdfs) for arm in arms}
        if regression:
            require(result[variant]["index"] == regression_index(case), "回归的原题或索引不一致")
        else:
            require(result["default"]["index"] == result[variant]["index"], "两组索引不一致")
        verification = check_receipts(args.receipts, raw, runs, result)
    except (OSError, KeyError, IndexError, TypeError, ValueError, StopIteration):
        # Avoid dumping private paths, request data or Pydantic input values.
        parser.error("运行档案、登记、逐笔预算或证据核验失败")
    print(
        json.dumps(
            {
                "case_sha256": sha256(raw).hexdigest(),
                "verification": verification,
                **({"purpose": "known-regression"} if regression else {}),
                "runs": result,
            },
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
