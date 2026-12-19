# Phase 1 合成实验

三次实际离线运行使用同一个问题：“甲和乙哪个更好？请检查实验条件是否一致。”

| 语料 | 报告 | 轨迹 |
| --- | --- | --- |
| D1、D2、D3 | [14/20 对 13/20，方法甲高 5 个百分点](baseline/report.md) | [事件](baseline/events.jsonl) |
| 删除 D3 | [现有材料无法直接比较](missing-d3/report.md) | [事件](missing-d3/events.jsonl) |
| D3 改为 15/20 | [14/20 对 15/20，方法乙高 5 个百分点](reversed-d3/report.md) | [事件](reversed-d3/events.jsonl) |

每个目录还含报告 JSON、计划、快照、证据、审查、用量和 manifest。
所有资料都是虚构的机制测试材料。每次运行均使用离线规则、两轮研究和三次本地检索。

从仓库根目录运行：

```bash
uv run python examples/phase1/reproduce.py --output runs/phase1-reproduction
```

使用新的输出目录可重复运行。运行 ID、UTC 时间戳和耗时随执行变化。
