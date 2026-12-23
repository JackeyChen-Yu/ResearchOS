# ResearchOS 冻结语料 v1

该版本是合成研究场景。方法、数值、任务集、环境与材料均为虚构。
适合验证检索、比较、冲突处理、拒答与评分机制。所有标签均为 `draft`，待独立人工复核。

| 文件 | 内容与使用方 |
| --- | --- |
| `v1/public.jsonl` | 公开问题、题型、主题分组和预算。候选系统可读取 |
| `v1/corpora.jsonl` | 每道题共用的完整检索快照，含不同实验条件的材料及干扰项 |
| `v1/grader_only.jsonl` | 必答点、证据组、拒答要求和禁止结论。仅评分器解析 |
| `v1/manifest.json` | 版本、每个输入文件的 SHA-256 与分组统计 |

开发集 10 道，冻结候选集 40 道。冻结集四种题型各 10 道。开发集和冻结集的主题组互斥。
不同主题仍共用合成实验模板，因此这些分数反映当前机制语料上的行为。

可在新目录重建版本并核对散列。现有版本一旦用于对照实验，后续修订使用新版本。
更改题目、语料或评分标签会导致冻结校验失败。

```bash
uv run python benchmarks/build_v1.py --output runs/rebuilt-benchmark-v1
uv run researchos eval --suite dev --mode offline --dataset runs/rebuilt-benchmark-v1
```

## QASPER 真实论文子集

从 QASPER v0.3 官方测试集按固定种子选出 20 道题，每篇论文最多一道。其中 12 道可由单个段落支持，8 道需要多个段落。保留论文的摘要和正文段落供检索，人工标注的答案片段及证据段落只用于评分。[QASPER 数据卡与 CC BY 4.0 许可](https://huggingface.co/datasets/allenai/qasper) · [Dasigi 等，NAACL 2021](https://aclanthology.org/2021.naacl-main.365/)

纳入题目至少有两位标注者给出相同的抽取式答案，且该答案获得多数标注支持。规则评分检查答案片段和对应的证据段落，对改写措辞较严格。这一子集衡量单篇论文内的问答与取证，适用于同题消融。报告中的分数采用 ResearchOS 评分口径。

将官方测试集压缩包下载到本地后，可核对上游 SHA-256 并重建冻结题集。[官方数据文件及校验和](https://huggingface.co/datasets/allenai/qasper/blob/main/dataset_infos.json)

```bash
uv run python benchmarks/build_qasper.py \
  --archive qasper-test-and-evaluator-v0.3.tgz \
  --output runs/qasper-frozen --max-models 9

uv run researchos eval --mode live --suite frozen \
  --dataset runs/qasper-frozen --strategy F --strategy A1 --strategy B1 --dry-run
```

冻结输出包含公开问题、论文段落、独立评分标签、校验清单和上游题目 ID。确认真实调用上限后，用 `--allow-paid` 执行。检索在本地快照中完成。

### 固定计划与两轮记忆对照

- B0 复用上述 20 题，用 QASPER 原题做一次关键词检索，再调用同一个模型写报告并核验引用。
- A2 复用同一道题的论文和评分标签。并行 F 与串行 A2 各使用一份相同的已归档首轮计划，计划生成不重复计费。后续检索动作和审查均由各自的真实模型调用决定。
- A3 用 `benchmarks/build_qasper_memory.py` 生成同一篇论文的不同问题，两轮答案片段不重叠，但证据所在章节相关。每组使用独立的本地记忆库。首轮 F 保存检索经验，第二轮 F 可以读取，A3 跳过读取。两组使用相同的题目和预算。

`benchmarks/run_qasper_extensions.py` 接收三套冻结输入。运行 `--dry-run` 可分别查看三个对照的请求上限。串行对照输入另外包含 `initial_plans.json`，来自同题的已归档完整方案。
