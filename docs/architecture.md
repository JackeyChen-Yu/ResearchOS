# Phase 1 架构

```mermaid
flowchart LR
    Start --> Planner
    Planner --> Researcher
    Researcher --> Critic
    Critic -->|新查询与剩余预算| Planner
    Critic -->|终止原因| Writer
    Writer --> Verify
    Verify -->|需要修复且有一次机会| Writer
    Verify --> Publish
    Publish --> End
```

[Workflow](../src/researchos/graph/workflow.py) 编译并运行真实的同步 LangGraph。
`State` 保存请求、历次计划、结果、查询、证据 ID 和报告状态。
[契约](../src/researchos/contracts.py) 校验工具参数、DAG 和导出数据。
Researcher 的顺序调度按依赖、优先级和任务 ID 选择就绪节点，检索前检查工具权限、预算和重复查询。

[离线适配器](../src/researchos/providers/offline.py) 对合成实验记录比较四个字段。
当条件不同，Critic 把锚点条件转换为结构化证据缺口，控制器拒绝已执行的等价查询。
补检轮数只在 Planner 追加新计划时增长。
一份来源反复命中时，[证据账本](../src/researchos/evidence/ledger.py) 复用内容哈希及定位所标识的证据。

[报告核验](../src/researchos/evidence/report.py) 检查引用覆盖、账本、快照哈希与字符区间。
核验失败时，图把错误返回 Writer 一次，再核验该草稿并移除残留的无效主张。

实际轨迹见 [默认案例的事件](../examples/phase1/baseline/events.jsonl)。
第一轮命中 D1、D2，Critic 发现环境、工具预算和任务集不同。
第二轮查询要求 `方法乙 环境X 预算4 任务集T 任务数20`。
命中 D3 后退出，报告的直接比较引用 D1、D3。删除 D3 后相同查询返回空，
等价查询去重阻止了第三轮。复测方向反转时，计算的比较方向同步反转。

# Phase 2 架构

```mermaid
flowchart LR
    Planner --> Scheduler
    Scheduler -->|Send 就绪任务| W1[Researcher 子图]
    Scheduler -->|Send 就绪任务| W2[Researcher 子图]
    W1 --> Merge
    W2 --> Merge
    Merge --> Scheduler
    Scheduler -->|当前计划完成| Critic
    Critic -->|新缺口| Planner
    Critic -->|结束检索| Writer
    Writer --> Verify
    Verify -->|修复一次| Writer
    Verify --> Publish
```

[调度器](../src/researchos/graph/workflow.py) 只派发依赖已完成且预算仍可用的工作。
[子图](../src/researchos/graph/researcher.py) 运行选择、校验、执行、观察和提交。
同批输出由 reducer 按任务 ID 合并，主图串行登记证据快照，随后才派发有依赖的任务。
反复命中同一论文可以保存多份摘要快照，同一工作只给 Critic 提供一项独立证据。

[模型客户端](../src/researchos/providers/chat.py) 和 [论文接口](../src/researchos/tools/papers.py) 共用
可替换的 HTTPX 传输层，常规测试用 MockTransport 验证请求和响应契约。
DeepSeek 原生工具调用须经工具权限与参数双重校验。Writer 仅提交结构化主张；
语义复核使用独立的模型调用、明确的证据子集和四类判断。

# Phase 3 架构

```mermaid
flowchart TD
    Dispatch[派发与预算检查] --> Reserve[业务 SQLite 记录 pending]
    Reserve --> Call[HTTP 调用]
    Call --> Commit[事务保存结果和用量]
    Commit --> Step[图节点完成]
    Step --> Checkpoint[SQLite Checkpointer]
    Checkpoint --> Check[恢复同一 thread_id]
    Check -->|已完成| Commit
    Check -->|外部 pending| Unknown[标记 unknown]
    Step --> Approval[证据缺口需审批]
    Approval -->|interrupt| Wait[等待决定]
    Wait -->|Command resume| Dispatch
```

[调用账本](../src/researchos/persistence/run.py)和[检查点](../src/researchos/persistence/checkpoint.py)有不同职责。
图保存控制流，账本处理图节点内部请求已执行但节点结果未落盘的窗口。
进程结束后，恢复可能重新进入节点。相同操作键从账本取回已提交的结果。
外部请求若未能确认结果，恢复将其标为 `unknown`。
真实的 [进程恢复测试](../tests/test_phase3_recovery.py) 分别在这两个窗口发送 SIGKILL。

# Phase 5 工作台

```mermaid
flowchart TD
    Vue[Vue 工作台] -->|POST 创建、恢复或取消| API[FastAPI]
    API --> Queue[本机执行队列]
    Queue --> Service[CLI 共享研究服务]
    Service --> Graph[LangGraph]
    Graph --> EventDB[SQLite 事件与状态]
    EventDB -->|顺序事件| SSE[SSE 加载与回放]
    SSE --> Vue
    Graph --> Report[结构化报告与快照]
    Report -->|JSON 与证据接口| Vue
```

[任务控制](../src/researchos/api/jobs.py)先分配 UUID，再把执行交给线程池。HTTP 返回 202，
CLI 与工作台共用 [研究服务](../src/researchos/service.py) 的预算、持久化、取消和恢复。
服务内调用受线程锁保护。进程间访问同一运行仍经过已有的文件锁与 SQLite 检查点。
检索与模型请求只通过原来的工具和模型适配器发出。

[事件接口](../src/researchos/api/app.py)按 SQLite 事件 ID 同序发送 SSE。
重连时可通过 Last-Event-ID 请求增量回放，终态前会补发最后一批已落盘事件。
页面根据任务事件和运行状态更新进度，用户操作仍走普通 HTTP 请求。
报告用结构化 JSON 条目渲染，引用按钮向证据接口读取定位及核验状态。

## 报告追问

每个已生成报告的运行目录有一份独立的 `conversation.json`。首次读取旧报告时返回空对话，无需迁移。[对话接口](../src/researchos/api/conversation.py) 使用 `/api/runs/{run_id}/conversation`。GET 返回 `revision`、完整的 `turns` 和从 1 开始编号的 `pinned_turn`。

| 操作 | 请求内容 | 行为 |
| --- | --- | --- |
| POST | `revision`、`question`、`history_limit`、`allow_external` | 追加一轮问答。问题上限 2000 字符，历史上限可选 0、3、6，默认 6 |
| PATCH | `revision`、`pinned_turn` | 固定一轮，传入 `null` 取消固定 |
| DELETE | 查询参数 `revision` | 清空问答和固定状态，生成新版本 |

写操作与删除研究共用运行锁。在模型请求前核对版本，冲突返回 409。成功后原子替换本地文件，返回完整对话。客户端保留失败的草稿，避免自动重发引起重复计费。研究运行的预算、事件、长期记忆和导出内容保持独立。

[上下文选择](../src/researchos/conversation.py) 将所选历史与当前报告材料组织为最多 30 KiB 的 UTF-8 JSON 消息，系统提示另计。优先保留当前问题、固定问答和最近的成对问答，按时间顺序发送。长文本按预算截取。按引用编号、中英文词语和上一轮所用来源筛选最多 12 段证据和 16 条报告主张。历史上限为 0 时，排序和消息均不使用历史。

[联网回答](../src/researchos/providers/followup.py) 只发起一次结构化模型调用。服务端检查返回的引用编号是否在本次提供的证据内，未通过则放弃整轮。编号检查不能判定论述是否成立，读者可以点开原始证据核查。离线回答直接摘录报告和证据，不访问外部服务。

## 论文库与全文阅读

[论文库接口](../src/researchos/api/library.py) 位于 `/api/library`，继承工作台的本机访问和桌面会话检查。收藏报告来源时，服务端通过运行 ID 和来源 ID 查验原始报告，复制论文的书目信息和可用的摘要摘录。手工录入支持 arXiv、DOI 和 OpenAlex W 编号。

- [本地存储](../src/researchos/persistence/library.py) 使用数据目录中的 `library.sqlite3`。元数据和附件分表，列表请求仅读取元数据。DOI、去版本号的 arXiv ID 和规范网址用于匹配条目，PDF 通过 SHA-256 判重。更新附件与阅读页码在同一事务完成。删除研究不会级联删除论文。
- [全文下载](../src/researchos/tools/fulltext.py) 只接受论文标识或由报告带入的规范网址。优先使用 arXiv，其他编号通过 OpenAlex 查询开放位置。每次跳转都要符合 HTTPS、主机白名单和端口要求。下载、导入均限制 40 MiB 并检查 PDF 头尾。文件内容只通过本地附件接口返回。
- [阅读器](../web/src/components/PdfReader.vue) 按需加载 PDF.js 和本机资源，逐页渲染，发起查询后才提取其他页文字。快速翻页时合并进度写入。全文不会自动进入报告、对话或长期记忆。解读需逐次授权，单次输入限 12,000 字原文和 2,000 字问题，结果可由用户加入笔记。
- `GET /api/library/export?format=ris` 导出全部已保存的书目信息、标签及笔记，`format=md` 导出阅读笔记与进度。两个文件都不含 PDF 附件。
