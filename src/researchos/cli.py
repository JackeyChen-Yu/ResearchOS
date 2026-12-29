import argparse
import json
import sys
from collections.abc import Sequence
from importlib.metadata import version
from pathlib import Path

from pydantic import ValidationError

from researchos.config import ConfigError, load_settings
from researchos.persistence.memory import PREFERENCE_LIMITS, Memory, Scope


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="researchos", description="可追溯的本地研究工作流")
    parser.add_argument("--version", action="version", version=version("researchos"))
    commands = parser.add_subparsers(dest="command")
    run = commands.add_parser("run", help="运行研究并导出 Markdown、JSON 和执行轨迹")
    run.add_argument("--mode", choices=("offline", "papers", "live"))
    run.add_argument("--question", required=True)
    run.add_argument("--paper", action="append", help="指定全文研究的 arXiv ID 或 DOI，可重复使用")
    run.add_argument("--allow-open-pdf", action="store_true", help="允许下载缺失的开放 PDF")
    run.add_argument("--adaptive-study", action="store_true", help="为指定论文试用动态选段与补检")
    run.add_argument("--max-tools", type=int, help="检索尝试次数上限")
    run.add_argument("--max-models", type=int, help="模型请求次数上限")
    run.add_argument("--max-tokens", type=int, help="模型 Token 预留上限")
    run.add_argument("--max-context", type=int, help="指定论文研究的单次输入与预留输出估算上限")
    run.add_argument("--require-approval", action="store_true", help="在补检之前暂停等待审批")
    run.add_argument("--remember", action="store_true", help="获准时保存本次有效查询与失败经验")
    add_scope(run)
    run.add_argument(
        "--paper-source", choices=("openalex", "arxiv"), help="为 papers 模式指定论文提供方"
    )
    run.add_argument("--dry-run", action="store_true", help="只显示数据去向及请求上限")
    run.add_argument("--max-rounds", type=int, help="总研究轮次上限（含初始轮）")
    run.add_argument("--corpus", type=Path, help="替换默认合成语料的本地 JSON 文件")
    run.add_argument("--runs-dir", type=Path, default=Path("runs"))
    for command, help_text in (
        ("inspect", "查看运行状态和产物"),
        ("resume", "使用原 SQLite 检查点恢复"),
        ("cancel", "通知当前运行停止派发新请求"),
        ("continue-study", "在剩余预算内将新导入的论文纳入已有研究"),
    ):
        option = commands.add_parser(command, help=help_text)
        option.add_argument("--run-id", required=True)
        option.add_argument("--runs-dir", type=Path, default=Path("runs"))
        if command == "resume":
            option.add_argument("--decision", choices=("approve", "deny"))
        if command == "continue-study":
            option.add_argument(
                "--use-version",
                action="append",
                metavar="ID=SHA256",
                help="明确接受论文库中与原指定版本不同的 PDF",
            )
    from researchos.evaluation.cli import arguments as evaluation_arguments

    evaluation_arguments(commands.add_parser("eval", help="真实模型论文评测与论文接口连通性检查"))
    server = commands.add_parser("serve", help="启动本机单用户研究工作台")
    server.add_argument("--host", default="127.0.0.1")
    server.add_argument("--port", default=8000, type=int)
    server.add_argument("--runs-dir", default=Path("runs"), type=Path)
    server.add_argument("--web-dir", default=Path("web/dist"), type=Path)
    memory = commands.add_parser("memory", help="查看或更改指定范围的本地记忆")
    memory_commands = memory.add_subparsers(dest="action", required=True)
    for command in ("list", "set", "delete"):
        option = memory_commands.add_parser(command)
        add_scope(option)
        if command == "set":
            option.add_argument("name", choices=tuple(PREFERENCE_LIMITS))
            option.add_argument("value", type=int)
            option.add_argument("--expires-days", type=int, default=90)
        elif command == "delete":
            option.add_argument("target", help="偏好名称或经验记录 ID")
    return parser


def add_scope(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--user-id", default="local")
    parser.add_argument("--project-id", default="default")


def scoped_memory(args: argparse.Namespace) -> dict[str, object]:
    from researchos.contracts import Request

    identity = Request(question="scope", user_id=args.user_id, project_id=args.project_id)
    scope = Scope(identity.user_id, identity.project_id)
    settings = load_settings()
    memory = Memory(settings.researchos_data_dir / "memory.sqlite3")
    if args.action == "set":
        memory.set_preference(scope, args.name, args.value, lifetime_days=args.expires_days)
        return {"name": args.name, "value": args.value, "status": "saved"}
    if args.action == "delete":
        return {"target": args.target, "deleted": memory.delete(scope, args.target)}
    return {
        "preferences": memory.preferences(scope),
        "experiences": [item.model_dump(mode="json") for item in memory.experiences(scope)],
        "automatic_reuse": settings.enable_long_term_memory,
    }


def inspect_result(directory: Path) -> dict[str, object]:
    from researchos.persistence.run import exclusive_run
    from researchos.service import read_manifest

    result = read_manifest(directory) or {"run_id": directory.name, "status": "incomplete"}
    if result.get("status") == "running":
        try:
            with exclusive_run(directory):
                result["status"] = "incomplete"
        except ValueError:
            pass
    if "report" in result:
        result["report"] = str(directory / str(result["report"]))
    result["events"] = str(directory / "events.jsonl")
    return result


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.command is None:
        parser.print_help(sys.stdout)
        return 0
    status = 0
    try:
        if args.command == "eval":
            from researchos.evaluation.cli import run as evaluation_run

            result, status = evaluation_run(args)
        elif args.command == "serve":
            from researchos.api.app import serve

            serve(args.host, args.port, load_settings(), args.runs_dir, args.web_dir)
            return 0
        elif args.command == "run":
            settings = load_settings()
            mode = args.mode or settings.researchos_mode
            settings.check_mode(mode)
            if mode != "offline" and args.mode is None and not args.dry_run:
                raise ConfigError(f"请显式添加 --mode {mode} 以启动联网研究")
            if args.corpus and mode != "offline":
                raise ConfigError("--corpus 仅适用于 offline 模式")
            if args.paper_source and mode != "papers":
                raise ConfigError("--paper-source 仅适用于 papers 模式")

            from researchos.contracts import PaperStudy, PaperTool, Request
            from researchos.service import memory_for, run_offline, run_online
            from researchos.tools.local import LocalCorpus, default_corpus

            scope = Scope(args.user_id, args.project_id)
            if args.paper and mode != "live":
                raise ConfigError("--paper 仅适用于 --mode live")
            if args.allow_open_pdf and not args.paper:
                raise ConfigError("--allow-open-pdf 需要同时使用 --paper")
            if args.adaptive_study and not args.paper:
                raise ConfigError("--adaptive-study 需要同时使用 --paper")
            if args.max_context is not None and not args.paper:
                raise ConfigError("--max-context 需要同时使用 --paper")
            study_sources: tuple[PaperTool, ...] = ("search_arxiv",)
            if settings.openalex_api_key.get_secret_value().strip():
                study_sources += ("search_openalex",)
            paper_study = (
                PaperStudy(
                    identifiers=tuple(args.paper),
                    sources=study_sources,
                    allow_download=args.allow_open_pdf,
                    adaptive=args.adaptive_study,
                    max_context_tokens=args.max_context,
                )
                if args.paper
                else None
            )
            memory = memory_for(settings)
            preferences = memory.preferences(scope) if memory else {}
            request = Request(
                question=args.question,
                mode=mode,
                paper_study=paper_study,
                user_id=scope.user_id,
                project_id=scope.project_id,
                require_approval=args.require_approval,
                remember=args.remember,
                max_tools=args.max_tools
                if args.max_tools is not None
                else min(
                    settings.max_tool_calls, preferences.get("max_tools", settings.max_tool_calls)
                ),
                max_model_calls=args.max_models
                if args.max_models is not None
                else min(
                    settings.max_model_calls,
                    preferences.get("max_model_calls", settings.max_model_calls),
                ),
                max_rounds=args.max_rounds
                if args.max_rounds is not None
                else min(settings.max_rounds, preferences.get("max_rounds", settings.max_rounds)),
                max_estimated_tokens=(
                    settings.max_estimated_tokens if args.max_tokens is None else args.max_tokens
                ),
                max_active_seconds=settings.max_active_seconds,
                max_concurrency=settings.max_concurrency,
            )
            preferred: PaperTool = (
                "search_openalex"
                if (
                    args.paper_source == "openalex"
                    or (
                        args.paper_source is None
                        and settings.openalex_api_key.get_secret_value().strip()
                    )
                )
                else "search_arxiv"
            )
            if args.dry_run:
                destinations: dict[str, str] = {}
                if mode == "live":
                    from urllib.parse import urlsplit

                    hostname = urlsplit(settings.llm_base_url).hostname or ""
                    destinations[hostname] = (
                        "问题、论文标题、命中的正文和表格片段，以及引用复核内容"
                        if paper_study
                        else "问题、任务、摘要片段和引用复核内容"
                    )
                if paper_study:
                    destinations["export.arxiv.org"] = "arXiv 论文标识"
                    if "search_openalex" in paper_study.sources:
                        destinations["api.openalex.org"] = "论文标识及已配置的 OpenAlex 密钥"
                    if paper_study.allow_download:
                        destinations["开放全文来源"] = "论文标识和 PDF 获取请求"
                elif mode != "offline":
                    destinations["api.openalex.org"] = "论文查询词、过滤条件"
                    destinations["export.arxiv.org"] = "论文查询词、过滤条件"
                print(
                    json.dumps(
                        {
                            "mode": mode,
                            "destinations": destinations,
                            "max_external_requests": (
                                request.max_tools - 1
                                if paper_study
                                else request.max_tools
                                if mode != "offline"
                                else 0
                            ),
                            **({"max_total_tool_calls": request.max_tools} if paper_study else {}),
                            **(
                                {"max_context_tokens": paper_study.max_context_tokens or 24_000}
                                if paper_study
                                else {}
                            ),
                            "max_model_requests": request.max_model_calls if mode == "live" else 0,
                            "estimated_cost": None,
                            "max_estimated_tokens": request.max_estimated_tokens
                            if mode == "live"
                            else 0,
                        },
                        ensure_ascii=False,
                    )
                )
                return 0
            if mode == "offline":
                run = run_offline(
                    request,
                    LocalCorpus.load(args.corpus or default_corpus()),
                    args.runs_dir,
                    settings=settings,
                )
            else:
                import httpx

                with httpx.Client(follow_redirects=False, trust_env=False) as client:
                    run = run_online(
                        request, settings, args.runs_dir, client, paper_source=preferred
                    )
            result = inspect_result(run.directory)
        elif args.command == "continue-study":
            import httpx

            from researchos.service import continue_study, run_directory

            pairs = [value.partition("=") for value in (args.use_version or [])]
            if any(not key or not separator or not value for key, separator, value in pairs):
                raise ConfigError("--use-version 应为 ID=SHA256")
            choices = {key: value for key, _, value in pairs}
            with httpx.Client(follow_redirects=False, trust_env=False) as client:
                run = continue_study(
                    run_directory(args.runs_dir, args.run_id), load_settings(), client, choices
                )
            result = inspect_result(run.directory)
        elif args.command == "resume":
            from researchos.service import resume_run

            run = resume_run(args.run_id, args.runs_dir, load_settings(), decision=args.decision)
            result = inspect_result(run.directory)
        elif args.command == "cancel":
            from researchos.service import cancel_run

            result = cancel_run(args.runs_dir, args.run_id)
        elif args.command == "memory":
            result = scoped_memory(args)
        else:
            from researchos.service import run_directory

            result = inspect_result(run_directory(args.runs_dir, args.run_id))
    except ValidationError as exc:
        for error in exc.errors(include_input=False, include_context=False, include_url=False):
            field = ".".join(map(str, error["loc"]))
            print(f"输入错误 {field} {error['msg']}", file=sys.stderr)
        return 2
    except (ConfigError, ValueError, OSError) as exc:
        print(f"运行错误 {exc}", file=sys.stderr)
        return 2
    print(json.dumps(result, ensure_ascii=False))
    return status
