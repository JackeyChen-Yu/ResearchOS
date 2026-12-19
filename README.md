# ResearchOS

一个用 LangGraph 编排、保留逐条证据的本地研究工作流。参见 [交付与验收](docs/delivery.md) 和 [开发计划](ResearchOS_Codex_Plan.md)。

## macOS 桌面版

Apple Silicon 用户可以从 GitHub Release 下载 `ResearchOS-0.2.0-macOS-arm64.dmg`。
打开磁盘映像，将 ResearchOS 拖入「应用程序」。首次打开可直接用离线样例发起研究。
安装支持范围、预览版签名状态、模型配置和源码打包步骤见 [macOS 桌面版说明](docs/macos.md)。

## 安装

在 macOS、Linux 或 WSL 的项目根目录运行。项目使用 Python 3.12、Conda 和 uv。

```bash
conda create -n research python=3.12 pip
conda activate research
python -m pip install uv==0.14.0
uv sync --frozen --all-groups --python "$CONDA_PREFIX/bin/python"
uv run researchos --help
```

uv 以 Conda 环境的 Python 创建项目内的 `.venv`，应用依赖由 `uv.lock` 固定。

## DeepSeek V4.1 Flash

在项目根目录编辑 `.env`。如果文件还未创建，先执行 `cp -n .env.example .env`。离线运行可以跳过这一步。

```dotenv
LLM_BASE_URL=https://api.deepseek.com
LLM_MODEL=deepseek-flash
LLM_API_KEY=
```

把自己的 Key 填在 `LLM_API_KEY=` 右边。保留 `RESEARCHOS_MODE=offline` 作为默认值，需要联网时显式指定 `--mode live`。模型名使用服务端的 API ID，参见 [DeepSeek 官方模型列表](https://api-docs.deepseek.com/quick_start/pricing/)。

## 运行离线研究

```bash
uv run researchos run --mode offline --question "甲和乙哪个更好？请检查实验条件是否一致。"
uv run researchos inspect --run-id "替换为上条输出的实际运行 ID"
```

输出在 `runs/<run_id>/`。从 `report.md` 点击引用可查看证据卡。
`events.jsonl` 含检索、审查和补检决策，`snapshots.jsonl` 含原文，
`report.json` 含机器可读主张和引用。离线运行使用规则和虚构材料，禁用远程追踪。
对该语料之外的问题，离线命令可返回相关片段或报告证据不足。

`--max-tools` 限制离线检索次数，`--max-rounds` 包含初始一轮。
可用 `--corpus` 传入同格式的合成语料替换默认版本。
用 `--runs-dir` 可重定向生成目录。默认生成目录 `runs/` 和本地 `.env` 均由 Git 忽略。
本地报告与请求包含输入问题，分享前请检查内容。清理时可删除所选运行 ID 对应的目录。

## 开发者检查

```bash
uv sync --frozen --all-groups
uv run ruff check .
uv run ruff format --check .
uv run mypy src/researchos
uv run pytest -q -m "not live"
uv run researchos eval --mode offline --suite smoke
```

Python 测试默认禁用套接字。浏览器测试会在本机启动回环服务。完整检查由 [CI 工作流](.github/workflows/ci.yml) 定义。

## 运行论文检索与 DeepSeek

`papers` 生成材料清单和可定位摘要。默认优先走 arXiv，设置 `OPENALEX_API_KEY` 后改为优先走 OpenAlex。
用 `--paper-source` 可以选择优先提供方，失败时按剩余额度尝试备用提供方。用适合论文索引的关键词检索。

```bash
uv run researchos run --mode papers --paper-source arxiv --question "Reflexion language agents"
```

`live` 用配置的模型做任务拆分、工具选择、证据审查、写作和独立语义复核。
先预览数据去向与请求上限。预览不会创建运行记录或外发请求。

```bash
uv run researchos run --mode live --question "比较 ReAct 和 Reflexion 如何使用反馈" \
  --max-tools 6 --max-models 12 --max-rounds 2 --dry-run
```

移除 `--dry-run` 即发起真实请求。模型供应商接收研究问题、任务、摘录和引用复核内容。
论文提供方接收检索词和筛选条件。运行产物会在本地保存原始问题、来源和摘要。
`usage.json` 记录实际请求和服务商返回的 Token 数，费用未配置时为 `null`。
真实探测已经连通 OpenAlex 和 arXiv。DeepSeek 链路复测完成了摘要检索、报告写作和引用核验，
最终在论文调用上限处以部分报告收尾。受控真实模型对照仍待执行。参见 [离线评测和联网诊断](docs/evaluation.md)。

阶段一的三组实际报告和轨迹见 [合成实验](examples/phase1/README.md)，核心设计见
[架构](docs/architecture.md)，面试复盘见 [面试问题与实测](docs/interview.md)。

## 暂停、恢复和取消

每个运行的 `run_id` 对应一个独立的 LangGraph `thread_id`。
`runs/<run_id>/checkpoints.sqlite3` 保存图状态，`run.sqlite3` 保存操作、预算、证据账本和事件。
用 `inspect` 可查看运行状态和待审批缺口。

```bash
uv run researchos run --mode offline --question "甲和乙哪个更好？" --require-approval
RUN_ID="replace-with-run-id"
uv run researchos inspect --run-id "$RUN_ID"
uv run researchos resume --run-id "$RUN_ID" --decision approve
```

把 `RUN_ID` 设置为上一条 `run` 返回的 ID。选 `deny` 会结束后续补检，使用已有材料生成部分报告。
进程意外退出后使用 `uv run researchos resume --run-id "$RUN_ID"`。
恢复沿用原有的模型、语料快照、预算和线程，无需重新提交问题。
如果请求发出后进程在记录结果前退出，该操作保留为 `unknown`，由用量文件单列。

`uv run researchos cancel --run-id "$RUN_ID"` 请求协作取消。
运行中的任务停止派发新调用，已发请求允许结算。暂停中的任务可用普通 `resume` 完成取消后的报告。
在运行结束后删除其整个 `runs/<run_id>/` 目录，可同时清除本地报告、快照、业务库与检查点。
Phase 0–2 生成的旧报告仍可 inspect，这些运行没有 Phase 3 检查点。

## 跨任务偏好与检索经验

在 `.env` 中设置 `ENABLE_LONG_TERM_MEMORY=true` 才允许自动复用同一用户和项目的偏好与查询提示。
默认范围为 `local/default`。所有 `run` 和 `memory` 命令都可附带
`--user-id <用户>` 和 `--project-id <项目>`。

```bash
uv run researchos memory set max_tools 6 --expires-days 30
uv run researchos memory list
uv run researchos memory delete max_tools
```

预算偏好支持 `max_tools`、`max_rounds` 和 `max_model_calls`。在新任务中传入明确的 CLI 值可覆盖偏好。
对一次运行附加 `--remember` 可保存获准的查询策略和已分类的失败原因。
同一范围最多取三条未过期的相关策略作为 Planner 提示。新事实由新运行的证据核验。
经验记录可用 `memory delete <ID>` 删除。停止使用本地记忆后，可清理
`RESEARCHOS_DATA_DIR` 下的 `memory.sqlite3`。

## 运行评测

```bash
uv run researchos eval --suite smoke --mode offline
uv run researchos eval --suite dev --mode offline
uv run researchos eval --suite frozen --mode offline
uv run researchos eval --suite memory --mode offline
```

Smoke 使用源码仓库的测试及开发依赖执行 S01–S12。开发集和冻结集使用同一版本语料，
分别运行固定检索 B0、单智能体 B1、完整方案 F、关闭补检 A1 和串行 A2。
记忆专项另做 F 与 A3 的两轮对照。单题可用 `--case-id frozen-01 --strategy F` 复现。
每次运行在 `runs/evaluations/` 保存报告、逐题日志、指标和 manifest。
可用 `--out-dir` 指定独立的归档根目录。
参见 [评测方法](docs/evaluation.md) 和 [数据说明](benchmarks/README.md)。

真实模型对照使用相同冻结语料。先用 `--mode live --dry-run` 查看请求上限，
明确传入 `--allow-paid` 才执行。可选 `--judge` 对分层样本进行独立语义复核。
论文接口探测可用 `--suite connectivity --mode papers --dry-run` 预览；
授权后可用 `--previous-probe` 对比前次输出的 `per_task.jsonl`。

## 启动本机工作台

工作台使用 Vue 3、TypeScript 和 Vite 构建，由同一个 FastAPI 服务提供页面与 API。
构建需要 Node.js 22.18+ 的 22.x 或 24.12+。CI 使用 `.nvmrc` 的 22.22.0。从仓库根目录执行。

```bash
conda activate research
uv sync --frozen --all-groups
npm --prefix web ci
npm --prefix web run build
uv run researchos serve --host 127.0.0.1 --port 8000
```

打开 [本机 ResearchOS](http://127.0.0.1:8000/)。默认选择离线语料。
研究页保留运行事件与补检审批，报告页可打开证据和下载 Markdown / JSON，
评测页读取 `runs/evaluations/` 中现有归档。选择论文检索或模型研究时，先确认请求数据会外发。

可以从仓库根目录用 `npm --prefix web run dev` 开发前端，Vite 将 API 请求转给
`127.0.0.1:8000`。工作台是本机单用户服务，启动命令限制在回环地址。
多用户使用必须加入鉴权和资源归属校验。浏览器读取报告的结构化字段，文本以转义方式渲染。

前端检查：

```bash
npm --prefix web run typecheck
npm --prefix web test
npm --prefix web run build
(cd web && npx playwright install chromium)
npm --prefix web run test:e2e
```

浏览器测试会启动独立本机服务和临时数据目录。如果已有系统浏览器，可以设置
`RESEARCHOS_E2E_BROWSER` 指向其可执行文件。演示步骤见 [docs/demo.md](docs/demo.md)。

## 常见问题

| 现象 | 检查方法 |
| --- | --- |
| `uv sync` 提示 Python 版本不兼容 | 先执行 `conda activate research`，确认 `python --version` 为 3.12，再同步。 |
| `live` 报缺少模型配置或认证失败 | 检查根目录 `.env` 中的 `LLM_BASE_URL`、`LLM_MODEL` 和 `LLM_API_KEY`。同名环境变量可以覆盖文件里的配置。用 `--dry-run` 检查配置和请求范围。认证需要实际请求才能验证。 |
| 首页返回 503 | 执行 `npm --prefix web ci` 和 `npm --prefix web run build`，从源码根目录启动，或用 `serve --web-dir` 指向构建产物。 |
| Playwright 缺浏览器或系统依赖 | 在 `web` 执行 `npx playwright install chromium`；Linux CI 用 `--with-deps` 安装系统依赖。 |
| 恢复时返回 409 | 查看最新状态。运行中等待当前请求完成，待审批时明确提交批准或拒绝。 |
| 评测页没有记录 | 从源码根目录运行 `uv run researchos eval --mode offline --suite frozen`，再刷新页面。 |

归档可独立运行。源码用于开发、Smoke 和工作台构建，Python wheel 用于 CLI 与冻结语料评测。
[源码和 wheel 的复现说明](docs/delivery.md)。
