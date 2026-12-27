"""Prepare an unscored, local review workspace from an existing live evaluation."""

import argparse
import json
import re
from hashlib import sha256
from pathlib import Path

from local_workspace import write_workspace

from researchos.evaluation.quality import load_review_archive

TEMPLATE = Path(__file__).with_name("blind_review.html")
SLOT = "__REVIEW_PAYLOAD__"


def canonical(value: object) -> bytes:
    return json.dumps(value, sort_keys=True, allow_nan=False, separators=(",", ":")).encode()


def build(previous: Path, output: Path) -> dict[str, object]:
    manifest, _, packets = load_review_archive(previous)
    if not packets:
        raise ValueError("该批次没有可复核的报告")
    # A live opaque ID is independent of the attempt order. Never use the input
    # line number, strategy or a task identifier to label a report in this page.
    if any(not re.fullmatch("[a-f0-9]{20}", packet.review_id) for packet in packets):
        raise ValueError("需要使用匿名编号的真实盲审包")
    for packet in packets:
        keys = {ref.evidence_id for ref in packet.evidence}
        if not packet.question or "" in keys or len(keys) != len(packet.evidence):
            raise ValueError("盲审包的问题或证据编号有误")
    rows = [
        item.model_dump(mode="json") for item in sorted(packets, key=lambda item: item.review_id)
    ]
    # Bind the draft to *this* batch. Even if two runs produce identical text,
    # a different archived manifest (including completion time) changes this digest.
    batch = sha256(canonical([manifest, rows])).hexdigest()
    payload = {"batch_sha256": batch, "packets": rows}
    write_workspace(TEMPLATE, SLOT, payload, output)
    return {"packets": len(rows), "batch_sha256": batch, "real_model_calls": 0, "local_only": True}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run", type=Path, required=True, help="已有的真实评测批次目录")
    parser.add_argument("--workspace", type=Path, required=True, help="新建本机 .local.html 盲审页")
    args = parser.parse_args(argv)
    try:
        result = build(args.run, args.workspace)
    except FileExistsError:
        parser.error("工作页已存在，请指定新文件")
    except (OSError, ValueError, TypeError, AttributeError):
        # Pydantic diagnostics and paths can contain raw labels, evidence or private notes.
        parser.error("无法生成盲审页，请检查真实评测档案、匿名编号和 .local.html 输出路径")
    print(json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
