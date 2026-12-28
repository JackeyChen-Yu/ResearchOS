# 哪些文字值得读

**接手工作时**读[交接](../HANDOFF.md)中的授权边界和未决事项。**按症状找测试时**，检索[12 条回归记录](../PROGRESS.md)。没有证据支持每次会话加载完整日志或规格书。

## 审计范围与处置

基线为 `51e322e`。检查了 20 份受版本控制的 Markdown 和 1 份本机上传指南。仓库没有自有的 AGENTS.md、skills、Cursor 规则或其他自动注入指令。排除依赖、缓存、运行产物。应用发给研究模型的提示词另属产品行为，本次保持不变。

| 基线材料 | 处置 |
| --- | --- |
| ResearchOS_Codex_Plan.md、HANDOFF.md | 移除过期阶段模板与通读要求。旧计划可用 `git show 51e322e:ResearchOS_Codex_Plan.md` 查阅。交接保留授权、待办与手验缺口 |
| docs 下的 architecture、decisions、product-outline | [运行图和类型](../scripts/inspect_contracts.py)从实现生成。保留设计动机和测试入口，早期产品草案已移除 |
| PROGRESS.md | 审计后只保留 S01–S12 和查找命令 |
| README、docs/delivery、docs/evaluation、benchmarks/README | 操作、消融设计和标注流程按需读。检查顺序归入 [CI](../.github/workflows/ci.yml)，[测试](../tests/test_source_package.py)验证命令解析和源码包链接 |
| docs/demo、docs/macos、5 份发布说明、本机上传指南 | 保留三分钟演示、手验流程和 [0.5.0 发布说明](releases/0.5.0.md)。旧版说明可在 Git 历史中查阅。本机指南不打包 |
| examples/phase6 下的 README、live/connectivity 和 fixtures/synthetic/README | 保留样例来源、运行条件与限制 |

前两行的 5 个文件从 147,592 缩至 11,903 UTF-8 字节，减少 91.94%。这是选定文件的体积变化，未计新增报告，也未测量会话实际用量。

## 无需阅读就能发现的错误

预算边界由共享类型约束，工具参数与证据区间由运行时校验。Ruff 限制业务模块导入评分器。编译图、私有标签隔离、Vue 模板和打包内容由测试检查。

把当前的架构、契约和配置三份测试放回基线代码及配置，32 项中 8 项失败，分别涉及 3 种评分器导入、3 种错配工具参数、2 种无效区间。当前 32 项全过。在不含 Markdown 的临时副本里，29 项回归先全部通过。随后逐个注入 15 个故障，15 个都触发了预期断言，覆盖 S01–S12、参数、区间和预算。只对这些故障有证据。

## 哪些文字帮忙找到测试

从旧计划 §7.2 取 12 个场景各自的输入与验收断言，得到 24 条查询。比较 751 个测试函数及不同附加文本。检索前隐藏编号，前三名内找到目标测试或能映射到目标的记录算命中。表内为首位命中数 / 前三命中数，分母均为 24。

| 候选内容 | BM25 | 多语言 E5 |
| --- | ---: | ---: |
| 仅测试 | 3 / 3 | 4 / 8 |
| 加 12 条场景记录（1,460 字节） | **19 / 22** | **14 / 22** |
| 同样的记录，编号循环错配一位 | 1 / 4 | 0 / 5 |
| 加完整日志（639 个非空行，含场景记录） | 18 / 19 | 10 / 16 |

固定其他得分，逐条移除记录。**S02 针对缺口补检、S07 超时切换备用源、S10 并发争用最后一次请求、S11 不可信文本与保密**各自让两种方法都少命中两条。S01、S04 只改善 BM25，S05 只改善 E5。两种方法都漏掉了“所有来源为空”。

两个问法来自同一场景，规格和日志也有共同来源。普通日志行即使有帮助，缺少目标映射也不计分。实验支持按需检索这些索引，未测智能体修复成功率，也无法给交接、设计动机或手验说明估算收益。

## 离线复现

[逐题排名、故障和基线失败项](../benchmarks/context-results.json)中，每对名次依次对应输入、断言，空值表示未进前三。E5 命令需要预先准备本机模型。当前 `log` 只包含精简后的索引及表头。要复现原来的 639 行对照，请在有 Git 历史的仓库中先导出原版，用其中的脚本和语料运行。

```sh
snapshot=$(mktemp -d)
git archive 00b2177 PROGRESS.md tests benchmarks/probe_context.py | tar -x -C "$snapshot"
uv run --frozen python "$snapshot/benchmarks/probe_context.py"
uv run --frozen python benchmarks/probe_context.py --find '主源持续超时、备用源正常'
uv run --frozen --extra retrieval python "$snapshot/benchmarks/probe_context.py" --e5 .researchos/models/multilingual-e5-small
uv run --frozen python benchmarks/probe_invariants.py
```
