"""No provider calls. Bind a saved budget preview to the live run and exported files."""

import json
from collections import Counter
from collections.abc import Mapping, Sequence
from hashlib import sha256
from pathlib import Path
from typing import Any, get_args

from researchos.config import Settings
from researchos.contracts import Retriever, Strategy
from researchos.evaluation.acceptance import identifier
from researchos.evaluation.artifacts import VERSION
from researchos.evaluation.dataset import FrozenDataset, PublicTask, file_hash
from researchos.evaluation.judge import MAX_JUDGE_CALLS, stratify
from researchos.evaluation.pairing import paper_groups, valid_groups
from researchos.evaluation.scoring import SCORING_VERSION, SUPPORTED_SCORING
from researchos.providers.chat import TEMPERATURE
from researchos.providers.papers import PROMPT_VERSION
from researchos.service import redactor_for
from researchos.tools.hybrid import profile
from researchos.tools.inference import inference_fields, recorded_inference
from researchos.tools.local import PAPER_LIMIT

BATCH_SCHEMA = "frozen-batch-v1"
FILES = ("per_task.jsonl", "review_packets.jsonl", "retrieval.jsonl", "progress.json")
REPORT_FILES = ("metrics.csv", "acceptance.csv", "summary.md", "failures.md")
BUDGET_KEYS = {"max_tools", "max_models", "max_tokens", "max_rounds", "max_seconds"}
CONTROLS = (
    "suite",
    "mode",
    "seed",
    "repeats",
    "strategies",
    "model",
    "retriever",
    "prompt_version",
    "temperature",
    "judge_enabled",
    "endpoint_sha256",
    "scoring_version",
    "tasks",
    "attempts",
    "passage_limit",
)


def digest_json(value: object) -> str:
    return sha256(
        json.dumps(value, allow_nan=False, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


def read_record(path: Path) -> dict[str, Any]:
    """Reject ambiguous duplicate fields even when the last value still matches the digest."""

    def unique(items: list[tuple[str, Any]]) -> dict[str, Any]:
        result = dict(items)
        if len(result) != len(items):
            raise ValueError("批次文件含重复字段")
        return result

    try:
        record = json.loads(path.read_bytes(), object_pairs_hook=unique)
        if isinstance(record, dict):
            return record
    except (ValueError, RecursionError):
        pass
    raise ValueError("批次文件格式错误")


def task_budgets(tasks: Sequence[PublicTask]) -> dict[str, dict[str, object]]:
    return {t.id: t.model_dump(include=BUDGET_KEYS) for t in tasks}


def group_index(plan: Mapping[str, Any], ordered: Sequence[str]) -> dict[str, int] | None:
    """Join anonymous groups only in the order committed to by the plan."""
    if "paper_groups" not in plan:
        return None
    groups = plan["paper_groups"]
    if (
        digest_json(ordered) != plan["task_order_sha256"]
        or len(ordered) != plan["tasks"]
        or len(set(ordered)) != plan["tasks"]
        or not valid_groups(groups, len(ordered))
    ):
        raise ValueError("无法核对冻结题序与论文分组")
    return dict(zip(ordered, groups, strict=True))


def check_frozen_inputs(
    dataset: FrozenDataset, tasks: Sequence[PublicTask], settings: Settings | None
) -> None:
    """Fail before billing if the service would change a frozen question or passage."""
    safe = redactor_for(settings)
    if any(safe.text(task.question) != task.question for task in tasks):
        raise ValueError("脱敏会改变所选冻结问题，请核对数据与配置后重新预览")
    for key in dict.fromkeys(task.corpus_id for task in tasks):
        corpus = dataset.corpora.get(key)
        if not corpus or not corpus.documents:
            raise ValueError("所选题目缺少冻结语料")
        for document in corpus.documents:
            value = document.model_dump(mode="json")
            if safe.value(value) != value:
                raise ValueError("脱敏会改变所选冻结语料，请核对数据与配置后重新预览")


def token_limits(candidate: int, judge: bool) -> dict[str, object]:
    # The judge uses an independent request cap, without a token ledger.
    return {
        "max_estimated_tokens": candidate,
        "estimated_token_scope": "candidate_only",
        "max_judge_estimated_tokens": None if judge else 0,
        "max_total_estimated_tokens": None if judge else candidate,
    }


def preview(
    dataset: FrozenDataset,
    tasks: Sequence[PublicTask],
    strategies: Sequence[Strategy],
    *,
    suite: str,
    seed: int,
    repeats: int,
    retrieval: Retriever,
    settings: Settings | None,
    judge: bool,
) -> dict[str, Any]:
    if (
        not tasks
        or not strategies
        or len(set(strategies)) != len(strategies)
        or len({t.id for t in tasks}) != len(tasks)
        or not 1 <= repeats <= 5
    ):
        raise ValueError("批次中的题目、方案或重复次数无效")
    eligible = {t.id: t for t in dataset.tasks if t.split == suite}
    if any(
        t.id not in eligible
        or eligible[t.id].model_dump(exclude=BUDGET_KEYS) != t.model_dump(exclude=BUDGET_KEYS)
        for t in tasks
    ):
        raise ValueError("选题与冻结数据不匹配")
    check_frozen_inputs(dataset, tasks, settings)
    branches = len(strategies) * repeats
    sampled = stratify(tasks, seed)
    candidate = sum(t.max_models for t in tasks) * branches
    judges = MAX_JUDGE_CALLS * len(sampled) * branches if judge else 0
    endpoint = settings.llm_base_url.strip().rstrip("/") if settings else ""
    model = settings.llm_model.strip() if settings else ""
    safe = redactor_for(settings)
    if settings and (
        model != settings.llm_model
        or safe.text(model) != model
        or endpoint != settings.llm_base_url.rstrip("/")
    ):
        raise ValueError("请检查模型名称或地址中的敏感内容和首尾空格")
    fields: dict[str, Any] = {
        "schema": BATCH_SCHEMA,
        "suite": suite,
        "mode": "live",
        "dataset": identifier(dataset.manifest.version, safe),
        "dataset_sha256": digest_json(dataset.manifest.model_dump(mode="json")),
        "task_budgets_sha256": digest_json(task_budgets(tasks)),
        "task_order_sha256": digest_json([t.id for t in tasks]),
        "paper_groups": paper_groups(dataset, tasks),
        "report_files": list(REPORT_FILES),
        "model": identifier(model, safe) if model else None,
        "model_sha256": sha256(model.encode()).hexdigest() if model else None,
        "endpoint_sha256": sha256(endpoint.encode()).hexdigest() if endpoint else None,
        "prompt_version": PROMPT_VERSION,
        "archive_version": VERSION,
        "scoring_version": SCORING_VERSION,
        "temperature": TEMPERATURE,
        "retriever": profile(retrieval),
        **inference_fields(retrieval, frozen_graph=True),
        "passage_limit": PAPER_LIMIT,
        "seed": seed,
        "repeats": repeats,
        "strategies": list(strategies),
        "tasks": len(tasks),
        "split_tasks": len(eligible),
        "categories": dict(sorted(Counter(t.category for t in tasks).items())),
        "review_sample_tasks": len(sampled),
        "review_sample_by_category": dict(
            sorted(Counter(t.category for t in tasks if t.id in sampled).items())
        ),
        "attempts": len(tasks) * branches,
        "judge_enabled": judge,
        "max_local_searches": sum(t.max_tools for t in tasks) * branches,
        "max_rounds_per_attempt": max(t.max_rounds for t in tasks),
        **token_limits(sum(t.max_tokens for t in tasks) * branches, judge),
        "max_model_requests": candidate,
        "max_judge_requests": judges,
        "max_total_model_requests": candidate + judges,
        "max_external_retrieval_requests": 0,
        "estimated_cost": None,
        "data_sent_to_model": "公开问题、冻结语料片段、任务与引用复核内容"
        + ("。另向评审发送盲化材料" if judge else ""),
    }
    if settings is None:
        return {**fields, "batch_sha256": None}
    return {**fields, "batch_sha256": digest_json(fields)}


def save_plan(path: Path, plan: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("x", encoding="utf-8", newline="\n") as handle:
        print(json.dumps(plan, ensure_ascii=False, sort_keys=True, indent=2), file=handle)


def _valid_limits(plan: dict[str, Any]) -> bool:
    order = plan.get("strategies")
    counts = (
        "tasks",
        "split_tasks",
        "attempts",
        "repeats",
        "max_total_model_requests",
        "max_model_requests",
        "max_judge_requests",
        "review_sample_tasks",
    )
    if any(type(plan.get(k)) is not int or plan[k] < 0 for k in counts):
        return False
    if "paper_groups" in plan and not valid_groups(plan["paper_groups"], plan["tasks"]):
        return False
    if "report_files" in plan and (
        plan["report_files"] != list(REPORT_FILES) or "paper_groups" not in plan
    ):
        return False
    if (
        not isinstance(order, list)
        or not order
        or not all(s in get_args(Strategy.__value__) for s in order)
        or len(order) != len(set(order))
        or type(plan.get("judge_enabled")) is not bool
    ):
        return False
    branches = len(order) * plan["repeats"]
    tokens = plan.get("max_estimated_tokens")
    if type(tokens) is not int or tokens <= 0:
        return False
    budget = token_limits(tokens, plan["judge_enabled"])
    # Earlier archives contain only max_estimated_tokens. Never accept partial new fields.
    if (
        plan.get("scoring_version") in SUPPORTED_SCORING
        or (budget.keys() - {"max_estimated_tokens"}) & plan.keys()
    ):
        if not budget.keys() <= plan.keys() or digest_json(budget) != digest_json(
            {key: plan[key] for key in budget}
        ):
            return False
    judges = (
        MAX_JUDGE_CALLS * plan["review_sample_tasks"] * branches if plan["judge_enabled"] else 0
    )
    return bool(
        0 < plan["review_sample_tasks"] <= plan["tasks"] <= plan["split_tasks"]
        and 1 <= plan["repeats"] <= 5
        and plan["attempts"] == plan["tasks"] * branches
        and plan["max_model_requests"] > 0
        and plan["max_judge_requests"] == judges
        and plan["max_total_model_requests"] == plan["max_model_requests"] + judges
    )


def read_plan(path: Path) -> dict[str, Any]:
    try:
        raw = read_record(path)
        if raw.get("schema") == BATCH_SCHEMA:
            expected = digest_json({k: v for k, v in raw.items() if k != "batch_sha256"})
            if raw.get("batch_sha256") == expected and _valid_limits(raw):
                retriever = raw.get("retriever")
                if not isinstance(retriever, dict):
                    raise ValueError
                recorded_inference(retriever.get("mode"), raw)
                return raw
    except (OSError, ValueError, RecursionError):
        pass
    raise ValueError("无法核对预算文件或内容已改变，请重新预览")


def check_plan(path: Path, current: dict[str, Any]) -> None:
    # The receipt is not an authorization. The live CLI still requires explicit opt-in.
    saved = read_plan(path)
    if digest_json(saved) != digest_json(current):
        changed = [
            key
            for key in current
            if key != "batch_sha256" and digest_json(saved.get(key)) != digest_json(current[key])
        ]
        raise ValueError("预算预览与本次执行不一致，请重新预览并确认。变化项 " + "、".join(changed))


def launch_digest(path: Path) -> str | None:
    launch = path / "launch.json"
    if launch.is_symlink() or launch.is_junction():
        raise ValueError("批次启动记录不可为链接")
    if not launch.exists():
        return None
    if not launch.is_file() or launch.stat().st_nlink != 1 or launch.stat().st_size > 4096:
        raise ValueError("批次启动记录无效")
    return file_hash(launch)


def artifact_hashes(path: Path, plan: Mapping[str, Any]) -> dict[str, str]:
    # Never interpret filenames supplied by a saved plan.
    names = FILES + REPORT_FILES if "report_files" in plan else FILES
    hashes = {}
    for name in names:
        source = path / name
        if source.is_symlink() or source.is_junction() or not source.is_file():
            raise ValueError("评测产物缺失或文件类型无效")
        hashes[name] = file_hash(source)
    return hashes


def batch_fields(path: Path, plan: Mapping[str, Any]) -> dict[str, object]:
    launch = launch_digest(path)
    return {
        **({"launch_sha256": launch} if launch else {}),
        **({"inference": plan["inference"]} if "inference" in plan else {}),
        **({"paper_groups": plan["paper_groups"]} if "paper_groups" in plan else {}),
        **({"report_files": plan["report_files"]} if "report_files" in plan else {}),
        **{
            k: plan[k]
            for k in (
                "batch_sha256",
                "prompt_version",
                "temperature",
                "judge_enabled",
                "endpoint_sha256",
                "scoring_version",
            )
        },
        "artifact_sha256": artifact_hashes(path, plan),
    }


def verify_binding(path: Path, manifest: Mapping[str, Any]) -> dict[str, Any] | None:
    if (
        not any(
            k in manifest
            for k in ("batch_sha256", "artifact_sha256", "paper_groups", "report_files")
        )
        and not (path / "batch.json").exists()
        and not (path / "progress.json").exists()
    ):
        return None  # legacy reports predate the saved plan
    plan = read_plan(path / "batch.json")
    model = manifest.get("model")
    mode = plan["retriever"].get("mode")
    controls = {key: manifest.get(key) for key in CONTROLS}
    if plan.get("model") is None:
        controls["model"] = None
    if (
        not isinstance(model, str)
        or sha256(model.encode()).hexdigest() != plan.get("model_sha256")
        or manifest.get("version") != plan.get("archive_version")
        or manifest.get("retrieval") != "frozen_published_papers"
        or not set(CONTROLS) <= manifest.keys()
        or digest_json(controls) != digest_json({key: plan.get(key) for key in CONTROLS})
        or recorded_inference(mode, manifest) != plan.get("inference")
        or ("paper_groups" in manifest) != ("paper_groups" in plan)
        or digest_json(manifest.get("paper_groups")) != digest_json(plan.get("paper_groups"))
        or ("report_files" in manifest) != ("report_files" in plan)
        or manifest.get("report_files") != plan.get("report_files")
        or digest_json(manifest.get("dataset")) != plan.get("dataset_sha256")
        or digest_json(manifest.get("task_budgets")) != plan.get("task_budgets_sha256")
        or manifest.get("batch_sha256") != plan["batch_sha256"]
        or manifest.get("launch_sha256") != launch_digest(path)
        or manifest.get("artifact_sha256") != artifact_hashes(path, plan)
    ):
        raise ValueError("评测档案与预算、批次或产物摘要不一致")
    return plan
