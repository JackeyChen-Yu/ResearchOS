# ResearchOS 桌面版产品大纲

## 1. 产品定位

用户在 macOS 客户端配置自己的模型 API，提出研究问题，选择资料范围，查看带引用的报告。首版以学术文献为主要资料，优先覆盖论文对比、研究现状梳理和证据核查。

首次使用从「设置」连接模型并选择资料范围。主导航提供「新建研究」「研究历史」和「论文库」，报告归入对应的研究任务。「设置…」可从侧栏底部及 macOS 应用菜单打开。开发者通过命令行执行论文问答评测。

## 2. 调研发现

| 参考 | 值得借鉴的做法 |
| --- | --- |
| Chatbox、Msty | 从应用内添加服务商、API 地址、密钥和模型。首次设置完成后就能进入工作区。[Chatbox 模型配置](https://docs.chatboxai.app/en/guides/providers) · [Msty 首次设置](https://docs.msty.app/getting-started/onboarding) |
| Gemini、ChatGPT Deep Research | 用户选择资料范围，可检查并修改研究计划。ChatGPT 还支持运行中调整方向。[Gemini 官方说明](https://support.google.com/gemini/answer/15719111) · [ChatGPT 官方说明](https://help.openai.com/en/articles/10500283-deep-research-in-chatgpt) |
| Perplexity | 进度区持续显示正在阅读的来源和已发现的要点。ResearchOS 可用已有任务事件显示检索结果及补检理由。[Perplexity 官方说明](https://www.perplexity.ai/help-center/en/articles/13600190-what-s-new-in-advanced-deep-research) |
| Elicit、Consensus | 文献筛选、证据提取和研究设计信息有独立展示。可逐步补齐研究方法、样本量及结论适用范围。[Elicit 系统综述](https://support.elicit.com/en/articles/14759154-systematic-reviews-in-elicit) · [Consensus 研究概览](https://help.consensus.app/en/articles/10065008-using-the-study-snapshot) |
| Zotero | 按项目归档并导出书目信息，便于把经核查的文献带入写作流程。[Zotero 分类与标签](https://www.zotero.org/support/collections_and_tags) · [Zotero 导出](https://www.zotero.org/support/kb/exporting) |

## 3. 工作台验收

| 交互 | 可执行场景 |
| --- | --- |
| 首次启动、保存密钥、读取模型、报告引用与导出 | [工作台](../web/e2e/workbench.spec.ts) · [配置文件与导入](../tests/test_desktop_api.py) |
| 连接失败、结构化响应、换模型时的在途请求 | [连接检查](../tests/test_connection_checks.py) · [配置绑定](../tests/test_connection_binding.py) |
| 研究进度、用量、补检审批和恢复 | [服务事件](../tests/test_phase5_api.py) · [用量](../web/e2e/run-usage.spec.ts) · [丢失回执](../web/e2e/submission.spec.ts) |
| PDF 阅读、精读、引文原页与多篇对照 | [论文库](../web/e2e/library.spec.ts) · [比较表](../web/e2e/comparison.spec.ts) · [前后文](../web/e2e/evidence-context.spec.ts) |

浏览器用例使用隔离数据。Finder 安装、原生窗口和旧资料升级见 [Mac 实机验收](macos.md#构建与验证)。真实模型的研究质量另见[评测范围](evaluation.md)。

## 4. 初版设想与后续方向

以下是产品调研时的候选项。已交付范围见[版本说明](releases/0.5.0.md)。

- **可编辑研究计划**。启动前快速核对研究子问题和来源范围。用户可修改后继续，也可直接跳过预览。
- **报告内定向追问**。从某条结论或证据缺口发起补查，留存原报告和补查结果，便于回看结论变化。
- **文献库和证据对照**。按主题归档，按年份、研究类型和来源筛选。结构化展示研究问题、方法、样本量和局限。允许导入 DOI 或本地 PDF，并保留页码。提供 BibTeX 或 RIS 导出。
- **更多已验证的模型连接**。继 DeepSeek 后支持经过验证的 OpenAI 兼容端点。若用户主要研究政策、公司或近期事件，再加入独立的网页来源选项与出处筛选。
