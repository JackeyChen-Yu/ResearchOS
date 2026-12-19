import json
from datetime import UTC, datetime
from pathlib import Path

import httpx

from researchos.config import Settings
from researchos.contracts import Contract, PaperTool, Request
from researchos.evaluation.artifacts import VERSION, Metric, write_metrics
from researchos.evaluation.dataset import read_rows
from researchos.service import run_online
from researchos.storage import write_json, write_jsonl, write_text

QUERY = "ReAct Synergizing Reasoning Acting Language Models"
PROVIDERS: tuple[PaperTool, ...] = ("search_openalex", "search_arxiv")


class Probe(Contract):
    provider: PaperTool
    response_ok: bool
    sources: tuple[str, ...]
    missing_abstracts: int
    added: tuple[str, ...] | None = None
    removed: tuple[str, ...] | None = None
    error_code: str | None = None
    report: str
    trace: str


def connectivity(
    output: Path,
    settings: Settings,
    client: httpx.Client,
    *,
    previous: Path | None = None,
) -> tuple[int, int]:
    old = {item.provider: item for item in read_rows(previous, Probe)} if previous else {}
    probes = []
    for provider in PROVIDERS:
        run = run_online(
            Request(question=QUERY, mode="papers", max_tools=1),
            settings,
            output / provider,
            client,
            paper_source=provider,
        )
        assert run.report
        sources = {
            str(source.canonical_url)
            for source in (*run.report.leads, *(ref.source for ref in run.report.references))
        }
        trace = run.directory / "events.jsonl"
        attempts = [
            item["details"]
            for line in trace.read_text(encoding="utf-8").splitlines()
            if (item := json.loads(line))["event_type"] == "tool_attempt_finished"
        ]
        prior = old.get(provider)
        last = attempts[-1] if attempts else {}
        error = last.get("error_code")
        ok = bool(last) and error is None
        comparable = prior is not None and prior.response_ok and ok
        probes.append(
            Probe(
                provider=provider,
                response_ok=ok,
                sources=tuple(sorted(sources)),
                missing_abstracts=len(run.report.leads),
                error_code=error,
                added=tuple(sorted(sources - set(prior.sources))) if comparable and prior else None,
                removed=tuple(sorted(set(prior.sources) - sources))
                if comparable and prior
                else None,
                report=str((run.directory / "report.md").relative_to(output)),
                trace=str(trace.relative_to(output)),
            )
        )
    write_jsonl(output / "per_task.jsonl", probes)
    write_metrics(
        output / "metrics.csv",
        [
            Metric(probe.provider, "Missing Abstracts", probe.missing_abstracts, layer="operations")
            for probe in probes
        ],
    )
    succeeded = sum(item.response_ok for item in probes)
    day = datetime.now(UTC).date().isoformat()
    lines = [
        "# 当日论文检索探测",
        "",
        f"UTC {day} · 成功响应 {succeeded}/{len(probes)}",
        "",
        "| 提供方 | 来源数 | 缺摘要 | 新增 | 消失 |",
        "| --- | ---: | ---: | ---: | ---: |",
    ]
    for probe in probes:
        added = len(probe.added) if probe.added is not None else "N/A"
        removed = len(probe.removed) if probe.removed is not None else "N/A"
        lines.append(
            f"| {probe.provider} | {len(probe.sources)} | {probe.missing_abstracts} | "
            f"{added} | {removed} |"
        )
    write_text(output / "summary.md", "\n".join(lines) + "\n")
    failures = [
        f"- {probe.provider} · {probe.error_code or '未发送请求'}"
        for probe in probes
        if not probe.response_ok
    ]
    write_text(
        output / "failures.md",
        "# 请求失败\n\n" + ("\n".join(failures) if failures else "本次未观察到失败。") + "\n",
    )
    write_json(
        output / "manifest.json",
        {
            "version": VERSION,
            "suite": "connectivity",
            "mode": "papers",
            "query": QUERY,
            "utc_day": day,
            "providers": PROVIDERS,
            "real_model_calls": 0,
            "successful": succeeded,
            "attempts": len(probes),
            "report": "summary.md",
        },
    )
    return succeeded, len(probes)
