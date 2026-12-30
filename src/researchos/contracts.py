from collections.abc import Iterator, Mapping
from datetime import date, datetime
from graphlib import CycleError, TopologicalSorter
from typing import Annotated, Literal, Self

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    HttpUrl,
    PlainSerializer,
    field_validator,
    model_validator,
)
from pydantic.json_schema import SkipJsonSchema

from researchos.config import (
    DEFAULT_ROUNDS,
    DEFAULT_TOKEN_BUDGET,
    MAX_ACTIVE_SECONDS,
    MAX_CONCURRENCY,
    MAX_MODEL_CALLS,
    MAX_TOOL_CALLS,
    ActiveSeconds,
    Concurrency,
    Mode,
    ModelBudget,
    RoundBudget,
    TokenBudget,
    ToolBudget,
)
from researchos.publication_dates import DateRange, validate_date_range

type SerializedURL = Annotated[HttpUrl, PlainSerializer(str, return_type=str)]

type PaperTool = Literal["search_openalex", "search_arxiv"]
type SearchIntent = Literal["explore", "original", "counterexample"]
type ResearchOutput = Literal["report", "literature"]
type PaperSort = Literal["relevance", "recent", "citations"]
type Strategy = Literal["B0", "B1", "F", "A1", "A2", "A3"]
type Retriever = Literal["baseline", "bm25", "embedding", "rrf", "rerank"]
type ToolName = Literal["search_local", "search_openalex", "search_arxiv"]
type LibraryID = Annotated[str, Field(pattern=r"^[0-9a-f]{32}$")]
type LibraryIDs = Annotated[tuple[LibraryID, ...], Field(min_length=1, max_length=3)]
type Dimension = Literal["method", "dataset", "metric", "budget", "result", "limitation"]
type ComparisonTag = Dimension | Literal["conditions"]
DIMENSION_LABELS: dict[Dimension, str] = {
    "method": "研究方法",
    "dataset": "数据集",
    "metric": "指标",
    "budget": "实验预算",
    "result": "主要结果",
    "limitation": "局限",
}


class Contract(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, str_strip_whitespace=True)


class PaperStudy(Contract):
    identifiers: tuple[Annotated[str, Field(min_length=1, max_length=512)], ...] = Field(
        min_length=1, max_length=3
    )
    sources: tuple[PaperTool, ...] = Field(("search_arxiv",), max_length=2)
    allow_download: bool = False
    adaptive: bool = Field(False, exclude_if=lambda value: not value)
    evidence_focus: bool = Field(False, strict=True, exclude_if=lambda value: not value)
    procedure_focus: bool = Field(False, strict=True, exclude_if=lambda value: not value)
    adaptive_revision: Literal[2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15, 16, 17] | None = (
        Field(None, exclude_if=lambda value: value is None)
    )
    max_context_tokens: int | None = Field(
        None, ge=12_000, le=64_000, exclude_if=lambda v: v is None
    )

    def adaptive_at_least(self, revision: int) -> bool:
        """Before revisions were recorded, adaptive runs used the initial policy."""
        return self.adaptive and (self.adaptive_revision or 1) >= revision

    @field_validator("identifiers")
    @classmethod
    def normalize_identifiers(cls, values: tuple[str, ...]) -> tuple[str, ...]:
        from researchos.tools.papers import study_identifier

        normalized: dict[str, str] = {}
        for value in values:
            identity, version = study_identifier(value)
            previous = normalized.get(identity, "")
            if previous and version and previous != version:
                raise ValueError("同一篇论文指定了不同版本，请选择一个版本")
            normalized[identity] = version or previous
        return tuple(identity + version for identity, version in normalized.items())

    @field_validator("sources")
    @classmethod
    def unique_sources(cls, value: tuple[PaperTool, ...]) -> tuple[PaperTool, ...]:
        return tuple(dict.fromkeys(value))


class StudyPaper(Contract):
    identifier: str
    status: Literal["local", "downloaded", "duplicate", "missing"]
    title: str | None = None
    library_id: LibraryID | None = None
    sha256: str | None = None
    version: str | None = None
    provider: PaperTool | None = None
    reason: str | None = None
    reason_code: str | None = Field(None, exclude_if=lambda value: value is None)


class Request(Contract):
    question: str = Field(min_length=1, max_length=4000)
    mode: Mode = "offline"
    max_tools: ToolBudget = MAX_TOOL_CALLS
    max_rounds: RoundBudget = DEFAULT_ROUNDS
    max_active_seconds: ActiveSeconds = MAX_ACTIVE_SECONDS
    max_concurrency: Concurrency = MAX_CONCURRENCY
    max_model_calls: ModelBudget = MAX_MODEL_CALLS
    max_estimated_tokens: TokenBudget = DEFAULT_TOKEN_BUDGET
    require_approval: bool = False
    user_id: str = Field("local", min_length=1, max_length=64, pattern=r"^[\w.-]+$")
    project_id: str = Field("default", min_length=1, max_length=64, pattern=r"^[\w.-]+$")
    remember: bool = False
    strategy: Strategy = "F"
    retrieval: Retriever = "baseline"
    output: ResearchOutput = "report"
    paper_sources: tuple[PaperTool, ...] | None = Field(None, min_length=1, max_length=2)
    publication_years: tuple[int, int] | None = None
    publication_dates: DateRange | None = None
    research_date: date | None = None
    paper_sort: PaperSort = "relevance"
    report_language: Literal["zh", "en"] = "zh"
    library_ids: LibraryIDs | None = None
    topic_study: bool = Field(False, strict=True, exclude_if=lambda value: not value)
    paper_study: PaperStudy | None = Field(None, exclude_if=lambda value: value is None)
    parent_run_id: str | None = Field(
        None, pattern=r"^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$", exclude_if=lambda v: v is None
    )

    @model_validator(mode="after")
    def live_model_floor(self) -> Self:
        if self.topic_study and (
            self.mode != "live"
            or self.output != "report"
            or self.strategy != "F"
            or self.paper_study
            or self.library_ids
            or self.parent_run_id
            or self.retrieval != "baseline"
        ):
            raise ValueError("主题研究仅支持 live 联网论文报告，不能混用指定论文或本机全文")
        if (
            self.topic_study
            and self.paper_sort == "citations"
            and self.paper_sources
            and "search_openalex" not in self.paper_sources
        ):
            raise ValueError("按引用次数排序的主题研究需要启用并选择 OpenAlex")
        if self.paper_study and (
            self.mode != "live"
            or self.output != "report"
            or self.strategy != "F"
            or self.paper_sources
            or self.publication_dates
            or self.publication_years
            or self.paper_sort != "relevance"
            or self.remember
            or self.parent_run_id
        ):
            raise ValueError("指定论文研究仅支持 live 全文报告")
        if self.parent_run_id and (not self.library_ids or len(self.library_ids) != 1):
            raise ValueError("定向补查只研究一篇原版 PDF")
        if self.library_ids and (
            self.mode != "live"
            or self.output != "report"
            or self.strategy != "F"
            or self.paper_sources
            or self.publication_dates
            or self.publication_years
            or self.paper_sort != "relevance"
            or self.remember
            or len(set(self.library_ids)) != len(self.library_ids)
        ):
            raise ValueError("全文研究只使用明确选中的不同论文与真实模型")
        if self.mode != "live" and self.strategy != "F":
            raise ValueError("策略对照只支持真实模型研究")
        if self.mode == "live" and self.max_model_calls < 4:
            raise ValueError("live 至少需要 4 次模型请求额度")
        if self.publication_years:
            PaperSearchArgs(query="validate", year_range=self.publication_years)
        if self.publication_dates:
            validate_date_range(self.publication_dates)
        if self.paper_sources and len(set(self.paper_sources)) != len(self.paper_sources):
            raise ValueError("论文来源不能重复")
        return self


class SearchArgs(Contract):
    terms: tuple[str, ...] = Field(min_length=1, max_length=12)
    match: Literal["all", "any"] = "all"
    limit: int = Field(5, ge=1, le=10)

    @property
    def signature(self) -> tuple[str, tuple[str, ...]]:
        return self.match, tuple(sorted({term.casefold() for term in self.terms}))


class Task(Contract):
    id: str = Field(min_length=1)
    objective: str
    depends_on: tuple[str, ...] = ()
    priority: int = Field(1, ge=1, le=5)
    acceptance: str
    allowed_tools: tuple[ToolName, ...] = ("search_local",)
    status: Literal["pending"] = "pending"
    query: SearchArgs
    library_ids: LibraryIDs | None = Field(None, exclude_if=lambda value: value is None)
    # Assigned by the topic policy. Keep existing planner prompts byte-compatible.
    search_intent: SkipJsonSchema[SearchIntent | None] = Field(None, exclude_if=lambda x: x is None)


class Plan(Contract):
    version: int = Field(ge=1)
    tasks: tuple[Task, ...] = Field(min_length=1, max_length=5)
    gap_id: str | None = None

    @model_validator(mode="after")
    def ordered_dag(self) -> Self:
        dependencies = {task.id: set(task.depends_on) for task in self.tasks}
        if len(dependencies) != len(self.tasks):
            raise ValueError("重复任务 ID")
        if any(needed - dependencies.keys() for needed in dependencies.values()):
            raise ValueError("未知任务依赖")
        try:
            TopologicalSorter(dependencies).prepare()
        except CycleError:
            raise ValueError("任务依赖成环") from None
        return self


class TaskResult(Contract):
    task_id: str
    status: Literal["completed", "empty", "skipped", "failed"]
    evidence_ids: tuple[str, ...] = ()
    # Metadata-only hits are discovery paths, never citable evidence.
    source_ids: tuple[str, ...] = Field((), exclude_if=lambda ids: not ids)
    reason: str | None = None
    relevance_ranks: tuple[int, ...] = Field(default=(), exclude_if=lambda ranks: not ranks)

    @model_validator(mode="after")
    def aligned_ranks(self) -> Self:
        ranks = self.relevance_ranks
        if ranks and (
            len(ranks) != len(self.evidence_ids) or len(set(ranks)) != len(ranks) or min(ranks) < 1
        ):
            raise ValueError("全文检索的原始名次必须与返回片段一一对应")
        return self


class PaperSearchArgs(Contract):
    query: str = Field(min_length=1, max_length=500)
    title_only: SkipJsonSchema[bool] = Field(False, strict=True, exclude_if=lambda v: not v)
    limit: int = Field(3, ge=1, le=5)
    year_range: tuple[int, int] | None = None
    date_range: DateRange | None = None
    sort: PaperSort = "relevance"

    @model_validator(mode="after")
    def ordered_years(self) -> Self:
        if self.date_range:
            validate_date_range(self.date_range)
        if self.year_range:
            first, last = self.year_range
            if not 1800 <= first <= last <= 2100:
                raise ValueError("年份区间需要从早到晚且位于 1800–2100")
        return self


class PaperAction(Contract):
    tool: PaperTool
    args: PaperSearchArgs


class Paper(Contract):
    title: str = Field(min_length=1, max_length=1000)
    authors: tuple[str, ...] = ()
    canonical_url: SerializedURL
    doi: str | None = None
    arxiv_id: str | None = None
    version: str | None = None
    published_at: datetime | None = None
    cited_by_count: int | None = Field(None, ge=0)
    abstract: str | None = Field(None, max_length=12000)
    provider: PaperTool


class ToolCall(Contract):
    call_id: str
    task_id: str
    tool: ToolName = "search_local"
    validated_args: SearchArgs | PaperSearchArgs
    attempt: Literal[1] = 1
    timeout: float = Field(gt=0)
    cache_key: str

    @model_validator(mode="after")
    def matching_arguments(self) -> Self:
        if (self.tool == "search_local") != isinstance(self.validated_args, SearchArgs):
            raise ValueError("检索参数与工具不匹配")
        return self


class Source(Contract):
    source_id: str
    title: str
    authors: tuple[str, ...] = ()
    canonical_url: SerializedURL | None
    library_id: LibraryID | None = None
    doi: str | None = None
    arxiv_id: str | None = None
    published_at: datetime | None = None
    cited_by_count: int | None = Field(None, ge=0)
    citation_count_retrieved_at: datetime | None = None
    retrieved_at: datetime
    content_hash: str
    source_type: Literal["fictitious", "paper"] = "fictitious"
    work_id: str | None = None
    providers: tuple[PaperTool, ...] = ()

    @model_validator(mode="after")
    def require_origin(self) -> Self:
        if self.canonical_url is None and self.library_id is None:
            raise ValueError("必须有论文地址或本机 PDF 标识")
        return self


class Snapshot(Contract):
    snapshot_id: str
    source_id: str
    content_hash: str
    text: str
    provider: PaperTool | None = None
    version: str | None = None
    # New online abstracts pin the observed edition independently of the merged work.
    origin_url: SerializedURL | None = Field(None, exclude_if=lambda value: value is None)


class Locator(Contract):
    start: int = Field(ge=0)
    end: int = Field(gt=0)
    page: int | None = Field(None, ge=1)
    section: str | None = None
    table_index: int | None = Field(None, ge=1, exclude_if=lambda value: value is None)

    @model_validator(mode="after")
    def nonempty_interval(self) -> Self:
        if self.end <= self.start:
            raise ValueError("证据区间必须满足 start < end")
        if self.table_index is not None and self.page is None:
            raise ValueError("表格证据必须有原 PDF 页码")
        return self


class Evidence(Contract):
    evidence_id: str
    source_id: str
    snapshot_id: str
    exact_span: str = Field(min_length=1)
    locator: Locator
    scope: Literal["abstract", "full_text", "snippet", "fixture"] = "fixture"
    task_id: str


class Gap(Contract):
    gap_id: str
    evidence_type: str
    description: str
    suggested_query: SearchArgs
    acceptance: str


class Review(Contract):
    task_id: str
    verdict: Literal["supported", "conflict", "insufficient"]
    support_ids: tuple[str, ...] = ()
    counter_ids: tuple[str, ...] = ()
    gap: Gap | None = None
    suggested_query: SearchArgs | None = None
    stop_recommendation: bool
    summary: str


class StudyAction(Contract):
    kind: Literal["write", "search", "reselect", "inspect_page"]
    reason: str = Field(min_length=1, max_length=320)
    library_ids: LibraryIDs | None = None
    evidence_ids: tuple[str, ...] = Field((), max_length=6)
    goal_evidence: dict[str, tuple[str, ...]] = Field(
        default_factory=dict, exclude_if=lambda x: not x
    )


class Claim(Contract):
    claim_id: str
    text: str = Field(min_length=1)
    kind: Literal["fact", "inference", "proposal", "limitation"]
    evidence_ids: tuple[str, ...] = ()

    @field_validator("evidence_ids")
    @classmethod
    def distinct_evidence(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        return tuple(dict.fromkeys(value))

    def supports_cell(self, field: ComparisonTag) -> bool:
        if field == "conditions":
            return self.kind == "inference"
        return self.kind == "fact" or (field == "limitation" and self.kind == "limitation")


class Section(Contract):
    title: str
    claims: tuple[Claim, ...]


class Reference(Contract):
    number: int
    evidence: Evidence
    source: Source


class ComparisonPaper(Contract):
    library_id: LibraryID
    title: str
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    cells: dict[Dimension, Claim]
    # Keep the first claim in the original field so pre-0.5.1 reports remain readable.
    additional_claims: dict[Dimension, tuple[Claim, ...]] = Field(
        default_factory=dict, exclude_if=lambda groups: not groups
    )

    @model_validator(mode="after")
    def anchored_groups(self) -> Self:
        if not self.additional_claims.keys() <= self.cells.keys() or not all(
            self.additional_claims.values()
        ):
            raise ValueError("同一维度的其他主张必须跟随首条主张")
        return self

    def claims_for(self, field: Dimension) -> tuple[Claim, ...]:
        first = self.cells.get(field)
        return (first, *self.additional_claims.get(field, ())) if first else ()


class ComparisonTable(Contract):
    papers: tuple[ComparisonPaper, ...] = Field(min_length=2, max_length=3)
    conditions: Claim | None = None

    @staticmethod
    def owners(refs: tuple[Reference, ...], versions: Mapping[str, str]) -> dict[str, str]:
        return {
            ref.evidence.evidence_id: key
            for ref in refs
            if (key := ref.source.library_id) is not None
            and versions.get(key) == ref.source.content_hash
            and ref.evidence.locator.page is not None
            and ref.evidence.scope == "full_text"
            and ref.evidence.source_id == ref.source.source_id
        }


class ReportDraft(Contract):
    summary_claims: tuple[Claim, ...] = ()
    sections: tuple[Section, ...] = ()
    limitations: tuple[Claim, ...] = ()
    # Only MultiPaperDraft exposes this mapping in the writer's JSON Schema.
    assignments: SkipJsonSchema[dict[str, ComparisonTag]] = Field(
        default_factory=dict, exclude_if=lambda tags: not tags
    )

    def iter_claims(self) -> Iterator[Claim]:
        yield from self.summary_claims
        for section in self.sections:
            yield from section.claims
        yield from self.limitations


StopReason = Literal[
    "evidence_sufficient",
    "model_budget",
    "token_budget",
    "review_failed",
    "writer_failed",
    "planner_unconfirmed",
    "researcher_unconfirmed",
    "critic_unconfirmed",
    "verify_unconfirmed",
    "no_new_strategy",
    "round_limit",
    "tool_budget",
    "time_budget",
    "insufficient_evidence",
    "cancelled",
    "approval_denied",
    "supplement_disabled",
    "incomplete_comparison",
    "unresolved_requirements",
]


UNCONFIRMED_BEFORE_WRITING = {
    "planner_unconfirmed": "规划请求未确认",
    "researcher_unconfirmed": "检索工具选择请求未确认",
    "critic_unconfirmed": "证据审查请求未确认",
}


class Report(ReportDraft):
    title: str
    question: str
    references: tuple[Reference, ...] = ()
    stop_reason: StopReason
    mode: Mode = "offline"
    status: Literal["completed", "partial", "insufficient_evidence"]
    dropped_claims: int = Field(0, ge=0)
    leads: tuple[Source, ...] = ()
    publication_dates: DateRange | None = None
    research_date: date | None = None
    library_titles: tuple[str, ...] = ()
    comparison: ComparisonTable | None = None
    study_papers: tuple[StudyPaper, ...] = Field((), exclude_if=lambda papers: not papers)

    @model_validator(mode="after")
    def grounded_cells(self) -> Self:
        table = self.comparison
        if table is None:
            return self
        versions = {p.library_id: p.sha256 for p in table.papers}
        if (
            self.mode != "live"
            or len(versions) != len(table.papers)
            or tuple(p.title for p in table.papers) != self.library_titles
        ):
            raise ValueError("对比表与所选 PDF 不一致")
        owners = table.owners(self.references, versions)
        titles = {p.library_id: p.title for p in table.papers}
        if len(owners) != len(self.references) or any(
            ref.number != i
            or ref.source.title != titles.get(ref.source.library_id or "")
            or ref.source.source_type != "paper"
            or ref.evidence.locator.end - ref.evidence.locator.start != len(ref.evidence.exact_span)
            for i, ref in enumerate(self.references, 1)
        ):
            raise ValueError("对比表的引用编号、论文或片段范围不一致")
        original = {c.claim_id: c for c in self.iter_claims()}
        assigned: set[str] = set()

        def check(claim: Claim, expected: set[str], field: ComparisonTag) -> None:
            if (
                original.get(claim.claim_id) != claim
                or claim.claim_id in assigned
                or not claim.supports_cell(field)
                or {owners.get(key) for key in claim.evidence_ids} != expected
            ):
                raise ValueError("对比项必须与原主张一致，并引用对应版本 PDF 的证据")
            assigned.add(claim.claim_id)

        for paper in table.papers:
            for dimension in paper.cells:
                for cell in paper.claims_for(dimension):
                    check(cell, {paper.library_id}, dimension)
        if table.conditions:
            check(table.conditions, set(versions), "conditions")
        return self


class Event(Contract):
    event_id: int
    run_id: str
    node: str
    task_id: str | None = None
    event_type: str
    timestamp: datetime
    duration_ms: float = Field(ge=0)
    usage: dict[str, int] = Field(default_factory=dict)
    public_summary: str
    details: dict[str, object] = Field(default_factory=dict)
