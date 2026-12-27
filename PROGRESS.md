# 开发进度

当前源码为 **0.5.0**，详见[本次合并记录](#050-跨设备合并与-macos-验证)和[开发交接](HANDOFF.md)。原开发机内部快照的编号仅用于追溯历史实验。下文 `runs/` 下的原始产物仅保存在各自开发机，可复核 [Phase 7 真实评测明细](examples/phase7/acceptance.csv)、[Phase 8 引文核对记录](examples/phase8/citations.csv)、[Phase 9.1 单题检索记录](examples/phase9/qasper-06.json) 和 [Phase 9.2 对照数据](examples/phase9/qasper-06-retrieval.json)。

## Phase 0 · 工程准备

**离线通过。** 已完整阅读任务书。初始目录只有任务书，没有 Git 元数据或适用的 AGENTS.md。

- 创建可安装的 `researchos` 包和 CLI，提供类型化配置、.env 示例、安装说明和质量工具配置。关键文件为 `pyproject.toml`、`uv.lock`、`src/researchos/config.py` 和 `src/researchos/cli.py`。
- 首次 `conda create -y -n research python=3.12 pip` 在默认沙箱中退出 1，原因是环境目录不可写。尝试项目内前缀后仍因 DNS 和 Conda 缓存权限退出 1。随后在授权下重跑默认命令，退出 0，环境建在 `/opt/anaconda3/envs/research`。
- `conda run -n research python --version` 退出 0，Python 3.12.15。`conda run -n research python -m pip install --disable-pip-version-check uv` 退出 0，uv 0.14.0。
- `uv sync --all-groups --python /opt/anaconda3/envs/research/bin/python` 退出 0，生成锁文件并从空项目虚拟环境安装成功。
- `uv run researchos --help` 退出 0。阶段专项 `uv run pytest -q tests/test_config_cli.py` 首次退出 0，3 通过、0 失败、0 跳过。
- 真实 CLI 校验 `MAX_ROUNDS=bad uv run researchos run --mode offline --question '甲和乙哪个更好？'` 按预期退出 2，错误指出了 `MAX_ROUNDS`。已创建本地 `.env`，DeepSeek 地址和 `deepseek-flash` 已填写，Key 留空。

## Phase 1 · 研究闭环

**离线通过。** LangGraph 1.3.5 编排 Planner、Researcher、Critic、Writer、Verify 和 Publish。
用类型化状态传递计划与证据 ID，保留原文快照，并按缺口查询追加计划。
报告包含来源、字符定位、合成范围和采集时间。引用验证失败后允许修复一次。

### 实际执行

各条 uv 检查使用 `UV_CACHE_DIR="$PWD/.uv-cache" UV_OFFLINE=1`，并从 Conda `research` 使用 uv。

| 实际命令 | 结果 |
| --- | --- |
| 在空项目虚拟环境重新执行 `uv sync --frozen --all-groups --python /opt/anaconda3/envs/research/bin/python` | 退出 0，按锁安装 52 个包 |
| `uv lock --check` | 退出 0 |
| `uv run ruff check .` | 退出 0 |
| `uv run ruff format --check .` | 退出 0 |
| `uv run mypy src/researchos` | 退出 0，15 个源文件通过 |
| `uv run pytest -q -m 'not live'` | 退出 0，25 通过、0 失败、0 跳过 |
| `uv run researchos run --mode offline --question '甲和乙哪个更好？请检查实验条件是否一致。'` | 退出 0，运行 ID `5de178fb-324b-45d8-80cb-8fff7e91c23e` |
| `uv run researchos inspect --run-id 5de178fb-324b-45d8-80cb-8fff7e91c23e` | 退出 0，读取真实的报告和轨迹位置 |
| `uv build --wheel --out-dir dist` | 退出 0，检查 wheel 包含三份合成语料且未打包 `.env` 或 uv 缓存 |

首轮全目录 Ruff 误扫工作区内的临时依赖缓存，首轮 mypy 报 12 项构造器类型问题。
随后排除缓存、启用 Pydantic 的 mypy 插件、重新安装依赖并修复 URL 类型。上表是修复后结果。

三个反事实变体的机制验证保留在 [工作流测试](tests/test_workflow.py) 中。

## Phase 2 · 多智能体与联网

**离线及 HTTP mock 验收通过。真实研究接口连通性单独待验。**
开发前运行 `uv run pytest -q -m 'not live'`，退出 0，25 项原有测试全部通过。

- 主图通过 LangGraph Send 按任务依赖和并发上限派发。Researcher 子图执行选择、校验、检索、观察和提交。合并节点按稳定任务 ID 登记成果。关键文件为 `graph/workflow.py` 和 `graph/researcher.py`。
- DeepSeek 官方端点通过 Chat Completions 提供原生工具调用。兼容端点支持经 Pydantic 校验的 JSON 动作。Writer 和独立语义复核各有角色提示与输入权限。关键文件为 `providers/chat.py` 和 `providers/papers.py`。
- OpenAlex 倒排摘要、arXiv Atom、每提供方限流/超时/缓存、证据去重、文献线索与三种模式在 `tools/papers.py`、`evidence/ledger.py` 和 CLI 接入。每个 worker 本阶段执行一次论文检索，结构校验可要求模型修正一次。

### 实际执行

| 命令 | 结果 |
| --- | --- |
| `uv lock`，随后 `uv lock --check` 和 `uv sync --frozen --all-groups` | 均退出 0。首次纯离线锁解析因新增 HTTPX 直接依赖缺少 PyPI 索引缓存退出 1，已通过访问 PyPI 解析修复 |
| `uv run ruff check .` 与 `uv run ruff format --check .` | 均退出 0 |
| `uv run mypy src/researchos` | 退出 0，19 个源文件通过 |
| `uv run pytest -q -m 'not live'` | 退出 0，37 通过、0 失败、0 跳过 |
| `uv run researchos run --mode live --question "比较 ReAct 和 Reflexion 如何使用反馈" --max-tools 6 --max-models 12 --max-rounds 2 --dry-run` | 退出 0。读取当前已配置的 Key，显示请求去向和上限，全程无外发 |
| `uv run researchos run --mode papers --paper-source arxiv --question "Reflexion language agents" --dry-run` | 退出 0。只预览 arXiv 去向，模型请求上限为 0 |
| `uv run researchos run --mode offline --question "甲和乙哪个更好？请检查实验条件是否一致。"` | 退出 0，运行 ID `e63a3d31-a4eb-4e0d-b550-aa4178ae8ab5` |
| `uv run researchos inspect --run-id e63a3d31-a4eb-4e0d-b550-aa4178ae8ab5` | 退出 0，实际事件（`runs/e63a3d31-a4eb-4e0d-b550-aa4178ae8ab5/events.jsonl`）显示先派发两项初始任务，再派发一项补检 |

### S01–S05

| 用例 | 实际断言 |
| --- | --- |
| S01 | 同步屏障确认两个无依赖 worker 同时工作。依赖任务等待两者完成，前置无证据时显式跳过 |
| S02 | 三个离线语料变体经过新图仍通过。模拟 live 第一次 Critic 给出具体缺口，补检保留原证据 |
| S03 | OpenAlex/arXiv 同 DOI 或同 arXiv 来源计作一项独立证据，版本快照分别保存 |
| S04 | 保留方向相反的两条来源和限制，报告没有消去分歧 |
| S05 | 篡改片段和虚构 ID 均失败。引用可定位但语义相反的事实，以及伪装成局限的无据事实，均在一次修复后剔除 |

模拟响应只用于测试接口、路由与结构校验。真实模型、OpenAlex 与 arXiv 的当日连通性、费用和报告质量没有实测结果。
Phase 3 从 `uv run pytest -q -m 'not live'` 开始，继续 SQLite 检查点、持久化调用账本、限额重试、回退和进程恢复。
参见 [Phase 2 架构](docs/architecture.md)。

## Phase 3 · 可靠性

**离线和 HTTP mock 验收通过。** Phase 2 基线运行 `pytest -q -m 'not live'` 退出 0，37 项通过。
Phase 3 加入真实 SQLite Checkpointer、持久化操作账本、并发预算和 Token 预留、协作取消、
限额重试、论文提供方回退、LangGraph 审批、范围记忆及日志脱敏。
核心代码在 `src/researchos/persistence/`、`src/researchos/graph/workflow.py` 和
`src/researchos/service.py`。本地长记忆支持三个明确保存的预算字段，以及经核验的查询提示。

初次整合中，检查点序列化无法处理报告的 Pydantic URL，论文请求拆分后也有两处旧变量引用。
已使用 JSON 兼容的 URL 字段序列化修正，并复跑原有与新增测试。

### 实际执行

| 命令 | 结果 |
| --- | --- |
| `uv sync --all-groups` | 退出 0，更新 `uv.lock`，安装 `langgraph-checkpoint-sqlite` 3.2.0 |
| `uv lock --check` 与 `uv sync --frozen --all-groups` | 均退出 0 |
| `uv run ruff check .`、`uv run ruff format --check .`、`uv run mypy src/researchos` | 均退出 0，25 个源文件通过类型检查 |
| `uv run pytest -q -m 'not live'` | 退出 0，60 通过、0 失败、0 跳过 |
| `uv run pytest -q tests/test_phase3_recovery.py -k s09 --basetemp runs/phase3-recovery.LC1R9r` | 退出 0，两个真实进程恢复用例通过，4 个同文件的用例由筛选排除 |
| `uv run researchos --help` | 退出 0，显示 run、inspect、resume、cancel、memory |
| CLI 用 `run --mode offline --require-approval` 后执行 `inspect`、两次 `resume --decision deny` | 均退出 0，同一线程从等待审批变成部分完成；两次拒绝的响应一致，保留首轮证据 |
| `uv run researchos run --mode live --question '比较 ReAct 和 Reflexion 如何使用反馈' --max-tools 6 --max-models 12 --max-tokens 50000 --dry-run` | 退出 0，只显示数据去向、请求上限和 Token 预留上限 |

### 机制验收

| 用例 | 实际结果 |
| --- | --- |
| S06 | OpenAlex 模拟 429 后按 Retry-After 退避，第二次请求成功，外部尝试计 2 次 |
| S07 | 主源模拟持续超时，第 3 次外部尝试切至 arXiv 并保留实际来源与原始错误 |
| S08 | 模拟两提供方均无结果，返回证据不足，无虚假引文 |
| S09 | 在本地结果已提交但节点尚未返回时强制结束子进程，恢复后不重复已完成搜索；在模拟外部请求已发出但无本地结果时强制结束子进程，恢复后该操作为 unknown 且未重发 |
| S10 | 三个就绪任务剩 1 次额度时实际只发出 1 个模拟外部请求 |
| S11 | 带越权操作指令的外部摘要在工具权限校验中无法新增工具，日志和 SQLite 不包含测试密钥或本地私有路径 |
| S12 | 拒绝审批并重放不追加事件、不重复审批或检索，保留首轮证据 |
| 记忆专项 | 7 组两轮预算用例覆盖继承、明确覆盖、未启用、用户隔离、项目隔离、过期和删除；另外验证经验按相关度与时间选取并显式授权保存 |

实际产物见 审批报告（`runs/phase3-approval/ab004512-a5ec-4a1f-bc2b-614ac398bc0f/report.md`）、
审批轨迹（`runs/phase3-approval/ab004512-a5ec-4a1f-bc2b-614ac398bc0f/events.jsonl`）、
本地恢复轨迹（`runs/phase3-recovery.LC1R9r/test_s09_sigkill_after_tool_co0/runs/8ad120bf-8cb8-4644-a997-6c61ed651d5b/events.jsonl`）
和 未知外部操作用量（`runs/phase3-recovery.LC1R9r/test_s09_uncertain_external_re0/runs/cb42fc74-a885-4305-872c-34c08836eaef/usage.json`）。
外部请求用 MockTransport 注入，未使用真实 API 进行连通性或计费验证。

Phase 4 从 `uv run pytest -q -m 'not live'` 开始。正式评测入口、基线、消融和冻结数据集按计划在 Phase 4 实施。

## Phase 4 · 正式评测

建立评测 CLI、公开题目和评分标签分离、基线与消融、按题配对统计、用量和人工复核入口。
现行评测仅使用真实模型和论文材料，参见 [Phase 7 评测方法](docs/evaluation.md)。

## Phase 5 · 产品展示

**本机验收通过。真实 DeepSeek 鉴权和响应通过，联网研究端到端未通过。**
工作台支持研究和报告浏览。FastAPI 与 CLI 共用研究服务，SSE 推送已落盘事件并支持 Last-Event-ID。
报告可查看逐条证据、字符定位和核验状态，可下载 Markdown / JSON。审批、取消和恢复已接入。
服务在回环地址运行，模型研究及论文检索从界面发起时需明确同意外发。
关键文件为 `src/researchos/api/`、`web/src/`、`web/e2e/workbench.spec.ts`。

### 实际执行

| 命令或动作 | 结果 |
| --- | --- |
| `uv sync --all-groups` 后 `uv lock --check` 和 `uv sync --frozen --all-groups` | 全部退出 0，安装并锁定 FastAPI、Uvicorn |
| `uv run ruff check .`、`uv run ruff format --check .`、`uv run mypy src/researchos` | 全部退出 0，40 个源文件通过类型检查 |
| `uv run pytest -q -m 'not live'` | 退出 0，76 通过、0 失败、0 跳过 |
| 校验 Node.js 22.22.0 官方 darwin-arm64 安装包，`npm --prefix web ci --offline` | 均退出 0。Node 安装在项目本地目录，npm 使用锁文件 |
| `npm --prefix web run typecheck`、`npm --prefix web test`、`npm --prefix web run build` | 均退出 0，前端单元测试 4 通过 |
| `npm --prefix web run test:e2e -- --output runs/phase5-browser-final` | 使用本机 Microsoft Edge，退出 0，3 通过。覆盖任务派发、引用、下载、审批拒绝、取消恢复和 390px 移动端布局 |
| `researchos serve --host 127.0.0.1 --port 8000` | 已启动，回环 GET 实际读取到首页和 API 配置 |

浏览器验收截图见 桌面工作台（`runs/phase5-browser-final/workbench-desktop-run-stre-2438b-tion-and-downloads-a-report/desktop-workbench.png`）、
证据抽屉（`runs/phase5-browser-final/workbench-desktop-run-stre-2438b-tion-and-downloads-a-report/desktop-evidence.png`）。
第一次普通沙箱 curl 无法访问回环地址，随后在本机回环权限下读取首页和配置成功。
浏览器验收全程只访问本机离线运行。

### 经授权的真实联网运行

先运行 `researchos run --mode live --max-tools 4 --max-models 12 --max-rounds 2 --max-tokens 65000 --dry-run`，
确认只发送公开 ReAct / Reflexion 问题、检索词和摘要片段。随后在相同限制下执行该次真实运行。
运行 ID 为 `c71d04de-f8c9-4f5f-9aad-861b7da1ea4a`。

- 首次执行退出 2。DeepSeek 返回了两份有效 JSON，但在各任务上附加展示用 `title`，严格校验拒绝。
  仅兼容该展示字段后，用 `researchos resume --runs-dir runs/phase5-live --run-id c71d04de-f8c9-4f5f-9aad-861b7da1ea4a` 恢复同一运行，复用已持久化的规划响应，未扩大额度。
- 恢复退出 0，最终报告为 `insufficient_evidence`。模型在工具选择时多次返回两条建议，
  当时的单动作校验拒绝了整批建议，实际没有发出论文请求。
- 在同一模型回复含多条建议时，现实现会检查全部工具名均获许可，只选第一项执行参数校验。
  已通过 HTTP mock 回归验证。此次授权的模型额度已耗尽，因此未另发真实请求验证修复。
- 实际累计 12 次 DeepSeek 请求，9,781 输入 Token、5,599 输出 Token，论文请求 0 次，费用未知。
  报告（`runs/phase5-live/c71d04de-f8c9-4f5f-9aad-861b7da1ea4a/report.md`） ·
  实际用量（`runs/phase5-live/c71d04de-f8c9-4f5f-9aad-861b7da1ea4a/usage.json`） ·
  事件（`runs/phase5-live/c71d04de-f8c9-4f5f-9aad-861b7da1ea4a/events.jsonl`）。

Phase 6 进入交付复现、部署边界说明和验收清理。当前剩余线上项为论文接口连通性和修复后的真实端到端复验。
参见 [架构](docs/architecture.md)、[三分钟演示](docs/demo.md)。

### 2026-12-19 真实联网复测

按用户授权执行公开的 ReAct / Reflexion 验收。模型最多 12 次，端到端论文请求最多 4 次，
另做 2 次独立论文连通性探测。先执行两个 dry-run，均退出 0，确认数据去向和额度。

| 检查 | 真实结果 |
| --- | --- |
| `researchos eval --suite connectivity --mode papers --allow-paid --out-dir runs/online-verification` | 退出 0。OpenAlex 和 arXiv 各 1 次请求，均成功。分别返回 3 项和 1 项来源，均含摘要，均命中 ReAct |
| `researchos run --mode live --max-tools 4 --max-models 12 --max-rounds 2 --max-tokens 65000` | 退出 0，ID `56432f0a-c8ce-4adf-8242-7660952b94c6`。8 次模型请求、4 次论文请求。两篇原论文摘要均已落盘，Critic 完成审查，旧写作节点两次均用完 1,600 输出 Token 并被截断 |
| 提高 Writer 输出上限并精简提示，复制该运行的 SQLite 检查点和预算账本后仅从 Writer 恢复 | 退出 0。额外 2 次模型请求、0 次论文请求，完成写作与语义复核；两条发布引用均回溯到冻结的原论文摘要 |
| 最终记录 | 端到端累计 10 次模型请求、4 次论文请求。输入 16,068 Token，输出 6,651 Token，实际费用未核对。状态为 `partial`，停止原因是 `tool_budget` |

Writer 的上限改为 3,600 输出 Token，Verifier 为 2,400，预留使用各自实际发送的上限。
模型写作失败时，程序生成的原文摘录继续经过证据结构校验，原文中出现 URL 不再误删摘录。
Ruff、格式检查、mypy 与全量 `pytest -q -m 'not live'` 均退出 0，78 项测试通过。

连通性结果（`runs/online-verification/connectivity-20261219T065019Z-360c4d9b/summary.md`） ·
原始截断报告（`runs/online-verification/live/56432f0a-c8ce-4adf-8242-7660952b94c6/report.md`） ·
复测报告（`runs/online-verification/writer-recheck/56432f0a-c8ce-4adf-8242-7660952b94c6/report.md`） ·
累计用量（`runs/online-verification/writer-recheck/56432f0a-c8ce-4adf-8242-7660952b94c6/usage.json`）。
本次是一次应用链路验收，Phase 4 系列的真实模型对照评测仍未执行。

## Phase 6 · 交付

状态为本机离线验收通过。真实模型与论文接口沿用上轮诊断记录，本阶段未发起计费请求。

增加 [无密钥 CI](.github/workflows/ci.yml)、[源码归档脚本](scripts/package_release.py)、[交付手册](docs/delivery.md) 和
[可携带验收产物](examples/phase6/README.md)。更新 README 常见问题、三分钟演示、评测和面试复盘。
源码 ZIP 与 CLI wheel 交付在 `dist/phase6/`。云端服务的用量记录只含统计。完整本机归档保存在 `runs/`。

| 实际命令 | 退出码与结果 |
| --- | --- |
| `uv sync --frozen --all-groups --python "$CONDA_PREFIX/bin/python"` | 首次从 base 启动退出 2，解释器为 3.14。激活 `research` 后从新解压目录退出 0，使用 Python 3.12.15 并新装 61 个包 |
| `uv run researchos --help`，README 的 `run`、`inspect`、`resume --decision approve` | 均退出 0。默认研究完成，待审批的独立运行恢复并完成 |
| `uv run ruff check .`、`uv run ruff format --check .`、`uv run mypy src/researchos`、`uv run pytest -q -m 'not live'` | 均退出 0。78 项通过，0 项失败 |
| `npm --prefix web ci --offline`、`run typecheck`、`test`、`run build`、`run test:e2e` | 均退出 0。4 项前端单测与 3 项 Edge 浏览器测试通过。锁定的 `lucide-vue-next` 有上游弃用提示 |
| `uv build --wheel`、`uv export --frozen --no-dev --no-emit-project`、`uv pip sync`、`uv pip install --no-deps` | 均退出 0。独立安装的 wheel 从源码树外完成 CLI 研究 |

## 0.2.0 · macOS 桌面版

- 使用 AppKit 和 WebKit 提供原生窗口、菜单及导出对话框。Vue 工作台改用 macOS 系统字体、可收起边栏、分段控制与明暗外观。参见 [AppKit 启动器](macos/ResearchOS.swift) 和 [桌面版说明](docs/macos.md)。
- [桌面后端](src/researchos/desktop.py) 复用原有研究与证据图，使用动态回环端口和每次启动生成的会话凭证。应用使用独立的 Application Support 目录，退出时关闭启动管道。
- 本机 macOS 27.0.1 arm64 实测。Ruff、格式检查、mypy、79 项 Python 测试 均通过。Vue 类型检查、4 项前端单测、4 项 Edge 端到端测试及 Vite 构建均通过。
- 编译调试时修正了图标的位图参数。最终构建使用 `bash scripts/build_macos.sh dist/macos-release`，通过 app 签名结构和 DMG 校验。候选 DMG 挂载后复制到临时位置，包内服务实际完成研究、可定位引用与报告下载，AppKit 窗口实际显示工作台。原始日志在 `runs/macos-validation/`。
- 最终 DMG 再次独立挂载，包内服务通过启动、访问控制、离线研究、引用核验、导出和退出验收。原生窗口提交的离线运行达到 `evidence_sufficient`，发布 3 条引用。
- [GitHub v0.2.0](https://github.com/JackeyChen-Yu/ResearchOS/releases/tag/v0.2.0) 已公开，DMG 和校验文件的远端大小与 SHA-256 摘要均核对一致。[托管离线 CI](https://github.com/JackeyChen-Yu/ResearchOS/actions/runs/50463350690) 已通过。部署目标为 macOS 14、Apple Silicon。当前证书列表无 Developer ID，交付为临时签名的预览版，未执行 Apple 公证或真实 API 运行。

## 0.3.0 · 客户端设置与在线研究

- 按 [桌面版产品大纲](docs/product-outline.md) 重做主流程。客户端可保存及导入模型连接、测试服务并读取模型列表。密钥由 macOS 钥匙串保存。研究报告和论文检索均运行模型研究图，历史记录与报告归入各自任务。
- 桌面默认 4 轮、12 次检索和 24 次模型请求。高级选项支持 1–6 轮。研究任务保存来源、时间范围及排序，OpenAlex 提供的引用次数与获取日期随证据保存。进度区可折叠长计划和证据缺口。
- Ruff、格式检查、mypy、81 项 Python 测试通过。Vue 类型检查、4 项单测与 4 项浏览器端到端测试通过。模拟接口测试覆盖论文检索触发模型规划、选源、审查、写作和引用复核。本阶段的模型请求验证使用模拟接口。
- 本地构建为 `dist/macos-030/ResearchOS-0.3.0-macOS-arm64.dmg`。挂载、SHA-256、应用签名校验、包内服务测试及独立模拟凭证的实际钥匙串读写均通过。日志位于 `runs/macos-030-validation/`。

## 0.3.1 · 研究历史和精确日期检索

- 研究历史支持确认后删除单条记录。队列内或持有执行锁的任务会拒绝删除。浏览器覆盖取消删除与确认删除，API 测试验证对应记录消失且其他记录仍可打开。
- 固定研究基准日并解析「近三个月」等相对时间。arXiv 与 OpenAlex 接收明确的日期参数，具有精确日期窗口的任务过滤缺少日期或超出区间的候选。补检、任务详情和报告共用保存下来的区间。
- 重写 README，更新 macOS 使用说明与 0.3.1 发布说明。Ruff、格式检查、mypy、89 项 Python 测试、4 项前端单测和 5 项浏览器端到端测试已通过。模型调用验证使用模拟接口。日志与打包验证产物位于 `runs/macos-031-validation/`。
- 从最终 DMG 挂载安装副本，通过签名、页面资源与包内历史删除验收。Git HTTPS 传输超时后使用 GitHub REST API 写入相同的源码树并快进 `main`，发布提交为 `47a81dac228334626d0346cf68b51fbf59939927`。[公开预览 v0.3.1](https://github.com/JackeyChen-Yu/ResearchOS/releases/tag/v0.3.1) 的两个资产与本地 SHA-256 一致。[GitHub Actions](https://github.com/JackeyChen-Yu/ResearchOS/actions/runs/50470361152) 已通过。

## 0.3.2 · 设置页模型检测

- 「读取模型」和「验证模型输出」分别处理配置校验、HTTP 错误、服务端响应体和模型输出。结构化验证沿用研究请求的响应结构，区分空白、截断、非 JSON 和内容校验失败。每次点击只发送一次验证请求。
- 102 项 Python 测试、4 项前端单测、5 项浏览器端到端测试通过。模型验证回归使用模拟响应，不消耗用户的 DeepSeek 额度。
- 本地安装包位于 `dist/macos-032/ResearchOS-0.3.2-macOS-arm64.dmg`，打包与验证日志位于 `runs/macos-032-validation/`。

## 0.3.3 开发构建 · macOS 本地连接配置

- 移除原生启动器和后端的钥匙串集成。客户端将连接设置写入应用数据目录的 `.connection.json`，通过权限为 `0600` 的临时文件原子替换。设置 API 仅返回密钥是否已配置，旧 `.env` 仍可在设置页导入。
- Ruff、格式检查、mypy、104 项 Python 测试、4 项前端单测及 5 项浏览器端到端测试通过。回归测试覆盖重新加载、切换服务商清除旧密钥、保存失败保留旧配置和拒绝符号链接。测试没有请求真实模型。
- 本地安装包位于 `dist/macos-033/ResearchOS-0.3.3-macOS-arm64.dmg`。从 DMG 挂载复制后，应用签名、DMG 校验和、设置保存、文件权限、引用核验、导出和删除单条历史记录均通过验证。构建验证记录位于 `runs/macos-033-validation/`。

## 0.3.2 发布构建 · macOS 本地连接配置

- 将移除钥匙串的开发构建重新编号为 0.3.2，统一源码、锁文件、应用包和 DMG 版本，并更新 README 与发布说明。
- Ruff、格式检查、mypy、104 项 Python 测试、Vue 类型检查和 4 项前端单测通过。从最终 DMG 挂载复制得到的应用通过签名、包内版本、设置保存、文件权限、引用、导出和历史删除验证。发布安装包为 `dist/macos-032/ResearchOS-0.3.2-macOS-arm64.dmg`，构建与检查记录位于 `runs/macos-032-release-validation/`。

## 0.4.0 · 论文库、PDF 精读和报告追问

- 将 Python、前端和应用包版本统一为 0.4.0。Apple Silicon 本地安装包位于 `dist/macos-040/ResearchOS-0.4.0-macOS-arm64.dmg`，最低支持 macOS 14。
- 157 项 Python 测试、7 项前端单测及静态检查通过。挂载最终 DMG 后验证了 SHA-256、应用签名、架构和包内版本。使用包内服务与界面资源验证了导入论文、渲染和搜索 PDF、带引用的报告追问，使用临时数据和离线研究。验证记录位于 `runs/macos-040-validation/`。

## 真实论文消融评测

- 下载并核对 QASPER 官方测试集校验和，冻结 20 道英文论文问答，其中 12 道为单段取证、8 道为多段综合。真实论文段落、原始链接、独立评分标签及上游题目 ID 随题集归档。
- 修复真实论文 URL 的 LangGraph 检查点序列化，新增引用回溯回归测试。158 项 Python 测试、Ruff 和 mypy 通过。
- DeepSeek 正式重跑完成 60 份报告，系统错误为 0。F 和 A1 各通过 7/20，B1 通过 8/20，配对区间均包含零。正式运行使用 422 次模型请求，首轮异常使用 137 次，两轮合计 559 次。报告与题集位于 `runs/real-evaluation/`。
- 补齐 B0、A2、A3 的真实论文对照。B0 为 3/20。A2 与同首轮计划的并行 F 均通过 5/20，并行组端到端 P50 为 7.11 秒，串行组为 8.13 秒。记忆专项第二轮 F 和 A3 均为 3/6，F 在 4 组读到了首轮提示，A3 为 0 组。
- 78 次新增 DeepSeek 任务均生成报告，模型请求 437 次，其中暖身 43 次，低于新增授权上限 662 次。初始计划复用的回归测试通过，共 159 项 Python 测试。题集和对照报告保存在 `runs/real-evaluation/extensions-datasets.zip` 与 `runs/real-evaluation/extensions/report.md`。

## macOS 启动加速

- Python 后端改用 PyInstaller 目录封装，作为签名后的后台助手随应用分发。启动时直接加载随包展开的依赖。原生启动器继续通过进程管道接收本地服务就绪信号。
- 同机交替各测两次，从启动后端到本地服务就绪的耗时中位数从 20.78 秒降至 0.73 秒。159 项 Python 测试通过。试验 DMG 已通过校验和、签名、设置、论文库、PDF 搜索和报告追问验证。
- 本地试验包位于 `dist/macos-040-fast-start/ResearchOS-0.4.0-macOS-arm64.dmg`，验证记录位于 `runs/macos-startup-validation/`。

## 客户端模型预设与研究页文案

- 首次启动的模型 ID 留空。可以先保存服务地址和密钥，读取模型列表，再选择模型。验证模型输出和发起研究均要求已保存模型。
- 移除研究页交付物下方的重复说明。160 项 Python 测试、7 项前端单测和 10 项浏览器端到端测试通过。本地 DMG 已验证签名、设置与研究流程，位于 `dist/macos-040-settings/ResearchOS-0.4.0-macOS-arm64.dmg`。

## 0.4.1 · 连续阅读和资料范围设置

- PDF 改为上下连续阅读，按需渲染视口附近的页面。支持 macOS 触控板捏合、搜索定位、带页码摘录和滚动进度恢复。
- 资料来源统一在设置中保存，旧配置默认继续启用 arXiv。解读、追问和恢复运行由操作按钮触发，移除重复的联网确认勾选与研究页提示。
- 160 项 Python 测试、7 项前端单测、10 项浏览器端到端测试通过。从最终 DMG 验证了签名、包内版本、设置和研究闭环。浏览器测试覆盖滚动、搜索定位、模拟捏合和原生事件桥接的网页接收端。

## Phase 7 · 真实模型评测与补检修复

- 删除合成评测题库、专用机制和记忆评测、评测归档页及 API、CI 评测步骤、打包资源和本机生成的 21 组旧评测。保留研究历史、真实实验记录、常规单元测试及进程恢复测试。`eval` 的问答对照只接受已发布论文题集和 `live` 模式。
- [调度器](src/researchos/graph/workflow.py) 按剩余调用数分配首轮并发名额，预留审查、补检、写作和核验。补检计划、实际执行、新增证据和所需证据增益分开统计。B1 检查决策轮次，并与 F 共用段落检索分词、匹配和结果上限。
- 同一题同一次重复的 F 与 A1 共用真实首轮快照，逻辑预算包含已共享的调用和时间，用量只累加实际新增请求。评分同时报告严格匹配和受引用约束的英文词形归一化。
- 第一次真实验收（`runs/phase7-live/frozen-20261226T060928Z-8ab3ef40/summary.md`） 使用 QASPER 第 6、8 题，F、A1、B1 共 6 次尝试。第 6 题 F 在 9 次调用上限内实际补检一次，新增一段材料，仍缺所需证据。第 8 题初审返回多余右花括号，A1 无可复用快照，另有 B1 输出截断。保留首次异常记录。
- 修复单个多余右花括号的严格校验、审查失败的快照复用和 B1 的输出上限。第 8 题复测（`runs/phase7-live/frozen-20261226T061408Z-d826913f/summary.md`） 的 3 次任务系统错误为 0。三组均找齐证据，严格规则仅 B1 通过，归一化规则三组通过。
- 两批真实 DeepSeek 对话请求共 27 + 16 = 43 次，输入 111,031、输出 16,500 Token，未请求外部论文接口。费用以服务商账单为准。首次归档有一项无用量，已按逐任务记录与账本核对。未执行人工盲审或独立评审模型。仅用于问题复现和功能验收，未重跑完整题集。[复现命令与指标说明](docs/evaluation.md)
- [第 6 题事件摘录](examples/phase7/supplement.csv) 保留首审、工具返回、补检新增、复审与报告状态的原事件编号。对首次运行的两条真实审查响应，原始 JSON 校验失败，仅移除末尾一个多余的 `}` 后均通过完整 `Review` 校验。此验证未重发模型请求。写作失败保留的原文摘录不参与答案命中。
- 重新构建 QASPER 后，20 题的公开问题、论文段落及评分标签 SHA-256 与历史真实评测一致。两题三方案预算预览上限为 54 次。B0、A2、A3 的扩展脚本也已验证预算预览，未发起新批次。

### 验证命令与结果

| 检查 | 结果 |
| --- | --- |
| `uv lock --check`、`ruff check .`、`ruff format --check .`、`mypy src/researchos` | 依赖锁和静态检查通过 |
| `python -m pytest -q -m "not live"` | 171 项通过。覆盖低预算和重试、配对用量、轮次、异常响应、来源校验、停用旧评测入口和进程恢复 |
| `npm --prefix web run typecheck`、`npm --prefix web test`、`npm --prefix web run build` | 类型检查通过，7 项单测通过，构建成功。PDF.js 延迟加载分块超过 500 kB，Vite 提示体积警告 |
| `npm --prefix web run test:e2e` | 本机 Edge 10 项通过。覆盖设置、研究、引用、论文库、PDF 连续阅读、追问和历史管理 |
| `uv build --wheel --out-dir runs/phase7-validation/wheel` | 构建成功，维持原版本号，未打包或发布新 DMG |
| `python scripts/package_release.py --output runs/phase7-validation/researchos-phase7-source.zip` | 源码归档和 wheel 已检查，未发现已配置密钥、运行库、旧评测模块、题库或历史测试归档 |
| 真实调用和清理复核 | 两批 8 份报告的请求次数与 SQLite、事件日志一致。80/80 对引用可定位。另 1 次尝试在复制首轮状态时失败，未生成报告。`runs/` 下的旧评测套件清单剩余 0 份 |

当前限制是第 6 题未收齐证据，两道问题已用于调试。后续质量验证应另选未参与调试的论文，按题配对、预先锁定预算与评分方法，复核严格评分和归一化评分发生分歧的样本。

## Phase 8 · 论文库全文研究与跨论文对比

**已实现并完成验收。** 论文库 → 全文研究支持 1–3 篇带文字层的 PDF。关键词查找只用本机索引。开始研究后，真实模型参与规划、审查、写作和独立核验。模型接收研究问题、论文标题、命中的原文及其页码和研究过程中产生的结构化信息。范围内无命中时不会改查外部服务。[演示与面试要点](docs/demo.md#用两篇-pdf-演示证据核验)

- [分页检索](src/researchos/tools/pdf_index.py) 保留物理页序，空白页不入索引。文件摘要与解析版本控制 SQLite 缓存。每个片段最多 900 个字符，页内分段，中文双字与英文词分别参与 BM25。每篇有命中的论文先取最佳片段，然后按分数填满候选。
- [LangGraph 工作流](src/researchos/graph/workflow.py) 继续使用 StateGraph 与 Send。检索工具限定为 `search_local`，补检预留复审、写作和核验。客户端每次默认最多 3 轮、8 次本机检索、8 次模型请求，受服务配置约束。多篇研究需覆盖全部所选论文，且至少有一条通过核验的主张同时引用多篇。缺口可触发一次重写，仍不满足时标为部分完成或证据不足。
- [证据账本](src/researchos/evidence/ledger.py) 将论文、页面快照和引文分别编号。页面快照记录原文与页码，定位使用页内字符区间和可选章节提示。同一 PDF 的多处摘录只算一个来源。前端研究提交、预览和恢复按文件 SHA-256 核对版本。历史快照可在原件删除后查阅，移除全文缓存不会删除研究历史。

### 真实验收

- 独立数据目录仅放入 [ReAct](https://arxiv.org/abs/2210.03629) 和 [Reflexion](https://arxiv.org/abs/2303.11366) 两篇公开论文，分别 33 和 19 页，52 页均成功提取文本。问题为「对比 ReAct 和 Reflexion 怎样使用环境反馈，以及反馈能否在不同尝试之间保留。请引用两篇论文的方法段落说明差异。」
- 首次运行（`runs/phase8-validation/runs/f91f5284-dd88-49ef-9b16-7104f674fead/usage.json`） 3 次请求，审查与写作在约 25 秒时未收到可确认的结果，保留 `unknown_operation` 和原文摘录。请求已计数，两次缺失的 Token 和费用没有填零。
- 为 PDF 研究将单次读取等待上限调到 70 秒，仍受运行总时限约束，缩减重复上下文。预留剩余 5 次请求后，第二次运行（`runs/phase8-validation/rerun/ac333c4b-52e2-4017-85be-6e8e23c6dbe3/report.md`） 实际使用 4 次，模型 `deepseek-flash` 返回 9,304 输入和 1,897 输出 Token，4 次本地检索，1 轮完成，用时约 126 秒。两次合计发起 7 次模型请求，研究流程未调用外部论文接口。费用以服务商账单为准。[逐请求数据](examples/phase8/requests.csv)
- 第二次运行的 [7 条独立引文](examples/phase8/citations.csv) 全部通过账本校验，在 Edge 中逐一从报告跳至对应 PDF 页。另核对了 ReAct 第 3、33 页和 Reflexion 第 4 页的原页渲染。一次正文提取将商品重量 `0.42 Ounce` 误判为标题，已缩紧编号规则并添加测试。后续改动未重写历史报告，页码以 PDF 物理页为准。
- 此验收只验证单题研究流程、文件版本和引用定位。模型对主张的语义核验不等同于人工准确率。扫描件需要先做 OCR，双栏、图表和公式仍可能出现提取顺序错误。

### 工程验证

| 检查 | 结果 |
| --- | --- |
| `uv lock --check`、`ruff check .`、`ruff format --check .`、`mypy src/researchos` | 依赖锁与静态检查通过 |
| `python -m pytest -q -m "not live"` | 189 项通过，新增 18 项测试，覆盖版本阻断、缓存清理、错误文件、原文篡改、私有数据范围、跨论文缺口及审批恢复 |
| `npm --prefix web run typecheck`、`npm --prefix web test`、`npm --prefix web run build` | 类型检查与构建通过，8 项单测通过。PDF.js 按需加载，Vite 提示该分块超过 500 kB |
| `npm --prefix web run test:e2e` | Edge 11 项通过。增加 PDF 替换后快照查看用例，发现只读预览仍挂载隐藏解读框，修复后整套复测通过 |
| 独立核对原件 | 重新从原 PDF 提取文本并按页码与字符区间截取，7/7 与已保存原文完全一致。修正分段后 52 页生成 254 个候选片段。修正后仅重新运行本地检索、自动化回归和已存报告的原页跳转 |
| `uv build --wheel` 与干净环境安装 | 本机缓存不足以进行无锁解析，改用 `uv sync --frozen --no-dev --no-install-project` 安装锁定依赖后安装 wheel。`uv pip check` 通过，已安装的包成功解析并检索两份原件。此次未更改发行版本或发布 DMG |

## 2026-12-26 · Windows 接手与 Phase 8 基线复核

- 从 `main` 的 `a7c3b84` 开始。阅读交接、历史、原始计划、README、架构、评测及决策文档，核对实际源码、依赖锁、测试和 Git 历史。当前发布版本 `v0.4.1` 对应 `2b9a9ff`，后续源码包含 Phase 7 和 8。保留 LangGraph StateGraph、Send、SQLite 恢复和既有真实评测命令。
- Windows x64，系统构建 26300。未使用 Conda。uv 0.12.17 以 `uv sync --frozen --all-groups --python 3.12` 创建项目环境，Python 3.12.14、LangGraph 1.3.5。核对官方压缩包校验和后使用项目内 Node.js 22.22.0 和 npm 10.9.4，运行 `npm.cmd --prefix web ci --no-audit --no-fund`。保留系统 Node。可在 PowerShell 执行 `. .\scripts\dev-windows.ps1` 复用。DeepSeek 配置仅保存在 Git 忽略的本机 `.env`。
- 原始 Python 测试收集因 Windows 缺少 `fcntl` 报 17 项错误。首次移植后 179 项通过、10 项失败，继续处理临时路径过长导致的 SQLite 建库失败、文件权限差异与进程中断。Windows 锁使用独占创建和关闭自动清理，文件关闭后原子替换，冻结数据统一 LF。遇到短暂文件共享冲突时仅重试本地文件操作。Windows 使用目录 ACL，有重解析点防护。当前用户没有创建符号链接的权限，相关测试在 WinError 1314 时模拟重解析点。未在此机验证 POSIX 权限或 macOS 安装包。
- 浏览器首次无法启动 Unix 路径下的命令，修正为 Windows 虚拟环境入口。PDF.js 模块被当作纯文本导致加载失败，显式声明 `.mjs` 类型。兼容修复后在 Phase 9.1 开发前，实际跑通 **189 项 Python（49.12 秒）、8 项前端、11 项 Edge 端到端**。内置功能示例运行两轮、3 次本地检索、0 次模型请求，仅用于启动验证。

## 2026-12-26 · Phase 9.1 检索失败诊断与证据召回分析

**诊断功能验收完成。第 6 题仍答错。** 真实运行已定位本次证据丢失的环节，未改变检索默认值、模型提示、题集或评分阈值。

### 实现

- [候选检索](src/researchos/tools/local.py) 与 [PDF BM25](src/researchos/tools/pdf_index.py) 记录实际截断前顺序、有效上限、返回 ID 和耗时。命中与排序一次结算，旧缓存缺失候选时标为未知。候选使用账本同源 ID，不向账本写入未返回的段落。
- [主图](src/researchos/graph/workflow.py) 区分合并、送进写作、初稿引用、核验拒绝、核验不可用、修改稿与最终报告。[运行追踪](src/researchos/retrieval.py) 按计划顺序导出 `retrieval.json`，将 A1 复用的首轮标记为共享。写作失败后保留的原文摘录不计作模型引用。
- [事后归因](src/researchos/evaluation/diagnostics.py) 只在研究结束后使用标注和语料摘要。按题输出 `retrieval.jsonl`，汇总到 `summary.md`。分开统计去重段落数、已具备完整证据的必答点数与答对的题数。参见 [架构](docs/architecture.md#phase-91-证据链诊断) 和 [字段说明](docs/evaluation.md#phase-91-检索诊断)。

### 第 6 题实测

- 按 [QASPER 说明](benchmarks/README.md) 校验 v0.3 官方压缩包，冻结 `qasper-v0.3-extractive-20-m9` 共 20 题。仅选择 `qasper-06` 的 F 方案。先 `--dry-run`，经当次授权只执行 1 次，预算上限 9 次模型请求、120,000 Token、6 次本地检索、2 轮、120 秒。原始记录位于 `runs/p91/frozen-20261226T161450Z-5386b68a`，运行 ID 为 `86dc5c54-dd51-45a2-ba1b-2cc10e709cb1`。授权已消耗完毕。
- DeepSeek `deepseek-flash` 实际请求 9 次，输入 18,780、输出 3,004 Token，2 轮共 4 次本机检索，耗时 13.031 秒。事件用量与 SQLite 操作账本一致，无未知调用，无外部论文查询或额外裁判调用。费用未知。系统错误 0，严格和归一化均为 0/1。15/15 个主张与引文配对定位成功，共 4 个不同证据 ID。
- 首轮 3 次检索去重得到 7 段。补检新增 p003，标注段落增量为 0，必答点覆盖 0/3 → 0/3。补检时 p041、p042、p043 均仅命中标题与章节的 4 个词，和第 5 名同分的段落共 36 个，按 ID 排序后目标位于第 25、26、27 名。三个目标均归入 `below_limit`。旧机 Phase 7 没有完整候选可供核实，原始排名原因仍待复现。
- `uv run python examples/phase9/verify.py` 只读取冻结数据，已重现本次 4 次查询的候选和返回顺序、边界得分与并列数、目标名次和正文命中数。[脱敏记录](examples/phase9/qasper-06.json) 来自真实运行。标注为草稿，未做独立盲评。此题保留作回归，不能据此估算通用准确率或检索提升。

### 回归与下一步

| 检查 | 实测结果 |
| --- | --- |
| `uv lock --check`、`uv pip check`、Ruff 检查与格式、mypy | 通过。mypy 同时检查本机和 Linux 平台分支 |
| `uv run python -m pytest -q -m "not live"`，指定独立短临时目录 | 207 项通过（34.61 秒）。覆盖截断、同页不同片段、并行顺序、补检命中、重复、预算不足、共享、缓存、写作和核验失败等 |
| `npm.cmd --prefix web run typecheck`、`test`、`run build` | 类型检查、8 项测试与生产构建通过。PDF.js 按需分块仍有超过 500 kB 提示 |
| `npm.cmd --prefix web run test:e2e` | 一次复测 10 项通过、1 项超时。PDF 重绘会清空正在使用的选区，增加选区保护和窗口缩放回归后，Edge 11 项全部通过（49.9 秒） |

下一步在相同题目和预算下分别对比 BM25、Embedding、RRF。后续单独测量 Cross-Encoder。正式评测需使用未调试题目及新确认的模型预算。本机未打包 macOS 应用，未更改发行版本或创建 Release。

## 2026-12-26 · Phase 9.2 BM25 + Embedding + RRF

**已完成本地开发与检索验证。** 原词项策略和原 PDF BM25 仍为默认检索。使用公开论文和真实本机 E5 模型验证，新增付费请求 0 次。未重跑生成模型或裁判，未恢复已删除的离线答案评测。

### 功能

- 抽取[通用 BM25 和 RRF](src/researchos/tools/ranking.py)。[混合索引](src/researchos/tools/hybrid.py) 复用 PDF 的窗口、偏移量与跨论文优先规则。每路最多 32 段，按稳定证据 ID 融合，RRF 常数 60。冻结语料与 PDF 分别使用原来的分词和返回上限。冻结查询的任一词项包含长短语时，两路仍共用至多 12 个不同词。
- [E5 适配器](src/researchos/tools/embedding.py) 使用本机 CPU，384 维，权重和分词器合计 135,390,915 字节。可选 `retrieval` 依赖与 `uv.lock` 已更新。只在本机忽略目录保存模型，按固定 SHA-256 校验。多个 LangGraph 研究任务并行时，同一索引只计算一次段落矩阵。批间检查取消和超时。恢复或复用共享首轮时保留检索方式、证据 ID 与原始排名。
- [论文库工作台](web/src/components/FullTextResearch.vue) 可选关键词、语义、混合方式。仅对当前 PDF 生效。切换后忽略先前请求的迟到结果。本机查找不需要生成模型。选择向量方式但依赖不可用时，在启动或继续研究前提示，不消费生成请求。
- [真实评测命令](src/researchos/evaluation/cli.py) 新增 `--retrieval`。按方案导出候选召回、Recall@K、必答点覆盖、检索与整题延迟、向量编码量及新增和共享用量。无完整排名时保留未知。对第 6 题 F + RRF 仅预览上限，为 9 次生成、6 次本机检索、0 次外部论文与裁判请求。未使用 `--allow-paid`。

### 真实检索观察

- 固定 Phase 9.1 的 4 次查询，原策略、BM25、E5、RRF 各执行相同检索。4 组候选召回均为 3/3，前五名并集召回和必答点覆盖均为 0/3。最靠前的标注段落名次依次为 25、23、6、15。首条查询中单独 E5 排第 6 的 p043 在融合后降到第 17。保留所有失败，无独立效果结论。[逐条数据](examples/phase9/qasper-06-retrieval.json) · [计时和复核方法](docs/evaluation.md#phase-92-混合检索)
- 通过真实 FastAPI 论文库接口导入 8 页公开英文 PDF，以中文查找。BM25 无返回，向量、混合各返回相同的 5 段。使用逐页提取文本核对 5 个独立区间，全部可定位。首段不足以回答问题。已用独立临时目录再次复核，位置一致。[记录](examples/phase9/pdf-retrieval.json) · [验证脚本](examples/phase9/check_pdf.py)

### 工程回归

- 早期全量测试 232 项通过、2 项失败。测试将含 3 段的语料误写为 2 段，修正为按实际语料长度核对编码量。新增真实记录一致性与长短语限制回归。安装可选依赖时 **236 项 Python 测试通过**（38.02 秒）。独立基础环境未安装 ONNX Runtime，**同样 236 项通过**（38.62 秒）。均使用独立短临时目录。自动化测试中的模型契约替身仅验证行为。
- 前端类型检查、8 项单测和构建通过。PDF.js 分块 508.44 kB，仍有体积提示。Edge 新增切换检索方式、迟到响应与请求作用域用例。首次全套 12 项通过，重复时发现一次 PDF 摘录超时。浏览器通知 Vue 选区变化之前，异步绘制可能已准备替换文本层。已增加原生选区同步检查。
- 首次选区专项复测 3/4，通过工作台全套 12 项。将测试中定位文本与创建选区合并到同一个浏览器任务，避免操作已脱离页面的旧节点，并校验实际选中的文字和长度。随后专项连续 **5/5**，最终 Edge **12/12**（35.6 秒）。Ruff、格式、Windows 与 Linux 目标 mypy、依赖锁校验、安装包一致性和 `git diff --check` 均通过。Windows 未验证原生 macOS 包。
- [演示、面试与简历要点](docs/demo.md#用一个失败样例演示混合检索) 已更新。下一步固定双通道候选并集与 K 进入 Phase 9.3。保留原默认策略，正式质量收益仍需独立题集验证。没有发布版本或推送仓库。

## 2026-12-26 · Phase 9.3 Cross-Encoder 重排

- 接入[固定版本的本机交叉编码器](src/researchos/tools/reranker.py)，沿用混合检索候选与 LangGraph 预算，支持前端查找、全文研究、恢复与真实评测。对并集分批编码，按原序打破同分。评测阶段按题汇总[成对召回与新增用量](src/researchos/evaluation/recall.py)，排除共享调用的重复开销。
- [真实查询重放](examples/phase9/qasper-06-rerank.json)共 155 对、4 次检索，重排耗时 6,418.234 ms，已含在检索 7,639.037 ms 内。候选命中 3/3，最佳证据从 15 降至 23，前五证据和必答点仍为 0/3。[公开 PDF](examples/phase9/pdf-rerank.json) 32 个候选可定位，重排后五条返回与账本对应。仅验证检索，无新增答案或独立质量结论。生成命令只用 `--dry-run`，未付费。
- Windows 全量验收，检索依赖环境 255 项 Python 测试通过（53.42 秒），独立基础环境 255 项通过（56.98 秒），前端 8 项、Edge 12 项通过。Ruff、两平台 mypy、锁文件、依赖、前端类型检查、构建和 Git 空白检查通过。PDF.js 构建体积仍有提示。进入 Phase 10，继续沿用原版本与默认检索方式。

## 2026-12-26 · Phase 10 多论文对比与引用定位

- [报告契约](src/researchos/contracts.py) 增加可选的六维表和可比性说明。只有通过现有核验的主张才能填表，证据的论文 ID 和文件摘要决定归属。三篇对比只引用两篇时不显示全体可比性结论。旧报告不强制补表。
- [报告界面](web/src/components/ComparisonTable.vue) 与 Markdown 导出使用同一组主张、页码和证据编号。点击页码先核对文件版本，目标页唯一匹配时标出原文所在文字块。重复、缺失和换版均不猜测位置。确认[补查](src/researchos/api/supplement.py)后新建单篇运行，沿用父任务的检索方式和语言，上限 4 次模型、2 次本地、1 轮。
- 正式生成回归只做预算预览。对两份原版 PDF 实际执行本地查找。7 条历史引文原文摘要完全吻合，其中 4 条已经不与新窗口边界重合。3 种方式各返回 5 条可定位引文。相同查询 4 次切换策略后，工作台段落编码从 1,016 降到 254，20 条结果的位置、次序不变。见[位置、用量和复现命令](docs/evaluation.md#phase-10-多论文对比)。
- Windows 整体验收（已包含部分下一阶段的准备测试）291 项 Python 通过，54.13 秒。10 项前端单测、14 项 Edge 测试通过，最后一轮端到端用时 45.7 秒。类型检查、Ruff、前端构建通过。PDF.js 仍有 508 kB 体积提示。真实模型验收和正式评测待分别授权。

## 2026-12-26 · Phase 11 评测准备与验收记录

- [按论文排除](benchmarks/build_qasper_holdout.py)旧问答、记忆调试与全文回归共 28 篇，重建出 12 道单段、2 道多段题。用新目录再次构建并核对摘要，见[独立题集记录](examples/phase11/holdout.json)。只剩 2 篇符合多段资格，保留缺口。F 预算预览最多 126 次模型请求，同批 F/A1/B1 最多 378 次。未运行计费批次。
- [逐题验收表](src/researchos/evaluation/acceptance.py)保留失败、未知、共享请求和独立复核结果。事前标注与事后评审职责各自独立。新建[双篇题](examples/phase11/transformers.json)并实际解析两个固定版本，分别为 15、22 页。验证空白模板不能通过核验。原文定位助手在第一份 PDF 首页找到唯一标题位置 [174,199)。现场核对检索策略与预算预览，最多 6 次模型请求、4 次本机检索、12 万预算 Token、1 轮，0 次裁判及外部论文请求。
- [事后复核脚本](benchmarks/review_pdf_run.py)核对原始字符坐标、真实运行与人工材料的绑定。契约测试用临时 PDF 和 HTTP 测试替身检查参数、候选、最终引文、缺失数据和异常写作时的保留摘录。测试输出不进入研究数据。独立题仍待事前人工标注和逐批付费授权，未产生独立题正式通过率。
- 完善多篇报告，逐条检测遗漏或冲突的单元格归属，对同一主张的引文稳定去重。补查时复用原始标题。多任务交织且报告证据截断时保留每篇的代表片段。向量查询改为按实际编码输入与匹配方式去重，保持旧运行的操作缓存格式。

## 2026-12-26 · Phase 12 本地候选与跨平台验证

- 同步候选版本 0.5.0。源码 ZIP 采用[允许清单](scripts/package_release.py)，[产物核查](scripts/audit_package.py)覆盖版本一致性、隐私文件、常见凭据格式、链接、ZIP 路径、主界面与动态 PDF 资源。CI 增加工作台构建后的源码双启动验证。未创建标签、安装包或 Release。
- [桌面检查](scripts/verify_macos.py)实测空目录启动、前端资源、临时配置、PDF 版本、删除、旧记录兼容、暂停恢复、引文与下载。修复 Windows 运行时等待启动器管道导致首次加载 NumPy 阻塞的问题。默认模式、指定两个本地模型的模式均成功启动两次。Windows 验证使用模拟旧结构副本。Mac 构建脚本已通过 Bash 语法检查，AppKit、Apple Silicon 推理、签名、DMG 和真实旧资料副本迁移待 Mac 实机验证。
- 使用 Windows 已安装依赖检查通知收集，补入 ONNX Runtime 的 LICENSE 和 ThirdPartyNotices.txt。当前 tokenizers wheel 缺少独立许可文件，收集器保留元数据说明，分发前需核对上游完整文本。
- 前端改善窄屏横版文献的页码定位，自动刷新本机检索能力。增加中途取消查找，HTTP 断开后分批停止，等待向量锁也可取消。返回前再次核对文件摘要，防止展示已移除或已换版的 PDF。真实原件复跑查找序列，编码段数 254、0、0、0，20 个位置及顺序与[原记录](examples/phase10/preview.json)完全一致。
- 全程没有发起新的付费模型请求。见[各阶段演示和面试说明](docs/demo.md)及[后续交接](HANDOFF.md)。

### 追加验证

- 在 Windows 回环地址启动真实 Uvicorn 进程内服务，使用两份已核对摘要的公开回归 PDF 和本机 E5。第一批编码开始时关闭 TCP 连接，观察到线程只处理 254 段中的 8 段、未编码查询、未发布矩阵。下一次 BM25 返回 5 条。仅为一次断连行为检查。
- [本机标注页](benchmarks/pdf_annotation.html)从核对过的原件生成。用真实双篇题验过 15/22 页、标题在 [174,199) 的位置、浅色桌面与深色窄屏，未填写事实和判断。另用临时 PDF 跑断网浏览器测试，验证选区、草稿保存与恢复、人工确认、Unicode 位置和过期引文拦截。生成页、草稿及人审文件已排除在源码归档之外。

### 0.5.0 源码候选验收

| 实测项目 | 结果 |
| --- | --- |
| Windows 启用可选检索依赖 | Python 419 项通过，用时 59.39 秒 |
| 新解压源码，独立 Python 3.12.14 基础环境，未安装 ONNX Runtime | Python 419 项通过，用时 63.09 秒 |
| 独立安装 Node 22.22.0 项目依赖并生产构建 | 类型检查通过，Vitest 11 项通过，Vite 构建成功 |
| 全新解压环境的本机浏览器 | Edge 17 项通过，Playwright 报告 1.0 分钟 |
| 源码和依赖检查 | Ruff、139 个文件格式检查、Windows/Linux/macOS 目标 mypy 各 71 个源文件、uv 锁和依赖一致性、Bash 语法与 Git 空白检查通过 |
| 本机服务 | Windows 实际子进程、临时配置、默认检索与外部模型测试通过，基础源码包双启动通过 |
| 归档一致性 | 203 个文件，解压后从零重建的源码包与受测包逐字节相同。受测后只更新交接和进度文档 |

Windows Git 提示 uv.lock 下次写入可能转换行尾。Vite 对按需加载的 PDF.js 508.44 kB 分块有大小提示，npm 提示 lucide-vue-next 0.562.0 已弃用。未隐藏警告。测试使用隔离目录与本地网络，依赖安装复用本机包缓存。未连接外部裁判，未推送或发布。

## 0.5.1 双论文真实回归与修复 · 2026-12-27 UTC

- 用户批准只执行一次、最多 6 次 DeepSeek 请求。公开版本核对和预算预览通过，随后从 LangGraph 默认 PDF 流程完成 1 轮。DeepSeek Flash 6/6 次、4 次本机检索、0 次外部论文请求和裁判请求，输入 18,381 Token、输出 7,468 Token。总量 25,849，活动时间 26.078 秒。无未知用量。没有推算金额。
- 原报告为 `partial / incomplete_comparison`，脚本返回 1。[档案复盘](docs/evaluation.md#双论文真实生成回归)记录 218 个去重候选、19 个返回片段、8 个写作片段、7 条可定位引用。两稿核验分别判定 16、21 条获支持，未做人工评分。修订仍有同维度主张被表格隐藏的问题。原档案不变，未追加付费请求。
- 维度分组保留正文次序和独立引文，旧格式首条继续可读。漏标或仅有跨篇结论而缺少单篇事实时继续反馈缺口。两版原草稿展示数分别由 5/8、5/10 变为 8/8、10/10。新版提示要求回答明确的比较问题，并区分证据缺失与实际条件差异。新提示尚未生成实测。
- 每个检索列表保留跨篇提位，写作按各查询的原始名次交错、再统一保留各论文位置。重排同分按原始 RRF 次序。旧队列没有原始名次时整体沿用旧规则。增加缓存定位与证据顺序检查。
- 固定同一批真实查询，本机执行 BM25、E5、RRF、同池重排。四个事后诊断区间在限额不变的写作选段中依次由 1、0、1、0 处变成 3、1、3、1 处。独立题未参与调试。默认 PDF 继续使用 BM25。重排的 181 对打分无法单独证明生成质量提高。
- 工作台全文研究增加论文、模型、费用上限及外发范围确认。追问提示独立 1 次请求上限，补查另行确认，切换报告时隔离迟到响应。引用可在本地展开同一页前后各一个窗口。实测 ReAct 第 3 页原引文两侧与原件区间一致，未扩大模型引用。
- 复核工具会核对预算、事件、计划、检索结果、写作输入与最终引用。缺失、冲突或未知用量与零命中分开。归档的生成记录和只读检查结果分开保存。新的无标注审计仅允许回归题。独立题的人工标注与评分流程保持不变。
- 首轮全量 466 项通过，1 项严格断言未同步原始名次字段。增加 `[1, 3]` 的明确断言后，与新增的写作选段防错用例一起重新执行。

### 0.5.1 本地交付验收

| 环境与范围 | 实际结果 |
| --- | --- |
| Windows x64，Python 3.12.14，带检索依赖 | 472 项通过，141.61 秒。Ruff 检查与 145 份文件格式检查通过，mypy 的 Windows、Linux、macOS 目标各 72 份源码通过，uv 锁及依赖检查通过 |
| 将同一源码候选解压到新目录，重新创建基础环境 | 63 个包，未安装 ONNX Runtime，472 项通过，86.86 秒 |
| 工作树与新解压目录的 Node 22.22.0 | 两边各通过 Vue 类型检查、11 项单测、生产构建、21 项 Edge 端到端测试。包含费用上限、对比表、迟到响应、引文前后文与重复提交 |
| 本机服务 | 工作树带本机模型、基础源码包无模型分别通过两次启动与关闭。核验了静态文件、历史记录、审批恢复、引用与导出。额外通过 E5、Cross-Encoder 和向量复用实测 |
| 归档 | 214 项，干净解压后重打包字节一致。受测后仅补充交接、进度与评测口径文档。源码包和网页资源检查通过 |
| 独立复盘页 | 本机无头 Edge 断网模式，在 1160 像素亮色和 375 像素深色检查四种检索切换、三个展开项、七条引文、无外部请求、无水平溢出 |

保留 PDF.js 异步分块 508.44 kB、lucide-vue-next 0.562.0 弃用、Windows uv.lock 行尾等提示。依赖重新安装使用本机缓存。未创建提交、推送或发布。下一步仍需要独立题人工标注、真实实验的逐次预算批准与 Apple Silicon 实机验收。

## 0.5.2 本机人工盲审 · 2026-12-27 UTC

- 用户明确本阶段只做本机验证，新增付费调用为 0。使用 0.5.1 基础包从本机的原始 QASPER v0.3 重新构建留出集。14 道题，冻结清单、公开题、语料和评分文件摘要一致。仅核对预算预览，没有运行独立题生成。
- 新增本机工作页，复用真实归档和现有报告复核入口。网页仅显示问题、主张与已关联的证据，抽取内容与原报告一致。可以筛选未评、保存和恢复草稿、导出部分人工结果。草稿在不同批次或原文变动时拒绝套用。生成页面与双篇标注页共用禁止覆盖的本地模板写入逻辑。
- 增加匿名 ID 内容核对与严格布尔校验，拒绝重复尝试、未知 ID、错配内容和伪布尔值。导入器使用实际文件行尾切分，兼容 UTF-8 BOM。对包含 Unicode 段落分隔符的备注增加往返测试。未评保留为空。支持早期无摘要编号的复核命令，不为这些记录声称内容验证。
- 本机从已存在的 QASPER 第 6 题真实归档生成空白复核页。断网 Edge 实际检查 15 个关联入口、4 个不同摘录。保持 0/1 已评，没有写入判断、导出结果或新增模型请求。首轮页面测试在脚本摘要写入前启动，两个用例未能初始化。补齐摘要后通过，增加模板摘要自动检查。

### 0.5.2 验收记录

| 实测范围 | 结果 |
| --- | --- |
| 工作树和新解压源码的 Python 3.12.14 | 各 492 项通过，分别用时 52.16 秒、57.54 秒。干净环境未安装 ONNX Runtime |
| 前端 | 两套环境完成 Vue 类型检查、11 项 Vitest 和生产构建。Edge 各通过 23 项。追加特殊字符用例后单独复跑盲审 2 项通过，最终解压包运行完整 23 项通过 |
| 静态检查与运行 | Ruff、149 个文件格式、3 种平台目标各 74 份源码的 mypy、uv 锁与依赖检查通过。服务两次启动可用，工作树另实测 E5、Cross-Encoder 与向量复用 |
| 本机复核 | 重建原第 6 题工作页与本机页面字节相同。空人工判断导入后已评 0/1，分歧为 null，模型请求 0。首次双篇回归的原报告、账单用量、选段与引用再次核对通过 |
| 真实独立题输入 | 0.5.2 基础包重新构建 14 题，清单与三个数据文件摘要一致。仅预览预算，没有正式评测数据 |
| 交付 | 本地源码包 220 个文件，重新打包摘要一致。受测后仅补写交接和进度文档。没有推送、发布、额外付费调用、独立人工结论或新版 macOS 实机验收 |

[复核操作](benchmarks/README.md#本机人工盲审)与[面试演示](docs/demo.md#展示独立样本和费用核算)已补充。源码包排除盲审工作页、用户草稿、人工结果、本地模型、数据库、原件与连接配置。

## 0.5.3 · Phase 11 本地核对和实验准备 · 2026-12-27 UTC

- 用旧 m9 开发题实际运行两轮本机检索，每轮 20 题 × 5 种策略。两次独立进程记录中的输入与模型摘要、目标名次、命中及计算量一致。两批各有 100 次查询，独立题数仍为 20。新增[原始数据与交互图表生成器](docs/evaluation.md#phase-11-固定问题检索回归)。两次耗时分开记录。
- 原始检索、BM25、向量、RRF、混合重排的前五段分别覆盖 13、16、34、27、29 个必答点，共 51 个。相对 RRF，重排后 5 题增加、3 题减少，完整覆盖数维持 10/20。数据不足以推断实际答案质量，保持默认策略。未使用独立题做调试。
- 新建 QASPER 单篇标注页，检查 14 题导航、出处、草稿和导出，真实页面仍为 0/14。两份计划复算一致，事前检查均为待审。F 与三策略同批上限各为 126、378 次模型请求。另验证了独立双篇题的无标注预览，仍需人工核对后新建计划。没有把这些方案合并或执行。
- 单篇预算绑定数据集、题序、策略、重复、模型、端点、检索配置与评分版本。多篇绑定 PDF 原件、提取页、上下文与人工摘要。错换种子与检索方式均在预览阶段遭拒。新增原子进度快照、真实归档核对、跨检索方案的按题配对分析。旧双篇报告重查仍为部分完成，7/7 引文可定位，旧预算无计划绑定。对照无关计划时会明确报告不匹配。
- 修复证据与来源错配、英文局部否定、无来源标注误计召回、裁判漏评、部分用量被当作完整合计等问题。用量 JSON 损坏时允许只读恢复已有 SQLite 账本。新评分版本 `phase11-v2` 与历史归档格式分开。中断检查不发出请求。原始运行文件保留在忽略目录。
- 未运行独立集真实生成或裁判，未调用付费 API。未添加正式成绩、人工判断或外部发布。核心代码与面试说明见[架构](docs/architecture.md#从预算预览到归档)、[设计记录](docs/decisions.md#phase-11)和[演示提纲](docs/demo.md#展示-phase-11-的检索实验与费用控制)。

### 0.5.3 验收记录

| 核对项 | 实测结果 |
| --- | --- |
| 工作树与独立解压包 | 分别通过 Python 643 项、前端单测 11 项、Edge 25 项。测试禁止 Python 网络连接，浏览器使用本机隔离服务。未运行真实生成测试 |
| 依赖与静态检查 | Python 3.12.14、Node 22.22.0、uv 冻结安装与依赖检查通过。Ruff 覆盖 165 个文件，mypy 分别按 Windows、Linux、macOS 检查 79 个文件，另检查两个检索实验脚本 |
| 构建与桌面服务 | 两套环境均通过前端类型检查和生产构建，隔离服务各启动两次。开发环境用真实 E5 和重排权重核验，基础包没有 ONNX Runtime。未运行原生 macOS 窗口与 DMG |
| 独立输入 | 从原始 QASPER v0.3 压缩包重建 14 题。清单、三个数据文件、对齐文件和冻结摘要逐字节一致，单篇复核页与本机图表可重新生成相同内容 |
| 批次控制 | 五种检索 × 两种策略组合 × 开关独立裁判，共 20 种仅预览配置。摘要各异、均可复核、全部待审。未连接模型或外部论文接口。浏览器未勾选任何真实复核决定 |
| 源码清单 | 241 个文件。独立解压并重打包得到相同摘要。核对 Git 文件集合、相对链接、敏感值、私有数据排除及空暂存区。交付包仅更新两份验收文档 |
| 已知构建提示 | `lucide-vue-next` 依赖弃用提示和延迟加载的 PDF.js 分块大小提示仍在。未更换前端依赖 |

**排名复核**　两份开发记录按 `candidates.target_ranks` 重算，各题按不为空且名次不超过截止位计数，再将命中相加。下表每格的分母均为 39 个目标段落。两次计数相同。第 10 位为既有候选顺序的分析截面，工作流每次仍最多返回 5 段。

| 检索方式 | 前 1 位 | 前 3 位 | 前 5 位 | 前 10 位 |
| --- | ---: | ---: | ---: | ---: |
| 原始检索 | 0 | 4 | 7 | 14 |
| BM25 | 1 | 5 | 8 | 17 |
| E5 | 7 | 15 | 20 | 26 |
| RRF | 4 | 10 | 15 | 19 |
| 混合重排 | 4 | 14 | 20 | 28 |

重排在前 10 位比 E5 多 2 个目标，但两者前 5 位相同，前 1 位 E5 多 3 个。扩大返回量还会改变写作上下文、延迟和用量，本次未改变返回上限。

## 0.5.4 · Phase 11 重排深度实验与 Phase 12 桌面验证 · 2026-12-27 UTC

**工作边界**　本轮只做本地开发、基于夹具的回归及公开开发集检索。DeepSeek、外部检索、自动模型裁判请求均为 0。未填写人工判断，未使用独立 14 题或独立多篇题作对照，未生成正式报告。未推送或发布。

### Phase 11

- 预检按生产脱敏规则检查所选问题和去重后的语料。扩展实验拒绝付费参数缩写和相互冲突的模式，在 Python 优化模式下也强制检查 662 次历史上限。独立裁判的请求数单列，总 Token 预算无法确定时写 null。预览结果不会授权模型调用。
- `phase11-v3` 保留写作失败记录和检索召回，屏蔽恢复用摘录的模型得分，跳过没有可评模型答案的裁判调用。状态错误按未知处理。重新核对归档时，从原报告、证据、检索轨迹与事件复算规则分数、逐题诊断和盲审材料。旧计划须在恢复正式流程时重新预览。
- 检索对照页展示前 1、3、5、10 位命中以及按题配对差异。旧开发集 RRF 到全池重排的逐题平均召回变化为 +14.2 个百分点。按题重采样 2,000 次，95% 区间为 −2.5 至 +31.7 个百分点，包含零。两轮重复不增加题数。
- 新增[重排深度实验](examples/phase11/probe_depth.py)，使用真实本机 E5 和 mMARCO MiniLM，沿用旧 m9 的 20 道问题。2 个独立进程共 40 次 RRF 检索、160 次独立重排、3,706 个有效查询与段落配对。两轮的各档目标名次、覆盖和计数一致。首轮记录元数据使用 `query`，复跑时字段名改为 `query_policy`，两份原始脱敏记录均保留。
- 只送前 8 段与送全池分别计算 160 和 780 对。前 5 条证据覆盖 30/51 和 29/51 个必答点，目标段落命中 19/39 和 20/39。前 8 段相对全池有 4 题覆盖增加、13 题持平、3 题减少。两轮重排耗时为 21.579 / 20.517 秒及 58.917 / 58.147 秒。详见[全档数据和局限](docs/evaluation.md#固定-rrf-候选改变重排深度)。不根据这组结果调整默认配置。

### Phase 12

- 论文库按内容版本防止旧窗口覆盖笔记。新旧记录与本地草稿逐字段合并，文件变化或同字段冲突交由用户决定。覆盖重复导入、删除与阅读进度。全文研究将确认时的标题、ID 和 PDF 摘要与实际冻结的语料核对。
- 连接版本随启动和成功写入旋转，在接收设置写入、检查、研究、补查、恢复、论文下载、解读或追问前核对。过期请求返回 409，新客户端要求重新载入并确认。未将密钥或版本写入研究请求档案。
- 历史支持来源、状态、问题与模型筛选。仅在需要时读请求元数据，跳过损坏、过大或链接异常的索引文件。支持直接打开报告、草稿保留、快捷保存。原生退出判断同时检查活跃任务和未保存编辑。若引擎意外停止且页面仍可用，会显示仅供复制的草稿文本，不展示未保存的连接设置。
- macOS 构建增加对 DMG 本体、签名、安装副本与重启的检查。在 Windows 测试源码服务、原生桥接脚本及临时文件，Swift、WKWebView、镜像挂载与实际安装另需 Apple Silicon。详见[实机核验](docs/macos.md#窗口和数据保护验收)。

### 开发集敏感性复核

前 8 段与全池的重排阶段总耗时差在两次实测中分别为 −63.37%、−64.72%。每题耗时中位数分别为 929.8 对 2,759.3 毫秒、940.5 对 2,686.7 毫秒。不能将重排阶段的降幅直接用作端到端提速。

比较方向统一为前 8 段减全池。按题等权，对同一组 20 题按题重采样 2,000 次，种子 2026，复用 `view_probe.paired_interval`。这是事后描述性分析。三项区间均包含零。

| 前五指标 | 增加 / 持平 / 减少的题数 | 逐题平均差（百分点） | 描述性 95% 区间（百分点） |
| --- | --- | ---: | ---: |
| 目标段落召回率 | 4 / 11 / 5 | −2.50 | [−20.83, +15.02] |
| 必答点覆盖率 | 4 / 13 / 3 | +1.67 | [−15.00, +18.33] |
| 完整覆盖题目比例 | 3 / 16 / 1 | +10.00 | [−10.00, +30.00] |

逐次移除任意一道题时，剩余 19 题覆盖的必答点净变化介于 −3 到 +4。第 13 题一题就贡献了 +4。完整样本的总差为 +1，结果依赖少量样本。没有删题重报主结果。可在仓库根目录用以下代码核对。

```python
import json
from pathlib import Path

rows = json.loads(Path("examples/phase11/m9-depth.json").read_bytes())["tasks"]
delta = [
    t["depths"]["8"]["top_k"]["covered"] - t["depths"]["full"]["top_k"]["covered"] for t in rows
]
leave_one_out = [sum(delta) - d for d in delta]
print(sum(delta), min(leave_one_out), max(leave_one_out))
```

### 0.5.4 验收记录

Windows x64，Python 3.12.14，Node.js 22.22.0。开发目录与候选 ZIP 独立解压目录使用各自的虚拟环境和前端依赖。后者按锁文件离线安装基础依赖，未安装可选 ONNX Runtime。

| 验收项 | 开发目录 | 独立解压目录 |
| --- | --- | --- |
| pytest | 744 通过，1 跳过，198.69 秒 | 744 通过，1 跳过，288.93 秒 |
| Vitest | 19 通过 | 19 通过 |
| Edge / Playwright | 38 通过，5.5 分钟 | 38 通过，4.6 分钟 |
| 生产构建与类型检查 | 通过 | 通过 |
| 隔离数据目录启动与重启 | 通过，另验 E5、重排与向量复用 | 通过，使用基础依赖 |

- 两边跳过的项目均需要 Swift 编译器。解压目录首次与其他任务同时启动 Edge 测试时，Web 服务未在 30 秒内就绪。换独立端口单独重跑全部 38 项通过，保留原超时设置。测试中的模拟接口和归档用例只用于验证软件行为。
- Ruff 格式及规则检查通过。mypy 针对 Windows、Linux 和 macOS 各检查 80 个 Python 文件，另检查 3 个 Phase 11 脚本。前端构建保留了 PDF.js 延迟加载分块约 508.44 kB 的体积提示，安装仍有 lucide-vue-next 弃用提示。
- 源码清单包含 263 个文件。独立解压再打包，候选 ZIP 与原压缩包字节一致。核验范围含静态资源和本机报告，排除本地密钥、数据库、模型权重和原论文。原生签名、安装、窗口及升级仍待 Apple Silicon 实机验收。
- 本轮新增付费模型请求为 0，未开展人工复核，未使用独立题目调参。提交正式实验前需重新生成与评分版本相符的计划并逐批确认上限。未发布 GitHub Release。

## 0.5.5 · 双篇核验、回执和本机数据维护

### Phase 11

- 回归测试复现了一项误判。只比对已发布的证据编号集合时，核验阶段明确拒绝的主张仍可能被视作已通过。新逻辑限定在最后一轮，要求每项带引文的主张获唯一支持且未被规则拒绝。修复前后复用主张 ID 或多个主张共用同一段证据时分别检查。
- 在 LangGraph 的核验节点记录通过检查的带证据主张摘要。新双篇预览为 `pdf-comparison-plan-v2`。旧 v1 计划可核对原档案，不能作为新批次预览。自动化测试覆盖正文被替换、ID 复用、证据顺序改变、摘要缺失、旧版核验和新旧计划混用。
- 使用已保存的两篇公开 PDF 核对旧回归两次。核验前后各 18 个原始文件的 SHA-256 均相同。该档案按历史可用字段核验通过。报告仍为部分完成，候选、返回、写作选段分别为 218、19、8，7/7 引文可定位。旧版缺少正文摘要，`claim_binding_status=legacy`。没有事前标注和人工结论，不报告事实覆盖率。历史 6 次模型调用没有重放。
- 14 道独立题与双篇标注仍按原状态保留。未开展人工复核、生成或裁判调用，未更改默认检索参数。

### Phase 12

- 在解析论文和排队前登记提交编号。普通研究、PDF 研究和定向补查共用窗口级保护。浏览器实测由测试服务创建本机任务后中断响应，刷新页面仅通过 GET 找回原任务，POST 共一次。遇到不确定的 500 时保留输入，需要重新核对才能恢复提交。
- PDF 分页与文章 ID、版本、摘要绑定。历史删除中断时可通过原运行 ID 单条确认重试，不按猜测清理旧目录。分发程序核查应用内部 arm64 原生依赖声明的最低系统版本。详细边界见[架构](docs/architecture.md)、[设计决策](docs/decisions.md)和[演示与面试](docs/demo.md)。

### 开发集的未命中分解

使用同一批 m9 开发题和已归档的两轮真实本机计数。无新生成、无独立样本。对每题分别计算总数 N、RRF 候选覆盖 A、送入重排的前缀覆盖 B、前五覆盖 C。按 N−A、A−B、B−C、C 划分为互斥四组。对必答点按完整证据组判断。各阶段输入是上一阶段的子集，因此可以用计数作差。此方法不能恢复段落原文或跨策略目标身份。

| 重排深度 | 目标段落（候选缺失 / 前缀截断 / 重排未进前五 / 前五命中） | 必答点（同序） |
| --- | --- | --- |
| 8 | 5 / 15 / 0 / 19 | 5 / 16 / 0 / 30 |
| 16 | 5 / 11 / 5 / 18 | 5 / 13 / 4 / 29 |
| 32 | 5 / 4 / 11 / 19 | 5 / 4 / 14 / 28 |
| 全池 | 5 / 0 / 14 / 20 | 5 / 0 / 17 / 29 |

全池有 19 个目标段落未命中，其中 14 个进入了候选池却没排进前五。这 14 个里，综合题占 11 个、事实题占 3 个。全池综合题覆盖 8/23 个必答点，事实题为 21/28。前 8 段未出现额外的重排阶段损失，但截断损失已达 15 段，不能据此称为完美重排。不同范围的推理相互独立，不能从计数推断重排失分全由模型错误引起。固定返回数量也限制了能覆盖的材料。

以下代码在仓库根目录运行，需要 Python 3.12。输出文件已存在时停止。只使用分发的脱敏记录，每行对应一道开发题的一档深度和一种计数，两个试次的 160 行均已逐项比对。

```python
import csv
import json
import sys
from pathlib import Path

sys.path.insert(0, "examples/phase11")
import view_probe as v


def split(raw):
    result = {}
    for row in json.loads(raw)["tasks"]:
        pool = row["rrf"]["candidates"]
        for depth in v.DEPTHS:
            trial = row["depths"][depth]
            for name, numerator, total in (
                ("目标段落", "target_hits", "targets"),
                ("必答点", "covered", "required"),
            ):
                n = pool[total]
                a = pool[numerator]
                b = trial["prefix"][numerator]
                c = trial["top_k"][numerator]
                assert n == trial["prefix"][total] == trial["top_k"][total]
                assert n >= a >= b >= c >= 0
                key = row["number"], row["category"], depth, name
                assert key not in result
                result[key] = (n, n - a, a - b, b - c, c)
    return result


source = v.SOURCE.read_bytes()
first, second = [
    v.SOURCE.with_name(name).read_bytes() for name in ("m9-depth.json", "m9-depth-replay.json")
]
v.depth_comparison(first, second, source, v.payload(source))
rows = split(first)
assert len(rows) == 160 and rows == split(second)
columns = "题号 题型 重排深度 统计对象 总数 候选池未覆盖 前缀截断未覆盖 重排后未进前五 前五命中"
Path("runs").mkdir(exist_ok=True)
with Path("runs/m9-losses.csv").open("x", encoding="utf-8-sig", newline="") as file:
    writer = csv.writer(file)
    writer.writerow(columns.split())
    writer.writerows([*key, *value] for key, value in rows.items())
```

### 0.5.5 验收记录

| 范围 | 开发环境 | 源码包独立解压环境 |
| --- | --- | --- |
| Python 3.12.14 | 806 通过，1 跳过，150.05 秒 | 806 通过，1 跳过，173.05 秒 |
| Node.js 22.22.0 / Vitest | 30 通过 | 30 通过 |
| Edge / Playwright | 41 通过，2.6 分钟 | 41 通过，2.4 分钟 |
| 隔离启动两次 | E5、重排与向量复用均通过 | 未安装 ONNX Runtime，基础检索通过 |
| 生产构建 | 通过 | 209 个资源逐项相同 |

- Windows x64 两个环境都跳过了依赖 Swift 编译器的检查。mypy 分别对 Windows、Linux 和 macOS 检查 84 个文件，Ruff 检查与格式校验通过。没有在 Mac 真机上执行构建与签名。
- 开发环境首次浏览器回归 40 项通过，1 项测试拦截了新增的待清理列表 GET。只为该测试补充空列表响应并重跑全部用例。通过时 Windows 服务日志在客户端断开处出现过一次 WinError 10054，未屏蔽错误或调整验收时限。构建仍提示 PDF.js 延迟加载分块约 508.44 kB，安装提示 lucide-vue-next 已弃用。
- 独立构建使用锁文件与本机依赖缓存，核验 273 项源码和目标路径。解压重打包校验和一致。以上 CSV 复现代码在解压目录执行后生成的文件与核对过的 160 行交付明细逐字节相同。
- 旧双篇报告按历史字段只读核对。新多篇计划使用 v2，单篇评分保持 v3。暂停人工复核与付费模型调用。未暂存、推送或发布。

## 0.5.6 · 检索稳定性与论文库迁移

### Phase 11 开发实验

- 固定旧 m9 开发集的 20 道 QASPER 题与真实本机 ONNX 权重。没有引入独立题集，未调用付费模型、外部论文服务或人工评审。主方案 SHA-256 为 `64287e5e340925a41eeda7d06bcc6ed7bb40028c8cbc41d93f118a7277f23729`。
- [问句方案](examples/phase11/probe_queries.py)每轮进行 40 次 RRF、80 次全池重排，1,079 个段落仅按题编码一次，共重排 3,146 对。两轮的非耗时记录一致。两阶段从短词项改用原问句，题均 Recall@5 由 63.3% 到 68.3%，合计由 20/39 到 22/39，必答点覆盖由 29/51 到 35/51。按题配对 95% 区间为 −2.5 至 +13.4 个百分点。仅改重排输入命中 23/39 属探索性数据，默认方法不变。
- [批量对照](examples/phase11/probe_batching.py)在相同 RRF 候选上每轮分别打分 780 对，生产批量为 8，逐对拆分为 1。底层调用 106 与 780 次。两轮均观察到 13 题前五名单改变，合计命中从 20/39 变为 19/39。只观察到这一 CPU 上的批量敏感性，不能确定量化与补齐长度各自的影响。
- 保留 [首轮问句](examples/phase11/m9-query.json)、[问句复跑](examples/phase11/m9-query-replay.json)、[首轮批量](examples/phase11/m9-batching.json) 和 [批量复跑](examples/phase11/m9-batching-replay.json)。两轮之外，又在独立解压目录安装本机推理依赖，各从头运行一次。两套脚本均复现逐题对照，交互报告的 120 行 CSV 重建相同。该次复核不增加主实验分母。详见[统计与局限](docs/evaluation.md#问句形式与重排批量)。

### Phase 11 评测归档

- 新增 [推理配置](src/researchos/tools/inference.py)。神经检索的预算、执行清单、检查点和配对核验记录批量、分桶、CPU 执行器与运行库版本。基础检索不增加推理字段。旧档案只读兼容，旧神经检查点缺配置时不允许拼接不同环境。
- [跨批次对照](benchmarks/compare_live_runs.py)分别核对策略、检索通道、候选、预算、失败与共享来源，已知超限和未知用量分开计数。不能用别题未消耗的上限抵扣。A1 的首轮应来自同题同重复序号的 F。
- [评分恢复](src/researchos/evaluation/recover.py)先验证每份已确认分片、题集、用量、成功与失败标志、轨迹召回、共享首轮和盲审包，再重建归档。预检不写原批次，补导出不请求模型，已有文件不覆盖，最终清单最后落盘。失败示例使用 FROZEN_DATASET 占位，避免暴露本机目录。没有保存判定、确认不足或评分中断，均不得自动重试。
- 故障测试曾在 Windows 沙箱遇到硬链接拒绝。现采用同卷重命名，目标已存在即失败。已覆盖二次中断后的续写、并发写入保护、重算摘要后的矛盾记录、未知用量的原始失败项及已计数的评审结果。全为临时测试夹具，不能计入研究质量结果。

### Phase 12 产品与桌面

- [论文库备份](src/researchos/persistence/library_backup.py)导出规范清单与原 PDF，不含连接、缓存、研究历史或数据库文件。ZIP 无加密，仅用于可信设备。预览可展开最多 50 个冲突标题与原因。确认后在事务内复查来源、目标、损坏集合及合并容量，只新增条目。预览后另一窗口修改时返回 409。
- 服务器按块收发备份并限制成员和大小。旧库附件损坏或缺行保留冲突，允许恢复无关条目。健康的重复导入保留缓存，原件摘要相同可修复损坏内容。SQL 层限制异常大 BLOB 和元数据。已核验的免费查找缓存可能在低层损坏后暂时仍可读取，正式研究等路径重验原件。
- 桌面服务在数据目录持锁，第二个实例以 75 退出。原生保存面板接受目标路径后跟踪进行中的下载，保存或退出提示期间的失败延后提示，仍允许用户主动退出。Mac 构建显式收集推理库版本元数据。
- 全文查找可展开 CPU、本机运行库版本和批量。Edge 在测试 PDF 上依次切换 RRF、重排、BM25，检索与缓存复用正确。初版测试将浏览器安全软件注入的请求与应用请求混在一起。最终测试拒绝所有外部 HTTP，局部 API 写入仅允许三次检索。系统安全设置保持不变。

### 0.5.6 验收记录

Windows x64，Python 3.12.14、uv 0.12.17、Node.js 22.22.0。测试与实验使用隔离数据。工作区与解压目录分别运行，未累加重复测试。

| 环境 | Python 非 live 测试 | Swift 跳过 | Vitest | Edge |
| --- | ---: | ---: | ---: | ---: |
| 开发环境，含本机模型 | 1,000 通过 | 2 | 30 通过 | 46 通过 |
| 全新解压，基础依赖 | 1,000 通过 | 2 | 30 通过 | 45 通过 |

- 开发环境多一项真实 E5 与重排的 PDF 浏览器测试。两项跳过分别需要 macOS Swift 运行环境和 swiftc，未做原生窗口验收。桌面服务从临时目录启动两次，验证新装、升级兼容、替换与恢复 PDF、查找、引用、备份与关闭。开发环境带真实模型，独立基础环境不带模型。未构建、签名或发布 Mac 安装包。
- Ruff 检查和格式检查 204 个文件。mypy 在 Windows、Darwin、Linux 目标各检查 95 个源文件。两套环境的 Vue 类型检查、构建和 209 个前端文件哈希比对通过。Git Bash 语法检查通过。Vite 仍提示按需加载的 PDF.js 分块约 508 kB，npm 对 lucide-vue-next 有弃用提示。
- 最终源码清单 306 项，测试包解压后在新环境重打包字节一致。HTML 与 CSV 都能用无推理依赖的环境重建，文档相对链接均有目标。首次解压环境完成真实模型复核后，另一个新解压环境重新验证了新增的失败项与共享来源保护。两包中的检索实现、实验代码、依赖和界面完全相同。
- 本轮新增付费请求为 0。14 道独立单篇题与独立双篇题的人工工作继续暂缓，历史付费额度不再使用。项目仍为本地候选，未暂存、推送或发布。

## 0.5.7 · 双篇检索去向、正式启动核对与桌面可靠性

### 双篇开发回归

- [实际探针](examples/phase11/probe_pdf_coverage.py) 校验公开 ReAct 和 Reflexion 原件、查询和事后锚点的摘要。对同一次检索逆推最后一次覆盖调整前的完整列表，再正向重放并核对。旧通道筛选、模型批量和候选范围保持不变。分类统计依据同一 PDF 页和字符区间。
- 双篇同时进入前五的查询组数，BM25 和 RRF 从 0/4 到 4/4，E5 和重排从 1/4 到 4/4。共换入 14 个窗口，均挤出第 5 名。四组展示并集完整包含事后锚点的数量依次为 BM25 3、E5 3、RRF 3、重排 2，与调整前一致。此前归档的写作八段依次覆盖 3、1、3、1 个。仅限同一道开发题，不评答案质量，不把重复执行算成样本。
- [回放](examples/phase11/coverage_report.py) 校验归档候选数量、原名次和八个写作窗口，显示新增、移出、去重后锚点和写作选段。导出两侧 160 行位置记录。两次独立查找和解压源码借用已有真实权重的第三次结果字节相同，SHA-256 为 `a65f524a2ec9f1bb5423bf9d15e1b1c1b1ea30220dadb7ed20953826b36fa84c`。基础安装可用标准库重建相同的 HTML、CSV。

### 预算、追踪与本地体验

- 已接通独立单篇评测的事前复核凭据。储存脱敏摘要，计划、对齐、题序或复核导出不一致时拒绝。多篇独立题付费也需核对预算。相同计划目录与摘要下的首次执行和显式重试都用独占创建排重。合成并发验证每轮六个竞争者只允许一个成功。保留旧档缺凭据状态。单篇新归档的快照、补导出和清单核对启动摘要。此机制无法认证人员、授权和跨设备启动状态。
- 用量与回答分别校验，字段不全、类型错误或合计矛盾时保留原回答和预留量，不为统计缺失重发。跨运行比较显示未知，明确超限优先。历史零值未改动。
- 工作台区分通道、重排前展示、相关性与跨论文展示名次。可按论文筛选且不追加检索。Edge 中用三份临时 PDF 实测第 9 名提前到第 2 名，筛选后仍可跳回正确页。真实 CPU E5 和重排浏览器回归使用浏览器生成的测试文档。
- 清理原件行缺失后可能残留的同 ID 全文，不改动其他论文缓存。原生保存位置确认后，渲染进程或本机服务中断会提示文件可能不完整。Windows 真实复现长度 252 的 SQLite 检查点文件创建后写事务失败，扩展路径修复后验证长目录写入、只读查看、归档回查和 WAL。UNC 只测词法转换。
- 面试可用「为何第二篇出现了，关键证据仍未进入上下文」串联排序、覆盖、选段与核验。简历可写「实现多论文检索名次追踪与同池回放，为正式评测增加预算去重和评分后恢复」。不声称正式质量提升或已经发布 Mac 应用。

### 验收

- 开发目录与独立解压目录各通过 Python 1,104 项、跳过 2 项 Swift，前端各 33 项。Edge 开发目录 48 项（含真实 CPU 模型），基础解压目录 47 项。两套源码服务均经临时目录起停两次，完成检索、原件更换与恢复、升级兼容、备份和历史记录检查。
- Ruff 检查和格式检查 221 个文件。mypy 按 Windows、Darwin、Linux 各检查 102 个源文件。Vue 类型检查和构建通过。解压后离线重新安装，209 个构建文件逐字节一致，330 个源码文件重新打包一致。Vite 的 PDF.js 分块约 508 kB，npm 仍提示 lucide-vue-next 已弃用。
- 本轮新增付费请求为 0。未启用独立留出题、人工复核或新答案生成。尚需 Apple Silicon 实机验证原生故障路径、构建和 DMG。无发布、推送或暂存。

## 0.5.8 检索逐段去向与本机检索对照

### 实现和实测

- `probe_lineage.py` 每题只走一次生产检索。同一身份在 E5、RRF、交叉编码器前五的三位命中标记可区分找回和丢失。匿名记录保留名次、计数和次序摘要，不含段落原文和题目。两组脚本都只跑旧 m9 的 20 道题，在检索完成后才读取草稿标签。
- 前五目标依次为 20、15、20 个，共 39 个。必答点为 34、27、29 个，共 51 个。重排相对融合找回 8 个、移出 3 个，新增中有 5 个在 E5 前五已出现。5 个目标在池外，10 个在池中却未进任一前五。首尾各有 4 个独有目标。
- `probe_dense_rerank.py` 每轮重排完整池 780 对，另对仅向量候选实际重算 593 对。移除 187 个独有词法候选但沿用分数，命中 21、覆盖 33；真正重算后命中 19、覆盖 28。440 对分数变化，8 题前五成员变化。未单独控制量化与补齐效应，不据此声称加速或提升。默认路径保持不变。
- 单页报告和 CSV 支持按目标去向查看原始计数。两套记录均做三次进程级复跑，第三次复用本机模型并使用独立解压源码，逐字节一致。三次仍为同一批题。另用无第三方库的解释器从解压目录生成同字节报告，复核 CSV 的 20 行、68 列和逐段合计。
- 工作台支持用户主动对照两次不同策略检索，分别展示段落与页码变化。覆盖真实 CPU 检索、跳回原页和中途取消。分发审计拦截误包的备份、默认报告、环境示例，检查应用与引擎的最低系统版本。
- 面试可说明相同命中数如何掩盖目标替换，为什么过滤排序结果不能代替重新推理。简历可写「为混合检索实现逐段召回归因与真实重排对照，在 20 道公开开发题上完成多进程复现，并在桌面工作台提供原页定位」。

### 验收

- Windows 开发与独立解压目录分别通过 Python 1,211 项、Vitest 36 项，均跳过 2 项 Swift。Edge 分别通过 50 项（含本机 E5 与重排）和 49 项（无模型）。源码服务各在隔离数据目录启动两次。
- Ruff 检查与格式检查覆盖 231 个文件。mypy 在 Windows、Darwin 和 Linux 目标上各检查 107 个源文件。Vue 类型检查与构建通过，209 个构建文件逐字节一致。348 个源码文件通过打包审计与重打包检查。npm 仍提示 lucide-vue-next 弃用，PDF.js 延迟加载分块约 508 kB。
- 付费请求 0 次，未启动独立评测、人工复核或模型生成，未发布。仍待 Apple Silicon 上原生构建、安装与运行检查。

## 0.5.9 逐笔模型用量和核验中断

### Phase 11

- 用同一函数验证验收表和跨批次比较中的证据命中。核对同题、同次、同配置、候选顺序与目标映射，冲突时不给出错误的召回率。严格成功不能与无效引文、明确归一化失败或缺失必答点并存。补检增益报告尝试次数及其分母。
- A1 复用 F 首轮时传递缺少用量的请求数。总预算包含首轮，新增 Token 只统计分支自身。共享不完整时逻辑预算为未知，已确定超限优先。批次验收按是否携带本机账本列出能逐笔核对的运行数量。
- 两份公开历史回归分别有 9 和 6 笔模型调用，输入与输出合计分别为 21,784 和 25,849 Token。逐笔核对本机账本、事件与原有公开摘录，两个环境生成相同脱敏 CSV。核对前后各 18 个文件内容一致。两份报告均为部分完成，无新增生成。

### Phase 12

- 将运行用量和评测恢复共用的读取代码移到持久化层。未落盘、损坏、待确认、真实零值分别处理。剩余次数同时扣除新增和复用。工作台展开模型请求明细可按阶段核对用量、事件和耗时。冲突时明确提示。晚到的轮询不能覆盖已结算状态。
- 核验结果未确认时停止修复，旧检查点若已排入重写也会重新路由。正常语义纠错仍保留。审批拒绝只跳过补检，界面明确提醒后续可能产生费用。故障测试基于真实 StateGraph 和模拟传输，不作为生成评测数据。
- 面试可解释为何单次 HTTP 不重试仍可能在图层触发第二轮写作，以及为什么总量一致不能证明事件逐笔对应。简历可写「实现 LangGraph 核验中断与恢复保护，用 SQLite 逐次关联请求、事件及导出用量，区分实际新增与共享首轮，核对两份历史回归共 15 笔调用」。

### 验收

- 两环境分别通过 1,291 项 Python、45 项前端单测，各跳过 2 项 Mac Swift 测试。Edge 分别为 55 项和 54 项。开发环境浏览器测试含本机 E5 和重排。运行时浏览器断连曾出现 Windows 10054 日志，全部断言通过。
- 236 个文件通过 Ruff 格式与代码检查。mypy 在 Windows、Darwin、Linux 目标下各检查 110 个源文件。Vue 类型检查与构建通过。两套服务均完成隔离启动及恢复流程，209 个前端构建文件逐字节相同。360 个文件的源码包通过内容审计和重复打包。原 PDF.js 分块及 lucide-vue-next 弃用提示仍在。
- 新增付费模型调用 0。未做人审、独立题实验或发布。Apple Silicon 实机验证仍待办。

## 0.5.10 论文组配对与请求确认

### Phase 11

- 评测计划按题组、语料 ID、快照及可识别的 arXiv 版本传递合并论文，匿名编号绑定冻结顺序。先对同题多次运行求均值，再按论文组做 2,000 次重采样。20 组起给出区间，2 组起另列逐组剔除的敏感性范围。跨批缺失会区分单侧与双侧。缺数据不记成失败。
- 重新核对 20 题和两份已归档的 m9 检索记录。前五目标段落从 RRF 的 15/39 增到重排的 20/39。完整题都为 10/20，重排新增第 1、9、19 题，失去第 2、13、20 题。完整题率差 0 个百分点，探索性配对区间为 −25 到 +25，逐篇剔除为 −5.26 到 +5.26。单段 8/12 到 9/12，多段 2/8 到 1/8。开发集结果不用于正式准确率或默认配置选择。
- 面试可解释为什么重复运行不能当作新的独立论文，以及段落命中增加为何不保证多证据题完整。简历可写「在真实 QASPER 开发集实现逐题配对、论文分组重采样与缺测对齐，复核五种检索方案，定位重排前后完整题数相同但六题状态互换」。

### Phase 12

- 本地追问以随机请求标识核对已提交的对话轮次。丢响应后先读归档，不重放提交。PDF 解读展示可得的用量，保留当前窗口在途请求，超时需手动确认。界面等待、响应丢失和实际扣费分别表示。退出检查会复查期间发生的写操作。面试可说明为什么请求回执只能证明本地提交，以及为什么复查空闲状态需要检查写入代次。
- 两环境分别通过 1,315 项 Python、63 项前端单测，均跳过 2 项 macOS Swift，Edge 分别 60 和 59 项。开发环境含本机 E5 和重排，解压环境未安装 ONNX。Ruff 格式与代码检查 242 个文件，三平台 mypy 各 112 个源文件，Vue 类型检查和构建通过。209 份前端产物、30 行对照的 CSV 及 HTML 均逐字节相同。隔离启动、372 文件源码包审计及重复打包通过。保留 PDF.js 分块与 lucide-vue-next 弃用提示。
- 付费请求 0，未执行独立题、人工复核、Apple Silicon 原生验收或对外发布。

## 0.5.11 单篇与三篇的检索对照、归档核对及桌面升级

### Phase 11

- 在运行前分别固定两项实验的输入、覆盖口径和复跑要求。只用 m9 开发题，完成检索才读草稿标签。20 篇论文有 1,079 段，本地编号仅 94 个取值，合并时按论文摘要区分，保留原文字与篇内顺序。每组两次独立进程，分别为 40 × 2 和 60 × 2 次本机检索，匿名结果分别一致。
- 单篇扩为三篇后，重排前五完整题 10 → 9，命中目标段落 20 → 14。损失 6 个目标中，未入候选 2 个，篇内排名也在第五以后 1 个，篇内前五但合并后落后 3 个。其他论文没有本题标注。向量联合编码与分篇复用相比较，13/20 题前五成员改变，完整覆盖均为 7 题，新增第 9 题、失去第 11 题。重叠论文池仅报观测计数。详见[复算及边界](docs/evaluation.md#phase-11-从一篇扩到三篇)。
- 恢复核对检索字段、冻结证据和补检增益。归档关联评分摘要和四份最终派生报告，正式验收以逐题材料重算报告。旧档无摘要显示未绑定。未对独立题或已暂停的人审流程做任何操作。
- 面试可讨论扩库如何改变 IDF、候选、批次和截断，为什么相同完整率可能对应不同题目。简历可写「基于真实 QASPER 开发集完成 200 次本机检索，对齐 BM25、E5、RRF 和重排名次，量化扩库造成的候选损失与跨篇位置竞争，验证分篇向量复用对排名的影响」。不写成正式问答效果。

### Phase 12

- 新 PDF 任务绑定分页与检索窗口，旧任务只核对留痕证据。文库元数据核对主键，取消查找在逐页解析、索引与缓存提交时生效。编辑器切换、引用错页、地址变化时的密钥和启动失败时的发送均有回归。全库导出会提示笔记范围并校验版本。忽略工作台默认导出的报告、笔记与 RIS 文件名。
- Vite 记录前端输入及全部资源摘要，源码和打包验证拒绝资源遗漏、替换和版本混用。面试可谈不同窗口对同一文库的修改、预检与实际下载之间的竞态，以及为何只比较 PDF 文件散列无法发现解析结果变化。
- 在临时目录用 Git 2b9a9ff 的应用代码生成合成旧库，未恢复旧评测套件。Windows 下只为此试验换用当前文件锁、关闭旧版连接存储、写入 LF 并先关闭文件再改名。在副本上用新版启动两次，核对 PDF、笔记、页码、检索、原报告、引文、固定追问和待审批任务恢复。原已完成目录内容不变。这项服务迁移检查不覆盖 Mac 客户端和真实密钥迁移。
- 两套环境各通过 1,386 项 Python 和 68 项 Vitest，均跳过 2 项 Swift。Edge 分别 67 项和 66 项。开发环境使用真实本机检索模型，干净环境不装 ONNX。Ruff 252 个文件，三平台 mypy 各 116 个源文件、Vue 类型检查和构建通过。源码 393 个文件可重复打包。两套环境 210 份构建文件、扩库 HTML 与两份共 100 行的数据表逐字节一致。隔离服务启动及备份恢复通过。
- 新付费调用 0。未执行正式生成、人工复核、Apple Silicon 原生验收或发布。PDF.js 分块及 lucide-vue-next 弃用提示仍在。

## 0.5.12 归档复算、终态补导出与升级演练

### Phase 11

- 单篇归档通过字段白名单输出匿名摘要，按题号、方案、重复次序展示每次尝试。分开标记档案完整性、正式批次检查、标签复核和运行后盲评。验证时重读归档及可选凭据，重新计算摘要和输出。显式兼容早期 m9 仅适用于固定版本、完整轨迹的词项记录。
- 第 6 题历史档案复算，4 次检索、9 次历史模型请求，候选命中 3/3，返回 0/3，严格成功 0/1，盲评待办。双篇旧档 6 次历史请求、25,849 Token，7/7 引用可定位，整体仍为 partial。两组共 43 个原文件哈希不变。匿名输出不包含原问题、答案、提示、模型配置和路径。
- 双篇启动清单关联预算、请求和重试前序。发生脱敏替换且无法核实原文时阻止付费启动。新增脚本逐次盘点，冲突、丢失和未知不作零消耗。归档前保存终态摘要，导出中断后可从数据库副本重算文件，核对原输入和账本后只补缺件。复用已记账事件，最后更新清单。旧档无摘要时拒绝补写。
- 面试可讲为什么“模型是否计费”“图是否结束”“报告是否写完”要独立记录，以及如何用故障注入验证断点。简历可写「为 LangGraph 多论文研究实现请求对账和终态导出恢复，支持在不重复推理的情况下补齐中断的报告文件」。

### Phase 12

- 增加上下文查找、匹配页导航、全角跳页、分层关闭和键盘焦点恢复。Edge 用实际 Ctrl 组合键及合成 Meta 事件验证。固定旧服务源码摘要，在临时库生成合成材料后迁移副本。检查历史、追问、审批、引文、笔记、页码、检索、导出及备份预览。面试可讨论如何用旧程序生成兼容性测试数据，在隔离副本上验证升级和第二次启动。简历可写「建立桌面服务跨版本升级回归，覆盖 PDF 阅读状态、历史引文和待审批工作流」。
- Windows 开发环境、独立解压的无 ONNX 环境分别通过 Python 1,427 项，各跳过 2 项 Swift。Vitest 均 70 项，Edge 69 / 68 项。Ruff 260 个文件，三平台 mypy 各 121 个文件，Vue 类型检查和 Vite 构建通过。两套环境 210 项网页资源一致，404 文件源码包可重复构建。升级 JSON 与旧第 6 题匿名导出逐字节一致。
- 本轮 0 次付费请求，未操作独立题、人工复核或发布。Windows 的历史源码适配和未验部分见[桌面验收](docs/macos.md#在临时副本上验证升级)。仍有 PDF.js 分块和 lucide-vue-next 弃用提醒。

## 0.5.13 未确认请求处理、真实查找性能与桌面数据保护

### Phase 11

- 真实图在初始规划或证据审查响应不明时停止本次尝试的后续模型调用。已合并的原文仍可查看。系统停止说明和保留的摘录不当作已生成答案计分。保留 F 首轮快照和 A1 共享用量，按轮次区分首轮失败和仅补检失败。合成故障覆盖 schema 修复超时、提示词变化、旧检查点、终态补导出和状态计数。
- 单篇启动盘点按计划核对各次尝试的前序、共享和评审请求。缺目录、重复归档或异常材料不会补出请求数。用量缺报与请求计次单独标记。合成测试中硬链接检查通过模拟链接数验证。无需打开独立集或发起模型请求。
- 在 ReAct、Reflexion 原件上用本机 E5 做四轮反向交错对照。总计 28 次查找，逐次检查原文定位与输出摘要。每轮段落编码分别为 1,016、508、508、1,016，查询各 7 次。实测用时 52.908、25.801、25.020、47.804 秒。详见[计时口径](docs/evaluation.md#在两篇论文间反复切换)。没有将几个时间点外推到端到端研究速度。
- 面试可解释为什么超时与失败要分开、为什么共享首轮不能重复计费，以及为何量化模型不能随意拆开矩阵。简历可写「在两篇公开论文的四轮 28 次本机检索中，用整组向量复用将每轮段落编码量从 1,016 降至 508，逐次核对排名和原文定位」。

### Phase 12

- 单工作台缓存至多四组完整有序矩阵、合计不超过 1,024 个窗口。并发请求按组上锁，最久未用的组优先淘汰。切换问题重新编码，删除、修复或换编码器会失效。正式工作流不读取该缓存。
- 跨页和越界选区禁止整页回退。解读回答保留到明确处理，超长笔记可修改后本地重试。暂存结果进入退出提醒和断线恢复，删除时隔离迟到的响应。工作台启动失败提供无需入口脚本的提示。可在面试中说明选区变化、对话框焦点、迟到回调和删除后重新导入同一文件产生的竞态。
- Windows 开发和独立安装环境各通过 Python 1,467 项，各跳过 2 项 Swift，Vitest 各 73 项，Edge 76 / 74 项。Ruff 266 文件，Windows、macOS、Linux 目标 mypy 各 124 个文件。源码服务两次启动、210 项前端产物、414 文件源码重打包、旧版升级、旧档摘要和检索报告复算通过。测试安装仍提示 lucide-vue-next 弃用与 PDF.js 大分块。
- 仍需单独处理单智能体 B1 在恢复时的搜索许可变化、研究子任务超时、核验未确认的评分和跨重复运行编号检查。未进行独立样本检索、人工复核、付费请求、Apple Silicon 验收或 GitHub 发布。

## 0.5.14 中断恢复、评分可信度和 PDF 定位

### Phase 11

- 图节点执行前检查 SQLite 操作顺序、状态和输入摘要，区分首次写作与修复。修复旧版同一编号的两步写作时，只允许精确匹配的历史输入。B1 按进入节点时的剩余预算重建提示，不改变账本。检索工具选择结果未知时，由预留事务阻止后续模型请求，已获预留的并行分支仍可完成。保留已取回的原始证据。
- 在两份独立解压源码上复现同一 B1 故障。真实 StateGraph、合成语料、HTTPX 模拟传输，请求上限 4，第二次决策时中断。0.5.13 恢复后又发起决策和核验，累计 4 次。0.5.14 累计仍为 2 次，原因 `writer_failed`。两者均有一次本机检索和一次未确认、缺用量请求。未向供应商发送请求。测到的是控制流差异。
- 单篇新计划固定 v4，未确认的核验或检索选择保留在失败分母，系统文案不计作模型答案。保留历史 v3 核对。检查同批与跨批运行 UUID，F/A1 仍可共享实际首轮。原开发第 6 题脱敏输出与旧文件逐字节一致，原档 25 文件不变。
- 面试可以讲请求内容为何会随预算改变，以及如何区分格式纠正、可重试失败和已经发出但结果未知。简历可写「基于 LangGraph 检查点与 SQLite 请求账本实现中断恢复，在第二次决策中断的故障注入场景中将恢复后额外请求从 2 次降至 0 次，保留未知用量」。

### Phase 12

- 混合页高时测量排版前后目标页的位置差，处理浏览器原有滚动锚定，用户主动导航后停止校正。快速关闭和重开同一版本 PDF 时使用在途页码，初始化不回写旧值。原先两种滚动锚定配置和一次保存延迟均能复现问题，修复后 Edge 回归通过。
- Windows 开发环境和解压离线安装环境各通过 1514 项 Python、75 项 Vitest，各跳过 2 项 Swift，Edge 分别 79 / 77 项。Ruff 268 个文件，mypy 三个平台目标各 124 文件。工作树含 ONNX、基础环境不含 ONNX。两次源码启动、210 个编译资源比对、418 文件源码重打包、旧版 Windows 适配源码升级、公开检索报告复算通过。保留 PDF.js 大分块与 lucide-vue-next 弃用提示。
- 后续检查同一研究内重复检索、PDF 词项截断、双论文原始预算关联，以及会话存储不可用时的已受理研究。未使用独立集、未人工复核、未调用付费服务、未做原生 Mac 验收或发布。

## 原开发机的暂停检查点（内部快照 0.5.15）

- 按用户要求暂停，已完整验证的最近源码包是 0.5.14。当前改动保留在本地工作树，未提交、未推送、未发布。人工复核、独立题和全部付费请求仍暂停。
- Phase 11 在冻结段落研究的同一执行器内合并相同神经检索输入，工具次数与实际编码、评分量分开计算。引入推理配置 `frozen_search`，拒绝新旧设置混合配对。PDF BM25 根据实际有序词项及 48 词截断判重。双论文预算与事件逐笔核对，拒绝用同目录无关文件恢复。
- 第 6 题原有 4 条查询各不相同。人为设置每条取前 2 和前 5 的两个请求，用 62 个真实段落和两套本机模型测试。每组 8 次，复用前后 E5 查询编码 8 → 4，重排输入 310 → 155 对，8 份输出摘要相同。两个进程分别完整重放，JSON 字节一致。仅用于观察重复条件下的计算量，不能作为独立评测、原负载提速或费用节省结论。
- Phase 12 修复禁用会话存储时已受理的研究无法正常导航。论文库可按窗口查看和清除暂存解读，其他窗口换版或删除后仍可识别原版本。定向覆盖两个浏览器存储错误和两种跨窗口时序。原生 Mac 待验。
- 验证已执行。核心新增及相邻模块的不同批次通过 60 项检索、76 项 PDF 查询相关、95 项预算恢复相关、142 项评分与工作流定向 Python 测试。批次有重叠。前端类型检查、77 项 Vitest 及生产构建通过。Windows Edge 完整回归 83 项通过，服务日志出现 WinError 10054 连接重置，未导致用例失败，原因待查。 未跑本版本完整 Python 和独立源码包验收。
- **当时阻塞封包的问题，现已修复。** 同输入并发时，内存复用可早于原操作落库。复用任务先提交后中断，若恢复时取消原计算任务，导出可报「复用检索缺少相同候选与排序的原始计算」。独立合成检查已复现，定向回归尚未覆盖。恢复开发先检查数据库提交与发布顺序。面试可讲清楚计算完成、持久化和可恢复三个时点的区别。修复并重新验收前不把这项并发能力写成已交付功能。

## 0.5.0 跨设备合并与 macOS 验证

- 在 `4125bc3` 基础上合并另一台电脑的源码。传入的 423 个项目文件覆盖本地全部 143 个跟踪路径，56 个保留、87 个更新、280 个新增。清理重复版本时原位替换旧实现，排除两份 Finder 元数据。本机连接配置、论文库、历史运行目录和个人上传指南均保留，上传指南不进入分发包。
- 同步 Python 版本、前端版本、两份锁文件和构建时读取的版本。恢复原交接文档中的五项工作和消融对照，合入 Phase 9–12 的实际进度。原机快照号保留在历史记录里。导入的 35 份 JSON 与 CSV 在统一换行后与来源一致，未带回原机的 `runs/`。
- 两项新回归先在原实现失败。相同输入并发时，现在先保存检索操作及对应的排序事件，再允许同组任务复用。任一步写入失败，等待任务可以重新计算。恢复时保留原有来源校验，缺失的事件仍按不完整记录处理。
- Mac 上复现了历史清理误匹配大小写不同目录的问题。删除和重试前核对磁盘实际目录名，覆盖原始目录与待清理目录。桌面进程测试在受限环境中无法监听回环端口，放行本机端口后已通过。
- 在 Apple Silicon、Python 3.12 和 Node 22.22.0 环境运行。Ruff、格式检查和三个目标平台的 mypy 通过。排除在线用例后 1,549 项 Python 测试通过。前端类型检查、77 项 Vitest、生产构建、81 项 Edge 测试通过。PDF.js 产物超过 Vite 500 kB 的提醒阈值。
- 源码服务通过首次启动、重启和从 `0.4.1` 隔离升级检查。使用临时资料核对笔记、页码、历史证据、追问、审批恢复、导出和备份预览。已核对源码包清单、重新打包一致性和 wheel 安装。干净目录重新构建工作台并通过 34 项检索、历史清理与打包测试。
- 用本机已冻结题集重放第 6 题的四次关键词检索。随包的两轮 20 题开发集记录在策略、计数与目标名次上相符。未调用模型 API，未产生新评测成绩。未附带外部权重，未执行依赖它们的两项浏览器测试。原生窗口与 DMG 待验，未发布。

### 0.5.0 本机检索模型安装与补测

- 从 Hugging Face 下载项目固定的 multilingual-e5-small 和 mMARCO MiniLM 量化权重及分词器。四个文件合计 271,093,591 字节，在项目和桌面应用的模型目录分别通过 SHA-256 校验。项目环境已安装 `retrieval` 依赖，原有 API 配置不变。模型文件保留在 Git 和安装包之外。
- Apple Silicon CPU 实测 E5 输出 384 维向量，重排器能对候选片段评分。58 项相关 Python 测试通过。桌面源码服务在隔离资料下连续两次启动，检索、重排与向量复用均通过。另行补跑 `web/e2e/inference.spec.ts` 的两项 Edge 测试，均通过。未调用外部生成模型，未测试打包后的原生窗口。

### 0.5.0 macOS 预览版打包

- 在 Apple Silicon 上生成 [ResearchOS 0.5.0 安装包](docs/releases/0.5.0.md)。首次构建时，`meteorjson` 默认选用的 arm64 文件要求 macOS 15，未通过部署目标检查。在隔离打包目录改用 `uv.lock` 里同版本 3.13.0 的 universal2 构建，校验其 SHA-256 后重新打包。应用与服务版本均为 0.5.0。
- DMG 的 SHA-256 为 `bd2b108d648ddb311fbedc3b726b13c59eb8474d4ae7d0fc30192aef8ccc7cb1`。已核对镜像、临时签名及 arm64 部署目标，挂载只读镜像并在卸载后启动隔离副本。空配置与外置权重两种启动检查均通过，含 E5、重排与向量复用。未做 Apple 公证，未在 macOS 14 真机验证原生界面。
