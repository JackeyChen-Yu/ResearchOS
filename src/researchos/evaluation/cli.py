import json
from argparse import ArgumentParser, Namespace
from pathlib import Path
from typing import Literal

import httpx

from researchos.config import load_settings
from researchos.contracts import Strategy
from researchos.evaluation.artifacts import output_directory
from researchos.evaluation.connectivity import PROVIDERS, connectivity
from researchos.evaluation.dataset import FrozenDataset, default_dataset
from researchos.evaluation.judge import stratify
from researchos.evaluation.mechanisms import CHECKS, smoke
from researchos.evaluation.memory import CASES, run_memory
from researchos.evaluation.quality import PRIMARY, evaluate, review_existing
from researchos.storage import write_json


def arguments(parser: ArgumentParser) -> None:
    parser.add_argument(
        "--suite", choices=("smoke", "dev", "frozen", "memory", "connectivity"), default="smoke"
    )
    parser.add_argument("--mode", choices=("offline", "live", "papers"), default="offline")
    parser.add_argument("--dataset", type=Path)
    parser.add_argument("--out-dir", type=Path, default=Path("runs/evaluations"))
    parser.add_argument("--strategy", choices=PRIMARY, action="append")
    parser.add_argument("--case-id", action="append")
    parser.add_argument("--repeat", type=int, default=1)
    parser.add_argument("--seed", type=int, default=2026)
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--allow-paid", action="store_true", help="明确授权此预算内的真实模型请求")
    parser.add_argument("--judge", action="store_true", help="授权对分层盲审样本调用独立模型评分")
    parser.add_argument("--human-reviews", type=Path, help="已审核的盲审 JSONL")
    parser.add_argument("--review-existing", type=Path, help="复核已归档的评测，无需再次运行候选")
    parser.add_argument("--previous-probe", type=Path, help="前次连通性报告的 per_task.jsonl")


def run(args: Namespace) -> tuple[dict[str, object], int]:
    if args.review_existing:
        if not args.human_reviews or args.mode != "offline" or args.judge:
            raise ValueError("--review-existing 需要 --human-reviews，并以离线方式运行")
        result = review_existing(args.review_existing, args.human_reviews)
        output = output_directory(args.out_dir, "human-review")
        write_json(output / "manifest.json", result)
        return {**result, "output": str(output)}, 0
    if not 1 <= args.repeat <= 5:
        raise ValueError("--repeat 必须在 1–5 之间")
    if args.suite == "connectivity":
        if args.mode != "papers" or args.strategy or args.case_id or args.judge or args.repeat != 1:
            raise ValueError("连通性探测使用 --mode papers 和固定查询")
        if args.dry_run:
            return {
                "suite": "connectivity",
                "mode": "papers",
                "providers": PROVIDERS,
                "max_external_retrieval_requests": len(PROVIDERS),
                "max_model_requests": 0,
            }, 0
        if not args.allow_paid:
            raise ValueError("论文接口探测需要明确授权，请先用 --dry-run 核对请求")
        output = output_directory(args.out_dir, "connectivity")
        with httpx.Client(follow_redirects=False, trust_env=False) as client:
            passed, cases = connectivity(
                output,
                load_settings(),
                client,
                previous=args.previous_probe,
            )
        return {"suite": args.suite, "passed": passed, "cases": cases, "output": str(output)}, int(
            passed != cases
        )
    if args.previous_probe:
        raise ValueError("--previous-probe 仅适用于 connectivity")
    if args.suite in ("smoke", "memory"):
        if (
            args.mode != "offline"
            or args.strategy
            or args.case_id
            or args.repeat != 1
            or args.dataset
            or args.judge
            or args.human_reviews
        ):
            raise ValueError("smoke 和 memory 使用固定的离线验收集")
        if args.dry_run:
            size = len(CHECKS) if args.suite == "smoke" else len(CASES)
            return {"suite": args.suite, "mode": "offline", "cases": size, "model_requests": 0}, 0
        checkout = Path(__file__).resolve().parents[3]
        output = output_directory(args.out_dir, args.suite)
        if args.suite == "smoke":
            passed, count, status = smoke(output, checkout)
        else:
            count, passed = run_memory(output, checkout)
            status = 0 if count == passed else 1
        return {"suite": args.suite, "passed": passed, "cases": count, "output": str(output)}, int(
            status != 0 or passed != count
        )

    if args.mode == "papers":
        raise ValueError("冻结语料对照使用 offline 或 live 模式")
    mode: Literal["offline", "live"] = args.mode
    if mode == "live" and args.strategy and "A2" in args.strategy:
        raise ValueError("A2 使用离线确定性计划保持与 F 的计划完全相同")
    defaults = PRIMARY if mode == "offline" else tuple(item for item in PRIMARY if item != "A2")
    strategies: tuple[Strategy, ...] = tuple(dict.fromkeys(args.strategy or defaults))
    dataset = FrozenDataset.load(args.dataset or default_dataset())
    case_ids = set(args.case_id or ())
    tasks = tuple(
        task
        for task in dataset.tasks
        if task.split == args.suite and (not case_ids or task.id in case_ids)
    )
    if not tasks or case_ids - {task.id for task in tasks}:
        raise ValueError("选择的题目不属于当前评测集")
    if args.judge and mode != "live":
        raise ValueError("独立模型评审需要选择 live 模式")
    if args.dry_run:
        samples = len(stratify(tasks, args.seed))
        return {
            "suite": args.suite,
            "mode": mode,
            "dataset": dataset.manifest.version,
            "tasks": len(tasks),
            "strategies": strategies,
            "attempts": len(tasks) * len(strategies) * args.repeat,
            "max_model_requests": sum(task.max_models for task in tasks)
            * len(strategies)
            * args.repeat
            if mode == "live"
            else 0,
            "max_judge_requests": 3 * samples * len(strategies) * args.repeat if args.judge else 0,
            "max_external_retrieval_requests": 0,
            "estimated_cost": None,
            "data_sent_to_model": (
                "公开问题、冻结语料片段、任务与引用复核内容；独立评审只接收盲化材料"
                if mode == "live"
                else None
            ),
        }, 0
    if mode == "live" and not args.allow_paid:
        raise ValueError("真实模型评测需要明确授权。在 --dry-run 核对上限后使用 --allow-paid")
    settings = load_settings() if mode == "live" else None
    if settings:
        settings.check_mode("live")
    output = output_directory(args.out_dir, args.suite)
    count, passed = evaluate(
        output,
        dataset,
        tasks,
        strategies,
        suite=args.suite,
        mode=mode,
        seed=args.seed,
        repeats=args.repeat,
        settings=settings,
        judge=args.judge,
        human_file=args.human_reviews,
    )
    metadata = json.loads((output / "manifest.json").read_bytes())
    failures = metadata["system_errors"]
    return {
        "suite": args.suite,
        "attempts": count,
        "successful": passed,
        "system_errors": failures,
        "output": str(output),
    }, int(failures != 0)
