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
