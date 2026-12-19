# ResearchOS 桌面版产品大纲

## 1. 产品定位

用户在 macOS 客户端配置自己的模型 API，提出研究问题，选择资料范围，查看带引用的报告。首版以学术文献为主要资料，优先覆盖论文对比、研究现状梳理和证据核查。

当前桌面版从样例起步，主界面把离线语料、论文检索和模型研究并列显示，侧栏还有评测结果。模型配置从菜单跳到 Finder，再编辑 `.env`。新版将客户端设置设为首次使用的入口，主导航收敛为「新建研究」「研究历史」，报告归入对应的研究任务。「设置…」同时可从侧栏底部及 macOS 应用菜单打开，支持 ⌘,。离线语料和评测归档归入开发者工具。

## 2. 调研发现

| 参考 | 值得借鉴的做法 |
| --- | --- |
| Chatbox、Msty | 从应用内添加服务商、API 地址、密钥和模型。首次设置完成后就能进入工作区。[Chatbox 模型配置](https://docs.chatboxai.app/en/guides/providers) · [Msty 首次设置](https://docs.msty.app/getting-started/onboarding) |
| Gemini、ChatGPT Deep Research | 用户选择资料范围，可检查并修改研究计划。ChatGPT 还支持运行中调整方向。[Gemini 官方说明](https://support.google.com/gemini/answer/15719111) · [ChatGPT 官方说明](https://help.openai.com/en/articles/10500283-deep-research-in-chatgpt) |
| Perplexity | 进度区持续显示正在阅读的来源和已发现的要点。ResearchOS 可用已有任务事件显示检索结果及补检理由。[Perplexity 官方说明](https://www.perplexity.ai/help-center/en/articles/13600190-what-s-new-in-advanced-deep-research) |
| Elicit、Consensus | 文献筛选、证据提取和研究设计信息有独立展示。可逐步补齐研究方法、样本量及结论适用范围。[Elicit 系统综述](https://support.elicit.com/en/articles/14759154-systematic-reviews-in-elicit) · [Consensus 研究概览](https://help.consensus.app/en/articles/10065008-using-the-study-snapshot) |
| Zotero | 按项目归档并导出书目信息，便于把经核查的文献带入写作流程。[Zotero 分类与标签](https://www.zotero.org/support/collections_and_tags) · [Zotero 导出](https://www.zotero.org/support/kb/exporting) |

## 3. P0 下一版交付

| 界面 | 需求 |
| --- | --- |
| 首次启动 | 显示「连接模型」入口。提供 DeepSeek 预设。首次配置完成后进入空白研究页。历史任务和已有报告随时可以打开。 |
| 设置 · 模型 | 填写服务商、API 地址、API Key、默认模型。支持读取模型列表和手动输入模型 ID。分别显示「已连接」和「研究能力已验证」。后者用一次小请求验证结构化输出和当前适配器需要的能力，运行前标注可能产生费用。重新保存后，新任务直接使用新配置。检测到旧版 `.env` 时提供一次性导入。 |
| 设置 · 资料来源 | 将论文来源与模型配置分开。默认提供 arXiv，OpenAlex 可单独启用并配置自己的密钥。对每个来源单独显示可用、限流或失败，便于定位检索故障。[arXiv API 手册](https://info.arxiv.org/help/api/user-manual.html) · [OpenAlex API 鉴权](https://help.openalex.org/api/authentication/) |
| 新建研究 | 输入问题，查看本次使用的模型和资料范围，直接开始。可选填时间范围、报告语言及重点。折叠区放调用上限和补检审批。首次启用联网时说明哪些资料会发给模型和检索服务。 |
| 研究中 | 显示正在规划、检索、核查证据或撰写报告，以及已读来源数、调用用量和具体补检理由。可以停止后续调用。失败或达到上限时显示原因、保留已有材料，并在状态允许时提供恢复入口。 |
| 报告与历史 | 同一研究页查看结论、证据不足或相互冲突的地方。引用可展开原文片段、来源链接、材料范围和定位。摘要与全文明确标识。可导出 Markdown，并从历史记录按研究问题找回报告。 |

### API 配置的行为

- 密钥保存在 macOS 钥匙串，服务商、地址和模型作为本地设置保存。设置页可更新或移除密钥，报告、日志和导出只记录模型及用量等非密钥信息。[Apple 钥匙串服务](https://developer.apple.com/documentation/security/keychain-services)
- 连接测试显示可操作的错误，如密钥无效、余额不足、模型不可用、限流或超时。模型列表访问成功后，再按需验证当前模型能否生成研究流程所需的结构化响应。DeepSeek 可使用官方模型列表，默认模型建议使用当前文档中的 `deepseek-flash`。[DeepSeek 模型列表](https://api-docs.deepseek.com/zh-cn/api/list-models/) · [模型与价格](https://api-docs.deepseek.com/zh-cn/quick_start/pricing/) · [错误码](https://api-docs.deepseek.com/zh-cn/quick_start/error_codes/)
- 每次运行记住选定的服务商、模型和来源。修改默认模型后，正在进行的任务沿用启动时的配置。恢复旧任务需要匹配原服务商和模型。用量以实际返回的调用数和 Token 为准，货币金额有可信计价数据时可以估算，其他情况显示「费用未知」。

## 4. P1 研究质量与日常使用

- **可编辑研究计划**。启动前快速核对研究子问题和来源范围。用户可修改后继续，也可直接跳过预览。
- **报告内定向追问**。从某条结论或证据缺口发起补查，留存原报告和补查结果，便于回看结论变化。
- **文献库和证据对照**。按主题归档，按年份、研究类型和来源筛选。结构化展示研究问题、方法、样本量和局限。允许导入 DOI 或本地 PDF，并保留页码。提供 BibTeX 或 RIS 导出。
- **更多已验证的模型连接**。继 DeepSeek 后支持经过验证的 OpenAI 兼容端点。若用户主要研究政策、公司或近期事件，再加入独立的网页来源选项与出处筛选。

## 5. 首版验收

1. 新用户从 Finder 启动后，仅在客户端内录入密钥、测试连接并选择模型，无需终端或手工编辑配置文件。
2. 用用户自行配置的 API 发起一条真实研究，完成资料检索和报告生成，至少一条事实引用能定位到检索到的原文片段。
3. 输入无效密钥、遇到来源限流或达到调用上限时，界面说明具体原因，保留已有任务状态或已取得的证据。
4. 关闭应用重新打开后，连接配置和历史报告仍可用，用户可以打开原始来源并导出报告。切换默认模型不改变已有报告记录。
