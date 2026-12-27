# ResearchOS 交付与验收

[源码运行与日常检查](../README.md) · [架构](architecture.md) · [三分钟演示](demo.md) · [macOS 构建](macos.md) · [真实模型评测](evaluation.md) · [开发进度](../PROGRESS.md)

## 源码与 Python 包

在仓库根目录构建。源码归档脚本只创建新文件，已有同名文件时请选择新的输出路径。

```bash
uv sync --frozen --all-groups
uv run --frozen python scripts/package_release.py --output dist/researchos-source.zip
uv run --frozen python scripts/audit_package.py --zip dist/researchos-source.zip
uv build --wheel --out-dir dist
```

源码 ZIP 按白名单收录程序、文档、测试及夹具、依赖锁、题集构建脚本与去除原文的实测统计。wheel 包含 CLI 和服务端。密钥、运行数据库、用户 PDF、模型原始响应与 QASPER 论文段落都不随包交付。具体打包内容见 [归档脚本](../scripts/package_release.py) 和 [Python 包配置](../pyproject.toml)。

## 验收范围

- [CI](../.github/workflows/ci.yml) 执行 Python 静态检查、回归测试和浏览器工作台验证，不使用私人模型密钥，不产生评测分数。
- 真实问答对照由开发者显式指定题集并授权模型请求。检查 [逐次结果](../examples/phase7/acceptance.csv) 时同时查看系统错误、检索覆盖率、引用和请求消耗。历史[论文接口诊断](../examples/phase6/README.md)单独记录。
- 服务用于本机单用户。远程多用户部署、鉴权及资源隔离尚未验收。
