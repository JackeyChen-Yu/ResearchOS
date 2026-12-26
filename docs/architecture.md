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
- [阅读器](../web/src/components/PdfReader.vue) 按需加载 PDF.js 和本机资源，按可见范围连续渲染，支持双指缩放。快速滚动时合并进度写入。全文不会自动进入报告、对话或长期记忆。点击开始解读才会发送选中的片段，单次输入限 12,000 字原文和 2,000 字问题，结果可由用户加入笔记。
- `GET /api/library/export?format=ris` 导出全部已保存的书目信息、标签及笔记，`format=md` 导出阅读笔记与进度。两个文件都不含 PDF 附件。


# Phase 7 真实模型对照

```mermaid
flowchart LR
    P[同题同次规划] --> R[并行检索]
    R --> C[首次审查]
    C --> S[保存首轮证据与用量]
    S --> F{F 有新缺口且有预算}
    F -->|是| Q[补检与复审]
    F -->|否| W[写作与核验]
    Q --> W
    S --> A[A1 禁止补检]
    A --> AW[独立写作与核验]
```

[主图](../src/researchos/graph/workflow.py) 先为必要的审查、写作和核验预留请求，再按模型余额、工具余额和并发上限派发任务。补检需要选工具、复审、写作、核验共四次调用。首次检索前如果规划重试已消耗额外额度，先确保至少一次检索能执行。预算不足时记录实际原因。可选重写仅在还能核验时发生。

[评测器](../src/researchos/evaluation/quality.py) 在相同题目和相同重复编号内先运行 F。首轮结束时，F 在自己的 SQLite 中保存计划、工具结果、查询、证据账本、审查状态和已经消耗的资源。A1 使用独立运行目录和新的图检查点，从相同的初审结果继续。它不会读取 F 补检后的证据、草稿或最终结论。首轮快照缺失则记系统错误。单独运行 A1 时不共享首轮。

[调用账本](../src/researchos/persistence/run.py) 在限额判断时加上共享调用，导出新增用量时扣除共享部分。共享时间也会占用 A1 的剩余时限。B1 每个检索决策算一轮。所有方案使用同一[段落检索](../src/researchos/tools/local.py)和[评分器](../src/researchos/evaluation/scoring.py)。[评测方法](evaluation.md) 给出规则边界和实测数字。

在 [QASPER 第 6 题的真实事件摘录](../examples/phase7/supplement.csv) 中，事件 22 选择补检，23 创建计划，29 返回 5 段，32 去重后只新增 1 段，33 再次调用审查模型。事件 35 判定没有新的补检策略，41 将报告标记为部分完成。日志中的事件编号沿用原始轨迹，省去了问题、检索词和论文正文。

# Phase 8 论文库全文研究

```mermaid
flowchart LR
    L[选择 1–3 篇 PDF] --> V{核对文件版本}
    V -->|不符| E[要求重新选择]
    V -->|相符| P[本机逐页提取并缓存]
    P --> B[本次任务共享 BM25 索引]
    B -->|关键词查找| J[只读原页预览]
    B -->|开始研究| A[模型规划检索维度]
    A --> S[Send 并行检索]
    S --> C[合并证据与模型审查]
    C -->|有新缺口且有预算| S
    C --> W[写作]
    W --> K[快照与语义核验、对照覆盖检查]
    K -->|最多一次修复| W
    K --> R[报告与引用]
    R -->|校验原件摘要| J
```

### 检索粒度与来源计数

[论文库](../src/researchos/persistence/library.py) 将提取结果缓存在 `pdf_text`，用 PDF 摘要和提取器版本判断能否复用。解析在写事务之外进行，回写时再次检查文件，移除原件时级联删除。整本扫描件、加密文件和超过容量的文档在启动模型前返回可操作的错误。空白页占用原页序但不生成文本块。

[索引](../src/researchos/tools/pdf_index.py) 每次只为选定文件建立倒排表，按物理页和可识别的标题分段，段内使用最多 900 字符的重叠窗口。检索归一化只作用于词项，偏移量始终指向保留的页面文本。优先放入每篇匹配论文的最佳结果，再按 BM25 填充。不同检索维度按排名轮流取片段，补检结果优先，单篇与双篇最多 8 段，三篇最多 12 段。章节识别依赖文本模式，定位以页码与原文为准。

[证据账本](../src/researchos/evidence/ledger.py) 用条目 ID 和文件摘要识别来源，用来源、页码和页文本摘要识别快照，用快照和左闭右开字符区间识别引文。两个段落来自同一篇论文时可分别引用，来源计数只增加一次。报告引用号展示快照，页码调取版本匹配的 PDF。原件不可用时仍可阅读研究快照，预览不更新阅读进度。

### 模型与程序分别约束什么

[全文适配器](../src/researchos/providers/library.py) 允许模型提出检索词和补检缺口，程序将任务固定到 `search_local`。搜索无需任何模型请求。点击开始研究后才运行规划、检索、审查、写作与独立语义核验。模型只能看到问题、所选标题、候选原文与页码、前述步骤生成的结构化内容。长时记忆、外部论文检索和公开题集均不参与。正文按不可信资料处理。

[主图](../src/researchos/graph/workflow.py) 校验模型返回的证据 ID。多篇研究需要通过语义核验的事实或推论覆盖每篇论文，还需要至少一条同时引用两篇及以上论文的主张。缺口反馈给写作节点，预算允许时最多重写一次。语义核验无法保证所有结论正确，实验条件和指标仍需读者确认。恢复时从 SQLite 读出原有文件摘要和标题，重建相同范围的索引。文件缺失或版本变动均拒绝继续。

### 接口与测试

- `POST /api/library/search` 接收 `paper_ids`、`query` 和可选 `limit`，返回可检索页数、总页数、命中片段及定位。`POST /api/runs` 使用 `mode=live`、`library_ids`、`question` 和 `allow_external=true` 发起研究。客户端两次请求都带上条目 ID 到文件 SHA-256 的映射 `pdf_versions`。所选文件版本不一致会收到 409。
- `GET /api/runs/{run_id}/evidence/{id}` 返回快照校验状态。`GET /api/library/{id}/pdf?sha256=…` 只在文件摘要匹配时提供正文，原件已移除返回 404。
- [回归测试](../tests/test_pdf_research.py) 使用动态生成的 PDF 和 HTTP 契约测试替身。真实运行单独记录在[逐请求明细](../examples/phase8/requests.csv)与[引文校验表](../examples/phase8/citations.csv)，未将测试替身计入结果。
