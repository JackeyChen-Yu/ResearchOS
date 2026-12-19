# 冻结语料评测

模式 offline · 数据 synthetic-research-v1 · 40 道题 · 200 次尝试

语料均为合成材料。结果为规则自动估计，标注审阅状态和语义复核覆盖分别记录。
人工复核 0/40 份报告，与规则判断分歧 N/A。

| 方案 | 成功 / 尝试 | 必答点宏覆盖 | 引用有效性 |
| --- | --- | --- | --- |
| B0 | 36/40 | 90.0% | 100.0% |
| B1 | 40/40 | 100.0% | 100.0% |
| F | 40/40 | 100.0% | 100.0% |
| A1 | 30/40 | 75.0% | 100.0% |
| A2 | 40/40 | 100.0% | 100.0% |

## 分题型成功次数

| 题型 | 方案 | 成功 / 尝试 |
| --- | --- | --- |
| comparison | B0 | 6/10 |
| comparison | B1 | 10/10 |
| comparison | F | 10/10 |
| comparison | A1 | 0/10 |
| comparison | A2 | 10/10 |
| conflict_or_insufficient | B0 | 10/10 |
| conflict_or_insufficient | B1 | 10/10 |
| conflict_or_insufficient | F | 10/10 |
| conflict_or_insufficient | A1 | 10/10 |
| conflict_or_insufficient | A2 | 10/10 |
| fact_check | B0 | 10/10 |
| fact_check | B1 | 10/10 |
| fact_check | F | 10/10 |
| fact_check | A1 | 10/10 |
| fact_check | A2 | 10/10 |
| synthesis | B0 | 10/10 |
| synthesis | B1 | 10/10 |
| synthesis | F | 10/10 |
| synthesis | A1 | 10/10 |
| synthesis | A2 | 10/10 |

## 同题配对成功率

| 对照 | F − 对照（百分点） | 同题数 | 95% 配对 bootstrap 区间 |
| --- | ---: | ---: | --- |
| B0 | 10.00 | 40 | 2.50, 20.00 |
| B1 | 0.00 | 40 | 0.00, 0.00 |
| A1 | 25.00 | 40 | 12.50, 40.00 |
| A2 | 0.00 | 40 | 0.00, 0.00 |

用量、分母和未知值见 [指标明细](metrics.csv)。逐题证据及日志见 [运行记录](per_task.jsonl)。
