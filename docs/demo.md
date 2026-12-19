# ResearchOS 三分钟演示

按 [README](../README.md) 构建并启动本机工作台。打开 [运行页面](http://127.0.0.1:8000/)。
默认样例是合成材料，所有数字仅用于机制演示。

演示前从项目根目录运行 `uv run researchos eval --mode offline --suite frozen`，让评测页能读到完整归档。

| 时间 | 演示 |
| --- | --- |
| 0:00–0:30 | 保持离线语料，载入样例。指定最多 6 次检索、2 轮，勾选补检审批后开始研究。 |
| 0:30–1:10 | 看首轮派发两个任务。Critic 发现环境、预算和任务集不同，留下补检缺口。批准补检。 |
| 1:10–1:50 | 打开结论旁的引用，展示原文、字符区间和快照。下载 Markdown 或 JSON，切到[缺 D3 报告](../examples/phase1/missing-d3/report.md)展示保守结论。 |
| 1:50–2:25 | 在已准备好的终端运行下方超时注入测试。指出首选提供方超时、备用返回资料和调用结算的断言。 |
| 2:25–3:00 | 选择评测页的冻结候选集。对比 F 的 40/40、85 次本地检索与 A1 的 30/40、70 次，并指出 B1 同分和真实费用待核对。 |

```bash
uv run pytest -q -v tests/test_phase3_faults.py::test_s07_primary_timeouts_use_last_slot_for_fallback
```

无浏览器时，可沿 [三组离线报告](../examples/phase1/README.md) 展示两轮查询、引用卡和反事实。
评测和真实联网复测的用量见 [交付样例](../examples/phase6/README.md)。
