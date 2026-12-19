# 冻结语料评测

模式 offline · 数据 synthetic-research-v1 · 10 道题 · 50 次尝试

语料均为合成材料。结果为规则自动估计，标注审阅状态和语义复核覆盖分别记录。
人工复核 0/20 份报告，与规则判断分歧 N/A。

| 方案 | 成功 / 尝试 | 必答点宏覆盖 | 引用有效性 |
| --- | --- | --- | --- |
| B0 | 9/10 | 90.0% | 100.0% |
| B1 | 10/10 | 100.0% | 100.0% |
| F | 10/10 | 100.0% | 100.0% |
| A1 | 7/10 | 70.0% | 100.0% |
| A2 | 10/10 | 100.0% | 100.0% |

## 分题型成功次数

| 题型 | 方案 | 成功 / 尝试 |
| --- | --- | --- |
| comparison | B0 | 2/3 |
| comparison | B1 | 3/3 |
| comparison | F | 3/3 |
| comparison | A1 | 0/3 |
| comparison | A2 | 3/3 |
| conflict_or_insufficient | B0 | 3/3 |
| conflict_or_insufficient | B1 | 3/3 |
| conflict_or_insufficient | F | 3/3 |
| conflict_or_insufficient | A1 | 3/3 |
| conflict_or_insufficient | A2 | 3/3 |
| fact_check | B0 | 2/2 |
| fact_check | B1 | 2/2 |
| fact_check | F | 2/2 |
| fact_check | A1 | 2/2 |
| fact_check | A2 | 2/2 |
| synthesis | B0 | 2/2 |
| synthesis | B1 | 2/2 |
| synthesis | F | 2/2 |
| synthesis | A1 | 2/2 |
| synthesis | A2 | 2/2 |

## 同题配对成功率

| 对照 | F − 对照（百分点） | 同题数 | 95% 配对 bootstrap 区间 |
| --- | ---: | ---: | --- |
| B0 | 10.00 | 10 | N/A |
| B1 | 0.00 | 10 | N/A |
| A1 | 30.00 | 10 | N/A |
| A2 | 0.00 | 10 | N/A |

用量、分母和未知值见 [指标明细](metrics.csv)。逐题证据及日志见 [运行记录](per_task.jsonl)。
