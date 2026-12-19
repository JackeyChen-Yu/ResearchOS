# Phase 6 实际验收产物

以下文件来自一次从源码 ZIP 解压、重新安装依赖后的验收。任务采用 `synthetic-research-v1` 合成草案数据。
manifest 记录输入版本、哈希和参数。CSV 含指标和分母，逐题 JSONL 含每次成功判定、用量和运行路径。

| 离线任务 | 实测结果 | 产物 |
| --- | --- | --- |
| Smoke | 12/12 组通过，已触发的可恢复故障 3/3 | [摘要](smoke/summary.md) · [指标](smoke/metrics.csv) · [清单](smoke/manifest.json) |
| 开发集 | 46/50，系统错误 0 | [摘要](dev/summary.md) · [指标](dev/metrics.csv) · [清单](dev/manifest.json) |
| 冻结候选集 | 186/200，系统错误 0 | [摘要](frozen/summary.md) · [指标](frozen/metrics.csv) · [清单](frozen/manifest.json) |
| 记忆 | 14/14 次符合两轮检查 | [摘要](memory/summary.md) · [指标](memory/metrics.csv) · [清单](memory/manifest.json) |

[冻结集失败案例](frozen/failures.md)中的三条样例附有实际报告、事件和证据快照。
逐题 JSONL 也保留了完整本机归档中的路径，其他任务的报告和事件可通过下面的命令重新生成。
完整原始路径见 [开发进度](../../PROGRESS.md)，可独立阅读的引用卡见 [三组离线报告](../phase1/README.md)。

```bash
for suite in smoke dev frozen memory; do
  uv run researchos eval --mode offline --suite "$suite" --out-dir runs/reproduction
done
uv run researchos eval --mode offline --suite frozen --case-id frozen-01 --strategy B0 --seed 2026
```

## 真实联网诊断

2026-12-19 先分别探测 OpenAlex 和 arXiv。公开 ReAct / Reflexion 问题的运行
`56432f0a-c8ce-4adf-8242-7660952b94c6` 随后在同一批冻结摘要上恢复 Writer 与核验。
累计 10 次模型请求、4 次论文请求，实际费用未知。最终报告状态 `partial`，
停止原因为 `tool_budget`。发布引用对应 arXiv:2210.03629 与 arXiv:2303.11366。
原始报告和摘要保存在本机。这里附 [探测结果](live/connectivity.md) 和 [累计用量](live/usage.json)。
