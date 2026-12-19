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
