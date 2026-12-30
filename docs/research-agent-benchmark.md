# ResearchOS Research Agent Benchmark v1

**协议草案已通过本机契约检查，正式独立集评测待执行。** 本文描述研究智能体的统一评测协议。已检查 `describe` 及三种 `schema` 输出。新入口没有执行智能体、运行测试、下载模型或发送远程请求的子命令。

## 评测问题

在相同论文快照、相同模型和相同预算下，完整研究流程能否比固定检索或单智能体获得更可靠的、有引用支撑的回答？补检带来的证据增益能否解释结果的变化？

- [QASPER](https://aclanthology.org/2021.naacl-main.365/) 提供论文问题、答案和证据。这里沿用项目筛选的抽取式子集与 `phase11-v4`，结果不能与 [QASPER 官方评测脚本](https://github.com/allenai/qasper-led-baseline/blob/main/scripts/evaluator.py) 的 Answer F1、Evidence F1 直接比较。
- [DeepResearch Bench](https://arxiv.org/abs/2506.11763) 分开考察报告质量与引用可信度。本协议也分别报告回答、取证和引用，仅使用可从原始记录核对的指标。未实现其 RACE、FACT 计分，不可提交为该榜单成绩。
- 这里评估单篇论文内的研究行为。跨文献综合、开放网络搜索和长篇报告写作需要各自的题集、权限与评分标准。有关跨文献问答的不同任务设置可参阅 [OpenScholar 与 ScholarQABench](https://www.nature.com/articles/s41586-025-10072-4)。

## 范围与隔离

| 分项 | 既有材料与入口 | 计分单位 | 可解释范围 |
| --- | --- | --- | --- |
| 单篇研究主评测 | [research_agent.py](../benchmarks/research_agent.py) 读取真实批次 | 题目 × 方案 × 重复号 | 回答、证据、稳定性与用量 |
| 检索回放 | [agent_replay.py](../benchmarks/agent_replay.py) 核对历史主组 F、B0 的查询与原始命中 | 同一条动作的五套排序 | 固定后续行动下的取证差异 |
| 双论文核对 | [review_pdf_run.py](../benchmarks/review_pdf_run.py) 读取论文版本、标注与档案 | 问题、论文、原文定位区间 | 候选、返回、写作选段与最终引用。人工判定另列 |
| 工程回归 | [原入口](../benchmarks/agent_benchmark.py) 的 [S01–S12](../PROGRESS.md) | 场景 × 重复号 | 依赖调度、异常、预算、恢复和审批行为 |

四项独立报告。主评测入口不启动其他三项，不将工程通过率、检索回放或未复核的双论文结果计入回答质量。

## 固定设计

设计文件为 [agent_protocol.json](../benchmarks/agent_protocol.json)。标准协议采用一种实际检索方式、一个模型身份、一套提示版本和同一题序。更换检索器或模型需分别登记，所有条件均保存在原预算。两个子集的原生 `suite` 均为 `frozen`，用协议中的 `m9-dev` 和 `m9-holdout` 区分用途。

| 组别 | 单段 / 多段 | 独立论文 | 每方案尝试 | 四方案合计 |
| --- | ---: | ---: | ---: | ---: |
| m9-dev | 12 / 8 | 20 | 60 | 240 |
| m9-holdout | 12 / 2 | 14 | 42 | 168 |

独立集 v2 修订第 02、09、11、13 题，沿用同一论文、题序及限额。登记时按数据清单选择协议版本。新版题集需重新复核与绑定原生预算。[协议 v1](../benchmarks/agent_protocol.json) · [协议 v2](../benchmarks/agent_protocol_v2.json) · [修订记录与复现](../benchmarks/README.md#独立集-v2-修订)

| 方案 | 允许的研究行为 | 核心比较 |
| --- | --- | --- |
| F | 完整 LangGraph 研究流程，允许根据证据缺口补检 | 统一候选 |
| A1 | 关闭补检，与同题同次 F 共享首轮 | 补检的边际效果 |
| B1 | 单智能体决定查询或结束，接受相同预算限制 | 编排方式的影响 |
| B0 | 对问题做一次固定检索，再回答并核验 | 相对固定检索的增益 |

每题每方案 3 次，种子 2026、温度 0。每次至多 9 次候选模型请求、6 次本机检索、2 轮、120,000 预算 Token、120 秒，每个检索动作最多返回 5 段。外部论文检索和独立模型评审上限均为 0。若将来另行生成整批答案，理论最高请求数分别为 2,160 和 1,512。本框架不触发该生成流程，登记文件从不授予计费权限，不能用此前的授权执行新批次。

开发题已参与调试，只用于回归。独立集导出必须提供原评审代号和原复核文件，核对标注回执、启动记录、逐次账本、盲审材料和原始评分。标注已复核也不能证明答案已通过人工盲审。开发题不能通过更名获得独立集资格。既有 [240 次历史说明](evaluation.md) 沿用原始证据范围，不从说明表反推逐题结果。

## 数据流与接口

1. **选择协议。** [agent_protocol.py](../benchmarks/agent_protocol.py) 定义协议、题目身份及登记文件。登记只接受项目已有的完整预算，核对题集清单、文件摘要、题型、论文组、每题上限和全部方案。题序以原计划为准。公开给智能体的输入仍由原研究服务构建，不传递答案、评分模式或标注证据。
2. **登记对照。** 登记文件绑定原批次 SHA-256、模型和端点摘要、检索配置、提示版本、分析协议。登记也可用于已有批次的事后整理。摘要只能检查一致性，不能证明事前登记时间、真实授权或身份。
3. **核对原始材料。** 标准入口复用 [原生归档核对](../benchmarks/compare_live_runs.py) 与 [批次分析](../benchmarks/agent_benchmark.py)。真实生成仍由 [原有工作流](../src/researchos/graph/workflow.py) 负责。按题号、策略、重复号一一对应。拒绝整格缺失、重复运行编号、策略替换和分母冲突。明确记录的失败保留在分母。轨迹缺件时相关诊断保持未知，冲突记录拒绝导出。
4. **投影与汇总。** [agent_scorecard.py](../benchmarks/agent_scorecard.py) 把已核对的尝试转成统一结构。只接收原档案，入口不接受任意外部自报分数。所有比例同时保留分子、分母、有贡献的样本数。模型请求次数、实际 Token、预算值、耗时和共享首轮分开报告。
5. **复算交付。** 以同版本框架和同一份原档重建输出，再逐文件核对。分析代码和 Python 版本进入结果，分析代码摘要不能证明生成时使用的提交。代码、环境或模板改变都可能导致字节复算不一致。

核对两个结果时，先确认 `protocol_sha256` 与分组一致，再检查两份登记中的模型、检索与题目身份。协议名称相同但摘要不同的批次不能直接合并。协议摘要覆盖实验设计，登记摘要还覆盖题目和批次。归档摘要只覆盖原生顶层材料，轨迹侧文件另做结构与事件一致性核对。复算可以检出交付物的内容变化，不能证明原材料从未被修改。

## 指标与缺失值

| 层次 | 核心指标 | 分母或统计单位 |
| --- | --- | --- |
| 回答 | `strict_success` 主指标，另列 `normalized_success`、可用回答率、要点命中率 | 各方案全部已登记尝试。要点命中按应答要点总数 |
| 证据 | 候选召回、返回召回、证据齐全率 | 前两项对题内各次检索取并集后按目标段落计，齐全率仅计可核对的尝试 |
| 引用 | 可定位率、规则判定覆盖率、可判定引用支持率 | 可定位 / 全部引用，已判定 / 已定位，支持 / 已判定 |
| 过程 | 轨迹完整率、子任务完成率、非空检索率、补检率、补检后新增覆盖率 | 对应尝试、任务、检索或执行补检且覆盖已知的尝试 |
| 稳定性 | Pass@k、Pass^k | 每题先算再等权平均，k 从 1 到重复次数 |
| 资源 | 新增与复用请求、计量缺失、预算异常、超时、系统错误、P50 / P95 | 物理新增请求不重复计入共享首轮。耗时包含逻辑首轮 |

已知数据分母为零时比例为空。无法核对的用量不按 0 相加。A1 的新增请求只表示该次共享下的增量，不能据此推算独立运行成本。规则支持率仅覆盖部分引用，无法替代事实正确率。回放另列题均召回率与全部目标段落的微平均召回率，MRR@5 与 nDCG@5 先对每题内的查询取均值。

每题 n 次中通过 c 次，Pass@k = 1 − C(n−c,k)/C(n,k)，Pass^k = C(c,k)/C(n,k)。主要比较方向为 F 减各对照的严格通过率，单位为百分点。题内先平均，再按论文组重采样。达到 20 组才给出 2,000 次 bootstrap 的 95% 区间。14 题独立集仅报告点估计、改善与退步等信息。重复不扩大独立样本量，多项比较未做多重校正。

## 后续操作参考

以下命令均未在本次搭建中执行。它们仅描述协议、绑定已有预算或读取已完成的档案。无参数时显示命令用法。原 `agent_benchmark.py` 默认会运行工程场景，需要只读整理历史批次时请使用本节的新入口。

```bash
uv run --frozen python benchmarks/research_agent.py describe
uv run --frozen python benchmarks/research_agent.py schema protocol
uv run --frozen python benchmarks/research_agent.py schema registration
uv run --frozen python benchmarks/research_agent.py schema attempt
```

已有原始开发题集与完整批次时，可将下列占位路径替换为本机档案。登记不会覆盖旧文件。也可在真实生成前使用原生预算预览文件替代下面的 `batch.json`。

```bash
uv run --frozen python benchmarks/research_agent.py register \
  --suite m9-dev --dataset runs/qasper-frozen \
  --budget runs/existing/batch.json --output runs/m9-registration.json

uv run --frozen python benchmarks/research_agent.py export \
  --registration runs/m9-registration.json --dataset runs/qasper-frozen \
  --archive runs/existing --out-dir runs/research-agent

uv run --frozen python benchmarks/research_agent.py verify \
  --registration runs/m9-registration.json --dataset runs/qasper-frozen \
  --archive runs/existing --bundle runs/research-agent/已有交付目录
```

独立集还需在 `export` 和 `verify` 中同时给出 `--reviewer` 与 `--review`。缺少原材料时保持待核对，不重造回执。原生批次生成沿用[现有审批流程](../benchmarks/README.md#单篇事前复核与预算计划)。

## 交付结构

| 文件 | 内容 |
| --- | --- |
| `registration.json` | 协议、题目索引、预算和模型绑定 |
| `attempts.jsonl` | 逐次结构化计数，排除原文、提示词、回答和本机路径 |
| `metrics.csv` | 长表，保留指标层次、方案、数值和分母 |
| `scorecard.json` | 主指标、配对比较、检验条件、来源摘要与分析环境 |
| `index.html` | 本机交互报告，包含策略、模型信息和轨迹，按本地材料管理 |
| `checksums.json` | 其余五个文件的内容摘要，最后写入 |

每次导出均新建独立目录。缺少完成清单的目录视为未完成。分享前检查本地档案，严禁包含连接信息、API Key、私有论文、原始数据库或人工盲审材料。

## 待验证的契约

以下只列出测试源码及预期行为。本次没有执行这些测试，也未读取真实批次来验证兼容性。

| 测试源码 | 预期行为 |
| --- | --- |
| [登记与计分](../tests/test_research_agent_protocol.py) | 描述协议不加载题目。合成计划可登记一次，预算被替换、方案不全、重复号冲突或复核缺失时拒绝导出。复算应检出交付文件改动 |
| [归档与共享首轮](../tests/test_agent_archive_contract.py) | 核对事件、计划、任务与用量。保留失败和未知值，防止把不完整的轨迹计为完成 |
| [检索回放](../tests/test_agent_replay_contract.py) | 先核对原始检索与重复号，再允许进入回放。分别计算题内并集与逐查询排名指标 |
| [报告模板](../tests/test_agent_report_template.py) | 区分两套数据，缺失值显示 N/A，归档文本不能作为 HTML 执行。部分用例依赖 Node.js |
| [源码分发](../tests/test_source_package.py) | 检查协议、模块和文档是否在源码清单中，以及说明链接能否解析 |
