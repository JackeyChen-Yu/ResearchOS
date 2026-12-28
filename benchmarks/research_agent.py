"""Describe a study, bind an existing budget, or inspect a completed ResearchOS archive.

There is deliberately no execution command in this entry point. The production graph, live
generation and optional regression scenarios remain separate from the benchmark protocol.
"""

import argparse
import json
import sys
from collections.abc import Sequence
from dataclasses import asdict
from hashlib import sha256
from pathlib import Path

from agent_protocol import (
    Protocol,
    ProtocolVersion,
    Record,
    Registration,
    RegistrationFile,
    protocol,
    register,
)
from agent_scorecard import RATES, Attempt, metrics, project
from pydantic import BaseModel

from researchos.evaluation.artifacts import metrics_csv, output_directory
from researchos.evaluation.batch import digest_json, read_plan, read_record, save_plan
from researchos.evaluation.pairing import DRAWS, MIN_GROUPS
from researchos.persistence.sqlite_paths import windows_path
from researchos.storage import write_text


def describe(version: ProtocolVersion = "researchos-research-agent-v1") -> Record:
    spec = protocol() if version == "researchos-research-agent-v1" else protocol(version)
    return {
        "design": spec.model_dump(mode="json"),
        "protocol_sha256": digest_json(spec.model_dump(mode="json")),
        "rate_metrics": {layer: list(rates) for layer, rates in RATES.items()},
        "pairing": {
            "baseline_arms": spec.controls,
            "candidate": spec.candidate,
            "resampling_unit": "paper_group",
            "minimum_groups": MIN_GROUPS,
            "draws": DRAWS,
        },
        "generation_limits": {suite: spec.envelope(suite) for suite in spec.suites},
        "inspection_model_requests": 0,
        "execution_authorized": False,
    }


def registration_record(reg: Registration) -> Record:
    return RegistrationFile(
        registration=reg, registration_sha256=reg.fingerprint(), execution_authorized=False
    ).model_dump(mode="json")


def bind_archive(path: Path, dataset: Path, archive: Path) -> Registration:
    raw = read_record(path)
    supplied = RegistrationFile.model_validate(raw).registration
    version = supplied.protocol.protocol
    spec = protocol() if version == "researchos-research-agent-v1" else protocol(version)
    if supplied.protocol != spec or digest_json(raw) != digest_json(registration_record(supplied)):
        raise ValueError("登记记录或分析协议已改变")
    batch = read_plan(archive / "batch.json")
    if supplied.batch_sha256 != batch["batch_sha256"]:
        raise ValueError("归档与登记批次不同")
    expected = register(dataset, supplied.suite, batch)
    if expected != supplied:
        raise ValueError("登记的题序、模型或推理控制与归档不一致")
    return expected


def inspection(
    reg: Registration,
    archive: Path,
    dataset: Path,
    reviewer: str | None,
    review: Path | None,
) -> Record:
    """Use the existing formal checker for the held-out track. Never infer human approval."""
    if not reg.protocol.suites[reg.suite].review_required:
        if reviewer is not None or review is not None:
            raise ValueError("开发集不能按独立样本的复核流程导出")
        return {"scope": "development", "label_review_checked": False}
    if not reviewer or review is None:
        raise ValueError("独立集需要原评审代号、复核记录和匹配的事前凭据")
    from export_qasper_acceptance import export

    receipt = export(
        archive, dataset=dataset, reviewer=reviewer, review=review, plan=archive / "batch.json"
    )["inspection"]
    if receipt["scope"] != "formal_checked":
        raise ValueError("独立集的盲审材料、标注凭据或逐次账本未通过核对")
    return {"scope": "holdout", "label_review_checked": True, "audit": receipt}


def encode(value: object) -> str:
    return json.dumps(value, sort_keys=True, ensure_ascii=False, allow_nan=False, indent=2) + "\n"


def bundle(reg: Registration, native: Record, audit: Record, archive_sha256: str) -> dict[str, str]:
    from agent_benchmark import render_html, report_context

    reviewed = reg.protocol.suites[reg.suite].review_required
    if (
        audit.get("scope") != ("holdout" if reviewed else "development")
        or audit.get("label_review_checked") is not reviewed
        or (reviewed and audit.get("audit", {}).get("scope") != "formal_checked")
    ):
        raise ValueError("复核凭据与登记分组不一致")
    if (
        native["batch"]["batch_sha256"] != reg.batch_sha256
        or native["status"]["state"] != "exported"
        or native["status"]["report_hash_status"] != "matched"
        or native["status"]["recorded_score_digests"] != len(native["rows"])
        or native["status"]["judge_requests"] != 0
        or set(native["board"]) != set(reg.protocol.arms)
        or set(native["pairs"]) != set(reg.protocol.controls)
    ):
        raise ValueError("缺少完整的原始批次、评分摘要或对照方案")
    attempts = project(reg, native["rows"])
    measures = [
        measure
        for arm in reg.protocol.arms
        for measure in metrics(arm, attempts, native["board"][arm])
    ]
    context = report_context(reg.protocol.seed)
    card = {
        "schema": "researchos-scorecard-v1",
        "protocol": reg.protocol.protocol,
        "protocol_sha256": digest_json(reg.protocol.model_dump(mode="json")),
        "suite": reg.suite,
        "registration_sha256": reg.fingerprint(),
        "archive_sha256": archive_sha256,
        "batch_sha256": reg.batch_sha256,
        "analysis_code_sha256": context["code_sha256"],
        "uv_lock_sha256": context["uv_lock"],
        "python": context["python"],
        "inspection": audit,
        "inspection_model_requests": 0,
        "primary": reg.protocol.primary,
        "metrics": [asdict(m) for m in measures],
        "pairing": {
            "difference": "F minus control, percentage points",
            "aggregation": "equal weight per task after averaging repeats",
            "resampling_unit": "paper_group",
            "minimum_groups": MIN_GROUPS,
            "draws": DRAWS,
            "seed": reg.protocol.seed,
            "multiplicity_adjusted": False,
            "comparisons": native["pairs"],
        },
    }
    context.update(
        protocol=reg.protocol.protocol,
        suite=reg.suite,
        live=native,
        metrics=card["metrics"],
        primary=reg.protocol.primary,
        registration_sha256=reg.fingerprint(),
    )
    files = {
        "registration.json": encode(registration_record(reg)),
        "attempts.jsonl": "".join(r.model_dump_json() + "\n" for r in attempts),
        "metrics.csv": metrics_csv(measures),
        "scorecard.json": encode(card),
        "index.html": render_html(context),
    }
    files["checksums.json"] = encode(
        {name: sha256(body.encode()).hexdigest() for name, body in files.items()}
    )
    return files


def collect(args: argparse.Namespace) -> dict[str, str]:
    # Defer even the regression driver import until an archive has been explicitly selected.
    from agent_benchmark import live
    from export_qasper_acceptance import fingerprint

    archive = windows_path(args.archive.resolve())
    before = fingerprint(archive)
    reg = bind_archive(args.registration, args.dataset, archive)
    audit = inspection(reg, archive, args.dataset, args.reviewer, args.review)
    native = live(archive)
    if fingerprint(archive) != before:
        raise ValueError("核对期间批次归档发生变化")
    return bundle(reg, native, audit, before)


def parser() -> argparse.ArgumentParser:
    cli = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    commands = cli.add_subparsers(dest="command", required=True)
    describe_parser = commands.add_parser(
        "describe", help="仅显示协议和理论上限", allow_abbrev=False
    )
    describe_parser.add_argument(
        "--protocol",
        choices=("researchos-research-agent-v1", "researchos-research-agent-v2"),
        default="researchos-research-agent-v1",
    )
    schema = commands.add_parser("schema", help="显示 JSON Schema", allow_abbrev=False)
    schema.add_argument("kind", choices=("protocol", "registration", "attempt"))
    bind = commands.add_parser("register", help="绑定已有的预算预览", allow_abbrev=False)
    bind.add_argument("--suite", choices=("m9-dev", "m9-holdout"), required=True)
    bind.add_argument("--dataset", type=Path, required=True)
    bind.add_argument("--budget", type=Path, required=True)
    bind.add_argument("--output", type=Path, required=True)
    for operation in ("export", "verify"):
        view = commands.add_parser(operation, help="核对已有归档", allow_abbrev=False)
        view.add_argument("--registration", type=Path, required=True)
        view.add_argument("--dataset", type=Path, required=True)
        view.add_argument("--archive", type=Path, required=True)
        view.add_argument("--reviewer")
        view.add_argument("--review", type=Path)
        if operation == "export":
            view.add_argument("--out-dir", type=Path, default=Path("runs/research-agent"))
        else:
            view.add_argument("--bundle", type=Path, required=True)
    return cli


def publish(files: dict[str, str], parent: Path) -> Path:
    # The checksum manifest is the completion marker and must be written last.
    folder = output_directory(parent, "research-agent")
    for name, text in files.items():
        write_text(folder / name, text)
    return folder


def verify(files: dict[str, str], folder: Path) -> None:
    if (
        folder.is_symlink()
        or folder.is_junction()
        or set(files) != {p.name for p in folder.iterdir()}
    ):
        raise ValueError("交付文件清单不符")
    for name, text in files.items():
        path = folder / name
        if path.is_symlink() or not path.is_file() or path.read_bytes() != text.encode():
            raise ValueError("归档复算与交付内容不一致")


def main(argv: Sequence[str] | None = None) -> int:
    args = parser().parse_args(argv)
    try:
        if args.command == "describe":
            print(encode(describe(args.protocol)), end="")
        elif args.command == "schema":
            schemas: dict[str, type[BaseModel]] = {
                "protocol": Protocol,
                "registration": RegistrationFile,
                "attempt": Attempt,
            }
            print(encode(schemas[args.kind].model_json_schema()), end="")
        elif args.command == "register":
            reg = register(args.dataset, args.suite, read_plan(args.budget))
            save_plan(args.output, registration_record(reg))
            print(reg.fingerprint())
        elif args.command == "export":
            print(publish(collect(args), args.out_dir))
        else:
            verify(collect(args), args.bundle)
            print("交付文件与本机核对结果一致")
    except (OSError, ValueError, KeyError, TypeError, RuntimeError):
        # Nested errors can include input data and local paths.
        print(
            f"{args.command} 未完成。请检查文件、实验设计和复核凭据。",
            file=sys.stderr,
        )
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
