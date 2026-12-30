# 从研究问题到可编辑综述

工作台和 CLI 共用 LangGraph 的规划、检索、审查、写作及核验节点。下方带 `--dry-run` 的命令只检查配置、资料范围、预算和数据去向。请先按[项目说明](../README.md)配置本机模型，实际执行前另行核对服务费用。文献注册表、草稿和更新核对均可直接读取归档，不需要密钥。

## 指定论文与动态选段

```sh
uv run --frozen researchos run --mode live --paper 2210.03629 --paper 2303.11366 --adaptive-study --adaptive-revision 8 --max-tools 8 --max-models 8 --max-rounds 2 --max-tokens 100000 --max-context 24000 --question '两篇论文如何使用环境反馈？请给出方法和实验设置的出处。' --dry-run
```

默认研究不启用动态策略。`--adaptive-study` 单独使用时仍为 v7。版本写入请求，恢复任务遵循已有选择。未授权下载时使用已有原件。v8 对用户明确要求的数值表和训练配置预留位置，保留同一查询的候选范围和返回条数。候选命中、返回、进入上下文、被引用、语义正确是五个不同的判断，详见[独立对照和固定查询回放](phase13-validation.md#bert-与-roberta-独立对照)。

### 版本选择

显式使用 `--adaptive-study --adaptive-revision 17` 可试验 v17。v9 分项选段，v10 核对成对指标的列序，v11 将单篇事实与跨篇推论分开，v12–14 保留拆分表格和解码条件。v15 让旧审查支持过或质疑过的原文重新参与选段。v16 检查实验协议、转述归属与增量补写，v17 处理机制描述和分问核验。参见[逐轮实测](phase13-validation.md#v16-和-v17-独立题)。

## Phase 14 主题检索与选读

在新建研究时启用主题研究，查看来源、年份、排序和预算。研究进度列出每项的查询、核对条件和摘要证据数量。按引用次数排序时只使用 OpenAlex，须启用该文献源。命令行预览示例使用固定年份，便于今后比较两次研究。

```sh
uv run --frozen researchos run --mode live --topic-study --paper-source arxiv --years 2020 2024 --max-tools 6 --max-models 6 --max-rounds 2 --require-approval --question 'LLM Agent 如何管理长期记忆？请比较使用条件和反例。' --dry-run
```

[主题适配器](../src/researchos/providers/topic.py)首次规划至多三个检索目的，先探索方向，视需要查找原作或反例。工作节点按已授权来源与时间范围检索，审查只能基于本轮看过的证据提出缺口。同义词仍可能造成相似查询。即使没发现反例也不能证明结论普遍成立。题录只作为线索，有摘要才会进入摘要证据。记忆写入需显式选择 `--remember`。

```sh
uv run --frozen researchos topic-registry --run-dir runs/运行ID --limit 3
uv run --frozen researchos topic-registry --run-dir runs/运行ID --limit 3 --strategy evidence
uv run --frozen researchos topic-coverage --run-dir runs/运行ID --reference examples/phase14/rag-diagnostic.json --limit 3
```

[文献注册表](../src/researchos/topic_registry.py)按 DOI、arXiv 标识和已确认的别名合并工作，分别保留版本、发现路径、证据和引用。检查结果中的 `shortlist`，用 `--pin 工作ID` 或 `--exclude 工作ID` 调整本次建议，两个参数都可重复。论文多次被发现不会自动增加独立来源数。精读仍需进入指定论文研究，选择版本并确认全文授权。开放主题暂未自动跟踪一跳引用或下载全文。下方结果来自开发期诊断，独立主题覆盖率仍待测。

### 真实主题试验

以 2020–2024 年检索增强生成与事实性错误为题，每次仅使用公开 arXiv 和 DeepSeek Flash，独立记录请求和失败。接口、生成查询与返回论文可能同时变化，不能将命中变化解释成策略提升。

| 主题版本 | 模型请求 | 输入和输出 Token | arXiv 尝试 / 成功 | 结果 |
| --- | --- | --- | --- | --- |
| v1 | 5 | 6,974 | 4 / 0 | 3 次超时、1 次限流，未取得摘要 |
| v2 | 5 | 16,282 | 3 / 3 | 8 篇有摘要，补查重复，部分完成 |
| v3 | 6 | 20,683 | 4 / 3 | 补查超时，8 篇有摘要，部分完成 |
| v4 | 2 | 1,791 | 0 / 0 | 规划输出不合约，无研究报告 |
| v5 | 5 | 24,858 | 4 / 4 | 12 条命中去重为 11 篇，工具预算耗尽，部分完成 |
| v6 | 5 | 22,356 | 4 / 4 | 10 篇有摘要，6 篇用于事实或推论，部分完成 |
| v7 | 5 | 26,072 | 4 / 4 | 11 篇有摘要，10 篇用于事实或推论，完成 |

检索词与年份分开处理，保留补查范围。主题版本 v5 容许规划对象带已知的格式标识，仍校验每个查询。重解析 v2–v4 的 6 份真实规划响应均通过，18 条任务保持原样。空结果、接口失败、仅有题录分别提示。若补查全部失败且既有证据未变，保留先前审查并提示失败。

v5 的 11 篇中有 6 篇被事实或推论引用，5 篇仅出现在局限说明。v2 对应为 7 篇和 1 篇。两次都没有解决原作覆盖问题。按工作去重后的用途计数与摘要可定位只是来源检查，语义正确性仍需另行复核。

### 怎样解释覆盖数字

主题版本与 Phase 13 的动态版本独立。主题 v7 在明确寻找原作且按相关性检索 arXiv 时，使用[标题字段](https://info.arxiv.org/help/api/user-manual.html)限定词项。计划获批后不重写查询。常规探索、反例、OpenAlex 以及非主题检索不沿用此限定。请求轨迹中的 `validated_args.title_only` 可用于复查。本题两次原作查询用到标题字段，第二次包含 knowledge intensive。

[诊断清单](../examples/phase14/rag-diagnostic.json)在观察 v2–5 后制作。核心包括 [RAG 原作](https://arxiv.org/abs/2005.11401)、[Self-RAG](https://arxiv.org/abs/2310.11511) 和 [Mindful-RAG](https://arxiv.org/abs/2407.12216)，补充包括 [Ragas](https://arxiv.org/abs/2309.15217) 和 [Face4RAG](https://arxiv.org/abs/2407.01080)。清单只交给读档命令，计划和写作不读取。其他题请另建清单，绑定原题 UTF-8 字节的 SHA-256，以独立工作为统计单位。人工事前登记还要在执行前冻结问题、资料、清单、版本、策略和预算。填写 `preregistered` 字段本身不能证明独立性。

[五份真实归档的同口径回放](../examples/phase14/rag-replay.json)固定每份的实际候选和三个名额。默认按发现路径选读，evidence 依次看摘要等材料是否可用、未覆盖的引用角色、检索意图和最好名次，排名基线按各次查询的局部名次交错。下列均为三篇核心文献中的篇数。

| 归档 | 检出 | 发现路径前三 | 证据策略前三 | 名次基线前三 | 实际精读 | 事实或推论引用 |
| --- | --- | --- | --- | --- | --- | --- |
| v2、v3、v5、v6 各自 | 1 | 0 | 1 | 1 | 0 | 1 |
| v7 | 1 | 1 | 0 | 0 | 0 | 1 |

前四份检出 Mindful-RAG，v7 检出 RAG 原作。v7 原作进入默认前三，但另两种策略都没选中。多条引用角色和排名无法单独判断论文是否为原作，暂不更改默认选文。核对时还要看 `outside_list`、`limitations_only`、`critic_counter` 和实际全文状态。识别了反例候选不代表它能推翻某个结论。

## Phase 15 整理已有主张

```sh
uv run --frozen researchos review-draft --run-dir runs/运行ID --output drafts/topic --outline-only
uv run --frozen researchos review-draft --run-dir runs/运行ID --output drafts/topic
```

1. 将输出放在运行目录以外。先看 `claims.json` 中的主张、出处、定位和快照，再修改 `outline.json`。保留原研究问题，可调整章节标题、顺序、目标篇幅、依赖、待补材料和 `claim_ids`。
2. 第二条命令按依赖顺序整理各节，生成 `sections/*.md` 和统一编号的 `review.md`。目标篇幅供编辑参考。程序只重排报告已有内容，未调用模型扩写，部分报告仍显示原来的停止原因。
3. 中断后复用同一输出目录。程序根据文件指纹刷新有变化的章节。若人工修改与新候选冲突，保留当前文件，将候选和差异放到 `.changes/`，返回 `needs_review`。先备份人工修改，核对差异后再选择是否采用候选。遇到冲突时旧总稿可能还没同步。
4. `ready` 表示整理成功。请检查 `missing`、`unassigned`、`checks.incomplete_report` 和 `checks.latest_review_flags`。参见[阅读单与人工改动](review-draft.md)、[在指定 PDF 内补查](inspect-gap.md)和[准备交换顺序的人工评阅](review-pair.md)。这批只做了空白包准备，尚无真人结论，分节模型写作与角色路由待验。

## Phase 16 本机工具

可直接用[保存的 Crossref 题录](source-extension.md#用-crossref-题录检索论文)试验第二种输入。以两条公开记录验收，CLI 与官方 MCP 1.30.0 stdio 返回一致，额外路径参数和超过进程额度的请求分别收到 invalid_arguments 和 tool_budget。只读取本机文件，尚无独立开发者接入验收。

[双篇方法对比技能](../skills/researchos-compare-papers/SKILL.md)可用于预览预算或复核已有报告。它随项目提供，不自动安装到用户的全局技能库，也不会自行发起模型调用。

按[本机文献源和 MCP](source-extension.md)读取自行选定的 JSON。可选标准流服务在启动时固定清单，仅提供检索。客户端无法通过查询切换路径。调用计数属于工具进程，未将外部工具自动并入主图的权限和用量账本。

## Phase 17 研究更新

```sh
uv run --frozen researchos update-plan --run-dir runs/较早运行ID --mode live
uv run --frozen researchos update-plan --run-dir runs/较早运行ID --mode live --verify 预览指纹
uv run --frozen researchos research-update --before runs/较早运行ID --after runs/较新运行ID --bibtex update.bib
uv run --frozen researchos update-reading --before runs/较早运行ID --after runs/较新运行ID --limit 3
```

在题目和范围一致时，[核对两个归档](research-update.md)会列出新增、重复、换版、未再次发现的工作及可能影响原主张的反例。只为新报告中已经引用的真实文献新建书目。两次 BERT / RoBERTa 归档识别出两个重复工作，换版、新增均为零，导出两条书目。这两份材料来自同题不同策略，仅用于检查归并和导出。工具不会自动订阅或发起新的联网研究。

### 从两版摘要到三篇全文

实际通过 [update-plan](research-update.md) 检查原归档、冻结的 2020–2024 年窗口、来源、用户、项目、模型和预算，再显式接受 v6 到 v7 的主题策略变更并启动。原归档文件校验值均未改变。新版相对旧版首次检出 7 篇，重复 4 篇，换版 0 篇，未再次发现 6 篇，导出 10 条书目。4 条新增反例无法明确对应旧主张，没有自动认定任何旧结论被推翻。

[跨归档选读](../src/researchos/update_reading.py)给出了原作 v4、Mindful-RAG v2 和[争议话题研究 v1](https://arxiv.org/abs/2403.08904v1)的精确标识。另行取得三个公开版本并核对哈希，共 39 页。以[细化后的问题与独立预算](../examples/phase14/reading-case.json)只运行默认全文流程一次。5 次本机检索，7 次模型请求，35,105 Token，2 轮后部分完成。跨归档有两篇核心材料可读，不改变先前任何一轮的 1/3 检出记录。

[逐段核验](../examples/phase14/reading-audit.json)显示，共 255 个窗口，去重后 242 段进候选，19 段返回，审查选中 13 段、写作选中 12 段，终稿 9 条引用对应 5 个页面快照。所有引文的版本、原页及文字位置都匹配。原作第 6 页关于减少幻觉的定性观察已返回，却未入写作。第三篇第 3 页定义段在五次全库检索中排名 67、131、21、129、24，均未进入前五。用本机查读工具限定到该篇并优先匹配 coverage error 与 hallucination 两个词组后，该段在 65 个候选中排第 3，字符区间为 [1123, 1991)。这是事后查读，未为模型补写答案或追加证据。

## 工程复盘与面试

使用上述主题 v5 的真实归档，本机复查了 11 个摘要快照、版本与字符区间，14 条主张整理为 5 节草稿，37 个引文标记均能定位到 11 个锚点。未改动重跑保持不变，编辑副本时触发复核并保留手工修改。将该批 arXiv 题录转为本机兼容输入，通过官方 MCP 1.30.0 的 stdio 握手与查询，额度为 1 时第 2 次被拒绝。未再次请求论文服务。v2 对照 v5 时重复 8 篇、首次检出 3 篇，换版和未再次发现均为零，导出 11 条书目。

| 阶段 | 核心实现 | 面试中值得解释的问题 |
| --- | --- | --- |
| 13 | [原生表格与上下文选段](../src/researchos/tools/pdf_index.py) | 关键事实已在候选中，为什么最后还会漏写？怎样固定查询，分别测量返回、选段与写作损失？ |
| 14 | [主图](../src/researchos/graph/workflow.py)和文献注册表 | 如何限制并发补查的总用量，并区分多次检索、多个版本与独立证据？ |
| 15 | [分节草稿](../src/researchos/review_draft.py) | 如何根据依赖顺序恢复编辑，避免覆盖作者改动，同时保持引用编号一致？ |
| 16 | [只读工具](../src/researchos/tools/source_mcp.py) | 为什么路径由启动者固定？如何让取消、超时和并发调用服从同一额度？ |
| 17 | [归档更新](../src/researchos/research_update.py) | 为什么没再次检索到不等于被撤回？怎样从新反例查到旧主张？ |

**可核实的简历表述**　基于 LangGraph 实现有预算约束的多论文研究流程，完成 6 组真实双论文同预算对照，建立从候选段落到原页引用的回放工具。实现文献身份去重、分节草稿、只读 MCP 检索和跨版本研究更新。在三篇 39 页的全文联调中追踪 242 个去重候选，核验 9 条引文的原页与文字位置，区分检索截断和写作选段遗漏。

| 阶段 | 简历可单独采用的工程事实 | 面试时怎样说明难点 |
| --- | --- | --- |
| 13 | 冻结候选与输入，用逐轮记录区分检索、选段、写作和核验 | v17 引文本身可以找到缺失条件，主指标仍按正文与引文共同判断。 |
| 14 | 实现独立清单与三种精读建议的同候选比较，复核五份历史归档 | 排名和引用角色都可能错过原作。取得新材料与保留旧反例需要分别观察。 |
| 15 | 使用证据 ID 组织可编辑阅读单，实现局部更新、差异与双向评阅包 | 章节引用齐全仍可能缺关键定义。先保存终稿的真实缺口，再查读并明确哪些证据还未登记。 |
| 16 | 使用保存的 Crossref 数据实现本机与只读 MCP 一致的文献检索 | 固定路径和进程额度，分别验证多余参数、预算耗尽和取消。 |
| 17 | 按归档、策略和预算指纹显式更新，保留新旧报告和版本依据 | “本次未找到”只描述检索范围。新反例要有可追溯的支持侧才能关联旧主张。 |

**面试时说明限制**　每道题仅运行一次，引用数按各报告分别计，同一原段在另一组可能再次出现。检索器命中目标、模型实际读到、报告引用原文和原文语义支持要分别统计。举例可用 [SimCLR 与 MoCo](phase13-validation.md#simclr-与-moco) 中已经检出的结果表未进入写作，以及 [摘要题](phase13-validation.md#bart-与-pegasus) 中数据无误但表格行列方向仍错的案例。不要把单题回放写成线上正确率提升。
