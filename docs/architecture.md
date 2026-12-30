# ResearchOS 架构索引

[主题研究与本机后处理](research-workflows.md)复用现有 LangGraph 工作流和证据账本。主题入口由 [TopicAdapter](../src/researchos/providers/topic.py) 提供结构化规划与审查。文献去重、覆盖核对、综述大纲与更新对比只读已导出的材料。指定论文研究的[动态决策](phase13-validation.md#v16-和-v17-独立题)需要显式启用。

| 操作 | 输入与边界 | 输出 |
| --- | --- | --- |
| [覆盖核对](../src/researchos/topic_coverage.py) | 归档注册表与外置清单，检查题目摘要和标识冲突 | 候选、三种选文、引文用途与未覆盖阶段 |
| [分节复核](../src/researchos/review_checks.py) | 报告、账本、审查和本地大纲，按证据 ID 关联 | 阅读单、审查缺口、差异和引文检查 |
| [题录扩展](../src/researchos/tools/crossref_source.py) | 进程启动时选定的数据文件与额度 | CLI 和 MCP 共用的只读检索 |
| [更新计划](../src/researchos/update_plan.py) | 归档、范围、策略、预算与预览指纹，实际执行另需显式启动 | 调用既有研究服务并新建运行目录 |
| [更新后选读](../src/researchos/update_reading.py) | 同题、同用户、同项目、同范围的新旧档，按身份和版本对齐 | 1–3 篇建议或空清单，不携带下载权限 |

[CLI](../src/researchos/cli.py) 和[工作台](../src/researchos/api/jobs.py)通过[研究服务](../src/researchos/service.py)运行同一张图。查看当前编译结果及单项 JSON Schema，无需配置模型。

```sh
uv run --frozen python scripts/inspect_contracts.py graph
uv run --frozen python scripts/inspect_contracts.py Request
uv run --frozen python scripts/inspect_contracts.py Report
```

图包含研究子图和所有可选分支。单次实际路径见该次运行的 `events.jsonl`。跨字段条件和预算决策还需看验证器与测试。

| 关注点 | 实现 | 可直接执行的断言 |
| --- | --- | --- |
| 就绪任务、派发与合并 | [主图](../src/researchos/graph/workflow.py) · [子图](../src/researchos/graph/researcher.py) | [节点权限](../tests/test_architecture.py) · [并发与依赖](../tests/test_phase2_graph.py) |
| 规划与补检、核验与降级 | [契约](../src/researchos/contracts.py) · [预算](../src/researchos/config.py) | [反事实](../tests/test_workflow.py) · [低额度](../tests/test_phase4_evaluation.py) |
| 恢复与重复计费 | [操作账本](../src/researchos/persistence/run.py) · [检查点](../src/researchos/persistence/checkpoint.py) | [杀进程](../tests/test_phase3_recovery.py) · [重放](../tests/test_agent_replay.py) · [核验中断](../tests/test_verify_unconfirmed.py) |
| 证据与多篇对照 | [快照](../src/researchos/evidence/ledger.py) · [报告](../src/researchos/evidence/report.py) | [引用核对](../tests/test_evidence.py) · [对照覆盖](../tests/test_comparison_workflow.py) |
| 本机检索、重排与复用 | [检索](../src/researchos/tools/hybrid.py) · [并发复用](../src/researchos/tools/grouped_search.py) | [等价查询](../tests/test_query_deduplication.py) · [写入中断](../tests/test_grouped_search.py) |
| 会话、历史与记忆 | [接口](../src/researchos/api/app.py) · [追问](../src/researchos/conversation.py) | [提交回执](../tests/test_run_submission.py) · [上下文](../tests/test_conversation_context.py) · [记忆隔离](../tests/test_phase3_memory.py) |
| 论文库与桌面 | [本机文库](../src/researchos/persistence/library.py) · [桌面服务](../src/researchos/desktop.py) | [版本冲突](../tests/test_library_revision.py) · [备份](../tests/test_library_backup.py) · [退出保护](../web/e2e/desktop-safety.spec.ts) |

## 研究智能体评测边界

[标准入口](../benchmarks/research_agent.py) 通过[实验协议](../benchmarks/agent_protocol.py) 绑定数据与批次计划，复用[原归档分析](../benchmarks/agent_benchmark.py) 核对运行记录。[计分模块](../benchmarks/agent_scorecard.py) 生成逐次记录、分母和按题配对的比较。评测层只读取已封存的模型输出，研究工作流不接收评测标签。详见[协议说明](research-agent-benchmark.md)。

## Phase 9.1 证据链诊断

[检索轨迹](../src/researchos/retrieval.py)对照[事后归因](../src/researchos/evaluation/diagnostics.py)。[回归用例](../tests/test_retrieval_diagnostics.py)区分候选、返回、写作输入和最终引用。旧记录缺少候选顺序时无法推断当时的排名。

## 从预算预览到归档

[批次预览](../src/researchos/evaluation/batch.py) → [启动凭据](../src/researchos/evaluation/formal.py) → [执行与评分](../src/researchos/evaluation/quality.py) → [补导出](../src/researchos/evaluation/recover.py)。分别验证[重复启动](../tests/test_formal_launch.py)、[评分完整性](../tests/test_scoring_integrity.py)和[归档恢复](../tests/test_archive_recovery.py)。

[设计取舍](decisions.md) · [评测实测](evaluation.md) · [交付验收](delivery.md)
