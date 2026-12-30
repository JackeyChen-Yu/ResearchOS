# 在指定原文内查读报告缺口

[查读工具](../examples/phase15/inspect_gap.py)只读一次指定论文研究的归档和一份原版 PDF。适合报告指出某个定义、条件或反例仍待核对时，先在该篇论文中找出可回看的位置。它不联网、不调用模型、不下载原文、不修改归档或添加引用。

## 本机运行

从研究报告的 `study_papers` 中选择状态为 `local` 或 `downloaded` 的论文，准备同一版本的本机 PDF。在已安装项目依赖的仓库根目录执行。把运行目录、PDF 和词组替换成实际值。

```sh
uv run --frozen --offline python examples/phase15/inspect_gap.py \
  --run-dir runs/运行编号 --pdf papers/原文.pdf \
  --phrase "coverage error" --phrase hallucination --limit 5
```

输出为终端 JSON。默认只列位置、命中序号与核对状态，不打印题名、路径、查询词或原文。**仅在允许显示原文时追加 `--text`**，此时会显示完整候选片段，注意终端记录与材料权限。参数、文件或归档不合要求时退出码为 2。

## 读懂结果

- `candidate_count` 是本篇论文至少命中一个词元的窗口总数。`hits` 先按命中的完整词组数降序，再按本篇 BM25 分数、原文顺序排列。每个 `--phrase` 可填一个术语或词组。`matched_phrases` 为从 1 开始的输入序号，空数组表示只有散词命中。连续匹配沿用原生 PDF 分词和大小写归一化，可能跨标点或换行，不是逐字符相等。
- `page` 从 1 开始，保留空白页。`[start, end)` 是本页提取文本中整个候选窗口的字符区间，从 0 开始，右端不含。可按 `pdf_sha256`、`library_id` 和 `extraction_version` 核对文件与解析方式。
- `not_registered` 表示归档中没有这一精确窗口。即使已有重叠区间也不借用编号。`registered_uncited` 表示已登记且报告未引，列出 `evidence_id`。`cited` 再列出报告参考编号 `reference`。仅在 PDF 版本、页快照、页码、区间和实际文本一致时返回已有证据编号。
- 没有命中时 `hits` 为空。只检查原生文本窗口，跨窗口短语、扫描页和独立重建的表格可能遗漏。命中不证明支持主张，未命中也不能断言全文没有相关内容。返回原页核对上下文后，再决定是否需要新的正式研究。

工具使用[归档核对](../src/researchos/topic_registry.py)与[原生 PDF 索引](../src/researchos/tools/pdf_index.py)，只接受本机普通文件。归档需要 `report.json`、`sources.jsonl`、`snapshots.jsonl`、`evidence.jsonl`，单个文件最多 32,000,000 字节。PDF 必须与归档中唯一入选版本的 SHA-256 一致，限 40 MiB。支持 1–8 组不同查询，每组至多 160 字符，共至多 48 个词元，返回上限 1–10 项，默认 5 项。[测试](../tests/test_inspect_gap.py)用合成 PDF 覆盖空页、短语优先、重叠区间和归档一致性。
