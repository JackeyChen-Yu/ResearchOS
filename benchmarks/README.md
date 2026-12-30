# ResearchOS 真实模型评测

## Agent Benchmark

### 标准化协议 v1

[协议说明](../docs/research-agent-benchmark.md) · [固定设计](agent_protocol.json) · [归档入口](research_agent.py)

使用 `describe` 与 `schema` 查看约定，`register` 绑定已有计划，`export` 和 `verify` 从原始档案导出与复算。独立集需要原标注复核凭据。新入口不启动生成、检索回放或工程场景。协议预览和合成契约已检查，独立集生成待执行。

### 兼容入口与工程回归

在仓库根目录运行。下面的程序只读模型归档，不发起 API 请求。每次新建独立目录，包含可离线打开的 `index.html` 和逐题记录 `results.json`。报告保留匿名题号、各阶段事件与计数，勿公开原始报告或盲审材料。

```bash
uv run --frozen python benchmarks/agent_benchmark.py
uv run --frozen python benchmarks/agent_benchmark.py --live-run runs/evaluations/已完成批次
```

- 默认把 [S01–S12](../PROGRESS.md) 各跑三遍，覆盖依赖调度、补检、证据校验、超时、恢复与审批。每轮用新进程，任一检查失败或跳过即判该场景失败，程序退出码为 1。可用 `--scenario-repeats` 设置 1 到 5 次。这些场景衡量工程回归。
- `--live-run` 读取当前评分版本的完整批次，核对计划、逐题评分、检索诊断与盲审包。先按题汇总全部重复，超时与失败留在分母。每题 n 次中成功 c 次，Pass@k 为 1 − C(n−c,k)/C(n,k)，Pass^k 为 C(c,k)/C(n,k)。再对题目取平均。相同提示和温度下的重复可能相关。
- 主指标采用严格规则评分。单段与多段分列，归一化分数另列。F 减对照按题配对，至少 20 个论文组才进行 2,000 次分组重采样。共享首轮仅在 F 统计新增消耗，不能用 A1 的增量当作单独运行成本。引用定位率与规则可判定的支持率分开看。请结合下文人工盲审。
- 有旧机四份完整归档时可附加 `--legacy-root runs/real-evaluation`，独立重评旧版主批、一次检索、串行与记忆实验。可再加 `--models .researchos/models` 重放旧 F 与 B0 查询，需要安装 retrieval 可选依赖和本机权重。核对原检索前五顺序后，从同一次混合检索读取 BM25、E5、RRF、重排轨迹。MRR@5、二值 nDCG@5 先在题内按查询平均，召回与要点覆盖按题内前五并集去重。仅改变取证，后续行动固定。

### 新建可比较的批次

按下文构建旧 20 题 m9 开发集。以下仅做免费预览。四个方案共 240 次尝试。每次最多 2 轮、6 次本机检索、9 次模型请求。单批上限 2,160 次请求、2,880 万候选预算 Token。需按批确认开销并使用同一计划，已有批次只读复核。独立留出集另走事前人工复核流程。

```bash
uv run --frozen researchos eval --dataset runs/qasper-frozen --repeat 3 \
  --strategy F --strategy A1 --strategy B1 --strategy B0 \
  --dry-run --write-plan runs/agent-plan.json
```

## QASPER 真实论文子集

从 QASPER v0.3 官方测试集按固定种子选出 20 道题，每篇论文最多一道。其中 12 道可由单个段落支持，8 道需要多个段落。保留论文的摘要和正文段落供检索，人工标注的答案片段及证据段落只用于评分。[QASPER 数据卡与 CC BY 4.0 许可](https://huggingface.co/datasets/allenai/qasper) · [Dasigi 等，NAACL 2021](https://aclanthology.org/2021.naacl-main.365/)

纳入题目至少有两位标注者给出相同的抽取式答案，且该答案获得多数标注支持。规则评分检查答案片段和对应的证据段落，对改写措辞较严格。这一子集衡量单篇论文内的问答与取证，适用于同题消融。报告中的分数采用 ResearchOS 评分口径。

将官方测试集压缩包下载到本地后，可核对上游 SHA-256 并重建冻结题集。[官方数据文件及校验和](https://huggingface.co/datasets/allenai/qasper/blob/main/dataset_infos.json)

```bash
uv run python benchmarks/build_qasper.py \
  --archive qasper-test-v0.3.tgz \
  --output runs/qasper-frozen --max-models 9

uv run researchos eval --mode live --suite frozen \
  --dataset runs/qasper-frozen --strategy F --strategy A1 --strategy B1 --dry-run
```

冻结输出包含公开问题、论文段落、独立评分标签、校验清单和上游题目 ID。确认真实调用上限后，用 `--allow-paid` 执行。检索在本地快照中完成。每个方案调用真实模型。F 和 A1 同批运行时，A1 从 F 的首轮证据与审查结果继续。共享请求计入各自的预算，实际消耗只计算一次。详见 [Phase 7 配对规则和验收记录](../docs/evaluation.md)。

### 固定计划与两轮记忆对照

- B0 复用上述 20 题，用 QASPER 原题做一次关键词检索，再调用同一个模型写报告并核验引用。
- A2 复用同一道题的论文和评分标签。并行 F 与串行 A2 各使用一份相同的已归档首轮计划，计划生成不重复计费。后续检索动作和审查均由各自的真实模型调用决定。
- A3 用 `benchmarks/build_qasper_memory.py` 生成同一篇论文的不同问题，两轮答案片段不重叠，但证据所在章节相关。每组使用独立的本地记忆库。首轮 F 保存检索经验，第二轮 F 可以读取，A3 跳过读取。两组使用相同的题目和预算。

`benchmarks/run_qasper_extensions.py` 接收三套冻结输入。运行 `--dry-run` 可分别查看三个对照的请求上限。串行对照输入另外包含 `initial_plans.json`，来自同题的已归档完整方案。

## Phase 11 单篇留出集

### 独立集 v2 修订

新版保留同一份 14 题论文语料、来源映射、题序和预算。第 02 题按十个方言名称分别计分。第 09、11 题明确所问的服务类型和基线范围。第 13 题分别核对首个模型的词向量算法、第三个模型的训练目标和 SSWE 的作用。[v2 冻结清单](../examples/phase11/holdout-v2.json)记录改动题号及摘要。

从已核对的 v1 目录和本机保存的私有修订文件重建。修订文件包含评分标签，应随本机评测材料保存。

```bash
uv run --frozen python benchmarks/revise_qasper_holdout.py \
  --base runs/qasper-holdout --revision runs/holdout-v2-revisions.json \
  --output runs/qasper-holdout-v2
uv run --frozen python benchmarks/review_qasper_labels.py \
  --dataset runs/qasper-holdout-v2 --reviewer r01 --workspace runs/holdout-v2.local.html
```

新版计划需指向 v2。重新导出复核结果后，沿用下方流程生成匹配的复核凭据。标准报告入口依据数据清单选用相应的协议版本。

### v1 构建与历史记录

旧的 20 道问题在 Phase 7 已经运行过。新的[构建工具](build_qasper_holdout.py)先从官方 v0.3 压缩包重建旧版 m9、两轮记忆样本，验证旧题集三个摘要和本次重建的记忆论文集合。按 arXiv 标识去掉版本号，再排除这两组论文和 ReAct、Reflexion。维持原有资格要求，采用固定种子 202611，优先分配较少的多段论文。每篇最多一题。

    uv run --frozen python benchmarks/build_qasper_holdout.py --archive qasper-test-v0.3.tgz --output runs/qasper-holdout --max-models 9
    uv run --frozen researchos eval --suite frozen --mode live --dataset runs/qasper-holdout --strategy F --strategy A1 --strategy B1 --dry-run

新目录要求为空。公开[冻结摘要](../examples/phase11/holdout.json)可与本地 `holdout.json` 对照，包含排除集、选中集、对齐文件和输入文件的 SHA-256。排除 28 篇后，78 篇可用于单段，2 篇可用于多段。保留 12 道单段与 2 道多段，共 14 题。原计划的多段配额缺 6 道。单独报告两类结果，不用新的两道多段题估计总体效果。记忆论文摘要是本次重建时固定的，缺少旧机原件，无法给出历史文件逐字节相同的结论。

F、A1、B1 各一次，共 42 次尝试。预览上限为 378 次候选模型请求、504 万预算 Token 和 252 次本机检索，单次最多 2 轮。若只选 F，上限为 126 次模型请求、168 万预算 Token 和 84 次本机检索。两种预览都没有外部论文或裁判请求。预算不抵扣可能共享的操作。选定批次需重新确认，不要把各选项相加执行。F/A1 同批才可复用首轮。

### 单篇事前复核与预算计划

先由独立复核人检查冻结映射。以下命令以 `r01` 作为本机代号。打开生成的 HTML，逐题核对公开问题、参考答案片段和允许的来源。每题可标为待审、已确认或有问题。暂时离开可存草稿。全部审完后确认并导出到本机，再检查导出文件。更换代号、题集或对齐文件会使旧记录失效。

    uv run --frozen python benchmarks/review_qasper_labels.py --dataset runs/qasper-holdout --reviewer r01 --workspace runs/phase11-annotations/qasper-labels.local.html
    uv run --frozen python benchmarks/review_qasper_labels.py --dataset runs/qasper-holdout --reviewer r01 --review runs/phase11-annotations/qasper-labels.reviewed.json

复核决定独立保存，原始冻结标签仍为 `draft`。不得为消除争议直接改旧文件。有问题的题目先查清来源，必要时版本化修订、重新冻结和复核。评审代号用于匹配工作页，系统无法认证人员身份。保留私有原件，不将标注交给生成模型。

下面的命令只读本机冻结集和配置。保存计划需要模型名称和端点，无需有效密钥。已有的计划文件不会被覆盖。只看限额时直接用 `--dry-run`，可以省略模型配置。

0.5.14 起采用 `phase11-v4`。恢复正式流程时使用新路径预览，保留旧计划供追溯。选中问题或冻结语料经生产脱敏会改变时，预检会终止，错误信息不含原文。请核对原件和配置，不能关闭脱敏来继续。绑定配置时还会检查仅在本机配置中出现的凭据。

`max_estimated_tokens` 仅指候选任务的预算，`estimated_token_scope` 为 `candidate_only`。不带裁判时，评审预算为零。使用 `--judge` 时，`max_judge_estimated_tokens` 与 `max_total_estimated_tokens` 为 null，裁判有独立的请求次数限制。费用和真实 Token 消耗以提供方记录为准。

    uv run --frozen researchos eval --dataset runs/qasper-holdout --strategy F --retrieval baseline --dry-run --write-plan runs/phase11-plans/holdout-v1-F-score4.json
    uv run --frozen researchos eval --dataset runs/qasper-holdout --strategy F --retrieval baseline --dry-run --plan runs/phase11-plans/holdout-v1-F-score4.json
    uv run --frozen researchos eval --dataset runs/qasper-holdout --strategy F --strategy A1 --strategy B1 --retrieval baseline --dry-run --write-plan runs/phase11-plans/holdout-v1-FAB-score4.json

**正式批次核对**　下方首条命令检查完整 14 题与计划，缺少复核文件时会显示待审。第二条再加入人工导出。运行后可用第三条检查实际生成的档案。只有独立集全量题序、标注与预算相符，且提供的运行档案通过核对，才能得到相应的结构确认。检查不计算新分数。正式运行前仍须单独确认费用，核对工具无法证明授权或复核的实际时间。

    uv run --frozen python benchmarks/check_qasper_batch.py --dataset runs/qasper-holdout --reviewer r01 --plan runs/phase11-plans/holdout-v1-F-score4.json
    uv run --frozen python benchmarks/check_qasper_batch.py --dataset runs/qasper-holdout --reviewer r01 --plan runs/phase11-plans/holdout-v1-F-score4.json --review runs/phase11-annotations/qasper-labels.reviewed.json
    uv run --frozen python benchmarks/check_qasper_batch.py --dataset runs/qasper-holdout --reviewer r01 --plan runs/phase11-plans/holdout-v1-F-score4.json --review runs/phase11-annotations/qasper-labels.reviewed.json --archive runs/evaluations/原批次

完整归档核对会从原始报告、证据与事件重新计算规则得分、检索去向、目标名次和盲审包。它不调用生成或评审模型。按原评审事件核对可评引用对和请求上限，无法复原裁判当时的判断。若裁判用量缺失，`judge_calls_without_usage` 单独报告缺失数，裁判及全批输入输出 Token 合计保持 null。新增候选消耗仍按已核对的调用统计，共享首轮不重复相加。

退出码 0 表示所给材料通过核对，1 表示待审或存在争议，2 表示输入、计划或档案不一致。结构核对失败时保留整批记录并分析原因，不筛除模型答错或执行失败的尝试。

**生成事前复核凭据。** 人工导出全部确认后，按每份计划分别运行下列免费命令。第一条仅在状态为 `ready` 时新建文件，拒绝覆盖。第二条检查凭据、版本、完整题序、模型、策略和预算，不启动推理。待审时仍可不带凭据做预算预览。

    uv run --frozen python benchmarks/check_qasper_batch.py --dataset runs/qasper-holdout --reviewer r01 --plan runs/phase11-plans/holdout-v1-F-score4.json --review runs/phase11-annotations/qasper-labels.reviewed.json --write-receipt runs/phase11-plans/holdout-v1-F-ready.json
    uv run --frozen researchos eval --dataset runs/qasper-holdout --strategy F --retrieval baseline --plan runs/phase11-plans/holdout-v1-F-score4.json --label-receipt runs/phase11-plans/holdout-v1-F-ready.json --dry-run

独立 QASPER 题集的付费命令必须带 `--label-receipt` 和 `--plan`。只有用户确认该批完整请求上限后，才可将第二条命令中的 `--dry-run` 替换为 `--allow-paid`。独立双篇题使用 `--receipt` 和 `--plan`。旧开发题可单独调试。旧版扩展实验不接收独立留出集的付费请求。凭据只保存版本、数量和摘要，不携带评审意见或题目。若重新导出、修订标注或更换计划，重新核对并另存凭据。凭据不能证明身份、时间或授权。事后对照须保留原始复核文件，旧档缺少启动凭据会显示 `missing`。

**避免误重跑。** 按计划启动后，在同目录下持久保存 `.researchos-launch-预算摘要/`，批次内另存 `launch.json`。同目录改名、复制或改输出位置都不能重复启动。保留该目录及历史记录，跨目录或跨电脑复制不会共享去重状态。此机制只约束使用计划的评测入口。没有预算文件的开发命令不具备此保护。

启动后即使中断也不要直接重试。先核对批次进度、服务商用量和恢复条件。若已确认全部评分，优先免费补导出。若确需重做，给原预览命令追加 `--retry-after 上次启动号` 和 `--dry-run`（保留一个），再核对整批上限，取得新授权后才可使用 `--allow-paid`。同一启动号只能用于一次新启动。这将从头运行整批，不能抵扣先前消耗。记录损坏时保留现场并核查已有批次，不删除记录来解锁。

**中断检查与消融**　从已有目录读取进度，不恢复任务、不重发请求、不推断已消费金额。未完成生成或评分可能已发出请求，未知量要结合提供方账单确认。不要把剩余额度当作另一批的许可。

    uv run --frozen researchos eval --batch-status runs/evaluations/原批次
    uv run --frozen python benchmarks/compare_live_runs.py --baseline runs/evaluations/基准批次 --candidate runs/evaluations/另一检索方式

跨批比较要求真实归档的题集、策略、重复号、模型、种子、题目预算和生成控制项可配对。差值方向为候选减基准。输出只含匿名序号、汇总和计数。旧档案如果缺少检索版本则不能进入对照。详见[指标解释](../docs/evaluation.md#phase-11-批次与消融)。

### 本机人工盲审

真实模型运行后，原批次目录会保留 `manifest.json`、`per_task.jsonl` 与 `review_packets.jsonl`。在本机用以下命令为抽中的报告生成一份空白盲审页。目录名替换为要复核的真实批次。工具不加载生成模型，不读取 `grader_only.jsonl`，也不填写任何分数。

    uv run --frozen python benchmarks/build_blind_review.py --run runs/evaluations/原批次 --workspace runs/reviews/batch.local.html

1. 用浏览器打开 `batch.local.html`。复核时不向评审者提供原批次、规则评分和方案映射。页面仅嵌入匿名包与批次摘要，按匿名编号排序。逐条查看主张所引用的片段，核对回答是否覆盖问题、引文是否直接支持结论、是否包含超出证据的比较。缺少可核对的原文时不能仅凭引用编号判为有依据。
2. 每份报告可以保持未评。保存草稿可以保留进度和备注。草稿只适用于对应批次，导入前核对摘要和编号。页面内含报告内容与论文片段，保存在本机。不要把页面、草稿或复核文件提交到 Git。
3. 导出已评条目为 `researchos.reviewed.jsonl`，每行含 `review_id`、布尔 `success` 和可选 `note`。也可手写相同格式。只接受 JSON 的 `true` 或 `false`，不接受带引号的字符串或数字。将文件保存在本机并传入实际路径。

    uv run --frozen researchos eval --review-existing runs/evaluations/原批次 --human-reviews runs/reviews/researchos.reviewed.jsonl --out-dir runs/reviews

复核只读原批次，写入新的 `human-review-*` 目录，不调模型。附加 `--dry-run` 只核对，不创建输出目录。`--human-reviews` 只能与 `--review-existing` 一起用。人工未评和系统无记录显示 `N/A`，不计作人工判错。保留失败、超时和缺少用量的尝试。

## Phase 11 独立多篇对比

使用[独立题目](../examples/phase11/transformers.json)，按指定顺序准备 [Attention Is All You Need 第 7 版](https://arxiv.org/abs/1706.03762v7) 与 [An Image is Worth 16x16 Words 第 2 版](https://arxiv.org/abs/2010.11929v2)。脚本逐份检查 PDF 原件摘要，全文、人工笔记和真实运行目录均应留在本机。初次执行下列命令创建空白模板，模板已存在时不会覆盖。

    uv run --frozen python benchmarks/check_pdf_annotations.py --case examples/phase11/transformers.json --pdf 1706.03762.pdf --pdf 2010.11929.pdf --template runs/phase11-annotations/transformers.draft.json
    uv run --frozen python benchmarks/check_pdf_annotations.py --case examples/phase11/transformers.json --pdf 1706.03762.pdf --pdf 2010.11929.pdf --page 1706.03762v7 1

也可使用**本地标注页**直接选择原文。执行下面的命令会创建一个单独的 HTML，内含提取出的全文和空白标注，不能上传到仓库。源码包仅包含空模板。已存在的页面不会被覆盖。

    uv run --frozen python benchmarks/check_pdf_annotations.py --case examples/phase11/transformers.json --pdf 1706.03762.pdf --pdf 2010.11929.pdf --workspace runs/phase11-annotations/transformers.local.html

1. 在浏览器打开生成的本地文件，无需开启服务器。选择右侧某条事实，在相应论文中选取文字并点击「收录选区」。可按页码或「下一处」定位。引文上的页码可回到原始选区。不同论文的事实应分开添加。
2. 每条条件都要判断能否直接比较，写明理由，并在每篇论文中分别选择依据。界面只检查是否填全，结论需由人独立判断。随时点「保存草稿」，下次使用「载入草稿」恢复同一题和版本的工作。页面不在后台保存内容。
3. 复核全部标注，填写代号并勾选「已逐条人工核对」，再点「导出人工标注」。任何内容变动都需要重新确认。请把导出文件保存到本机 `runs/phase11-annotations/reviewed.json`，或在下方命令使用实际下载路径。草稿不能用于正式核验。

如直接填写 JSON，在运行模型前，由人独立记录每篇必需的事实、依据及实验条件。每条事实只引用同一篇论文，条件说明需覆盖全部论文。填写布尔 `comparable`、具体理由、复核人代号及 `human_reviewed` 状态。页码从 PDF 第 1 页开始，字符按提取文本的 Unicode 位置计数，从 0 开始，左闭右开。锚点提供 `excerpt_sha256` 或完整 `quote`。核对后把文件另存为 `runs/phase11-annotations/reviewed.json`。

    uv run --frozen python benchmarks/check_pdf_annotations.py --case examples/phase11/transformers.json --pdf 1706.03762.pdf --pdf 2010.11929.pdf --annotations runs/phase11-annotations/reviewed.json > runs/phase11-annotations/receipt.json
    uv run --frozen python benchmarks/run_pdf_comparison.py --case examples/phase11/transformers.json --pdf 1706.03762.pdf --pdf 2010.11929.pdf --receipt runs/phase11-annotations/receipt.json --dry-run

**冻结双篇预算**　在最后一条命令追加 `--write-plan runs/phase11-plans/transformers.json`，再次预览时改用 `--plan runs/phase11-plans/transformers.json`。保存的摘要绑定 PDF 及提取页、题目、报告上下文限制、模型和检索设置、预算与人工标注校验摘要。无标注预览只用于准备。取得人工摘要后需新建计划。执行时仍需显式费用授权。每种检索方式单独预览并确认。

核验摘要绑定题目、论文版本、提取版本、标注摘要和数量。检查器只确认结构与出处，不鉴别标注人身份，也不判断结论是否成立。真实运行只接收摘要，不接收人工答案。可以在标注完成前省去 `--receipt` 做预算预览。正式执行要求独立完成人工标注、提供匹配的核验摘要并重新确认本次付费上限。该题单独报告，不与单篇题集合并。

### 快速定位与事后复核

选中一段引文后，可在本地按物理页定位。以下命令在第一篇论文的第 1 页查找标题。省略 `--on-page 1` 会逐页查找。

    uv run --frozen python benchmarks/check_pdf_annotations.py --case examples/phase11/transformers.json --pdf 1706.03762.pdf --pdf 2010.11929.pdf --find 1706.03762v7 "Attention Is All You Need" --on-page 1

至少输入 4 个非空白字符。连续空白和换行等价，其他字符逐字匹配。输出总数与至多 20 条 `matches`，含原始字符位置和摘要。退出码 0 表示唯一，1 表示未找到或不唯一，2 表示输入错误。复核物理页后可将选中项复制到模板的 `evidence` 数组，运行前仍需人工判断相关性和可比性。

`run_pdf_comparison.py` 支持 `--retrieval baseline|bm25|embedding|rrf|rerank`。PDF 的 baseline 与 bm25 使用同一路径。执行向量策略时需加 `uv run --frozen --extra retrieval` 并安装模型。每次只选一项，预览时不加载模型。每份授权只对应已预览的输入、模型和预算。

收到真实结果后，将以下命令的 `--run` 替换为程序打印的 output 目录，其上一级应有同批次的 budget.json。使用核验时的原始标注文件，不要重新排版。命令只读本机文件，输出脱敏 JSON。

    uv run --frozen python benchmarks/review_pdf_run.py --case examples/phase11/transformers.json --pdf 1706.03762.pdf --pdf 2010.11929.pdf --annotations runs/phase11-annotations/reviewed.json --run runs/pdf/本次批次/本次运行

有独立保存的预算时可追加 `--plan runs/phase11-plans/transformers.json`。事后检查分别返回档案内部的 `plan_status`、执行时是否指定外部计划的 `plan_verified_at_run`、本次对照结果 `external_plan_matches`。没有计划字段的旧档显示 `legacy`，不补填已核对。内部摘要冲突或外部计划不符会使审计不通过，已知用量和引文计数仍可单独查看。

第一次输出的 `report_sha256` 和 `annotations_sha256` 用于绑定人工评审。复核者核对正文、引文和事先写好的事实与可比条件后，另存含这两个摘要、非空 `reviewer_id` 和布尔值 `success` 的 JSON，再加 `--decision 复核文件.json`。没有人工决定时 `human_success` 保持 null。运行不完整时仍输出可用的请求量，退出码为 1。摘要可发现材料混用，不能替代独立复核或身份认证。

## 双论文回归档案核验

以下两条命令只读本地原件和已存在的运行记录，不读取 API Key，不触发生成。批次目录需含 `budget.json`，下一层运行目录需保留原始事件和产物。第一条适用于未标注的回归档案，不能传人工结论或用于独立题。第二条只核对已归档的本次公开回归，需要本地数据库和两版完整草稿。运行目录和论文原件不随源码分发。

    uv run --frozen python benchmarks/review_pdf_run.py --case examples/phase10/feedback.json --pdf 2210.03629.pdf --pdf 2303.11366.pdf --run runs/pdf/本次批次/本次运行 --audit-only
    uv run --frozen python examples/phase10/check_regression.py --pdf 2210.03629.pdf --pdf 2303.11366.pdf --run runs/pdf/本次批次/本次运行

`audit_complete` 反映档案与预算能否核对。生成报告的状态看 `status`、`stop_reason`。结构完成要求报告已完成且每列至少有一条带依据的事实。只有限制条件或跨篇推论的列仍有缺口。研究质量看单独提交的人工结论。原件缺失、证据冲突或用量未知时，相应统计保留 null，检查器返回非零退出码。无标注的回归只输出实际窗口数和引文定位，覆盖率、人工判断保持 null。

带事前标注的运行在 `coverage` 与 `by_paper` 中分开列出候选、返回、写作选段、最终引用四层命中数。每一层都要求同一版本、同一页内至少一个片段完整包含标注区间。写作选段核对已存事件和草稿，按原始名次、论文归属和上限复算。不会通过重新检索补齐缺失的运行信息。

### 双论文档案和计划版本

新生成使用 `pdf-comparison-plan-v2`。旧版 v1 预算只用于核对原档案。正式执行前重新生成预算、核对新摘要并另行确认费用。单篇评分版本为 `phase11-v4`。新计划不会触发模型调用，带有执行授权的命令须另行运行。

`publication_status` 核对末轮主张、语义判定与拒绝列表。`claim_binding_status` 单独报告正文和引文绑定，历史档案可为 `legacy`。新档案如缺少摘要或出现正文冲突，完整核验失败，受影响的引文计数保留为空。整份事件日志丢失时，仍可根据独立记录报告可核实的物理定位数，语义状态保持未知。无事前标注时切勿从引文数量推算覆盖率。

## 0.5.6 开发集检索实验

下面命令只使用原 m9 的 20 道开发题。严禁替换成独立题集运行这套调试对照。需要已安装的本机推理依赖与权重，两个输入目录的准备见[说明](../README.md#启用本机混合检索)。每条命令运行一次，在新的进程分别再运行一次，第二轮另存新文件。不要覆盖既有档案。

```bash
uv run --frozen --extra retrieval python examples/phase11/probe_queries.py --dataset runs/qasper-frozen --model .researchos/models/multilingual-e5-small --reranker .researchos/models/mmarco-minilm --output runs/query-first.json
uv run --frozen --extra retrieval python examples/phase11/probe_batching.py --dataset runs/qasper-frozen --model .researchos/models/multilingual-e5-small --reranker .researchos/models/mmarco-minilm --output runs/batching-first.json
```

将两个新文件名中的 `first` 改为 `replay` 完成第二轮后，按下面的顺序绑定输入。只阅读已归档记录时用 [README 中的短命令](../README.md#真实模型评测)。交互页与 CSV 均不需要服务、外网或密钥。

```bash
python examples/phase11/query_report.py --trials runs/query-first.json runs/query-replay.json --batch-trials runs/batching-first.json runs/batching-replay.json --output runs/queries.html --csv runs/queries.csv
```

汇总前检查方案 SHA-256、数据、权重、环境版本、候选分母、目标名次、交集约束和旧 RRF、重排对照。同一文件重复传入或仅修改模型加载时间均不能通过。这些检查能识别不一致，无法单独证明记录来源。遇到不同 CPU 或运行库产生的变化时保留原始差异，不要修改结果迎合旧值。统计口径见[评测说明](../docs/evaluation.md#问句形式与重排批量)。

## 真实批次的本机推理配置

神经检索在预算与执行时记录 `inference`，包括 CPU 执行器、线程数、E5 和适用时的交叉编码器批量、长度排序、截断上限、运行库版本。若环境变化，须重新核验预览。未安装的库标记为 `unavailable`。检查工具区分 `recorded`、`runtime_unavailable`、`legacy_unknown`、`not_applicable`，不能用审计机的新版本填补旧档案。不同检索的配对要核对共享组件。暂停后缺少配置记录的旧神经检索任务请保留原记录，新建研究前仍须确认付费请求上限。

对照工具分别报告每个逻辑尝试是否在预算内。遇到缺失、超限或共享调用，不得用其他任务未消耗的额度抵消，不得把未知当成零。每次真实生成都须另行预览并等待确认。

## 评分完成后导出中断

0.5.6 起，单篇真实批次按评分顺序写入私有的 `score-parts/000001.json` 等分片。判定、独立诊断和抽样时生成的盲审包落盘后，才将分片摘要写入 `progress.json` 并确认该条评分。分片可能含题目和论文原文，请留在本机批次目录，勿上传或放入源码包。

确认原进程已退出，再检查进度。示例中的目录请换成原批次和同一版本的冻结输入。

```bash
uv run --frozen researchos eval --batch-status runs/evaluations/original-batch
uv run --frozen researchos eval --recover-archive runs/evaluations/original-batch --dataset runs/qasper-frozen --dry-run
uv run --frozen researchos eval --recover-archive runs/evaluations/original-batch --dataset runs/qasper-frozen
```

- `recorded_score_digests` 只统计进度中已记录的摘要个数。要求所有尝试都为 `scored` 并且所有摘要都能与原分片、计划、题序、策略、重复次数、原预算、用量与抽样一致。预检在临时目录重建和校验产物，返回 `ready` 时原批次未改动。
- 正式补导出只补缺少的文件。保留一致的中间产物，冲突、链接、已有最终清单都拒绝。最终写入 `manifest.json` 后按原流程复核。恢复执行时间是重新导出时间。原请求量、失败记录和判定保持不变，`recovery_model_requests` 为 0。若写入再次中断，可从进度检查重新开始。
- 命令不读连接设置，不启动研究或裁判，不接受 `--allow-paid`。旧批次缺失分片、评分未确认或生成中中断时不可用。先保留现有数据并核实真实用量，禁止将缺失视为零。导出成功并不表示全部题都答对了，仍需检查 `system_errors` 和原始证据。

### 开发集证据去向与向量池重算

仅使用旧 `qasper-v0.3-extractive-20-m9`。命令中的目录应已存在，本机须预装 E5 和 mMARCO MiniLM。结果文件使用新名称，不覆盖现有记录。每次主回放执行 20 次本机检索。补充对照另执行 20 次本机检索，对完整池与向量候选分别打分，引用已发布的主回放摘要。结果说明见[评测文档](../docs/evaluation.md#从向量到重排的证据去向)。

    uv run --frozen --extra retrieval python examples/phase11/probe_lineage.py --dataset runs/qasper-frozen --model .researchos/models/multilingual-e5-small --reranker .researchos/models/mmarco-minilm --output runs/lineage-new.json
    uv run --frozen --extra retrieval python examples/phase11/probe_dense_rerank.py --dataset runs/qasper-frozen --model .researchos/models/multilingual-e5-small --reranker .researchos/models/mmarco-minilm --output runs/dense-new.json
    python examples/phase11/lineage_report.py --replay runs/lineage-new.json --dense-replay runs/dense-new.json --output runs/lineage.local.html --csv runs/lineage.csv

只看归档可省略两个复跑参数，报告生成仅需 Python 3.12 标准库。CSV 一题一行，路径位依次为 E5、RRF 和重排的前五命中标记。四个重排步骤的变化均相对紧邻的上一步，第一步作基准。两次重做同一道题不增加独立样本量。

### 逐次请求核对

单篇归档检查命令不变。保留原始 `run.sqlite3` 时，核对模型请求与对应事件，不读取操作响应正文。只保存导出文件时，结果中的 `runs_without_ledger` 统计无法进行此项核对的运行数。此时不可宣称逐笔对账通过。共享首轮缺少用量的次数见 `shared_model_calls_without_usage`，请与新增缺报数分开使用。数据口径见[评测文档](../docs/evaluation.md#用量核对与旧档案兼容)。若旧版已写入部分汇总但未完成归档，保留原目录并用原版本补导出，避免与新版汇总列冲突。

### 论文组与逐题检索对照

新预览含 `paper_groups`。旧预算若尚未启动，需要重新预览，并从已有的人工复核文件重新生成绑定该预算的凭据。仍须单独确认本批请求上限。检查归档时查看 `paper_group_count`，有分组的新档案还会重算同批配对结果。缺分组的两份旧档案可比较点估计，不给出组区间。分组不一致或只有一侧记录分组时拒绝比较。

跨批次用 `alignment` 查看共同有效尝试及全重复配对题数，`paired_groups` 查看论文组数，`bootstrap_95_pp` 查看区间，`leave_one_group_out_pp` 查看逐组剔除范围。两种对照的差值方向见[评测说明](../docs/evaluation.md#论文组配对与缺测)。

直接运行 `uv run --frozen python examples/phase11/paper_pairs.py --output pairs.html --csv pairs.csv`，无需密钥或权重。若有原 m9 数据，可加 `--dataset runs/qasper-frozen` 重新核对分组和题序。不要替换为独立题集。

## 复现扩库与向量分批实验

只使用固定的 m9 开发题。默认不需要运行模型。以下两条命令读取公开的匿名记录和协议，生成本地报告与可导入表格的 CSV。指定的输出文件必须不存在。

```bash
uv run --frozen python examples/phase11/pool_report.py --output runs/pool.html --csv runs/pool.csv
uv run --frozen python examples/phase11/blocks_report.py --csv runs/blocks.csv
```

如需实际复跑，预先准备项目指定的本机模型和 m9 开发集。以下命令中 `runs` 需要是已有目录。第一项每个进程 40 次本机检索，第二项 60 次。都没有外部请求或生成。只能使用完全匹配的题集、运行库、权重和检索设置。同一协议复跑时换一个新文件名。

```bash
uv run --frozen --extra retrieval python examples/phase11/probe_pool.py --dataset runs/qasper-frozen --model .researchos/models/multilingual-e5-small --reranker .researchos/models/mmarco-minilm --output runs/pool-new.json
uv run --frozen python examples/phase11/pool_report.py --replay runs/pool-new.json
uv run --frozen --extra retrieval python examples/phase11/probe_blocks.py --dataset runs/qasper-frozen --model .researchos/models/multilingual-e5-small --output runs/blocks-new.json
uv run --frozen python examples/phase11/blocks_report.py --replay runs/blocks-new.json
```

`--replay` 验证不同文件与固定记录的字节是否一致。独立复跑需要实际执行上一行检索，单凭相同文件无法确认执行过程。跨硬件或运行库存在数值差异时保留新记录，避免替换旧记录后再宣称相同。详见[实验范围](../docs/evaluation.md#phase-11-从一篇扩到三篇)。

## 恢复与最终材料核对

0.5.11 起新预览绑定 `report_files`，包含 metrics.csv、acceptance.csv、summary.md、failures.md。旧版未执行的计划需要按当前代码重新预览，并在恢复人工复核流程后重新绑定凭据。不要在已写入旧版数据的目录中混用新旧执行器。

- `batch-status` 的 `report_hash_status` 区分生成中、摘要一致和历史缺少绑定。摘要一致只能说明文件与清单一致。
- 正式 `check_qasper_batch.py --archive` 验收还会在内存中从归档重建四份派生报告，核对 `report_replay_status`。在 `score_binding_status` 中核对逐题评分与已存进度摘要。原分片目录不作为最终归档依赖。
- 旧档案无法提供的证明显示 `legacy_unbound`。新档缺评分摘要、旧档部分缺失或证据去向矛盾时停止验收。检查不能为同时被改写的所有材料提供独立的签名证明。

### 从已有 QASPER 归档导出可复算摘要

```bash
uv run --frozen python benchmarks/export_qasper_acceptance.py --archive "$archive" --output acceptance.json
uv run --frozen python benchmarks/export_qasper_acceptance.py --archive "$archive" --verify acceptance.json
```

选用归档外的新文件。两条命令须给出相同的输入选项。仅有原档时范围为 `archive_only` 或 `legacy`。核对独立批次时同时提供 `--dataset "$dataset" --reviewer "$reviewer" --plan "$plan" --review "$review"`，其中 review 是运行前确认标签的文件。运行后的盲评另用 `--human`，未评项留空。核对不足会显示 `not_ready` 或直接拒绝。即使标为 `formal_checked`，也只说明所提供的材料满足程序检查。确认人、确认时间和付费授权仍需另外核实。

仅缺少检索配置的早期 m9 词项记录可尝试在两条命令上同时加 `--legacy-lexical`。必须能从原记录核对语料、每次检索、候选顺序、返回前缀和目标去向。该路径保留 `profile_verified=false`，不可带入正式批次。摘要只保留匿名编号、归档指纹、分类、计数及比率等字段，核验会从原始材料重新导出并按字节比较。

### 双论文启动核对和中断处理

```bash
uv run --frozen python benchmarks/audit_pdf_launches.py --plan "$plan" --out-dir "$archive_root"
uv run --frozen python benchmarks/recover_pdf_export.py --case "$case" --pdf "$first" --pdf "$second" --run "$run" --plan "$plan"
```

第一条按同一计划的完整启动顺序列出各次尝试。分散存放时重复给出 `--out-dir`。缺目录、冲突、未关联记录或用量未知时，受影响的总数留空。退出码 0 表示本地账本核对完整，1 表示不完整，2 表示输入不可核对。保留启动记录、预算、归档和原始账本供调查。不要因缺少归档就自动重试。

第二条只适用于新版双论文脚本已写入终态摘要、仍标记 running 的目录。传入含 manifest.json 的 UUID 目录，按原顺序提供同一版 PDF。有绑定计划的运行必须传原计划。先核对只读预览和缺件列表，备份整个目录。仅在显示 ready 且确实需要补齐时，原命令末尾加 `--apply`。程序只补缺件，最后更新终态清单。再用原参数运行 `review_pdf_run.py --audit-only`。历史缺少终态摘要、仍在生成、原件变化或已有文件冲突时不能补导出。这里的恢复与重新付费尝试是两种独立操作。

### 复算双论文预览的缓存对照

已有的公开回归记录包含四轮摘要、时间和编码计数。确认运行环境装好基础 Python 依赖后，可用 `uv run --frozen python examples/phase11/preview_report.py` 直接核对。重跑需要 E5 本机模型与指定版本的两份原件。以下命令从项目根目录执行，输出到已忽略的 runs 目录，使用尚未存在的文件名。

```bash
mkdir -p runs
probe=examples/phase11/probe_pdf_preview.py
uv run --frozen --extra retrieval python "$probe" "$react_pdf" "$reflexion_pdf" --latest-only --output runs/first.json
uv run --frozen --extra retrieval python "$probe" "$react_pdf" "$reflexion_pdf" --output runs/second.json
uv run --frozen --extra retrieval python "$probe" "$react_pdf" "$reflexion_pdf" --output runs/third.json
uv run --frozen --extra retrieval python "$probe" "$react_pdf" "$reflexion_pdf" --latest-only --output runs/fourth.json
uv run --frozen --extra retrieval python examples/phase11/preview_report.py runs/first.json runs/second.json runs/third.json runs/fourth.json
```

对照开关在更换论文组时清空向量。程序检查四份记录的输入协议、推理配置、逐次结果摘要及编码量。计时由原进程记录，核对程序不验证运行时间来源，不要求本机与存档耗时相同。不要在运行正式题集或生成模型时改用此缓存。

使用 `uv run --frozen python examples/phase11/preview_report.py --html runs/preview.html` 可将已核对的四轮记录导出到新文件。浏览器打开后，展开时间明细即可比较首次建立索引和返回原论文组的耗时。

### 核对同一份 QASPER 预算的全部启动

```bash
uv run --frozen python benchmarks/audit_qasper_launches.py --plan "$plan" --out-dir "$archive_root"
```

指定原计划及保存各批次目录的上级目录。若曾更换输出位置，重复传入 `--out-dir`。命令只读本地记录，不会启动评测。按启动号和前序查找各次尝试，核对计划、启动摘要、进度、逐项请求量和 F/A1 共享关系。各次新增候选请求加评审请求构成总数，复用首轮只单列一次。保留未完成项目可知的部分，缺失或冲突时不推算总数。完整但缺少用量回报的请求仍要计次。

- `request_counts_complete` 指本地请求数可汇总。即使为真也需核对缺报。
- `accounting_complete` 还要求未确认操作和各类用量缺报为零。退出码 0 表示通过这项检查，1 表示未核对完整，2 表示输入无效。
- `billing_verified` 恒为 false。脚本无法证明授权、人物身份、真实完成时间或服务商结算。请保存原始材料并另查账单，无论哪种退出码都不自动授权重跑。

### 核对单篇旧归档

0.5.14 的单篇验收命令在终端附带 `scoring_version` 和 `historical_format`。后者为真表示本次验证匹配旧文件格式。证据齐全的旧 v3 结果在当前格式标为 `historical_checked`，不能用于 v4 正式统计。原预算和启动记录请随原档案保留，不能手改版本标记。新试验请另建目录预览。

核对重复或跨批结果时，同时查看已核对与无法核对的运行 UUID 数。跨启动重复使用同一运行会使双方均出现冲突。发现冲突时保留原档检查来源，不重新调用模型。

### 双论文归档与重复检索核对

双论文恢复时，若传入 `--plan`，会读取对应文件并验证计划摘要、预算预览字段和启动历史。相同目录下的无关文件不能证明原授权。启动盘点的 `model_audit`、`budget_ok`、`budget_issues` 分别记录模型操作核对、预算是否成立以及异常。只有账本归属、逐次事件与预算都符合时才可确认完整。历史缺失、冲突和部分完成不自动补跑。

单篇新神经检索预算固定本轮查询复用规则。请保留旧预算和启动记录，另建路径预览。正式执行仍需先复核样本并确认每批调用上限。
