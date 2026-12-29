# ResearchOS 0.5.1 交接

## Research Agent Benchmark 框架草案

[协议与交付格式](docs/research-agent-benchmark.md) · [标准入口](benchmarks/research_agent.py) · [契约测试源码](tests/test_research_agent_protocol.py)

按用户要求只搭建框架。尚未执行命令入口、单元测试、评测、构建或模型调用。历史 240 次开发集记录没有在本轮复跑。新入口只绑定已有预算与真实归档，原 `agent_benchmark.py` 的默认行为仍会运行工程回归。

恢复验证须先得到用户运行许可，优先检查合成契约用例与打包范围。独立集仍需标注复核。生成另行预览预算并逐批授权。

## 项目交接事项

当前以本机回归为主。用户已允许按任务需要调用 DeepSeek。公开论文的对照批次会事先登记资料版本和请求上限，运行后记录实际用量。推送与发布沿用用户授权。

本轮 Phase 12 的两个公开双篇题已用完预览的 **8 次 DeepSeek 请求**。ReAct / Reflexion 生成完成报告，Transformer / ViT 在单轮内生成部分报告，缺少 ViT 主实验的数值与训练资源。两次各有 8 条引用核对到原件。记录见[路线图验收](docs/roadmap.md#验收记录)。

Phase 13 的对照及修复回归已用完预览的 **32 次 DeepSeek 请求**。已修复长共现查询、补查提前停止和不完整报告误标。ViT 表格仍会在选段时丢失，修复版待新题独立对照。记录见[Phase 13 验证](docs/phase13-validation.md)。

论文库的 [PDF 结构化解析](README.md#pdf-结构化解析) 已接入全文研究。Agent 可检索已解析的表格并在核验时回查同版本原页，任务恢复沿用已登记的片段。

Phase 13 的 LoRA／QLoRA 新题对照使用 11 次 DeepSeek 请求，两组均部分完成。后续两次已知题回归及 RAG／FiD 独立对照合计使用 **21 次 DeepSeek 请求**。这次真实对照中，默认组覆盖 6／7 项，动态 v6 覆盖 4／7 项。[对照记录](docs/phase13-validation.md#rag-与-fid-独立对照)

动态 v7 的本机复跑复用了归档的 PDF 和检索计划，确认结果表、训练设置和显存原文能进入最终报告。定向修订只补写缺项并保留旧引用。此项复跑新增 0 次 DeepSeek 请求。当前停在 Phase 13，v7 独立同预算真实验收待跑。[本机回归](docs/phase13-validation.md#动态-v7-本机回归)

| 待办 | 验收依据 |
| --- | --- |
| 补检与预算 | [共享用量](tests/test_usage_snapshot.py)和[未确认请求](tests/test_agent_replay.py) |
| PDF 引用定位 | 原生窗口手验混合页高、换版与跳页，见 [macOS](docs/macos.md#构建与验证) |
| 检索与重排 | 冻结段落仍用词项计数，PDF 默认 BM25。[开发题结果](docs/evaluation.md#phase-93-同池重排)不足以改默认值 |
| 多篇对比 | [双篇题](examples/phase11/transformers.json)待独立标注事实、证据与可比条件。旧回归仍为部分完成 |
| 正式消融 | [14 题](examples/phase11/holdout.json)全部待人工复核。正式生成未执行，按[流程](benchmarks/README.md#单篇事前复核与预算计划)重做预算 |

[0.5.0](docs/releases/0.5.0.md) 已验证 DMG 和打包服务。原生菜单、触控板、拖放安装与打包版旧资料升级待验。

[检查命令](.github/workflows/ci.yml) · [运行图与测试](docs/architecture.md) · [消融设计](docs/evaluation.md#消融实验的对照方式) · [回归场景](PROGRESS.md)
