"""Preview or explicitly start an update of a completed local research archive."""

import argparse
import json
import re
import sqlite3
from collections.abc import Sequence
from contextlib import closing
from dataclasses import dataclass
from datetime import date
from hashlib import file_digest, sha256
from pathlib import Path
from typing import Any
from uuid import UUID

from researchos.contracts import PaperTool, Request, StudyPaper
from researchos.persistence.redact import Redactor
from researchos.persistence.sqlite_paths import readonly_uri
from researchos.providers.topic import TOPIC_POLICY
from researchos.research_update import _read
from researchos.topic_registry import read_materials

type Row = dict[str, Any]
_FILES = (
    "manifest.json",
    "request.json",
    "report.json",
    "plan_versions.json",
    "task_results.json",
    "reviews.jsonl",
    "sources.jsonl",
    "snapshots.jsonl",
    "evidence.jsonl",
)
_LIMITS = {
    "max_tools": "max_tool_calls",
    "max_model_calls": "max_model_calls",
    "max_estimated_tokens": "max_estimated_tokens",
    "max_rounds": "max_rounds",
    "max_active_seconds": "max_active_seconds",
    "max_concurrency": "max_concurrency",
}


@dataclass(frozen=True, repr=False)
class _Plan:
    request: Request
    identity: str
    preferred: PaperTool | None
    papers: tuple[StudyPaper, ...]
    versions: dict[str, str]
    pdf_index: str | None
    preview: Row


def _check(condition: object) -> None:
    if not condition:
        raise ValueError("研究归档、范围或确认信息不一致")


def _signature(data: object) -> str:
    return sha256(json.dumps(data, sort_keys=True, allow_nan=False).encode()).hexdigest()


def _fingerprint(directory: Path) -> str:
    _check(not directory.is_symlink() and not directory.is_junction())
    parts = []
    for name in _FILES:
        path = directory / name
        _check(path.is_file() and not path.is_symlink())
        with path.open("rb") as f:
            parts.append(file_digest(f, "sha256").hexdigest())
    return _signature(parts)


def _state(directory: Path) -> Row:
    """Read only scope bindings in a closed archive, never model or tool payloads."""
    path = directory / "run.sqlite3"
    _check(path.is_file() and not path.is_symlink() and path.stat().st_nlink == 1)
    for suffix in ("-wal", "-journal"):
        side = directory / (path.name + suffix)
        _check(not side.is_symlink() and (not side.exists() or side.stat().st_size == 0))
    with closing(sqlite3.connect(readonly_uri(path) + "&immutable=1", uri=True)) as db:
        db.execute("PRAGMA trusted_schema=OFF")
        sql = """SELECT key,value FROM state WHERE key IN
            ('thread_id','request','model_identity','preferred_source',
             'pdf_index_sha256','pdf_versions','study_papers')"""
        rows = db.execute(sql).fetchall()
        _check(len(rows) == len({k for k, _ in rows}))
        return {key: json.loads(value) for key, value in rows}


def _plan(directory: Path, mode: str, user_id: str, project_id: str) -> _Plan:
    _check(mode == "live" and str(UUID(directory.name)) == directory.name)
    digest = _fingerprint(directory)
    raw = (directory / "request.json").read_bytes()
    request = Request.model_validate_json(raw)
    _check(
        request.mode == mode
        and (request.user_id, request.project_id) == (user_id, project_id)
        and _signature(json.loads(raw)) == _signature(request.model_dump(mode="json"))
        and request.parent_run_id is None
        and request.strategy == "F"
        and request.retrieval == "baseline"
        and request.output == "report"
        and not request.remember
        and Redactor().text(request.question) == request.question
        and not any(marker in request.question for marker in ("[LOCAL_PATH]", "[REDACTED]"))
    )
    meta = json.loads((directory / "manifest.json").read_bytes())
    state = _state(directory)
    study = _read(directory)
    report, _ = read_materials(directory)
    _check(
        state["thread_id"] == meta["thread_id"]
        and re.fullmatch("[0-9a-f]{64}", state["model_identity"])
        and meta["strategy"] == request.strategy
        and report.stop_reason == meta["stop_reason"]
        and report.status in ("completed", "partial", "insufficient_evidence")
        and report.research_date == request.research_date
    )
    preferred: PaperTool | None = None
    versions: dict[str, str] = {}
    index = None
    original = request.model_dump(mode="json")
    if request.topic_study:
        _check(
            meta["retrieval"] == "online_papers"
            and re.fullmatch(r"topic-search-v[1-9]\d{0,3}", meta["topic_policy"])
            and meta["topic_policy"] == meta["prompt_version"]
            and request.paper_sources
            and tuple(meta["tools"]) == request.paper_sources
            and state["preferred_source"] in request.paper_sources
            and (request.paper_sort != "citations" or request.paper_sources == ("search_openalex",))
            and not report.study_papers
            and "pdf_versions" not in state
        )
        preferred = state["preferred_source"]
        # Preserve the resolved filters. Re-parsing a relative date would silently move the window.
        request = request.model_copy(update={"research_date": date.today()})
    else:
        versions = state["pdf_versions"]
        index = state["pdf_index_sha256"]
        _check(
            meta["retrieval"] == "library_pdf"
            and meta["tools"] == ["search_local"]
            and meta["pdf_index_sha256"] == index
            and re.fullmatch("[0-9a-f]{64}", index)
            and 1 <= len(versions) <= 3
            and all(re.fullmatch("[0-9a-f]{64}", v) for v in versions.values())
        )
        if selection := request.paper_study:
            # Acquired PDFs only. No repeat acquisition, new downloads, or automatic substitutions.
            _check(
                not selection.allow_download
                and not request.library_ids
                and selection.max_context_tokens is not None
                and (not selection.adaptive or selection.adaptive_revision is not None)
                and selection.identifiers == tuple(p.identifier for p in report.study_papers)
                and all(p.status in ("local", "downloaded") for p in report.study_papers)
                and {p.library_id: p.sha256 for p in report.study_papers} == versions
                and state["study_papers"]
                == [p.model_dump(mode="json") for p in report.study_papers]
            )
            original["library_ids"] = [p.library_id for p in report.study_papers]
        _check(set(original["library_ids"]) == set(versions))
    _check(
        _signature(state["request"]) == _signature(original)
        and _fingerprint(directory) == digest
        and state == _state(directory)
    )
    info: Row = {
        "version": "research-update-plan-v1",
        "mode": mode,
        "scope": "topic" if request.topic_study else "selected_pdf",
        "previous_policy": meta["topic_policy"] if request.topic_study else None,
        "update_policy": TOPIC_POLICY if request.topic_study else None,
        "sources": list(request.paper_sources or ("search_local",)),
        "publication_years": original["publication_years"],
        "publication_dates": original["publication_dates"],
        "paper_sort": request.paper_sort,
        "report_language": request.report_language,
        "require_approval": request.require_approval,
        "remember": False,
        "allow_download": False,
        "selected_papers": len(versions),
        "previous_works": len(study.registry.works),
        "previous_passages": len(study.registry.evidence),
        "limits": {key: original[key] for key in _LIMITS},
        "max_context_tokens": request.paper_study.max_context_tokens
        if request.paper_study
        else None,
        "adaptive_revision": request.paper_study.adaptive_revision if request.paper_study else None,
        "research_date": request.research_date.isoformat() if request.research_date else None,
    }
    info["fingerprint"] = _signature([digest, state, info])
    return _Plan(
        request, state["model_identity"], preferred, report.study_papers, versions, index, info
    )


def _start(directory: Path, plan: _Plan) -> str:
    import httpx

    from researchos import service
    from researchos.config import load_settings
    from researchos.persistence.library import Library
    from researchos.persistence.run import RunStore, exclusive_run
    from researchos.tools.hybrid import profile

    settings = load_settings().model_copy(update={"enable_long_term_memory": False})
    settings.check_mode("live")
    request = plan.request
    redactor = service.redactor_for(settings)
    _check(
        service.model_identity(settings) == plan.identity
        and all(getattr(request, k) <= getattr(settings, key) for k, key in _LIMITS.items())
        and redactor.value(request.model_dump(mode="json")) == request.model_dump(mode="json")
    )
    with httpx.Client(follow_redirects=False, trust_env=False) as client:
        if request.topic_study:
            return service.run_online(
                request, settings, directory.parent, client, paper_source=plan.preferred
            ).run_id
        _check(not settings.researchos_data_dir.resolve().is_relative_to(directory.resolve()))
        ids = request.library_ids or tuple(p.library_id for p in plan.papers if p.library_id)
        library = Library(settings.researchos_data_dir)
        library.check_pdf_versions(plan.versions)
        corpus = service._clean_corpus(
            library.corpus(ids, preview=True, table_papers=ids), redactor
        )
        _check(
            corpus.pdf_index
            and corpus.pdf_index.versions == plan.versions
            and corpus.pdf_index_fingerprint() == plan.pdf_index
        )
        if not request.paper_study:
            return service.execute(
                request, directory.parent, corpus=corpus, settings=settings, client=client
            ).run_id
        # Reuse the service's fixed-corpus entry, bypassing acquisition entirely.
        fresh = service.reserve_run_directory(directory.parent)
        with exclusive_run(fresh), closing(RunStore(fresh / "run.sqlite3")) as store:
            service.initialize_study(fresh, store, request, settings)
            fixed = request.model_copy(update={"library_ids": ids})
            store.put_many(
                {
                    **service._pdf_index_state(corpus),
                    "request": fixed.model_dump(mode="json"),
                    "retriever": profile(fixed.retrieval),
                    "study_papers": [
                        p.model_copy(update={"status": "local"}).model_dump(mode="json")
                        for p in plan.papers
                    ],
                }
            )
            return service.drive(
                fresh,
                store,
                fixed,
                corpus=corpus,
                settings=settings,
                client=client,
                redactor=redactor,
            ).run_id


def add_arguments(parser: argparse.ArgumentParser) -> None:
    parser.allow_abbrev = False
    parser.add_argument("--run-dir", type=Path, required=True)
    parser.add_argument("--mode", choices=("live",), required=True)
    parser.add_argument("--user-id", default="local")
    parser.add_argument("--project-id", default="default")
    parser.add_argument("--verify", metavar="SHA256", help="重新核验预览指纹")
    parser.add_argument(
        "--accept-policy-change", action="store_true", help="允许使用预览中的新版主题检索策略"
    )
    parser.add_argument("--start", action="store_true", help="核验后启动新研究，可能产生费用")


def run_command(args: argparse.Namespace) -> Row:
    try:
        plan = _plan(args.run_dir, args.mode, args.user_id, args.project_id)
        if args.verify is not None:
            _check(args.verify == plan.preview["fingerprint"])
        if not args.start:
            return {**plan.preview, "action": "verified" if args.verify is not None else "preview"}
        _check(args.verify is not None)
        _check(
            args.accept_policy_change
            or plan.preview["previous_policy"] == plan.preview["update_policy"]
        )
    except Exception:
        raise ValueError("更新计划核对失败。请检查原始归档、身份、范围和预览指纹。") from None
    try:
        new_run = _start(args.run_dir, plan)
        return {"action": "started", "run_id": new_run, "fingerprint": plan.preview["fingerprint"]}
    except Exception:
        raise ValueError(
            "更新未正常完成。请核对模型、预算、论文版本及新任务记录，勿盲目重试。"
        ) from None


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    add_arguments(parser)
    args = parser.parse_args(argv)
    try:
        print(json.dumps(run_command(args), indent=2))
    except ValueError as exc:
        parser.error(str(exc))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
