# ResearchOS

ResearchOS 是面向论文研究的 macOS 桌面应用。连接自己的模型 API 后，可以用自然语言查找论文、比较方法，或生成一份带出处的研究报告。报告里的引用可以展开查看来源、原文片段和发表日期。

**[下载 ResearchOS 0.3.2](https://github.com/JackeyChen-Yu/ResearchOS/releases/tag/v0.3.2)** · [桌面版使用说明](docs/macos.md)

## 安装与使用

1. 从 Release 下载 **ResearchOS-0.3.2-macOS-arm64.dmg**。打开 DMG，将 ResearchOS 拖入「应用程序」。部署目标为 Apple Silicon 的 macOS 14 及以上。
2. 打开「设置」（⌘,），选择 DeepSeek 或填写 OpenAI 兼容服务的地址，输入自己的 API Key 并保存。可以在设置页测试连接。0.3.2 起，连接配置和密钥以明文存放在应用数据目录的 `.connection.json`，文件权限为 `0600`。从旧版升级后，原先仅保存在钥匙串中的密钥需重新输入一次。
3. 进入「新建研究」。选择「论文检索」生成候选文献与创新点梳理，或选择「研究报告」对问题和证据做综合分析。两种任务都使用已配置的模型。
4. 从「研究历史」打开旧报告、核查引用或导出 Markdown / JSON。使用记录右侧的删除按钮并确认，可删除该任务的本地报告、证据、对话与运行记录。

软件内置研究后端，安装时无需 Python 或 Node.js。当前是使用临时签名的预览版，下载后首次打开可能出现 macOS 安全提示。[Apple 官方说明](https://support.apple.com/102445)

## 追问报告（当前源码版）

在「打开报告」中展开「追问报告」。可以先问「引用 2 的实验条件是什么？」，再问「这些条件能否支持报告的结论？」。点击回答下的引用编号可以核对原文。此功能需从当前源码构建，已发布的 0.3.2 安装包不含此功能。

- 每份报告单独保存问答。默认最多参考最近 6 轮，也可改为 3 轮。长问答会截短，实际使用的轮数显示在回答旁。
- 点击「固定」可让一轮较早的问答保留在上下文中，占用一个名额。「仅参考报告」会跳过全部历史，包括固定轮。切换范围不会删除记录。
- 联网报告需先勾选授权。每次追问向当前配置的模型发送一次请求，包含问题、所选对话、报告要点与相关证据，可能单独计费。追问不重新检索论文。离线报告只从本地材料中摘录。
- 「清空对话」会删除该报告的问答和固定状态。原报告、引用及其 Markdown / JSON 导出保持不变。模型可能误解材料，请对照引用核查。

## 论文库与 PDF 精读（当前源码版）

从源码运行工作台后，点击侧栏「论文库」即可开始。本地阅读无需模型密钥。GitHub 上的 0.3.2 安装包尚未包含论文库。

1. **收藏论文**。在报告的参考来源、引用证据或其他候选论文中点「加入论文库」。也可以点「添加论文」，输入 arXiv 编号（如 `1706.03762`）、DOI、OpenAlex 的 W 编号或相应链接。只录入编号时可自行补充标题和作者。
2. **获取全文**。选择论文并点「联网下载 PDF」。应用向 arXiv 或 OpenAlex 发送论文标识，在支持的开放来源中查找全文。若无开放副本、来源不受支持或需要机构登录，请自行取得有权使用的文件后点「关联 PDF」。已有文件也可直接「导入 PDF」。单个文件最大 40 MiB。
3. **精读**。点「阅读 PDF」后可缩放、跳页、搜索全文和摘录带页码的文字。重新打开会恢复阅读页码。扫描件可浏览，当前没有 OCR。选择「解读选区」或「解读本页」可查看待发送的原文，每次勾选授权后才会把页码、至多 12,000 字的原文和问题交给已配置的模型，可能产生费用。模型解读需对照 PDF 核查。
4. **整理和导出**。按标题、作者、标识、标签或笔记搜索，按状态和标签筛选。保存修改后，「导出清单」生成全库 RIS，「导出笔记」生成全库 Markdown。单篇 PDF 可以另存。移除 PDF 会保留条目与笔记，删除论文会一并移除本地副本和笔记。删除研究报告不会清空论文库。

## 时间范围和论文来源

可以试试「近三个月有关记忆的 agent 论文，分别说明创新点和证据局限」。ResearchOS 按启动任务当天计算起止日期，把区间交给检索和补检，并在任务与报告中显示实际范围。也可在高级选项中直接选择起止日期。

arXiv 提供预印本记录，OpenAlex 可在设置中启用。使用 OpenAlex 时可按引用次数排序。引用卡注明证据来自摘要还是其他可定位材料。默认预算为 4 轮、12 次检索、24 次模型请求，证据充分时会提前结束。[arXiv API 手册](https://info.arxiv.org/help/api/user-manual.html) · [OpenAlex 排序说明](https://help.openalex.org/api/sorting/)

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

离线测试使用随源码提交的合成语料和模拟接口，覆盖研究、调用预算、操作恢复和证据核验。GitHub Actions 可以在没有模型密钥的情况下运行这些测试。

    uv run ruff check .
    uv run ruff format --check .
    uv run mypy src/researchos
    uv run pytest -q -m "not live"
    uv run researchos eval --mode offline --suite smoke
    npm --prefix web run typecheck
    npm --prefix web test
    (cd web && npx playwright install chromium && npm run test:e2e)

[系统架构](docs/architecture.md) · [评测与复现](docs/evaluation.md) · [历史版本](https://github.com/JackeyChen-Yu/ResearchOS/releases)
