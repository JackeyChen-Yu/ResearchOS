from datetime import date, datetime
from typing import Annotated, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, HttpUrl, PlainSerializer, model_validator

from researchos.config import MAX_RESEARCH_ROUNDS, Mode
from researchos.publication_dates import DateRange, validate_date_range

type SerializedURL = Annotated[HttpUrl, PlainSerializer(str, return_type=str)]

type PaperTool = Literal["search_openalex", "search_arxiv"]
type ResearchOutput = Literal["report", "literature"]
type PaperSort = Literal["relevance", "recent", "citations"]
type Strategy = Literal["B0", "B1", "F", "A1", "A2", "A3"]
type ToolName = Literal["search_local", "search_openalex", "search_arxiv"]
type LibraryID = Annotated[str, Field(pattern=r"^[0-9a-f]{32}$")]
type LibraryIDs = Annotated[tuple[LibraryID, ...], Field(min_length=1, max_length=3)]


class Contract(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, str_strip_whitespace=True)


class Request(Contract):
    question: str = Field(min_length=1, max_length=4000)
    mode: Mode = "offline"
    max_tools: int = Field(18, ge=1, le=18)
    max_rounds: int = Field(3, ge=1, le=MAX_RESEARCH_ROUNDS)
    max_active_seconds: int = Field(180, gt=0, le=180)
    max_concurrency: int = Field(3, ge=1, le=3)
    max_model_calls: int = Field(24, ge=1, le=24)
    max_estimated_tokens: int = Field(500_000, ge=2000, le=2_000_000)
    require_approval: bool = False
    user_id: str = Field("local", min_length=1, max_length=64, pattern=r"^[\w.-]+$")
    project_id: str = Field("default", min_length=1, max_length=64, pattern=r"^[\w.-]+$")
    remember: bool = False
    strategy: Strategy = "F"
    output: ResearchOutput = "report"
    paper_sources: tuple[PaperTool, ...] | None = Field(None, min_length=1, max_length=2)
    publication_years: tuple[int, int] | None = None
    publication_dates: DateRange | None = None
    research_date: date | None = None
    paper_sort: PaperSort = "relevance"
    report_language: Literal["zh", "en"] = "zh"
    library_ids: LibraryIDs | None = None

    @model_validator(mode="after")
    def live_model_floor(self) -> Self:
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
        while dependencies:
            ready = {key for key, needed in dependencies.items() if not needed}
            if not ready:
                raise ValueError("任务依赖成环")
            dependencies = {
                key: needed - ready for key, needed in dependencies.items() if key not in ready
            }
        return self


class TaskResult(Contract):
    task_id: str
    status: Literal["completed", "empty", "skipped", "failed"]
    evidence_ids: tuple[str, ...] = ()
    reason: str | None = None


class PaperSearchArgs(Contract):
    query: str = Field(min_length=1, max_length=500)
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


class Locator(Contract):
    start: int = Field(ge=0)
    end: int = Field(gt=0)
    page: int | None = Field(None, ge=1)
    section: str | None = None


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


class Claim(Contract):
    claim_id: str
    text: str = Field(min_length=1)
    kind: Literal["fact", "inference", "proposal", "limitation"]
    evidence_ids: tuple[str, ...] = ()


class Section(Contract):
    title: str
    claims: tuple[Claim, ...]


class Reference(Contract):
    number: int
    evidence: Evidence
    source: Source


class ReportDraft(Contract):
    summary_claims: tuple[Claim, ...] = ()
    sections: tuple[Section, ...] = ()
    limitations: tuple[Claim, ...] = ()


StopReason = Literal[
    "evidence_sufficient",
    "model_budget",
    "token_budget",
    "review_failed",
    "writer_failed",
    "no_new_strategy",
    "round_limit",
    "tool_budget",
    "time_budget",
    "insufficient_evidence",
    "cancelled",
    "approval_denied",
    "supplement_disabled",
    "incomplete_comparison",
]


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
