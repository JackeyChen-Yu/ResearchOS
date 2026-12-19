# ResearchOS 0.1.0 交付与验收

| 入口 | 内容 |
| --- | --- |
| [README](../README.md) | 从源码锁定安装，运行命令行、评测与工作台 |
| [架构](architecture.md) | 主图、Researcher 子图、权限、预算与实际执行轨迹 |
| [三分钟演示](demo.md) | 审批补检、来源定位、故障恢复和对照结果 |
| [评测](evaluation.md) | 合成草案题集、自动评分、失败案例与真实链路诊断 |
| [面试复盘](interview.md) | 编排、证据、恢复和对照实验的设计取舍 |
| [验收产物](../examples/phase6/README.md) | 离线评测原始指标、选取的失败轨迹和联网调用计数 |
| [开发进度](../PROGRESS.md) | 各阶段命令、结果和本机归档路径 |

## 源码与 Python 包

源码交付包名为 `researchos-0.1.0-source.zip`，解压后从内层目录执行 README。
仓库根目录运行以下命令可重建归档并构建 wheel。

```bash
conda activate research
python scripts/package_release.py --output dist/researchos-0.1.0-source.zip
uv build --wheel --out-dir dist
```

源码 ZIP 用白名单收录程序、文档、测试、依赖锁与交付样例。`.env`、运行数据库、依赖目录和真实摘要保留在本机。
wheel 包含 CLI、API 后端、离线语料和冻结评测数据。Smoke 和工作台构建使用源码。
如果只运行 CLI，从已解压的源码导出运行依赖锁，然后安装 wheel。在另一目录调用环境内的 `researchos`。

```bash
uv export --frozen --no-dev --no-emit-project --format requirements-txt --output-file requirements-runtime.txt
uv venv ~/researchos-cli --python 3.12
uv pip sync --python ~/researchos-cli/bin/python requirements-runtime.txt
uv pip install --python ~/researchos-cli/bin/python --no-deps /path/to/researchos-0.1.0-py3-none-any.whl
~/researchos-cli/bin/researchos run --mode offline --question "甲和乙哪个更好？请检查实验条件是否一致。"
```

## 验收范围

- 本机 macOS arm64 用 Python 3.12、锁定依赖和 Node 22.22.0 实测。浏览器使用本机 Edge，桌面和手机视口均覆盖。本机复现只复用下载缓存，虚拟环境和 `node_modules` 重新生成。
- Linux 上的锁定安装、离线机制测试和 Chromium 浏览器测试由工作流定义。当前工作区没有 Git 仓库，托管 CI 尚无运行记录。[工作流](../.github/workflows/ci.yml) · [uv 的 Actions 指南](https://docs.astral.sh/uv/guides/integration/github/) · [Playwright 的 CI 指南](https://playwright.dev/docs/ci)
- 冻结候选集仍为草案，人工盲审和受控真实模型质量对照待执行。已取得的 DeepSeek 结果属于一次链路诊断，报告受论文调用上限约束，费用待核对。
- 工作台的交付边界为本机单用户。远程多用户部署、鉴权及资源隔离尚未验收。
