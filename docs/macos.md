# macOS 桌面版

## 安装

打开 Apple Silicon 的 DMG，把 ResearchOS 拖入「应用程序」。应用内含 Python 研究服务和 Vue 工作台。
部署目标是 macOS 14 及更新版本的 Apple Silicon。当前构建为预览版，使用本地临时签名，尚未通过 Apple 公证。
Gatekeeper 提示可参阅 Apple 的说明。[下载安装包](https://github.com/JackeyChen-Yu/ResearchOS/releases) · [在 Mac 上安全地打开应用](https://support.apple.com/102445)

在「设置」保存模型 API 后，进入「新建研究」，输入问题并选择「研究报告」或「论文检索」。两种任务均使用自己连接的模型。
研究历史包含任务状态、报告与可核查的引用。Markdown 和 JSON 通过系统存储对话框导出。
历史记录右侧的删除按钮会打开确认框。确认后删除该任务的报告、证据、追问和运行记录。删除正在执行的研究前，先停止任务并等待当前请求结束。
键盘可用 ⌘, 打开设置、⌘N 新建研究、⌃⌘S 显示或隐藏边栏、⌘W 关闭窗口。
窗口、菜单、存储对话框由 AppKit 提供。内容使用系统字体和随外观切换的明暗配色。
[Apple 边栏设计指南](https://developer.apple.com/design/human-interface-guidelines/sidebars)

## 继续追问

从「研究历史」选中一条记录，点击「打开报告」和「追问报告」。⌘ + Enter 发送，Enter 换行。问答以明文保存在本机相应任务目录下的 `conversation.json`。重开报告可以继续追问，固定的问答也会保留。

选择最多 3 轮或 6 轮时，固定问答占一轮，其余优先使用最近的记录。选择「仅参考报告」会跳过全部历史。联网追问只向当前设置的模型发送问题、所选问答与相关报告材料，可能产生费用。点击引用编号可以打开原报告的证据卡。需要新论文时，请新建研究。

## 论文库与精读

点击「论文库 → 导入 PDF」，用系统文件选择框打开一份文件。也可在报告里选「加入论文库 → 在论文库中打开」，再点「联网下载 PDF」。应用会尝试获取开放全文，部分 DOI 需要在设置中配置 OpenAlex 密钥。若无法获取，可用「关联 PDF」添加自己有权阅读的文件。单份上限为 40 MiB，加密文件请先解密。

点「阅读 PDF」后可上下连续滚动，用触控板双指捏合缩放，并从工具栏搜索全文。拖选文字再点「摘录选区」，右侧笔记会显示来源页码。可在「解读选区」中查看原文，再点「开始解读」发送预览中的原文、页码和问题。没有文本层的扫描页面支持滚动和缩放。

点「保存修改」后可导出全库 RIS 和 Markdown 笔记。切换条目时会尝试保存修改，退出应用前请确认已保存。PDF 通过「导出 PDF」单独另存。文件菜单中的「打开数据目录」可以找到 `library.sqlite3`。论文副本、书目信息、阅读进度和笔记均保存在这个未加密的本机数据库中，请在退出应用后备份。

## 使用 DeepSeek

在「设置」选择 DeepSeek，填写自己的 API Key 并保存。预设提供 `https://api.deepseek.com`。读取模型列表后，选择模型 ID 并保存。也可以直接输入模型 ID。
保存模型后，可以用一次简短请求验证结构化输出。新任务直接使用已保存的设置。
0.3.2 起，连接配置和密钥以明文 JSON 存放在 `~/Library/Application Support/ResearchOS/.connection.json`，文件权限为 `0600`，供当前 macOS 用户读写。从旧版升级时，原先仅保存在钥匙串中的密钥需在设置中重新输入并保存一次。
如果模型列表能读取，而输出验证提示这次结构化内容为空，可以再次点击验证。提示会区分连接状态与这次生成结果。每次点击只发送一次验证请求。[DeepSeek JSON 输出说明](https://api-docs.deepseek.com/zh-cn/guides/json_mode/)
如果旧应用数据目录里已有 `.env`，可在设置页点击「导入旧配置」。

在「设置 → 资料范围」启用 arXiv、OpenAlex 或两者，arXiv 默认启用。默认预算为 4 轮、12 次检索和 24 次模型请求，证据充分时提前结束。高级选项允许把轮次调整到 1–6 轮。
「近三个月」按任务启动当天往前推三个自然月，并包含起止日。例如在 2026-12-19 启动时，检索范围为 2026-09-19 至 2026-12-19。补检使用同一范围，任务详情和报告都显示日期。高级选项可指定其他起止日期。只有「最近」这类未指定时长的表达时，沿用上一自然年和当前自然年的默认范围。
在启用 OpenAlex 的热度查询中，可用其引用次数排序。arXiv 的时间筛选以提交日期为准。

配置、研究报告、引用快照和运行数据库位于 `~/Library/Application Support/ResearchOS/`。
菜单「文件 → 打开数据目录」可直接定位。移除应用后该目录仍保留，可先备份再按需清理。

## 构建与验证

使用 Apple Silicon Mac、Xcode 命令行工具、Python 3.12、uv 和 `.nvmrc` 指定的 Node。根目录执行以下命令。

```bash
bash scripts/build_macos.sh dist/macos
uv run python scripts/verify_macos.py dist/macos/ResearchOS.app
```

打包脚本从锁文件安装运行依赖，用固定版本的 PyInstaller 将 Python 后端及其依赖放入应用内的后台助手包，并通过 Swift 编译原生启动器。后台助手直接使用随包展开的依赖，省去每次启动时向临时目录解包的步骤。
产物包含 `ResearchOS.app`、DMG 与 SHA-256 校验文件。验证脚本通过包内服务实际运行离线问题，检查访问控制、设置保存、引用和报告下载。
完整分发签名与 Apple 公证需要 Developer ID 证书。[Apple 公证流程](https://developer.apple.com/documentation/security/notarizing-macos-software-before-distribution)

原生启动器通过进程管道接收动态端口和会话凭证。工作台服务只监听本机回环地址，页面请求需要会话 Cookie。
AppKit 退出后会关闭管道，研究进程据此停止。任务状态由 SQLite 留在应用数据目录。
