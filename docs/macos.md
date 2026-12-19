# macOS 桌面版

## 安装

下载 Apple Silicon 的 DMG，打开后把 ResearchOS 拖入「应用程序」。应用内含 Python 研究服务、Vue 工作台与离线语料。
部署目标是 macOS 14 及更新版本的 Apple Silicon。当前构建为预览版，使用本地临时签名，尚未通过 Apple 公证。
Gatekeeper 提示可参阅 Apple 的说明。[GitHub Release](https://github.com/JackeyChen-Yu/ResearchOS/releases/tag/v0.2.0) · [在 Mac 上安全地打开应用](https://support.apple.com/102445)

在工作台中选择「离线语料」并点「开始研究」。报告可打开定位到原文的引用，Markdown 和 JSON 通过系统存储对话框导出。
「评测结果」含随应用发布的合成语料实测归档。键盘可用 ⌘N 新建研究、⌃⌘S 显示或隐藏边栏、⌘W 关闭窗口。
窗口、菜单、存储对话框由 AppKit 提供。内容使用系统字体和随外观切换的明暗配色。
[Apple 边栏设计指南](https://developer.apple.com/design/human-interface-guidelines/sidebars)

## 使用 DeepSeek

在应用菜单「文件」选择「显示模型配置文件」。在 Finder 中用文本编辑器打开选中的 `.env`，设置
`LLM_BASE_URL=https://api.deepseek.com`、`LLM_MODEL=deepseek-flash` 和自己的 `LLM_API_KEY`。
退出并重新打开应用，再选择「模型研究」。对每次联网研究仍需确认发送范围。

配置、研究报告、引用快照和运行数据库位于 `~/Library/Application Support/ResearchOS/`。
菜单「文件 → 打开数据目录」可直接定位。移除应用后该目录仍保留，可先备份再按需清理。

## 构建与验证

使用 Apple Silicon Mac、Xcode 命令行工具、Python 3.12、uv 和 `.nvmrc` 指定的 Node。根目录执行以下命令。

```bash
bash scripts/build_macos.sh dist/macos
uv run python scripts/verify_macos.py dist/macos/ResearchOS.app
```

打包脚本从锁文件安装运行依赖，用固定版本的 PyInstaller 封装 Python，并通过 Swift 编译原生启动器。
产物包含 `ResearchOS.app`、DMG 与 SHA-256 校验文件。验证脚本通过包内服务实际运行离线问题，检查访问控制、引用和报告下载。
完整分发签名与 Apple 公证需要 Developer ID 证书。[Apple 公证流程](https://developer.apple.com/documentation/security/notarizing-macos-software-before-distribution)

原生启动器通过进程管道接收动态端口和会话凭证。工作台服务只监听本机回环地址，页面请求需要会话 Cookie。
AppKit 退出后会关闭管道，研究进程据此停止。任务状态由 SQLite 留在应用数据目录。
