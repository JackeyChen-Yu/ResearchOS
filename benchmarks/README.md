# ResearchOS 真实模型评测

## QASPER 真实论文子集

从 QASPER v0.3 官方测试集按固定种子选出 20 道题，每篇论文最多一道。其中 12 道可由单个段落支持，8 道需要多个段落。保留论文的摘要和正文段落供检索，人工标注的答案片段及证据段落只用于评分。[QASPER 数据卡与 CC BY 4.0 许可](https://huggingface.co/datasets/allenai/qasper) · [Dasigi 等，NAACL 2021](https://aclanthology.org/2021.naacl-main.365/)

纳入题目至少有两位标注者给出相同的抽取式答案，且该答案获得多数标注支持。规则评分检查答案片段和对应的证据段落，对改写措辞较严格。这一子集衡量单篇论文内的问答与取证，适用于同题消融。报告中的分数采用 ResearchOS 评分口径。

将官方测试集压缩包下载到本地后，可核对上游 SHA-256 并重建冻结题集。[官方数据文件及校验和](https://huggingface.co/datasets/allenai/qasper/blob/main/dataset_infos.json)

```bash
uv run python benchmarks/build_qasper.py \
  --archive qasper-test-v0.3.tgz \
  --output runs/qasper-frozen --max-models 9

uv run researchos eval --mode live --suite frozen \
  --dataset runs/qasper-frozen --strategy F --strategy A1 --strategy B1 --dry-run
```

冻结输出包含公开问题、论文段落、独立评分标签、校验清单和上游题目 ID。确认真实调用上限后，用 `--allow-paid` 执行。检索在本地快照中完成。每个方案调用真实模型。F 和 A1 同批运行时，A1 从 F 的首轮证据与审查结果继续。共享请求计入各自的预算，实际消耗只计算一次。详见 [Phase 7 配对规则和验收记录](../docs/evaluation.md)。

### 固定计划与两轮记忆对照

- B0 复用上述 20 题，用 QASPER 原题做一次关键词检索，再调用同一个模型写报告并核验引用。
- A2 复用同一道题的论文和评分标签。并行 F 与串行 A2 各使用一份相同的已归档首轮计划，计划生成不重复计费。后续检索动作和审查均由各自的真实模型调用决定。
- A3 用 `benchmarks/build_qasper_memory.py` 生成同一篇论文的不同问题，两轮答案片段不重叠，但证据所在章节相关。每组使用独立的本地记忆库。首轮 F 保存检索经验，第二轮 F 可以读取，A3 跳过读取。两组使用相同的题目和预算。

`benchmarks/run_qasper_extensions.py` 接收三套冻结输入。运行 `--dry-run` 可分别查看三个对照的请求上限。串行对照输入另外包含 `initial_plans.json`，来自同题的已归档完整方案。
