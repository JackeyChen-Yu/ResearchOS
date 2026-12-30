# 从本机文献清单添加一个只读检索工具

这是 Phase 16 的第一条扩展路径。研究者可以从一份本机清单检索候选、排除之前找到的工作，再自行决定是否进入指定论文研究。工具只读取明确选择的文件，默认不会启动。它不向研究主图注册新网络来源，不连接论文服务或模型，不用 API Key，也不读取工作台设置。

[本机查询与适配器](../src/researchos/tools/local_source.py) · [契约用例](../tests/test_local_source.py) · [研究任务文献注册表](../src/researchos/topic_registry.py)

## 用一份小清单试用

以下两条均为合成记录，标识仅用于演示，不表示真实论文或已验证的研究结论。保存为 `papers.json`，使用 UTF-8。示例适配器接受这个结构或直接给出记录数组。

```json
{
  "data": [
    {
      "paperId": "demo-a",
      "title": "Synthetic memory study",
      "authors": [{"name": "Example Author"}],
      "year": 2024,
      "externalIds": {"DOI": "10.5555/SYNTHETIC-A"}
    },
    {
      "paperId": "demo-b",
      "title": "Synthetic memory counterexample",
      "publicationDate": "2023-08-20",
      "citationCount": 2
    }
  ]
}
```

在仓库根目录、已安装项目的 Python 3.12 环境内执行下列命令。程序只向终端输出 JSON。

```sh
python -m researchos.tools.local_source --semantic-scholar papers.json --query memory --sort recent --limit 2
```

预期 `provider` 为 `semantic_scholar`，`data` 依次包含 `demo-a` 和 `demo-b`，`reading_ids` 仅含 `doi:10.5555/synthetic-a`。这是对所选文件格式的标记，工具无法确认文件的下载来源。可选 `--known-run runs/已有任务目录` 从该任务的报告、计划与证据归档读取已发现的工作，在应用返回条数上限之前排除相同 DOI 或 arXiv 工作。

对真实清单，先核对所选标识和版本。只有在你决定继续时，才将需要的条目交给已有的[指定论文研究](../README.md)。选文不自动下载全文，不启动付费研究，也不会把候选摘要当作全文证据。

## 用 Crossref 题录检索论文

[Crossref 适配器](../src/researchos/tools/crossref_source.py)直接读取一份已保存的 [Crossref REST API](https://www.crossref.org/documentation/retrieve-metadata/rest-api/) JSON 响应。它在内存中构造候选，不改文件、不跟进链接、不翻页。文件来自哪里仍需由提供者核对。

可自行在浏览器保存[两条公开题录](https://api.crossref.org/works?filter=doi:10.1038/nature14539,doi:10.1038/nature14236&select=DOI,title,author,issued,is-referenced-by-count)为 `crossref.json`。这一步会访问 Crossref。已有文件时可直接离线执行下面的命令。

```sh
python -m researchos.tools.crossref_source --crossref crossref.json --query "deep learning" --sort recent --limit 2
```

以该公开样本为例，`provider` 为 `crossref`。按发布日期从新到旧，预期依次返回 `doi:10.1038/nature14539` 和 `doi:10.1038/nature14236`。引用次数和文件摘要可能随上游更新变化。若要按任务排除已发现的论文，使用 Python 的 `LocalPaperSearch(path, Crossref()).search(args, known=registry)`。

支持的[题录字段](https://github.com/CrossRef/rest-api-doc/blob/master/api_format.md)范围如下。

- 响应必须含 `status=ok`、`message-version=1.0.0`。按 `message-type` 从 `work` 的 `message` 读取单篇，或从 `work-list` 的 `message.items` 读取当前页。空列表有效。导出时可用 `select` 精简字段，至少保留 `DOI` 和 `title`。若保留 `source`，其值须为 `Crossref`。
- **只检索第一条标题**，最长 1,000 字符。不索引摘要、参考文献或附件。可选的 `author` 最多 100 位，使用团体名 `name` 或个人的 `given` 和 `family`，其中个人姓氏必填。引用次数取 `is-referenced-by-count`，不使用该论文列出的参考文献数。
- `issued.date-parts` 接受形如 `[[2015,5,27]]`、`[[2015,5]]`、`[[2015]]` 的单个日期。后两种只保留年份。缺少 `issued` 时日期未知，不使用登记时间代替。
- 使用裸 DOI，最多 496 字符。后缀仅接受 ASCII 字母、数字及 `-._;()/:+`，排除空的中间路径段和点路径段。带查询参数、转义字符、解析器网址等格式会被拒绝，个别历史 DOI 可能不在支持范围。以规范化 DOI 的 SHA-256 生成记录 ID，同一 DOI 不重复占位。带版本的 arXiv DOI 由现有标识规则保留入选版本。不会由 `relation` 推定其他 DOI 可替代原作。
- 从本机普通 `.json` 文件读取，使用完整路径或从当前目录向下的路径。命令行拒绝含 `..` 的路径、UNC 路径及符号链接。输入不合规时整次查询失败，错误信息不显示文件路径或原始记录。

## 输入、排序与预算

- Semantic Scholar 适配器要求 `paperId` 和 `title`。可选字段为 `abstract`、`authors[].name`、`publicationDate`、`year`、`citationCount`、`externalIds.DOI` 和 `externalIds.ArXiv`。其他字段不输出。摘要仅参与检索，不进入序列化结果。
- 本机 [BM25](../src/researchos/tools/ranking.py) 以适配器提供的标题及可选摘要分词，至少命中一个检索词。可选 `relevance`、`recent`、`citations`。并列时使用相关性和文件顺序。Python 调用可以设置 `PaperSearchArgs.year_range` 和 `date_range`。日期筛选要求有准确日期，不把只有年份的记录填成 1 月 1 日。
- 同一文件内按记录 ID、规范化 DOI 和去版本 arXiv ID 传递合并。相同题名本身不构成合并依据。每组只返回排名最高的合格记录，保留该记录自己的版本信息。即使不命中查询词，中间记录仍可说明两个标识属于同一工作。
- 最多读取 2,000,000 字节和 2,000 条记录，返回 1–5 项。最多建议 3 个经过项目标识校验的精读候选。返回中的 `file_sha256` 指向所读字节的摘要，`local_calls` 是本工具实例的累计调用序号。每个实例默认 1 次、每次 5 秒。此处不更改既有研究的调用账本。
- 分配预算后，格式错误、超时或取消都不自动重试。文件读取、记录迭代与排序之间检查时间和调用方提供的取消标记。检查是协作式的，无法抢占阻塞的文件系统调用或第三方代码。格式、日期冲突、条数超限或敏感字段错误会拒绝整个输入。命令行失败返回 2，成功返回 0。

## 添加另一种格式

只在可信的 Python 代码中传入实现 [LocalSource](../src/researchos/tools/local_source.py) 的对象。为来源选择独立名称，避免复用已有的 `search_openalex`、`search_arxiv` 或 `search_local`。转换器只接收解码后的 JSON，并逐条返回统一的 `Candidate`。检索、去重、限额及已有任务过滤由调用方控制。

```python
from pathlib import Path
from researchos.contracts import PaperSearchArgs
from researchos.tools.local_source import Candidate, LocalPaperSearch


class LabExport:
    provider = "lab_export"

    def rows(self, payload):
        for record in payload["items"]:
            yield Candidate(
                record_id=record["id"],
                title=record["title"],
                doi=record.get("doi"),
            )


tool = LocalPaperSearch(Path("lab.json"), LabExport(), max_calls=1)
result = tool.search(PaperSearchArgs(query="memory", limit=2))
print(result.model_dump_json(indent=2))
```

清单不能指定要加载的 Python 模块。适配器在本机进程内运行，没有沙箱隔离。不要运行不可信的扩展，也不要在元数据中放入密钥或私有材料。可在[用例](../tests/test_local_source.py)中为新格式补充最小合成输入，核对独立来源身份、去重后顺序、未知日期、非法记录及取消时的用量。

## 通过 MCP 只读查询同一份清单

[可选 stdio 服务](../src/researchos/tools/source_mcp.py) 由客户端启动为本地子进程。它只公开 `search_papers`，不监听端口。工作台不会自行启动该服务。启动者明确选择一份 Semantic Scholar 或 Crossref JSON。工具请求不能指定路径、其他来源、运行目录或输出文件。

在项目根目录用支持 stdio 的 MCP 客户端配置以下命令。把 `papers.json` 换成已获准使用的本机文件。SDK 单独加载，首次准备环境可能需要下载依赖，不更改项目依赖或锁文件。依赖已在缓存时可给 `uv run` 加上 `--offline`。

```sh
uv run --frozen --with 'mcp>=1.20,<2' python -m researchos.tools.source_mcp --semantic-scholar papers.json --max-calls 1 --max-seconds 5
```

若选择 Crossref 清单，改用下面的启动命令。可用 `{"query":"deep learning","limit":2}` 复查上面的公开样本。MCP 统一按相关性排序。其他适配器可在受信任的启动代码中调用 `source_mcp.catalog(path, 1, 5, source=adapter)`，再使用 `anyio.run(source_mcp.serve, tool)`。省略 `source` 仍按 Semantic Scholar 格式解析。

```sh
uv run --frozen --with 'mcp>=1.20,<2' python -m researchos.tools.crossref_source --crossref crossref.json --stdio --max-calls 1 --max-seconds 5
```

工具入参只有非空检索词 `query`（最多 500 字符）和可选整数 `limit`（1–5，默认 3）。例如，调用 `search_papers` 并传入 `{"query":"memory","limit":2}`。成功时返回的结构化结果与上述本机工具一致，包含元数据和文件摘要，不含摘要正文与文件路径。候选标题、作者及其他元数据会发给发起调用的客户端，只向可信客户端开放获准分享的材料。客户端后续如何使用数据及其模型费用由客户端控制。

- 每个进程共用一次本机调用额度，可在启动时调整到 1–18 次。单次超时默认 5 秒，最多 180 秒。工具发现和参数校验失败不读取清单、不消耗额度。文件读取已占用的额度不会因失败、取消或超时而返还。
- 参数不符、超限、超时和清单无效分别返回 `invalid_arguments`、`tool_budget`、`time_budget` 和 `invalid_catalog`。错误不回显原始参数或清单内容。收到取消时，当前工作线程会在下一个检查点退出，同进程其他查询不共享取消标记。
- 服务没有模型权限，不读取工作台配置，不执行文献中的指令。调用额度仅限此进程，与研究任务的工具账本分开。重启进程会开始新会话。

准备好可选依赖后，可使用以下命令运行[合成用例](../tests/test_source_mcp.py)，其中包括官方 Python SDK 客户端通过 stdio 启动真实子进程、发现工具、提交查询和核对上限。未安装 SDK 的主环境会跳过 stdio 用例，其余用例仍可运行。

```sh
uv run --frozen --offline --with 'mcp>=1.20,<2' python -m pytest -q tests/test_local_source.py tests/test_source_mcp.py tests/test_crossref_source.py
```

[Crossref 用例](../tests/test_crossref_source.py)覆盖协议版本、单篇和列表输入、重复标识、部分日期、空结果、输入上限以及通过 stdio 查询与拒绝越权参数。正式研究中的证据质量及选文覆盖需要另行验收。

联网提供器、Agent 主图内调用 MCP 和第三方独立验收仍属[后续路线图](roadmap.md)。本地清单检索不扩大原工作流的权限。
