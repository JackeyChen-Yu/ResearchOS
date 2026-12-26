# ResearchOS

ResearchOS 是面向论文研究的 macOS 桌面应用。连接自己的模型 API 后，可以用自然语言查找论文、比较方法，或生成一份带出处的研究报告。报告里的引用可以展开查看来源、原文片段和发表日期。

**[下载 ResearchOS](https://github.com/JackeyChen-Yu/ResearchOS/releases)** · [桌面版使用说明](docs/macos.md)

## 安装与使用

1. 从 Releases 下载 Apple Silicon 的 DMG 安装包，并查看对应的发布说明了解可用功能。打开 DMG，将 ResearchOS 拖入「应用程序」。应用支持 Apple Silicon 的 macOS 14 及以上系统。
2. 打开「设置」（⌘,），选择 DeepSeek 或填写 OpenAI 兼容服务的地址，输入自己的 API Key 并保存。可以在设置页测试连接。连接配置和密钥以明文存放在应用数据目录的 `.connection.json`，文件权限为 `0600`。如果升级前的密钥仅保存在钥匙串里，请重新输入一次。
3. 进入「新建研究」。选择「论文检索」生成候选文献与创新点梳理，或选择「研究报告」对问题和证据做综合分析。两种任务都使用已配置的模型。
4. 从「研究历史」打开旧报告、核查引用或导出 Markdown / JSON。使用记录右侧的删除按钮并确认，可删除该任务的本地报告、证据、对话与运行记录。

软件内置研究后端，安装时无需 Python 或 Node.js。当前是使用临时签名的预览版，下载后首次打开可能出现 macOS 安全提示。[Apple 官方说明](https://support.apple.com/102445)

## 追问报告

在「打开报告」中展开「追问报告」。可以先问「引用 2 的实验条件是什么？」，再问「这些条件能否支持报告的结论？」。点击回答下的引用编号可以核对原文。

- 每份报告单独保存问答。默认最多参考最近 6 轮，也可改为 3 轮。长问答会截短，实际使用的轮数显示在回答旁。
- 点击「固定」可让一轮较早的问答保留在上下文中，占用一个名额。「仅参考报告」会跳过全部历史，包括固定轮。切换范围不会删除记录。
- 点击「发送追问」后，联网报告会把问题、所选对话、报告要点与相关证据交给已配置的模型。追问基于当前报告的证据。离线报告从本地材料中摘录。
- 「清空对话」会删除该报告的问答和固定状态。原报告、引用及其 Markdown / JSON 导出保持不变。模型可能误解材料，请对照引用核查。

## 论文库与 PDF 精读

点击侧栏「论文库」即可开始。本地阅读无需模型密钥。

1. **收藏论文**。在报告的参考来源、引用证据或其他候选论文中点「加入论文库」。也可以点「添加论文」，输入 arXiv 编号（如 `1706.03762`）、DOI、OpenAlex 的 W 编号或相应链接。只录入编号时可自行补充标题和作者。
2. **获取全文**。选择论文并点「联网下载 PDF」。应用向 arXiv 或 OpenAlex 发送论文标识，在支持的开放来源中查找全文。若无开放副本、来源不受支持或需要机构登录，请自行取得有权使用的文件后点「关联 PDF」。已有文件也可直接「导入 PDF」。单个文件最大 40 MiB。
3. **精读**。进入「阅读 PDF」后可上下连续滚动、双指缩放、搜索全文和摘录带页码的文字。重新打开会恢复阅读进度。扫描件可浏览，当前没有 OCR。点击「开始解读」后，应用会把当前预览的原文、页码和问题交给已配置的模型，原文上限为 12,000 字。
4. **整理和导出**。按标题、作者、标识、标签或笔记搜索，按状态和标签筛选。保存修改后，「导出清单」生成全库 RIS，「导出笔记」生成全库 Markdown。单篇 PDF 可以另存。移除 PDF 会保留条目与笔记，删除论文会一并移除本地副本和笔记。删除研究报告不会清空论文库。

## 全文研究与跨论文对比

源码版支持在「论文库 → 全文研究」选 1–3 篇 PDF。可以先输入论文中的关键词，点击「查找」在本机检索。点击命中片段可直接查看对应页面。扫描件需要先做 OCR。

也可以输入研究问题，例如「两篇论文分别怎样利用环境反馈？反馈能在多次尝试之间保留吗？」。点「开始研究」后，应用把问题、标题、检索命中的正文片段与页码交给已配置的模型，限定在所选论文内研究。不会上传 PDF 文件、笔记或未选论文。默认最多 8 次模型请求，可能产生费用。

在报告中点击引用编号查看原文快照，点击页码打开原 PDF。若文件已更换或删除，引用快照仍保留在研究历史中。多篇研究缺少某篇的有效依据或无法形成共同对照时，报告会说明缺口。[真实运行与页码核对记录](PROGRESS.md#phase-8--论文库全文研究与跨论文对比)

## 时间范围和论文来源

可以试试「近三个月有关记忆的 agent 论文，分别说明创新点和证据局限」。ResearchOS 按启动任务当天计算起止日期，把区间交给检索和补检，并在任务与报告中显示实际范围。也可在高级选项中直接选择起止日期。

在「设置 → 资料范围」选择 arXiv、OpenAlex 或两者。arXiv 提供预印本记录。使用 OpenAlex 时可按引用次数排序。引用卡注明证据来自摘要还是其他可定位材料。默认预算为 4 轮、12 次检索、24 次模型请求，证据充分时会提前结束。[arXiv API 手册](https://info.arxiv.org/help/api/user-manual.html) · [OpenAlex 排序说明](https://help.openalex.org/api/sorting/)

开启联网研究后，模型服务接收问题与相关证据，论文服务接收检索词。模型调用按所选服务商的规则计费。报告和应用数据存放在本机的 **~/Library/Application Support/ResearchOS/**。

## 从源码运行与验证

准备 Python 3.12、uv 和 [.nvmrc](.nvmrc) 指定的 Node 版本。以下命令在仓库根目录执行。

    uv sync --frozen --all-groups
    npm --prefix web ci
    npm --prefix web run build
    uv run researchos serve --host 127.0.0.1 --port 8000

浏览器工作台从启动环境读取模型配置，可参考 [.env.example](.env.example)。从源码构建桌面版还需要 Xcode 命令行工具和 Apple Silicon Mac。

    bash scripts/build_macos.sh dist/macos
    uv run python scripts/verify_macos.py dist/macos/ResearchOS.app

回归测试覆盖任务编排、调用预算、进程恢复和证据核验。GitHub Actions 无需模型密钥。

    uv run ruff check .
    uv run ruff format --check .
    uv run mypy src/researchos
    uv run pytest -q -m "not live"
    npm --prefix web run typecheck
    npm --prefix web test
    (cd web && npx playwright install chromium && npm run test:e2e)

## 真实模型评测

[QASPER 题集](benchmarks/README.md) 将真实论文段落、公开问题和评分标签分开。评测对照完整流程、关闭补检和单智能体等策略，分别报告证据召回、引用定位、严格通过率、英文归一化通过率及实际调用量。F 和 A1 同批时共享首轮计划、证据和审查结果，后续独立生成和核验报告。

使用 `--dry-run` 预览预算，只有加上 `--allow-paid` 才会请求模型。[两道历史失败题的真实验收记录](examples/phase7/acceptance.csv) 包含首次错误与复测，样本规模只用于验证修复。

[开发交接与后续阶段](HANDOFF.md) · [系统架构](docs/architecture.md) · [评测与复现](docs/evaluation.md) · [历史版本](https://github.com/JackeyChen-Yu/ResearchOS/releases)
