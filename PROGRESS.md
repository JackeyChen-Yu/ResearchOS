# 开发进度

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
| `uv run python examples/phase1/reproduce.py --output examples/phase1` | 退出 0，保存三次运行的实际产物 |
| `uv run researchos run --mode offline --question '甲和乙哪个更好？请检查实验条件是否一致。'` | 退出 0，运行 ID `5de178fb-324b-45d8-80cb-8fff7e91c23e` |
| `uv run researchos inspect --run-id 5de178fb-324b-45d8-80cb-8fff7e91c23e` | 退出 0，读取真实的报告和轨迹位置 |
| `uv build --wheel --out-dir dist` | 退出 0，检查 wheel 包含三份合成语料且未打包 `.env` 或 uv 缓存 |

首轮全目录 Ruff 误扫工作区内的临时依赖缓存，首轮 mypy 报 12 项构造器类型问题。
随后排除缓存、启用 Pydantic 的 mypy 插件、重新安装依赖并修复 URL 类型。上表是修复后结果。

### 第 08 节验收

三个变体首轮均检索到 D1、D2。Critic 识别环境、预算和任务集不一致，为第二轮追加
`方法乙 环境X 预算4 任务集T 任务数20`。每次实际执行两轮和三次本地检索，模型及外部请求均为 0。

| 语料 | 实际结果 | 产物 |
| --- | --- | --- |
| 原始 | 甲 14/20，乙 13/20，甲高 5 个百分点 | [报告](examples/phase1/baseline/report.md) · [轨迹](examples/phase1/baseline/events.jsonl) |
| 删除 D3 | 补查为空，无法直接比较，停止于 `no_new_strategy` | [报告](examples/phase1/missing-d3/report.md) · [轨迹](examples/phase1/missing-d3/events.jsonl) |
| 反转 D3 | 甲 14/20，乙 15/20，乙高 5 个百分点 | [报告](examples/phase1/reversed-d3/report.md) · [轨迹](examples/phase1/reversed-d3/events.jsonl) |

逐条复核三套归档中的 3、2、3 条引用均可在快照中按字符区间定位。
每个案例目录还含来源、计划版本、审查、任务结果、用量和 manifest。该数据集只用于机制验收。

### 后续阶段

Phase 1 结束时，Send 并行、论文接口、DeepSeek 和独立语义复核留给 Phase 2。
恢复、正式 smoke 评测和前端按后续阶段实施。参见 [架构](docs/architecture.md)、[技术决策](docs/decisions.md) 与
[面试复盘](docs/interview.md)。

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
| `uv run researchos inspect --run-id e63a3d31-a4eb-4e0d-b550-aa4178ae8ab5` | 退出 0，[实际事件](runs/e63a3d31-a4eb-4e0d-b550-aa4178ae8ab5/events.jsonl)显示先派发两项初始任务，再派发一项补检 |
| `uv run python examples/phase1/reproduce.py --output runs/phase2-counterfactuals` | 退出 0，三种变体结论与 Phase 1 一致。每次都是两轮、三次本地检索、零外部请求和零模型请求 |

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
参见 [Phase 2 架构](docs/architecture.md) 与 [面试复盘](docs/interview.md)。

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

实际产物见 [审批报告](runs/phase3-approval/ab004512-a5ec-4a1f-bc2b-614ac398bc0f/report.md)、
[审批轨迹](runs/phase3-approval/ab004512-a5ec-4a1f-bc2b-614ac398bc0f/events.jsonl)、
[本地恢复轨迹](runs/phase3-recovery.LC1R9r/test_s09_sigkill_after_tool_co0/runs/8ad120bf-8cb8-4644-a997-6c61ed651d5b/events.jsonl)
和 [未知外部操作用量](runs/phase3-recovery.LC1R9r/test_s09_uncertain_external_re0/runs/cb42fc74-a885-4305-872c-34c08836eaef/usage.json)。
外部请求用 MockTransport 注入，未使用真实 API 进行连通性或计费验证。
面试要点见 [Phase 3 复盘](docs/interview.md)。

Phase 4 从 `uv run pytest -q -m 'not live'` 开始。正式评测入口、基线、消融和冻结数据集按计划在 Phase 4 实施。

## Phase 4 · 正式评测

**离线验收通过。** 开工前 Phase 3 基线 60 项通过。本阶段已实现评测 CLI、B0/B1/F/A1/A2、
记忆专项 A3、可复建的冻结语料、规则评分、盲审包、可选模型复核和单独的连通性探测。
开发集 10 道，冻结候选集 40 道，四类各 10 道。语料为合成场景，人工标注状态均为 draft。

### 实际执行

| 命令 | 结果 |
| --- | --- |
| `uv lock --check`、`uv sync --frozen --all-groups` | 均退出 0 |
| `uv run ruff check .`、`uv run ruff format --check .`、`uv run mypy src/researchos` | 均退出 0，36 个源文件通过类型检查 |
| `uv run pytest -q -m 'not live'` | 退出 0，70 通过、0 失败、0 跳过 |
| `uv run researchos eval --suite smoke --mode offline` | 退出 0，12/12 组机制通过，3/3 可恢复故障用例通过；[报告](runs/evaluations/smoke-20261218T191840Z-25afa543/summary.md) |
| `uv run researchos eval --suite memory --mode offline` | 退出 0，7 组两轮任务，F/A3 合计 14/14 策略合规；[报告](runs/evaluations/memory-20261218T191843Z-9c8894c0/summary.md) |
| `uv run researchos eval --suite dev --mode offline` | 退出 0，实际成功 46/50，0 个系统错误；[报告](runs/evaluations/dev-20261218T192156Z-aba45f5f/summary.md) |
| `uv run researchos eval --suite frozen --mode offline` | 退出 0，实际成功 186/200，0 个系统错误；[报告](runs/evaluations/frozen-20261218T192158Z-494afa4b/summary.md) |
| `uv run python benchmarks/build_v1.py --output <新目录>` 与 `diff -q -r benchmarks/v1 <新目录>` | 均退出 0，生成文件逐字节一致 |
| `uv build --wheel --out-dir <临时目录>` | 退出 0，确认 wheel 包含 4 个冻结文件，未包含 .env 或运行产物 |
| `uv run researchos eval --suite dev --mode live --case-id dev-01 --strategy B1 --judge --dry-run` | 退出 0，显示最多 18 次候选模型请求、3 次评审请求、0 次外部检索；未发送请求 |
| `uv run researchos eval --suite connectivity --mode papers --dry-run` | 退出 0，显示向两个论文提供方各最多一次请求；未发送请求 |

首次对照发现评分器把缺少同条件复测时的正确保守回答归为“综合不足”。
已改为根据证据账本区分检索缺失和综合不足，并重跑开发集与冻结候选集。受影响的是失败分类，成功计数一致。

### 实测结论

冻结候选集 B0 36/40，B1 40/40，F 40/40，A1 30/40，A2 40/40。
F 相对 A1 高 25 个百分点，局限于需要补检的比较题；F 和 B1 同分。
逐题检查 F/A2 的所有 40 份计划完全一致。14 次失败均归因于检索缺失，
失败报告记录三个不同的实际题目、对应日志和复现命令。
冻结候选集抽取了四种题型中的 8 道，归档 40 份盲审包。

人工复核与独立模型评审实际均为 0，真实模型和外部论文接口请求为 0。
结果属于草案合成语料上的自动规则估计。线上端到端、人工审核及费用仍待授权或执行。
详见 [评测方法](docs/evaluation.md) 与 [面试复盘](docs/interview.md)。
Phase 5 从已通过的机制和评测入口接入 FastAPI/SSE 与工作台，本次未开发前端。

## Phase 5 · 产品展示

**本机验收通过。真实 DeepSeek 鉴权和响应通过，联网研究端到端未通过。**
工作台具备研究、报告、评测三个视图。FastAPI 与 CLI 共用研究服务，SSE 推送已落盘事件并支持 Last-Event-ID。
报告可查看逐条证据、字符定位和核验状态，可下载 Markdown / JSON。审批、取消和恢复已接入。
服务在回环地址运行，模型研究及论文检索从界面发起时需明确同意外发。
关键文件为 `src/researchos/api/`、`web/src/`、`web/e2e/workbench.spec.ts`。

### 实际执行

| 命令或动作 | 结果 |
| --- | --- |
| `uv sync --all-groups` 后 `uv lock --check` 和 `uv sync --frozen --all-groups` | 全部退出 0，安装并锁定 FastAPI、Uvicorn |
| `uv run ruff check .`、`uv run ruff format --check .`、`uv run mypy src/researchos` | 全部退出 0，40 个源文件通过类型检查 |
| `uv run pytest -q -m 'not live'` | 退出 0，76 通过、0 失败、0 跳过 |
| `uv run researchos eval --suite smoke --mode offline` | 退出 0，12/12；[报告](runs/evaluations/smoke-20261219T064717Z-9d197c3d/summary.md) |
| 校验 Node.js 22.22.0 官方 darwin-arm64 安装包，`npm --prefix web ci --offline` | 均退出 0。Node 安装在项目本地目录，npm 使用锁文件 |
| `npm --prefix web run typecheck`、`npm --prefix web test`、`npm --prefix web run build` | 均退出 0，前端单元测试 4 通过 |
| `npm --prefix web run test:e2e -- --output runs/phase5-browser-final` | 使用本机 Microsoft Edge，退出 0，3 通过。覆盖任务派发、引用、下载、审批拒绝、取消恢复和 390px 移动端布局 |
| `researchos serve --host 127.0.0.1 --port 8000` | 已启动，回环 GET 实际读取到首页和 API 配置 |

浏览器验收截图见 [桌面工作台](runs/phase5-browser-final/workbench-desktop-run-stre-2438b-tion-and-downloads-a-report/desktop-workbench.png)、
[证据抽屉](runs/phase5-browser-final/workbench-desktop-run-stre-2438b-tion-and-downloads-a-report/desktop-evidence.png) 和
[移动端评测](runs/phase5-browser-final/workbench-mobile-can-navig-ba443-without-horizontal-overflow/mobile-evaluation.png)。
第一次普通沙箱 curl 无法访问回环地址，随后在本机回环权限下读取首页和配置成功。
浏览器验收全程只访问本机离线运行与本地评测归档。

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
  [报告](runs/phase5-live/c71d04de-f8c9-4f5f-9aad-861b7da1ea4a/report.md) ·
  [实际用量](runs/phase5-live/c71d04de-f8c9-4f5f-9aad-861b7da1ea4a/usage.json) ·
  [事件](runs/phase5-live/c71d04de-f8c9-4f5f-9aad-861b7da1ea4a/events.jsonl)。

Phase 6 进入交付复现、部署边界说明和验收清理。当前剩余线上项为论文接口连通性和修复后的真实端到端复验。
参见 [架构](docs/architecture.md)、[三分钟演示](docs/demo.md) 与 [面试复盘](docs/interview.md)。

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

[连通性结果](runs/online-verification/connectivity-20261219T065019Z-360c4d9b/summary.md) ·
[原始截断报告](runs/online-verification/live/56432f0a-c8ce-4adf-8242-7660952b94c6/report.md) ·
[复测报告](runs/online-verification/writer-recheck/56432f0a-c8ce-4adf-8242-7660952b94c6/report.md) ·
[累计用量](runs/online-verification/writer-recheck/56432f0a-c8ce-4adf-8242-7660952b94c6/usage.json)。
本次是一次应用链路验收，Phase 4 系列的真实模型对照评测仍未执行。

## Phase 6 · 交付

状态为本机离线验收通过。真实模型与论文接口沿用上轮诊断记录，本阶段未发起计费请求。

增加 [无密钥 CI](.github/workflows/ci.yml)、[源码归档脚本](scripts/package_release.py)、[交付手册](docs/delivery.md) 和
[可携带验收产物](examples/phase6/README.md)。更新 README 常见问题、三分钟演示、评测和面试复盘。
源码 ZIP 与 CLI wheel 交付在 `dist/phase6/`。ZIP 附带合成报告和引用卡，
云端服务的用量记录只含统计。完整本机归档保存在 `runs/`。

| 实际命令 | 退出码与结果 |
| --- | --- |
| `uv sync --frozen --all-groups --python "$CONDA_PREFIX/bin/python"` | 首次从 base 启动退出 2，解释器为 3.14。激活 `research` 后从新解压目录退出 0，使用 Python 3.12.15 并新装 61 个包 |
| `uv run researchos --help`，README 的 `run`、`inspect`、`resume --decision approve` | 均退出 0。默认研究完成，待审批的独立运行恢复并完成 |
| `uv run ruff check .`、`uv run ruff format --check .`、`uv run mypy src/researchos`、`uv run pytest -q -m 'not live'` | 均退出 0。78 项通过，0 项失败 |
| `uv run python examples/phase1/reproduce.py --output …` | 退出 0。默认语料得出甲高 5 个百分点，删除 D3 后保守收尾，反转 D3 后方向翻转 |
| `uv run researchos eval --mode offline --suite <suite>` | smoke 12/12，已触发可恢复故障 3/3；dev 46/50，frozen 186/200；memory 14/14。四组均退出 0，质量对照的系统错误均为 0 |
| `npm --prefix web ci --offline`、`run typecheck`、`test`、`run build`、`run test:e2e` | 均退出 0。4 项前端单测与 3 项 Edge 浏览器测试通过。锁定的 `lucide-vue-next` 有上游弃用提示 |
| `uv build --wheel`、`uv export --frozen --no-dev --no-emit-project`、`uv pip sync`、`uv pip install --no-deps` | 均退出 0。独立安装的 wheel 从源码树外完成离线研究和 dev-01 单题评测，内含两套离线数据 |

完整评测归档位于 `runs/phase6-validation/evaluations/` 的
`smoke-20261219T070136Z-5ccd0dc5`、
`dev-20261219T070139Z-3caef0a1`、
`frozen-20261219T070140Z-13d11145` 和
`memory-20261219T070146Z-1ac94e99`。
命令日志和反事实报告位于 `runs/phase6-validation/`。

待核验项是托管 Linux CI、人工标签审阅、受控真实模型对照及真实模型费用。
工作区没有 Git 仓库。真实对照开始前，先运行
`uv run researchos eval --mode live --suite frozen --dry-run` 核对请求上限，再取得本轮所需授权。

## 0.2.0 · macOS 桌面版

- 使用 AppKit 和 WebKit 提供原生窗口、菜单及导出对话框。Vue 工作台改用 macOS 系统字体、可收起边栏、分段控制与明暗外观。参见 [AppKit 启动器](macos/ResearchOS.swift) 和 [桌面版说明](docs/macos.md)。
- [桌面后端](src/researchos/desktop.py) 复用原有研究与证据图，使用动态回环端口和每次启动生成的会话凭证。应用使用独立的 Application Support 目录，退出时关闭启动管道。附带的评测来自 Phase 6 已执行的合成语料归档。
- 本机 macOS 27.0.1 arm64 实测。Ruff、格式检查、mypy、79 项 Python 测试与离线 Smoke 12/12 均通过。Vue 类型检查、4 项前端单测、4 项 Edge 端到端测试及 Vite 构建均通过。
- 编译调试时修正了图标的位图参数。最终构建使用 `bash scripts/build_macos.sh dist/macos-release`，通过 app 签名结构和 DMG 校验。候选 DMG 挂载后复制到临时位置，包内服务实际完成研究、可定位引用与报告下载，AppKit 窗口实际显示工作台。原始日志在 `runs/macos-validation/`。
- 最终 DMG 再次独立挂载，包内服务通过启动、访问控制、离线研究、引用核验、导出和退出验收。原生窗口提交的离线运行达到 `evidence_sufficient`，发布 3 条引用。
- [GitHub v0.2.0](https://github.com/JackeyChen-Yu/ResearchOS/releases/tag/v0.2.0) 已公开，DMG 和校验文件的远端大小与 SHA-256 摘要均核对一致。[托管离线 CI](https://github.com/JackeyChen-Yu/ResearchOS/actions/runs/50463350690) 已通过。部署目标为 macOS 14、Apple Silicon。当前证书列表无 Developer ID，交付为临时签名的预览版，未执行 Apple 公证或真实 API 运行。

## 0.3.0 · 客户端设置与在线研究

- 按 [桌面版产品大纲](docs/product-outline.md) 重做主流程。客户端可保存及导入模型连接、测试服务并读取模型列表。密钥由 macOS 钥匙串保存。研究报告和论文检索均运行模型研究图，历史记录与报告归入各自任务。
- 桌面默认 4 轮、12 次检索和 24 次模型请求。高级选项支持 1–6 轮。研究任务保存来源、时间范围及排序，OpenAlex 提供的引用次数与获取日期随证据保存。进度区可折叠长计划和证据缺口。
- Ruff、格式检查、mypy、81 项 Python 测试和 12 项机制检查通过。Vue 类型检查、4 项单测与 4 项浏览器端到端测试通过。模拟接口测试覆盖论文检索触发模型规划、选源、审查、写作和引用复核。本阶段的模型请求验证使用模拟接口。
- 本地构建为 `dist/macos-030/ResearchOS-0.3.0-macOS-arm64.dmg`。挂载、SHA-256、应用签名校验、包内服务测试及独立模拟凭证的实际钥匙串读写均通过。日志位于 `runs/macos-030-validation/`。

## 0.3.1 · 研究历史和精确日期检索

- 研究历史支持确认后删除单条记录。队列内或持有执行锁的任务会拒绝删除。浏览器覆盖取消删除与确认删除，API 测试验证对应记录消失且其他记录仍可打开。
- 固定研究基准日并解析「近三个月」等相对时间。arXiv 与 OpenAlex 接收明确的日期参数，具有精确日期窗口的任务过滤缺少日期或超出区间的候选。补检、任务详情和报告共用保存下来的区间。
- 重写 README，更新 macOS 使用说明与 0.3.1 发布说明。Ruff、格式检查、mypy、89 项 Python 测试、4 项前端单测和 5 项浏览器端到端测试已通过。模型调用验证使用模拟接口。日志与打包验证产物位于 `runs/macos-031-validation/`。
- 从最终 DMG 挂载安装副本，通过签名、页面资源与包内历史删除验收。Git HTTPS 传输超时后使用 GitHub REST API 写入相同的源码树并快进 `main`，发布提交为 `47a81dac228334626d0346cf68b51fbf59939927`。[公开预览 v0.3.1](https://github.com/JackeyChen-Yu/ResearchOS/releases/tag/v0.3.1) 的两个资产与本地 SHA-256 一致。[GitHub Actions](https://github.com/JackeyChen-Yu/ResearchOS/actions/runs/50470361152) 已通过。

## 0.3.2 · 设置页模型检测

- 「读取模型」和「验证模型输出」分别处理配置校验、HTTP 错误、服务端响应体和模型输出。结构化验证沿用研究请求的响应结构，区分空白、截断、非 JSON 和内容校验失败。每次点击只发送一次验证请求。
- 102 项 Python 测试、4 项前端单测、5 项浏览器端到端测试以及 12 项机制检查通过。模型验证回归使用模拟响应，不消耗用户的 DeepSeek 额度。
- 本地安装包位于 `dist/macos-032/ResearchOS-0.3.2-macOS-arm64.dmg`，打包与验证日志位于 `runs/macos-032-validation/`。

## 0.3.3 开发构建 · macOS 本地连接配置

- 移除原生启动器和后端的钥匙串集成。客户端将连接设置写入应用数据目录的 `.connection.json`，通过权限为 `0600` 的临时文件原子替换。设置 API 仅返回密钥是否已配置，旧 `.env` 仍可在设置页导入。
- Ruff、格式检查、mypy、104 项 Python 测试、4 项前端单测、5 项浏览器端到端测试以及 12 项离线机制检查通过。回归测试覆盖重新加载、切换服务商清除旧密钥、保存失败保留旧配置和拒绝符号链接。测试没有请求真实模型。
- 本地安装包位于 `dist/macos-033/ResearchOS-0.3.3-macOS-arm64.dmg`。从 DMG 挂载复制后，应用签名、DMG 校验和、设置保存、文件权限、引用核验、导出和删除单条历史记录均通过验证。构建和评测记录位于 `runs/macos-033-validation/`。

## 0.3.2 发布构建 · macOS 本地连接配置

- 将移除钥匙串的开发构建重新编号为 0.3.2，统一源码、锁文件、应用包和 DMG 版本，并更新 README 与发布说明。
- Ruff、格式检查、mypy、104 项 Python 测试、Vue 类型检查和 4 项前端单测通过。从最终 DMG 挂载复制得到的应用通过签名、包内版本、设置保存、文件权限、引用、导出和历史删除验证。发布安装包为 `dist/macos-032/ResearchOS-0.3.2-macOS-arm64.dmg`，构建与检查记录位于 `runs/macos-032-release-validation/`。

## 0.4.0 · 论文库、PDF 精读和报告追问

- 将 Python、前端和应用包版本统一为 0.4.0。Apple Silicon 本地安装包位于 `dist/macos-040/ResearchOS-0.4.0-macOS-arm64.dmg`，最低支持 macOS 14。
- 157 项 Python 测试、7 项前端单测及静态检查通过。挂载最终 DMG 后验证了 SHA-256、应用签名、架构和包内版本。使用包内服务与界面资源验证了导入论文、渲染和搜索 PDF、带引用的报告追问，使用临时数据和离线研究。验证记录位于 `runs/macos-040-validation/`。

## 真实论文消融评测

- 下载并核对 QASPER 官方测试集校验和，冻结 20 道英文论文问答，其中 12 道为单段取证、8 道为多段综合。真实论文段落、原始链接、独立评分标签及上游题目 ID 随题集归档。
- 修复真实论文 URL 的 LangGraph 检查点序列化，新增引用回溯回归测试。158 项 Python 测试、Ruff 和 mypy 通过，合成集可按原散列重建。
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
- 160 项 Python 测试、7 项前端单测、10 项浏览器端到端测试和 12 项机制检查通过。从最终 DMG 验证了签名、包内版本、设置和研究闭环。浏览器测试覆盖滚动、搜索定位、模拟捏合和原生事件桥接的网页接收端。
