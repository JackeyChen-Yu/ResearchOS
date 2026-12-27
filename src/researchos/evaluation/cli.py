import json
from argparse import ArgumentParser, Namespace
from pathlib import Path
from typing import Literal

import httpx

from researchos.config import load_settings
from researchos.contracts import Strategy
from researchos.evaluation.artifacts import output_directory
from researchos.evaluation.batch import preview, read_record, save_plan
from researchos.evaluation.connectivity import PROVIDERS, connectivity
from researchos.evaluation.dataset import FrozenDataset
from researchos.evaluation.formal import PlannedLaunch, requires_review
from researchos.evaluation.progress import batch_status
from researchos.evaluation.quality import PRIMARY, evaluate, review_existing


def arguments(parser: ArgumentParser) -> None:
    # An abbreviated --allow must never enable a provider, even in a subparser.
    parser.allow_abbrev = False
    parser.add_argument("--suite", choices=("dev", "frozen", "connectivity"), default="frozen")
    parser.add_argument("--mode", choices=("live", "papers"), default="live")
    parser.add_argument("--dataset", type=Path)
    parser.add_argument("--out-dir", type=Path, default=Path("runs/evaluations"))
    parser.add_argument("--strategy", choices=PRIMARY, action="append")
    parser.add_argument(
        "--retrieval",
        choices=("baseline", "bm25", "embedding", "rrf", "rerank"),
        default="baseline",
        help="冻结论文检索方式，向量编码在本机完成",
    )
    parser.add_argument("--case-id", action="append")
    parser.add_argument("--repeat", type=int, default=1)
    parser.add_argument("--seed", type=int, default=2026)
    permission = parser.add_mutually_exclusive_group()
    permission.add_argument("--dry-run", action="store_true")
    plans = parser.add_mutually_exclusive_group()
    plans.add_argument("--write-plan", type=Path, help="仅预览时新建预算文件")
    plans.add_argument("--plan", type=Path, help="核对已保存的预算，文件本身不授予执行权限")
    parser.add_argument("--label-receipt", type=Path, help="已核对的 QASPER 独立集事前复核凭据")
    parser.add_argument("--retry-after", help="核查用量并重新授权后，指定上次计划启动号")
    plans.add_argument("--batch-status", type=Path, help="只读查看已保存的真实批次进度，不发出请求")
    plans.add_argument(
        "--recover-archive", type=Path, help="从全部已确认评分补齐归档，禁止模型调用"
    )
    permission.add_argument(
        "--allow-paid", action="store_true", help="明确授权此预算内的真实模型请求"
    )
    parser.add_argument("--judge", action="store_true", help="授权对分层盲审样本调用独立模型评分")
    parser.add_argument("--human-reviews", type=Path, help="已审核的盲审 JSONL")
    parser.add_argument("--review-existing", type=Path, help="复核已归档的评测，无需再次运行候选")
    parser.add_argument("--previous-probe", type=Path, help="前次连通性报告的 per_task.jsonl")


def run(args: Namespace) -> tuple[dict[str, object], int]:
    if (args.label_receipt or args.retry_after is not None) and not args.plan:
        raise ValueError("--label-receipt 和 --retry-after 仅可与 --plan 一起使用")
    if args.recover_archive:
        if (
            not args.dataset
            or args.allow_paid
            or args.judge
            or args.review_existing
            or args.human_reviews
            or args.strategy
            or args.case_id
            or args.previous_probe
            or args.suite != "frozen"
            or args.mode != "live"
            or args.retrieval != "baseline"
            or args.repeat != 1
            or args.seed != 2026
            or args.out_dir != Path("runs/evaluations")
        ):
            raise ValueError("--recover-archive 仅接受原批次、--dataset 和可选的 --dry-run")
        from researchos.evaluation.recover import recover_archive

        state = recover_archive(args.recover_archive, args.dataset, dry_run=args.dry_run)
        return state, 0
    if args.batch_status:
        if (
            args.allow_paid
            or args.judge
            or args.dry_run
            or args.review_existing
            or args.dataset
            or args.human_reviews
            or args.strategy
            or args.case_id
            or args.previous_probe
            or args.suite != "frozen"
            or args.mode != "live"
            or args.retrieval != "baseline"
            or args.repeat != 1
        ):
            raise ValueError("--batch-status 仅接受已有的批次目录")
        return batch_status(args.batch_status), 0
    if (args.write_plan or args.plan) and (args.review_existing or args.suite == "connectivity"):
        raise ValueError("预算文件只适用于冻结论文批次")
    if args.write_plan and not args.dry_run:
        raise ValueError("--write-plan 必须与 --dry-run 一起使用")
    if args.retrieval != "baseline" and (args.review_existing or args.suite == "connectivity"):
        raise ValueError("--retrieval 仅适用于论文问答评测")
    if args.review_existing:
        if (
            not args.human_reviews
            or args.mode != "live"
            or args.judge
            or args.allow_paid
            or args.strategy
            or args.case_id
            or args.repeat != 1
            or args.dataset
            or args.previous_probe
            or args.suite != "frozen"
        ):
            raise ValueError("--review-existing 需要 --human-reviews，不会发出模型请求")
        return review_existing(
            args.review_existing, args.human_reviews, out_dir=None if args.dry_run else args.out_dir
        ), 0
    if args.human_reviews:
        raise ValueError("--human-reviews 只适用于 --review-existing，先单独归档候选结果")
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
    if args.mode == "papers":
        raise ValueError("论文问答对照仅支持 live 模式")
    mode: Literal["live"] = "live"
    if not args.dataset:
        raise ValueError("请用 --dataset 指定 QASPER 等真实论文题集")
    strategies: tuple[Strategy, ...] = tuple(dict.fromkeys(args.strategy or PRIMARY))
    dataset = FrozenDataset.load(args.dataset)
    case_ids = set(args.case_id or ())
    tasks = tuple(
        task
        for task in dataset.tasks
        if task.split == args.suite and (not case_ids or task.id in case_ids)
    )
    if not tasks or case_ids - {task.id for task in tasks}:
        raise ValueError("选择的题目不属于当前评测集")
    if not args.dry_run and not args.allow_paid:
        raise ValueError("真实模型评测需要明确授权。在 --dry-run 核对上限后使用 --allow-paid")
    if not args.dry_run and requires_review(dataset) and not (args.plan and args.label_receipt):
        raise ValueError("独立题集须提供 --plan 和已核对的 --label-receipt，待审时仅可预览")
    settings = None
    if not args.dry_run or args.plan or args.write_plan:
        settings = load_settings().model_copy(update={"enable_long_term_memory": False})
        if args.plan or args.write_plan:
            settings.check_model_endpoint()
            if not settings.llm_model.strip():
                raise ValueError("保存或核对计划需要 LLM_MODEL，无需 API Key")
    plan = preview(
        dataset,
        tasks,
        strategies,
        suite=args.suite,
        seed=args.seed,
        repeats=args.repeat,
        retrieval=args.retrieval,
        settings=settings,
        judge=args.judge,
    )
    launch = PlannedLaunch(args.plan, args.retry_after, args.label_receipt) if args.plan else None
    if launch:
        launch.check(dataset, plan)
    if args.dry_run:
        if args.write_plan:
            dataset.validate_grading()
            save_plan(args.write_plan, plan)
        return plan, 0
    assert settings
    settings.check_mode("live")
    if launch and launch.retry_after is None:
        from researchos.evaluation.launch import check_available

        check_available(launch.path, plan["batch_sha256"])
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
        retrieval=args.retrieval,
        expected_batch_sha256=plan["batch_sha256"],
        launch=launch,
    )
    metadata = json.loads((output / "manifest.json").read_bytes())
    failures = metadata["system_errors"]
    return {
        "suite": args.suite,
        "attempts": count,
        "successful": passed,
        "system_errors": failures,
        "output": str(output),
        **({"launch_id": read_record(output / "launch.json")["launch_id"]} if launch else {}),
    }, int(failures != 0)
