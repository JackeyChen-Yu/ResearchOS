# ResearchOS 开发交接

**下一步建议从 Phase 9 的检索诊断开始。** 先查清一条正确证据在哪一步丢失，再决定要不要改排序、增加检索轮次或引入向量模型。Phase 9–12 是建议路线，尚未实施。已完成工作的依据见 [PROGRESS.md](PROGRESS.md)。

## 接手时先确认

| 范围 | 当前状态 | 可复核的材料 |
| --- | --- | --- |
| Phase 7 真实模型评测 | 已移除旧离线评测套件。QASPER 使用真实模型与固定论文段落。F 与关闭补检的 A1 可以共享首轮结果 | [评测规则](docs/evaluation.md) · [两道调试题记录](examples/phase7/acceptance.csv) |
| Phase 8 全文研究 | 论文库选择 1–3 篇 PDF，本机 BM25 检索，模型规划、审查、写作和核验。报告可跳回原页 | [架构](docs/architecture.md) · [请求明细](examples/phase8/requests.csv) · [页码核验](examples/phase8/citations.csv) |
| 交付状态 | 本次更新覆盖源码、测试和文档。已有 `v0.4.1` 安装包不包含这两阶段的改动 | [macOS 构建与验证](docs/macos.md) · [演示步骤](docs/demo.md) |

Phase 8 在 ReAct 与 Reflexion 两篇公开论文上试跑过一个问题。首次运行 3 次请求，其中 2 次状态未知。调整超时和上下文后，第二次用 4 次请求完成。7 条引文均能从 PDF 对应页重新截取。**7/7 仅说明这次引用可定位**，尚未测得通用的答案准确率或全文检索召回率。扫描件需要先做 OCR，表格、公式、双栏版面和章节标题可能提取错误。

## 接手环境

在仓库根目录使用 Python 3.12、uv 和 [.nvmrc](.nvmrc) 指定的 Node.js。原开发机已有 Conda 环境 `research`，其他机器可直接使用 uv。

```bash
git status --short --branch
uv sync --frozen --all-groups --python 3.12
npm --prefix web ci
npm --prefix web run build
uv run researchos serve --host 127.0.0.1 --port 8000
```

浏览器打开 [本地工作台](http://127.0.0.1:8000)。命令行和浏览器服务使用环境变量或根目录 `.env`，变量名见 [.env.example](.env.example)。macOS 应用在「设置」里单独配置。可先导入自己有权使用的 PDF，在「论文库 → 全文研究」查找关键词，验证点击片段能回到原页。点击「开始研究」会请求已配置的模型。

## Phase 9 · 查清检索漏掉证据的原因

**第一个任务**是追踪 QASPER 第 6 题。原始记录显示 F 确实执行了补检，新增一段原文，仍未命中目标证据。[事件摘录](examples/phase7/supplement.csv) 可复核这一现象，但没有完整候选列表，不能单凭摘录断定排序有错。

1. 沿 [段落检索](src/researchos/tools/local.py) → [研究子图](src/researchos/graph/researcher.py) → [合并与证据选择](src/researchos/graph/workflow.py) → [评分](src/researchos/evaluation/scoring.py) 对照一次运行。分别记录候选排序、实际返回、送入写作、最终引用的证据 ID。若缺少原始运行文件，将原因标为待复现。
2. 将「没有检索到」「排在返回上限以外」「合并后未送入模型」「写作未引用」「核验未通过」分开统计。评分标签只用于事后核对。日志不写入私人正文、密钥或笔记。
3. 先保留当前排序为对照，再只改变一个变量。QASPER 走 `LocalCorpus.search_passages`，PDF 走 [PDFIndex.search](src/researchos/tools/pdf_index.py)。两条路径要分别验证。在正式对照前固定题目、模型、检索次数和请求上限。

**验收时应能按题复核证据在哪一步消失**，说明补检新增了多少有效证据，并报告耗时和实际用量。加入首轮漏检、补检命中、重复片段、返回上限和预算不足的回归用例。没有独立样本支持时，保留原策略为默认值。

## Phase 10 · 让跨论文对比可以逐项核查

- 先给 [报告契约](src/researchos/contracts.py) 增加可选的比较表，按研究方法、数据集、指标、实验预算、主要结果与局限组织。复用 [证据账本](src/researchos/evidence/ledger.py) 的 ID，由程序生成页码。
- 在 [全文模型适配器](src/researchos/providers/library.py) 和 [报告视图](web/src/components/ReportView.vue) 接入比较表。缺失字段显示「未找到依据」，实验条件不同就写明差异。支持从一个缺口发起定向补查，并保留原报告。
- **验收用例**覆盖两篇和三篇论文、有缺失字段、指标不可比和旧版报告。每个含事实的单元格都能打开对应引文。导出与界面一致，更换 PDF 后拒绝跳转到错误版本。

## Phase 11 · 用独立样本检验研究质量

- 将 QASPER 第 6、8 题和已调试的 ReAct / Reflexion 问题留作回归。另选未参与调试的公开材料，分开报告单篇问答与多篇对比。多篇题先人工标注所需事实、出处和不可比条件。
- 按 [题集准备说明](benchmarks/README.md) 冻结输入。先用 `--dry-run` 预览预算，确认当次请求上限后再执行计费批次。不得沿用历史测试额度。普通单测使用的接口替身只验证程序行为。
- **验收时提交脱敏逐题明细**，列出总样本、失败数、证据召回、引用可定位比例、人工复核结果、耗时和模型请求量。区分 F/A1 的共享调用与新增调用。未知用量保持未知，保留失败记录，注明样本局限。

## Phase 12 · macOS 交付

选择新版本号，同步 `pyproject.toml`、`uv.lock`、`web/package.json` 和 `web/package-lock.json`。用 [构建脚本](scripts/build_macos.sh) 输出到新目录，再运行 [应用验证脚本](scripts/verify_macos.py)。源码上传与 GitHub Release 分开执行。

**安装验收**分两步进行。先在干净数据目录验证初次启动没有预填密钥或私人论文，再用隔离的旧数据副本验证升级后可打开历史记录。实测打包后的 PDF 解析、引文跳转、缺失文件提示和暂停恢复。核对包内版本、签名状态和 DMG 的 SHA-256，确认发布范围后创建新标签和 Release，保留旧版本。

## 每阶段交付前

```bash
uv run ruff check .
uv run ruff format --check .
uv run mypy src/researchos
uv run pytest -q -m "not live"
npm --prefix web run typecheck
npm --prefix web test
npm --prefix web run build
(cd web && npx playwright install chromium && npm run test:e2e)
git diff --check
```

Phase 8 本机基线为 189 项 Python 测试、8 项前端单测、11 项 Edge 端到端测试通过。重点回归 [PDF 工作流](tests/test_pdf_research.py)、[评测逻辑](tests/test_phase4_evaluation.py) 和 [论文库交互](web/e2e/library.spec.ts)。每阶段把实际执行、失败与未验证项写入 `PROGRESS.md`。提交前检查暂存区，排除 `.env`、`.connection.json`、论文原件、个人数据库、`runs/` 和 `dist/`。
