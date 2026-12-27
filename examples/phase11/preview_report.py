"""Verify four anonymous preview runs and print a paired, descriptive summary."""

import argparse
import json
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from probe_pdf_coverage import PROTOCOL_SHA256
from probe_pdf_preview import STEPS, digest
from pydantic import BaseModel, ConfigDict, Field

from researchos.evaluation.batch import read_record
from researchos.tools.embedding import MODEL_ID
from researchos.tools.inference import inference_fields, inference_status, recorded_inference

ORDER = ("latest", "bounded", "bounded", "latest")
DEFAULT = Path(__file__).with_name("pdf-preview.json")


class Search(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", allow_inf_nan=False)

    selection: str
    query_number: int
    method: str
    windows: int = Field(gt=0)
    elapsed_ms: float = Field(ge=0)
    encoded_passages: int
    encoded_queries: int
    results_sha256: str = Field(pattern="^[a-f0-9]{64}$")


def compare(data: dict[str, Any]) -> dict[str, Any]:
    if data.keys() != {"sessions"} or not isinstance(data["sessions"], list):
        raise ValueError("预览实验格式错误")
    reference: list[Search] = []
    reference_runtime = None
    samples = []
    for policy, session in zip(ORDER, data["sessions"], strict=True):
        if not isinstance(session, dict) or not isinstance(session.get("searches"), list):
            raise ValueError("缺查找轨迹")
        metadata = {k: v for k, v in session.items() if k != "searches"}
        runtime = recorded_inference("embedding", metadata)
        if not runtime or inference_status("embedding", runtime) != "recorded":
            raise ValueError("缺本地运行库版本")
        if reference_runtime is None:
            reference_runtime = runtime
        expected = {
            "policy": policy,
            "schema": "pdf-preview-v1",
            "protocol_sha256": digest([PROTOCOL_SHA256, STEPS]),
            "model": MODEL_ID,
            "inference": {
                **inference_fields("embedding")["inference"],
                "runtime": reference_runtime["runtime"],
            },
            "formal_evaluation": False,
            "paid_requests": 0,
        }
        if digest(metadata) != digest(expected):
            raise ValueError("协议、模型、运行库或实验顺序不一致")
        rows = [Search.model_validate(s) for s in session["searches"]]
        if not reference:
            reference = rows
        sizes = {"A": 163, "B": 91, "AB": 254}  # Fixed by the PDF extraction protocol.
        retained: set[str] = set()
        for row, ref, step in zip(rows, reference, STEPS, strict=True):
            if (
                (row.selection, row.query_number, row.method) != step
                or row.windows != sizes[row.selection]
                or row.results_sha256 != ref.results_sha256
                or row.encoded_queries != 1
                or row.encoded_passages != (0 if row.selection in retained else row.windows)
            ):
                raise ValueError("候选顺序、返回内容或编码记录有差异")
            if policy == "latest":
                retained.clear()
            retained.add(row.selection)
        samples.append(
            {
                "policy": policy,
                "encoded_passages": sum(row.encoded_passages for row in rows),
                "encoded_queries": sum(row.encoded_queries for row in rows),
                "total_ms": round(sum(row.elapsed_ms for row in rows), 3),
                "revisits_ms": round(sum(row.elapsed_ms for row in rows[3:]), 3),
            }
        )
    return {
        "sessions": samples,
        "identical_searches_per_session": len(reference),
        "local_searches": len(reference) * len(samples),
        "paid_requests": 0,
        "formal_evaluation": False,
    }


def render(data: dict[str, Any], summary: dict[str, Any]) -> str:
    # Use checked numeric fields and fixed strings only. Do not embed the input JSON.
    template = DEFAULT.with_name("preview_view.html").read_text(encoding="utf8")
    sessions = summary["sessions"]
    maximum = max(s["total_ms"] for s in sessions)
    times = []
    bars = []
    for i, s in enumerate(sessions, 1):
        title = f"{i}　" + ("仅保留上组" if s["policy"] == "latest" else "保留多组")
        total = s["total_ms"]
        again = s["revisits_ms"]
        initial = total - again
        scale = 100 / maximum if maximum else 0
        bars.append(
            f'<div class="line"><span>{title}</span><div class="track" aria-hidden="true">'
            f'<span style="width:{initial * scale:.4f}%"></span>'
            f'<span class="repeat" style="width:{again * scale:.4f}%"></span></div>'
            f"<b>{total / 1000:.3f} 秒</b></div>"
        )
        times.append(
            f"<tr><td>{title}</td><td>{initial / 1000:.3f} 秒</td>"
            f"<td>{again / 1000:.3f} 秒</td><td>{total / 1000:.3f} 秒</td></tr>"
        )
    first, second = data["sessions"][:2]
    steps = []
    for i, (a, b) in enumerate(zip(first["searches"], second["searches"], strict=True), 1):
        mode = "RRF" if a["method"] == "rrf" else "E5"
        steps.append(
            f"<tr><td>{i}　{a['selection']}</td><td>{mode}</td>"
            f"<td>{a['encoded_passages']}</td><td><strong>{b['encoded_passages']}</strong></td></tr>"
        )
    return (
        template.replace("<!--bars-->", "\n".join(bars))
        .replace("<!--times-->", "\n".join(times))
        .replace("<!--steps-->", "\n".join(steps))
    )


def main(argv: Sequence[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument(
        "inputs",
        nargs="*",
        type=Path,
        help="Combined file, or four runs (latest, bounded, bounded, latest)",
    )
    parser.add_argument("--html", type=Path, help="Save a new standalone report")
    args = parser.parse_args(argv)
    paths = args.inputs or [DEFAULT]
    try:
        if len(paths) == 1:
            data = read_record(paths[0])
        elif len(paths) == 4:
            data = {"sessions": [read_record(p) for p in paths]}
        else:
            raise ValueError
        summary = compare(data)
        if args.html:
            html = render(data, summary)
            with args.html.open("x", encoding="utf-8", newline="\n") as output:
                output.write(html)
    except FileExistsError:
        parser.error("报告已存在，请另选文件")
    except (OSError, ValueError, TypeError, OverflowError, RecursionError):
        parser.error("对照不一致，请核查原件、运行配置、各次顺序、结果摘要和计数")
    print(json.dumps(summary, allow_nan=False, indent=2))


if __name__ == "__main__":
    main()
