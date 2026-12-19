# ResearchOS

ResearchOS 是面向论文研究的 macOS 桌面应用。连接自己的模型 API 后，可以用自然语言查找论文、比较方法，或生成一份带出处的研究报告。报告里的引用可以展开查看来源、原文片段和发表日期。

当前源码版本为 **0.3.3**。可从源码构建最新版，或下载已发布的 0.3.1 预览版。[下载 0.3.1](https://github.com/JackeyChen-Yu/ResearchOS/releases/tag/v0.3.1) · [桌面版使用说明](docs/macos.md)

## 安装与使用

1. 从 Release 下载 **ResearchOS-0.3.1-macOS-arm64.dmg**。打开 DMG，将 ResearchOS 拖入「应用程序」。部署目标为 Apple Silicon 的 macOS 14 及以上。
2. 打开「设置」（⌘,），选择 DeepSeek 或填写 OpenAI 兼容服务的地址，输入自己的 API Key 并保存。可以在设置页测试连接。0.3.3 起，连接配置和密钥以明文存放在应用数据目录的 `.connection.json`，文件权限为 `0600`。从旧版升级后，原先仅保存在钥匙串中的密钥需重新输入一次。
3. 进入「新建研究」。选择「论文检索」生成候选文献与创新点梳理，或选择「研究报告」对问题和证据做综合分析。两种任务都使用已配置的模型。
4. 从「研究历史」打开旧报告、核查引用或导出 Markdown / JSON。使用记录右侧的删除按钮并确认，可删除该任务的本地报告、证据与运行记录。

软件内置研究后端，安装时无需 Python 或 Node.js。当前是使用临时签名的预览版，下载后首次打开可能出现 macOS 安全提示。[Apple 官方说明](https://support.apple.com/102445)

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
