from collections.abc import Mapping, Sequence
from typing import Literal, Self

from pydantic import Field, PrivateAttr, field_validator, model_validator

from researchos.contracts import (
    DIMENSION_LABELS,
    Claim,
    Contract,
    Dimension,
    Evidence,
    PaperAction,
    PaperSearchArgs,
    PaperTool,
    Plan,
    ReportDraft,
    Request,
    Review,
    SearchArgs,
    Section,
    Source,
    Task,
)
from researchos.evidence.display_labels import display_title
from researchos.evidence.paired_metrics import attach_metric_rows
from researchos.evidence.report import claims
from researchos.evidence.row_context import RowContext
from researchos.providers.chat import ChatClient, ModelError, Role
from researchos.providers.study_conditions import CHECK_CONDITIONS, CONDITIONS, numeric_guidance
from researchos.providers.verification_context import INDEXED_REVIEW, indexed_context

PROMPT_VERSION = "phase7-roles-v1"
PAPER_TOOLS: tuple[PaperTool, ...] = ("search_openalex", "search_arxiv")
TABLE_EVIDENCE_GUIDANCE = (
    "表格证据源自 PDF 原生文字行或版面重建。逐项核对行、列、表头、单位和实验配置。"
    "行列关系不明确、合并单元格含义不明，或两种提取结果冲突时，保留为待核对，勿推断数值归属。"
)


class PaperTask(Task):
    allowed_tools: tuple[PaperTool, ...] = Field(PAPER_TOOLS, min_length=1)

    @model_validator(mode="before")
    @classmethod
    def accept_display_title(cls, value: object) -> object:
        # Some providers attach a display-only title to an otherwise schema-valid task.
        if isinstance(value, dict) and isinstance(value.get("title"), str):
            return {key: item for key, item in value.items() if key != "title"}
        return value


class LivePlan(Plan):
    tasks: tuple[PaperTask, ...] = Field(min_length=1, max_length=5)


class Verdict(Contract):
    claim_id: str
    verdict: Literal["supported", "partial", "contradicted", "insufficient"]
    reason: str = Field(min_length=1, max_length=300)


class SemanticReview(Contract):
    items: tuple[Verdict, ...]
    # Only the local adapter can mark unsubmitted claims. Never trust model-provided IDs.
    _not_sent: dict[str, str] = PrivateAttr(default_factory=dict)
    _labels: dict[str, Dimension] = PrivateAttr(default_factory=dict)


class DimensionReview(SemanticReview):
    """An optional classification cannot turn into a new fact or replace a verified tag."""

    dimensions: dict[str, Dimension] = Field(default_factory=dict)

    @field_validator("dimensions", mode="before")
    @classmethod
    def valid_dimensions(cls, raw: object) -> object:
        if not isinstance(raw, dict):
            return {}
        return {
            k: v
            for k, v in raw.items()
            if isinstance(k, str) and isinstance(v, str) and v in DIMENSION_LABELS
        }

    def as_review(self, requested: set[str]) -> SemanticReview:
        result = SemanticReview(items=self.items)
        result._labels.update({k: v for k, v in self.dimensions.items() if k in requested})
        return result


class ResearchGoalCheck(Contract):
    goal_id: str
    status: Literal["covered", "open"]
    claim_ids: tuple[str, ...] = Field((), max_length=20)


class StudySemanticReview(SemanticReview):
    coverage: tuple[ResearchGoalCheck, ...] = Field((), max_length=6)


class QuestionCheck(Contract):
    status: Literal["covered", "open"]
    claim_ids: tuple[str, ...] = Field(max_length=20)


class QuestionReview(SemanticReview):
    """Make the original question a required field, separate from the planner's goals."""

    question: QuestionCheck
    coverage: tuple[ResearchGoalCheck, ...] = Field(max_length=5)

    def as_review(self) -> StudySemanticReview:
        root = ResearchGoalCheck(goal_id="question", **self.question.model_dump())
        return StudySemanticReview(items=self.items, coverage=(root, *self.coverage))


class PapersAdapter:
    """Explicit query and annotated excerpts for the papers-only mode."""

    def __init__(self, preferred: PaperTool = "search_arxiv") -> None:
        self.preferred = preferred

    def plan(self, question: str) -> tuple[Task, ...]:
        return (
            Task(
                id="paper-search",
                objective="检索与显式查询匹配的论文",
                acceptance="提供原始论文元数据和可定位摘要",
                allowed_tools=PAPER_TOOLS,
                query=SearchArgs(terms=(question[:500],), limit=3),
            ),
        )

    def choose(self, task: Task, dependencies: Sequence[Evidence]) -> PaperAction:
        return PaperAction(
            tool=self.preferred,
            args=PaperSearchArgs(
                query=" ".join(task.query.terms)[:500], limit=min(task.query.limit, 5)
            ),
        )

    def review(self, question: str, evidence: Sequence[Evidence]) -> Review:
        return Review(
            task_id="paper-search",
            verdict="supported" if evidence else "insufficient",
            support_ids=tuple(item.evidence_id for item in evidence),
            stop_recommendation=True,
            summary="仅整理论文元数据和可定位摘要。",
        )

    def write(
        self,
        question: str,
        evidence: Sequence[Evidence],
        review: Review,
        feedback: tuple[str, ...] = (),
    ) -> ReportDraft:
        excerpts = tuple(
            Claim(
                claim_id=f"abstract-{item.evidence_id}",
                text=f"摘要原文「{item.exact_span}」",
                evidence_ids=(item.evidence_id,),
                kind="fact",
            )
            for item in evidence
        )
        return ReportDraft(
            summary_claims=(
                Claim(
                    claim_id="paper-count",
                    text=f"收录 {len(excerpts)} 项有可定位摘要的独立论文。",
                    kind="limitation",
                ),
            ),
            sections=(Section(title="论文摘要摘录", claims=excerpts),) if excerpts else (),
            limitations=(
                Claim(
                    claim_id="papers-scope",
                    text="此模式提供论文材料清单和摘要摘录。",
                    kind="limitation",
                ),
            ),
        )


class AgentDecision(Contract):
    query: SearchArgs | None = None
    draft: ReportDraft | None = None
    evidence_sufficient: bool = False

    @model_validator(mode="after")
    def choose_one(self) -> Self:
        if (self.query is None) == (self.draft is None):
            raise ValueError("单智能体必须选择查询或提交报告")
        return self


class LiveAdapter:
    """Bounded policy calls for the live graph. Execution remains in the graph."""

    def __init__(
        self,
        chat: ChatClient,
        sources: Mapping[str, Source],
        hints: tuple[str, ...] = (),
        *,
        frozen: bool = False,
        request: Request | None = None,
    ) -> None:
        self.chat = chat
        self.sources = sources
        self.hints = hints
        self.frozen = frozen
        self.request = request
        self.row_context: RowContext | None = None

    def research_scope(self) -> dict[str, object]:
        request = self.request
        if not request or self.frozen:
            return {}
        return {
            "资料来源": request.paper_sources,
            "研究基准日": request.research_date.isoformat() if request.research_date else None,
            "发表日期区间": [item.isoformat() for item in request.publication_dates]
            if request.publication_dates
            else None,
            "发表年份区间": request.publication_years,
            "候选排序": request.paper_sort,
            "交付物": "文献清单，列出篇名、年份和入选理由"
            if request.output == "literature"
            else "研究报告",
        }

    def plan(self, question: str) -> tuple[Task, ...]:
        cap = 5
        if self.request:
            req = self.request
            protect = (
                2 if req.max_rounds > 1 and req.max_model_calls >= 7 and req.max_tools > 1 else 0
            )
            cap = min(
                5, req.max_tools - int(protect > 0), max(1, req.max_model_calls - 4 - protect)
            )
        plan = self.chat.structured(
            "planner",
            f"拆出 1–{cap} 个研究任务，version 为 1，给出合理的依赖，使用互不重复的英文论文检索词。"
            "任务 ID 简短，status 为 pending，allowed_tools 只可用 search_openalex、search_arxiv。"
            "对于方法比较，优先分别查原论文，再检查实验是否可比。历史检索提示只用于改进查询，本次事实需重新核实。",
            {
                "question": question,
                "optional_search_hints": self.hints,
                **self.research_scope(),
                **(
                    {"retrieval": "同篇论文，每次最多 5 段。优先用原文术语。"}
                    if self.frozen
                    else {}
                ),
            },
            LivePlan,
        )
        allowed = self.request.paper_sources if self.request else None
        if allowed is None:
            return plan.tasks
        return tuple(
            task.model_copy(
                update={
                    "allowed_tools": tuple(tool for tool in allowed if tool in task.allowed_tools)
                    or allowed
                }
            )
            for task in plan.tasks
        )

    def choose(self, task: Task, dependencies: Sequence[Evidence]) -> PaperAction:
        tools = tuple(tool for tool in task.allowed_tools if tool in PAPER_TOOLS)
        if not tools:
            raise ModelError("no_allowed_tools")
        action = self.chat.action(
            {
                "task": task.model_dump(mode="json"),
                "dependency_evidence": evidence_payload(dependencies, self.sources),
                **self.research_scope(),
                **(
                    {"retrieval": "检索本篇论文的正文段落。使用简短的英文关键词，每次最多 5 段。"}
                    if self.frozen
                    else {}
                ),
            },
            tools,
            task.id,
        )
        request = self.request
        if not request or self.frozen:
            return action
        return action.model_copy(
            update={
                "args": action.args.model_copy(
                    update={
                        "year_range": request.publication_years or action.args.year_range,
                        "date_range": request.publication_dates
                        or (None if request.publication_years else action.args.date_range),
                        "sort": request.paper_sort
                        if request.paper_sort != "relevance"
                        else action.args.sort,
                    }
                )
            }
        )

    def review(self, question: str, evidence: Sequence[Evidence]) -> Review:
        review = self.chat.structured(
            "critic",
            (
                "只回答当前这篇论文的问题。缺少被问及的具体名称、条件或枚举项时，用新的正文关键词补检，"
                "填写 gap.suggested_query，stop_recommendation 设为 false。"
                if self.frozen
                else ""
            )
            + "审查证据是否覆盖问题，判断冲突和实验条件。只使用已提供 evidence_id。"
            "冲突时分别填写 support_ids 和 counter_ids。"
            "若同模型、数据集、环境或预算缺直接证据，生成具体 gap、查询和完成条件；"
            "从摘要不得推断全文结果、统计显著性或普遍优势。task_id 用 comparison。"
            "对近期热门论文，只能用实际年份和有来源的引用次数。不同来源的缺失指标保留为未知，"
            "若提供研究基准日和发表日期区间，使用这些日期；匹配的部分候选足以形成注明范围的文献清单。"
            "没有覆盖同类候选时给出按选定指标的有代表性候选，避免要求检索无法获得的社媒或下载数据。",
            {
                "question": question,
                "evidence": evidence_payload(evidence, self.sources),
                **self.research_scope(),
            },
            Review,
        )
        return self.checked_abstract_review(review, evidence)

    @staticmethod
    def checked_abstract_review(review: Review, evidence: Sequence[Evidence]) -> Review:
        valid = {item.evidence_id for item in evidence}
        support = tuple(dict.fromkeys(key for key in review.support_ids if key in valid))
        counter = tuple(dict.fromkeys(key for key in review.counter_ids if key in valid))
        verdict = review.verdict
        if (verdict == "supported" and not support) or (
            verdict == "conflict" and (not support or not counter)
        ):
            verdict = "insufficient"
        return review.model_copy(
            update={
                "verdict": verdict,
                "support_ids": support,
                "counter_ids": counter,
            }
        )

    def write(
        self,
        question: str,
        evidence: Sequence[Evidence],
        review: Review,
        feedback: tuple[str, ...] = (),
    ) -> ReportDraft:
        return self.chat.structured(
            "writer",
            (
                "用英文写作。"
                if self.request and self.request.report_language == "en"
                else "用中文写作。"
            )
            + "每条事实和推论绑定证据 ID，证据不足时在局限中说明。"
            "冲突需呈现两方证据及条件。原文引语和转述分开。"
            "文献清单按相关性列出可定位的标题和年份，注明预印本或论文摘要的范围。"
            "有明确发表日期区间时，只在该范围内总结论文创新，注明候选覆盖局限。"
            "若使用 OpenAlex 引用次数，注明来源与检索范围，缺失值保持未知，避免宣称全网热度排名。"
            "只使用输入里的 evidence_id，不输出 URL，实验设计只作为 proposal。"
            "全文至多八条主张，每条不超过一百二十字，避免摘要与正文重复。"
            "若收到校验反馈，重新提交完整草稿并移除或修正相应主张。",
            {
                "question": question,
                "evidence": evidence_payload(evidence, self.sources),
                "review": review.model_dump(mode="json"),
                "validation_feedback": feedback,
                **self.research_scope(),
            },
            ReportDraft,
            repair=False,
        )

    def agent_step(
        self,
        question: str,
        evidence: Sequence[Evidence],
        queries: Sequence[SearchArgs],
        can_search: bool,
        feedback: tuple[str, ...],
    ) -> AgentDecision:
        return self.chat.structured(
            "agent",
            "你是同一个研究智能体。每次选择一个新的论文段落检索 query 或提交 draft。"
            "每次最多 5 段。使用英文关键词，any 匹配任意词，all 要求所有词。"
            "禁止检索时必须提交 draft。只有证据足以回答问题时设置 evidence_sufficient 为 true。"
            "根据检索快照保留原文、冲突和适用条件。"
            + (
                "写英文报告，"
                if self.request and self.request.report_language == "en"
                else "写中文报告，"
            )
            + "每项事实和推论引用已提供 evidence_id。"
            "报告最多八条主张，每条不超过一百二十字，优先简洁回答原问题，避免重复摘录。"
            "若收到校验反馈，使用相同证据修复报告。",
            {
                "question": question,
                "evidence": evidence_payload(evidence, self.sources),
                "previous_queries": [query.model_dump(mode="json") for query in queries],
                "search_allowed": can_search,
                "feedback": feedback,
            },
            AgentDecision,
            repair=False,
        )

    def enrich_tables[T: Contract](
        self, role: Role, instruction: str, context: dict[str, object], schema: type[T]
    ) -> None:
        """Only use spare context. Never displace a citation to fit a derived row."""
        if not (
            self.request
            and self.request.paper_study
            and self.request.paper_study.adaptive_at_least(10)
        ):
            return
        rows = context["cited_evidence" if role == "verify" else "evidence"]
        assert isinstance(rows, list)
        for row in rows:
            attach_metric_rows([row], self.request.question)
            if "paired_metrics" in row and not self.chat.fits(role, instruction, context, schema):
                del row["paired_metrics"]

    def verification_papers(self) -> Mapping[str, str]:
        """A PDF adapter can supply the same ordered title map used by its writer."""
        return {}

    def verify(
        self,
        draft: ReportDraft,
        evidence: Sequence[Evidence],
        already_invalid: set[str],
        *,
        goals: dict[str, str] | None = None,
        verified_prior: tuple[Claim, ...] = (),
    ) -> SemanticReview:
        items = [
            item.model_dump(mode="json")
            for item in claims(draft)
            if item.claim_id not in already_invalid
        ]
        if not items:
            return SemanticReview(items=())
        check_fields = ""
        if draft.assignments and self.request and len(self.request.library_ids or ()) > 1:
            for row in items:
                if field := draft.assignments.get(row["claim_id"]):
                    row["dimension"] = field
            check_fields = (
                "核实标注的维度与原文一致。conditions 必须说明实验条件和可比性，"
                "不能跨不同数据集、指标或预算直接断言优劣。"
            )
        # The compact path must not send passages exclusive to a rejected claim.
        ids = {key for row in items for key in row["evidence_ids"]}
        instruction = (
            "独立逐条核验主张和各自绑定的证据。每个 claim_id 返回一次。"
            "支持用 supported，部分支持用 partial，与证据相反用 contradicted，"
            "无法判断用 insufficient。摘要不能证明未披露的实验条件。"
            "对明确的待验证提议和如实说明的研究局限可给 supported。"
            "kind 为 proposal 或 limitation 的句子若包含事实，仍须核实事实。给出简短可公开理由。"
            + check_fields
        )
        schema: type[SemanticReview] = StudySemanticReview if goals else SemanticReview
        unlabeled: set[str] = set()
        if self.request and self.request.paper_study and not self.request.paper_study.adaptive:
            instruction += (
                "逐项检查范围和逻辑。节选中未见不能推断整篇未提及；"
                "不能把相关当成因果，不能由不充分推出必要。"
                "复合句的部分细节缺依据时须标 partial 或 insufficient。"
                "只返回本次提交的每个 claim_id，理由简短。"
            )
            if self.request.paper_study.procedure_focus:
                instruction += CONDITIONS + CHECK_CONDITIONS
                instruction += numeric_guidance(self.request.question, "verify")
                if not goals and len(self.request.library_ids or ()) > 1:
                    unlabeled = {
                        item["claim_id"]
                        for item in items
                        if item["kind"] == "fact" and not item.get("dimension")
                    }
                    if unlabeled:
                        schema = DimensionReview
                        instruction += (
                            "仅给没有 dimension、核验为 supported 且仅引用一篇的 fact 补分类。"
                            "在 dimensions 中用 claim_id 映射到 method、dataset、metric、"
                            "budget、result 或 limitation。不确定则省略，不能改写主张。"
                        )
        constraints: dict[str, object] = {"research_goals": goals} if goals else {}
        checks: dict[str, str] = {}
        focused = bool(
            self.request
            and self.request.paper_study
            and self.request.paper_study.adaptive_at_least(11)
            and len(self.request.library_ids or ()) > 1
        )
        if focused and goals and "question" in goals:
            schema = QuestionReview
            constraints = {
                "original_question": goals["question"],
                "research_goals": {k: v for k, v in goals.items() if k != "question"},
            }
            instruction += (
                "先核验每个 claim 的每个细节。有一处不受证据支持就不能给 supported。"
                "单独返回 question 对 original_question 的判断。"
                "coverage 仅列 research_goals 中的子问题，不要重复 question。"
                "只有事实和推论直接覆盖所有必答条件时才标 covered，列出对应 claim_ids。"
                "缺数字、仅承认缺口或比较条件不符时标 open。"
                "两篇都报告的差异与只有一篇报告的细节必须区分。"
            )
        elif goals:
            instruction += (
                "再逐项返回 coverage，覆盖原问题 question 和计划中的每个子问题。"
                "只有通过核验的事实或推论直接回答全部必答条件时才标 covered，并标注 claim_ids。"
                "承认材料缺口、只有部分数值或缺少相同实验配置时标 open。相关性不能代替覆盖。"
            )
        if verified_prior:
            constraints["verified_prior"] = [
                {"claim_id": item.claim_id, "text": item.text[:300]} for item in verified_prior
            ]
            instruction += (
                "items 只核验本次 claims。只有新增已核验主张补足了缺失条件，"
                "才能结合 verified_prior 标记该子问题 covered。"
                "有冲突时给新增主张标 contradicted 或 insufficient。"
            )
        cited_rows = [item for item in evidence if item.evidence_id in ids]
        excerpts = evidence_payload(cited_rows, self.sources)
        if self.row_context:
            self.row_context.annotate(cited_rows, excerpts)
        paper_map = self.verification_papers()
        if paper_map:
            constraints["papers"] = dict(enumerate(paper_map.values(), 1))
            numbers = {key: i for i, key in enumerate(paper_map, 1)}
            for source_row, excerpt in zip(cited_rows, excerpts, strict=True):
                key = self.sources[source_row.source_id].library_id
                if key in numbers and key is not None and excerpt["title"] == paper_map[key]:
                    excerpt["paper_index"] = numbers[key]
                    del excerpt["title"]
                elif self.request and not (
                    self.request.paper_study and self.request.paper_study.adaptive
                ):
                    raise ModelError("invalid_output")
                for name in tuple(excerpt):
                    if excerpt[name] is None:
                        del excerpt[name]
            instruction += (
                "按 paper_index 查 papers 原题名。数值须由该论文自己的结果直接支持。"
                "不可用另一方的对照表、消融或下游训练替代。每一条主张都必须返回判定。"
            )
            if (
                self.request
                and self.request.paper_study
                and self.request.paper_study.adaptive_at_least(17)
                and schema is QuestionReview
                and goals
            ):
                from researchos.providers.study_checks import (
                    MappedReview,
                    question_parts,
                )

                checks = question_parts(goals["question"])
                if checks:
                    schema = MappedReview
                    instruction += (
                        "question_parts 输出为以 q1、q2 等原始编号为键的 JSON 对象。"
                        "每个值含 status 和 claim_ids。coverage 仍按 goal_id 输出数组。"
                    )
                    constraints["question_parts"] = checks
                    instruction += (
                        "question_parts 用 q 编号逐项检查用户的每个问题，结合原问题理解。"
                        "每个编号恰列一次，只列直接回答该项的主张。证据中有但报告未写也算 open。"
                        "问方法如何工作，须回答每个动作的输入、规则和输出，不能只给名称与作用。"
                        "按实际采用的做法核对，不能用其他备选方法替代，特别核对各条件和并列要求。"
                    )
        if (
            self.request
            and self.request.paper_study
            and self.request.paper_study.adaptive_at_least(12)
        ):
            offsets = {item.evidence_id: item.locator.start for item in evidence}
            for excerpt in excerpts:
                excerpt["page_offset"] = offsets[str(excerpt["evidence_id"])]
            instruction += (
                "按同一题名、页码和 page_offset 对齐相邻片段的表头与数据行。"
                "数据集和模型配置必须对应。不得用其他论文的转述替代原文。"
                "比较推论中每一个声称的差异必须有双方原文支持。"
            )
            if self.request.paper_study.adaptive_at_least(13):
                instruction += (
                    "若表格数字所引片段不足以绑定列名和对应数据行，标为证据不足。"
                    "举例的候选操作不能证明指定版本实际采用的配置。"
                )
            if self.request.paper_study.adaptive_at_least(15):
                instruction += (
                    "逐篇检查所问参数是否给出了实际值。仅回答片段中未见或只列出一篇的值，"
                    "不能视为完整回答两篇的问题。有遗漏时原问题和受影响的目标均标 open。"
                )
        if (
            self.request
            and self.request.paper_study
            and self.request.paper_study.adaptive_at_least(10)
        ):
            instruction += (
                "按原表注逐个核对协议与指标的对应关系，paired_metrics 是辅助展开。"
                "同一主张的表格复述与具体解释有一处相反也标 contradicted。"
                "单模型不等于单裁剪。coverage 的 goal_id 必须与 research_goals 的键逐一对应。"
                "只将有引用、受支持的 fact 或 inference 的 ID 用于 covered。"
            )
        if any("table_index" in row for row in excerpts):
            instruction += TABLE_EVIDENCE_GUIDANCE
        not_sent: dict[str, str] = {}
        if self.chat.max_context_tokens is not None:
            # Retain the complete citation set for a claim or leave that claim unverified.
            chosen: list[dict[str, object]] = []
            cited: set[str] = set()
            available = {row["evidence_id"] for row in excerpts}
            for row in items:
                required = set(row["evidence_ids"])
                if not required <= available:
                    not_sent[row["claim_id"]] = "未送审：缺少完整引用片段"
                    continue
                combined = cited | required
                candidate: dict[str, object] = {
                    **constraints,
                    "claims": [*chosen, row],
                    "cited_evidence": [e for e in excerpts if e["evidence_id"] in combined],
                }
                if self.chat.fits("verify", instruction, candidate, schema):
                    cited = combined
                    chosen.append(row)
                else:
                    not_sent[row["claim_id"]] = "未送审：核验输入预算不足"
            # Use the original request whenever it fits. Never truncate evidence or
            # silently create extra calls, and preserve adaptive coverage contracts.
            if (
                not_sent
                and constraints.keys() <= {"papers"}
                and self.request
                and self.request.paper_study
                and not self.request.paper_study.adaptive
            ):
                compact = indexed_context(items, cited_rows, self.sources, paper_map=paper_map)
                shorter = instruction + INDEXED_REVIEW
                indents = {
                    index: row["indented_rows"]
                    for index, row in enumerate(excerpts, 1)
                    if "indented_rows" in row
                }
                if compact and indents:
                    compact["indented_rows"] = indents
                    shorter += "indented_rows 按证据编号索引。"
                if compact and self.chat.fits("verify", shorter, compact, schema):
                    self.chat.trace.emit(
                        "verify",
                        "pdf_context_selected",
                        f"合并重复题名后完整送审 {len(items)} 项主张",
                        details={
                            "candidate_count": len(items),
                            "claim_count": len(items),
                            "original_fit": len(chosen),
                            "indexed_pdf": True,
                        },
                    )
                    response = self.chat.structured(
                        "verify", shorter, compact, schema, repair=False
                    )
                    if isinstance(response, DimensionReview):
                        return response.as_review(unlabeled)
                    return response
            self.chat.trace.emit(
                "verify",
                "pdf_context_selected",
                f"在输入预算内逐条核验 {len(chosen)} 项主张",
                details={
                    "candidate_count": len(items),
                    "claim_count": len(chosen),
                    "not_sent_count": len(not_sent),
                },
            )
            items = chosen
            excerpts = [row for row in excerpts if row["evidence_id"] in cited]
            if not items:
                empty = SemanticReview(items=())
                empty._not_sent.update(not_sent)
                return empty
        context: dict[str, object] = {**constraints, "claims": items, "cited_evidence": excerpts}
        self.enrich_tables("verify", instruction, context, schema)
        result = self.chat.structured("verify", instruction, context, schema, repair=False)
        if checks:
            assert isinstance(result, MappedReview)
            checked = result.checked(checks)
            self.chat.trace.emit(
                "verify",
                "study_question_parts_checked",
                "逐项核对原问题中的并列要求",
                details={
                    "required": len(checks),
                    "returned": len(result.question_parts),
                    "question_open": checked.coverage[0].status == "open",
                    "veto": result.question.status == "covered"
                    and checked.coverage[0].status == "open",
                },
            )
            result = checked
        review = result.as_review() if isinstance(result, QuestionReview) else result
        if isinstance(result, DimensionReview):
            review = result.as_review(unlabeled - not_sent.keys())
        if not_sent:
            review = review.model_copy(
                update={"items": tuple(r for r in review.items if r.claim_id not in not_sent)}
            )
            review._not_sent.update(not_sent)
        return review


def evidence_payload(
    evidence: Sequence[Evidence], sources: Mapping[str, Source]
) -> list[dict[str, object]]:
    payload: list[dict[str, object]] = []
    for item in evidence:
        source = sources[item.source_id]
        payload.append(
            {
                "evidence_id": item.evidence_id,
                "scope": item.scope,
                "text": item.exact_span,
                "title": display_title(source.title) if source.library_id else source.title,
                **(
                    {"page": item.locator.page, "section": item.locator.section}
                    if item.locator.page is not None
                    else {}
                ),
                **(
                    {"table_index": item.locator.table_index}
                    if item.locator.table_index is not None
                    else {}
                ),
                "publication_year": source.published_at.year if source.published_at else None,
                **(
                    {
                        "publication_date": source.published_at.date().isoformat()
                        if source.published_at
                        else None,
                        "openalex_cited_by_count": source.cited_by_count,
                        "citation_count_retrieved_at": (
                            source.citation_count_retrieved_at.isoformat()
                            if source.citation_count_retrieved_at
                            else None
                        ),
                        "providers": source.providers,
                    }
                    if source.source_type == "paper" and not source.library_id
                    else {}
                ),
            }
        )
    return payload
