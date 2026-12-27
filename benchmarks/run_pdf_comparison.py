"""One pinned public multi-PDF question through the production workflow. No labels or judge."""

import argparse
import json
import sys
from collections.abc import Sequence
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Literal, get_args
from urllib.parse import urlsplit

import httpx
from pydantic import Field, ValidationError, model_validator

from researchos.config import Settings, load_settings
from researchos.contracts import Contract, Report, Request, Retriever
from researchos.evaluation.artifacts import output_directory
from researchos.evaluation.batch import digest_json, save_plan
from researchos.evaluation.launch import check_retry, claim_launch
from researchos.persistence.library import Library
from researchos.persistence.redact import Redactor
from researchos.providers.chat import TEMPERATURE
from researchos.providers.library import COMPARISON_PROMPT_VERSION
from researchos.service import execute, redactor_for
from researchos.storage import write_json
from researchos.tools import embedding, reranker
from researchos.tools.hybrid import profile
from researchos.tools.inference import NEURAL, inference_fields
from researchos.tools.local import Fixture
from researchos.tools.pdf_index import (
    CONTEXT_POLICY,
    EXTRACTION_VERSION,
    OVERLAP,
    WINDOW,
    pdf_context_limit,
)

PLAN_SCHEMA = "pdf-comparison-plan-v2"


class Paper(Contract):
    arxiv: str = Field(pattern=r"^\d{4}\.\d{4,5}(?:v\d+)?$")
    title: str = Field(min_length=1, max_length=500)
    sha256: str = Field(pattern=r"^[a-f0-9]{64}$")


class Case(Contract):
    id: str = Field(pattern=r"^[a-z0-9-]{1,50}$")
    purpose: Literal["regression", "holdout"] = "holdout"
    question: str = Field(min_length=1, max_length=4000)
    papers: tuple[Paper, ...] = Field(min_length=2, max_length=3)

    def fingerprint(self) -> str:
        payload = json.dumps(self.model_dump(mode="json"), sort_keys=True, separators=(",", ":"))
        return sha256(payload.encode()).hexdigest()

    @model_validator(mode="after")
    def distinct(self) -> "Case":
        if len({p.sha256 for p in self.papers}) != len(self.papers) or len(
            {p.arxiv.split("v")[0] for p in self.papers}
        ) != len(self.papers):
            raise ValueError("需要不同的论文和 PDF")
        return self


class AnnotationReceipt(Contract):
    """Only the metadata from check_pdf_annotations, never the human-written answers."""

    scope: Literal["anchors_only"]
    case_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    annotations_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    extraction_version: int
    papers: int = Field(ge=2, le=3)
    facts: int = Field(ge=2)
    conditions: int = Field(ge=1)
    anchors: int = Field(ge=4)
    unique_excerpts: int = Field(ge=1)

    def matches(self, case: Case) -> bool:
        return (
            self.case_sha256 == case.fingerprint()
            and self.extraction_version == EXTRACTION_VERSION
            and self.papers == len(case.papers)
            and self.facts >= self.papers
            and self.anchors >= self.facts + self.conditions * self.papers
        )


def structure(report: Report | None) -> dict[str, object]:
    table = report.comparison if report else None
    counts = [len(paper.cells) for paper in table.papers] if table else []
    facts = (
        [
            sum(claim.kind == "fact" for field in paper.cells for claim in paper.claims_for(field))
            for paper in table.papers
        ]
        if table
        else []
    )
    return {
        "status": report.status if report else "incomplete",
        "stop_reason": report.stop_reason if report else None,
        "comparison": table is not None,
        "grounded_cells_per_paper": counts,
        "grounded_facts_per_paper": facts,
        "has_conditions": bool(table and table.conditions),
        "structure_complete": bool(
            report and report.status == "completed" and facts and all(facts)
        ),
    }


def verify_plan(path: Path, expected: dict[str, object]) -> None:
    """Compare every field, including its JSON type. Never use saved values as inputs."""

    def unique_keys(items: list[tuple[str, object]]) -> dict[str, object]:
        data = dict(items)
        if len(data) != len(items):
            raise ValueError("重复的预算字段")
        return data

    try:
        saved = json.loads(path.read_bytes(), object_pairs_hook=unique_keys)
        if digest_json(saved) == digest_json(expected):
            return
    except (OSError, ValueError, RecursionError):
        pass
    raise ValueError("预算计划无法读取或与本次输入不一致，请重新预览并确认")


def launch_digest(launch: dict[str, object], request_sha256: str) -> str:
    """Bind a claim to this attempt's random library IDs, outside the portable plan."""
    return digest_json({"launch": launch, "request_sha256": request_sha256})


def plan_inputs(
    case: Case,
    request: Request,
    documents: Sequence[Fixture],
    scrub: Redactor,
    model: str,
    receipt: dict[str, object] | None,
) -> dict[str, object]:
    """Reproducible at review time without temporary library IDs or an API key."""
    changed = 0
    pages = []
    for doc in documents:
        assert doc.pdf
        text = scrub.text(doc.text)
        changed += text != doc.text
        pages.append(
            digest_json([doc.pdf.sha256, doc.pdf.page, doc.pdf.total, scrub.text(doc.title), text])
        )
    return {
        "plan_schema": PLAN_SCHEMA,
        "case_sha256": case.fingerprint(),
        "pages_sha256": digest_json(pages),
        "controls_sha256": digest_json(
            scrub.value(request.model_dump(mode="json", exclude={"library_ids"}))
        ),
        "extraction_version": EXTRACTION_VERSION,
        "requires_annotations": case.purpose == "holdout",
        "annotations_sha256": receipt["annotations_sha256"] if receipt else None,
        "receipt_sha256": digest_json(receipt) if receipt else None,
        "pages_changed_by_redaction": changed,
        "model_sha256": sha256(model.encode()).hexdigest(),
        "max_model_requests": request.max_model_calls,
        "max_rounds": request.max_rounds,
        "max_local_searches": request.max_tools,
        "max_estimated_tokens": request.max_estimated_tokens,
        "max_active_seconds": request.max_active_seconds,
        "max_concurrency": request.max_concurrency,
        "max_external_retrieval_requests": 0,
        "max_judge_requests": 0,
        "retrieval": request.retrieval,
        "estimated_cost": None,
    }


def run_case(
    case: Case,
    paths: list[Path],
    settings: Settings,
    out_dir: Path,
    *,
    paid: bool,
    receipt: AnnotationReceipt | None = None,
    retrieval: Retriever = "baseline",
    plan: Path | None = None,
    write_plan: Path | None = None,
    retry_after: str | None = None,
) -> dict[str, object]:
    if retry_after is not None and plan is None:
        raise ValueError("--retry-after 必须与 --plan 一起使用")
    if write_plan and (paid or plan):
        raise ValueError("--write-plan 只能与 --dry-run 一起使用，不能同时指定 --plan")
    if receipt and not receipt.matches(case):
        raise ValueError("人工标注校验记录与当前题目、论文版本或提取版本不一致")
    if case.purpose == "holdout" and paid and not receipt:
        raise ValueError("请先完成人工标注并用 --receipt 提供校验摘要")
    if case.purpose == "holdout" and paid and not plan:
        raise ValueError("请先用 --dry-run --write-plan 保存预算，再用 --plan 核对")
    if len(paths) != len(case.papers):
        raise ValueError("请按题目顺序提供每篇论文的原版 PDF")
    scrub = redactor_for(settings)
    if plan or write_plan:
        settings.check_model_endpoint()
        if (
            not settings.llm_model.strip()
            or settings.llm_model.strip() != settings.llm_model
            or settings.llm_base_url.strip() != settings.llm_base_url
            or scrub.text(settings.llm_model) != settings.llm_model
        ):
            raise ValueError("请检查 LLM_MODEL 和 LLM_BASE_URL 中的敏感内容或首尾空格")
    if paid:
        settings.check_mode("live")
    with TemporaryDirectory() as temp:
        store = Library(Path(temp))
        papers = []
        for paper, path in zip(case.papers, paths, strict=True):
            raw = path.read_bytes()
            if sha256(raw).hexdigest() != paper.sha256:
                raise ValueError(f"原件摘要与题目不符：{paper.arxiv}")
            papers.append(store.put_pdf(raw, title=paper.title))
        ids = tuple(item.id for item in papers)
        corpus = store.corpus(ids)
        request = Request(
            mode="live",
            retrieval=retrieval,
            library_ids=ids,
            question=case.question,
            max_tools=min(4, settings.max_tool_calls),
            max_model_calls=min(6, settings.max_model_calls),
            max_rounds=1,
            max_estimated_tokens=min(120_000, settings.max_estimated_tokens),
            max_active_seconds=settings.max_active_seconds,
            max_concurrency=settings.max_concurrency,
        )
        inference = inference_fields(request.retrieval)
        preview: dict[str, object] = {
            **plan_inputs(
                case,
                request,
                corpus.documents,
                scrub,
                settings.llm_model,
                receipt.model_dump(mode="json") if receipt else None,
            ),
            "prompt_version": COMPARISON_PROMPT_VERSION,
            "temperature": TEMPERATURE,
            "context_policy": CONTEXT_POLICY,
            "context_limit": pdf_context_limit(len(papers)),
            "window": WINDOW,
            "overlap": OVERLAP,
            "endpoint_sha256": sha256(settings.llm_base_url.rstrip("/").encode()).hexdigest(),
            "retriever": profile(request.retrieval),
            **inference,
        }
        digest = digest_json(preview)
        preview["plan_sha256"] = digest
        if plan:
            verify_plan(plan, preview)
            if retry_after is not None:
                check_retry(plan, digest, retry_after)
        # The audit uses the original physical page offsets. Even an unselected page
        # changes the corpus fingerprint. Never weaken redaction to match a receipt.
        if (
            preview["pages_changed_by_redaction"]
            or scrub.text(request.question) != case.question
            or any(scrub.text(p.title) != p.title for p in case.papers)
        ):
            warning = "问题、标题或正文脱敏后无法按原件核验，请重新核对公开输入。"
            if paid:
                raise ValueError(warning)
            print(warning, file=sys.stderr)
        if write_plan:
            try:
                save_plan(write_plan, preview)
            except FileExistsError:
                raise ValueError("预算计划已存在，拒绝覆盖") from None
        if not paid and (write_plan or plan):
            return preview
        budget = {
            **preview,
            "plan_verified": plan is not None,
            "case": scrub.value(case.model_dump(mode="json")),
            "model": settings.llm_model,
            "host": urlsplit(settings.llm_base_url).hostname,
            "data_sent": "公开问题、论文标题、选中的 PDF 片段及研究和核验上下文",
        }
        if not paid:
            return {"dry_run": True, **budget}
        budget["request_sha256"] = request_digest = sha256(
            request.model_dump_json().encode()
        ).hexdigest()
        launch_id = None
        if plan:
            # Finish local setup before consuming the launch. A later interruption
            # cannot prove that the provider did not bill the request.
            if retrieval in NEURAL:
                embedding.local_encoder(settings.embedding_model_dir)
                if retrieval == "rerank":
                    reranker.local_reranker(settings.reranker_model_dir)
            out_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
            launch_id = claim_launch(plan, digest, retry_after=retry_after)
        out = output_directory(out_dir, case.id)
        if launch_id:
            launch: dict[str, object] = {
                "plan_sha256": digest,
                "launch_id": launch_id,
                "retry_after": retry_after,
            }
            budget["launch_sha256"] = launch_digest(launch, request_digest)
            write_json(out / "launch.json", launch)
        write_json(out / "budget.json", budget)
        with httpx.Client(follow_redirects=False, trust_env=False) as client:
            run = execute(
                request,
                out,
                settings=settings,
                client=client,
                corpus=corpus,
                expected_inference=inference.get("inference"),
                pdf_budget_sha256=sha256((out / "budget.json").read_bytes()).hexdigest(),
            )
        report = run.report
        return {
            "output": str(run.directory),
            **({"launch_id": launch_id} if launch_id else {}),
            **structure(report),
            "usage": json.loads((run.directory / "usage.json").read_bytes()),
        }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--case", type=Path, required=True)
    parser.add_argument("--pdf", type=Path, action="append", required=True)
    parser.add_argument("--receipt", type=Path, help="人工标注检查输出的 JSON 摘要")
    parser.add_argument("--retrieval", choices=get_args(Retriever.__value__), default="baseline")
    parser.add_argument("--out-dir", type=Path, default=Path("runs/pdf"))
    plans = parser.add_mutually_exclusive_group()
    plans.add_argument("--write-plan", type=Path, help="仅预览时新建脱敏预算计划，不覆盖已有文件")
    plans.add_argument("--plan", type=Path, help="核验已保存的计划，不能替代标注或付费许可")
    parser.add_argument("--retry-after", help="核对上次用量并重新确认预算后，指定最新启动号")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--dry-run", action="store_true")
    mode.add_argument("--allow-paid", action="store_true")
    args = parser.parse_args(argv)
    if args.write_plan and not args.dry_run:
        parser.error("--write-plan 必须与 --dry-run 一起使用")
    if args.retry_after is not None and not args.plan:
        parser.error("--retry-after 必须与 --plan 一起使用")
    try:
        case = Case.model_validate_json(args.case.read_bytes())
        receipt = (
            AnnotationReceipt.model_validate_json(args.receipt.read_bytes())
            if args.receipt
            else None
        )
        result = run_case(
            case,
            args.pdf,
            load_settings(),
            args.out_dir,
            paid=args.allow_paid,
            receipt=receipt,
            retrieval=args.retrieval,
            plan=args.plan,
            write_plan=args.write_plan,
            retry_after=args.retry_after,
        )
    except ValidationError:
        parser.error("题目或核验摘要格式错误，请勿传入原始评审笔记")
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return int(not args.dry_run and not result["structure_complete"])


if __name__ == "__main__":
    raise SystemExit(main())
