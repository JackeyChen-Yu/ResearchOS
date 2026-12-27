"""Bind a completed label check to the exact QASPER plan without exposing review text."""

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from researchos.evaluation.batch import check_plan, digest_json, read_record, save_plan
from researchos.evaluation.dataset import FrozenDataset, file_hash

SCHEMA = "qasper-ready-v1"
FIELDS = (
    "dataset_sha256",
    "batch_sha256",
    "label_dataset_sha256",
    "label_batch_sha256",
    "review_sha256",
)


def requires_review(data: FrozenDataset) -> bool:
    return data.manifest.version.startswith("qasper-v0.3-holdout-") or any(
        t.id.startswith("qasper-holdout-") for t in data.tasks
    )


def receipt(result: dict[str, object]) -> dict[str, Any]:
    if (
        result.get("published_holdout") is not True
        or result.get("ready") is not True
        or result.get("archive_checked") is not False
        or result["confirmed"] != result["questions"]
        or result["issues"]
        or result["pending"]
    ):
        raise ValueError("仅可为已完整确认的独立题集新建事前复核凭据")
    body = {
        "schema": SCHEMA,
        "confirmed": result["confirmed"],
        **{k: result[k] for k in FIELDS},
    }
    return {**body, "receipt_sha256": digest_json(body)}


def check_receipt(data: FrozenDataset, plan: dict[str, Any], doc: dict[str, Any]) -> None:
    manifest = data.manifest.model_dump(mode="json")
    if (
        not requires_review(data)
        or set(doc) != {*FIELDS, "schema", "confirmed", "receipt_sha256"}
        or doc["schema"] != SCHEMA
        or type(doc["confirmed"]) is not int
        or doc["confirmed"] != len(data.tasks)
        or any(
            not isinstance(doc[k], str) or not re.fullmatch("[0-9a-f]{64}", doc[k]) for k in FIELDS
        )
        or doc["receipt_sha256"]
        != digest_json({k: v for k, v in doc.items() if k != "receipt_sha256"})
        or doc["batch_sha256"] != plan["batch_sha256"]
        or doc["dataset_sha256"] != plan["dataset_sha256"]
        or doc["dataset_sha256"] != digest_json(manifest)
        or plan["task_order_sha256"] != digest_json([t.id for t in data.tasks])
        or doc["label_dataset_sha256"]
        != digest_json(
            [
                file_hash(data.root / "manifest.json"),
                manifest,
                file_hash(data.root / "alignment.json"),
            ]
        )
    ):
        raise ValueError("核对题集、标签、题序或预算失败")


def load_receipt(data: FrozenDataset, plan: dict[str, Any], path: Path) -> dict[str, Any]:
    try:
        doc = read_record(path)
        check_receipt(data, plan, doc)
        return doc
    except (OSError, TypeError, ValueError, RecursionError):
        raise ValueError("事前复核凭据无效或与本批次不符，请重新核对复核记录与预算") from None


@dataclass(frozen=True)
class PlannedLaunch:
    path: Path
    retry_after: str | None = None
    labels: Path | None = None

    def check(self, data: FrozenDataset, plan: dict[str, Any]) -> dict[str, Any] | None:
        from researchos.evaluation.launch import check_retry

        check_plan(self.path, plan)
        doc = load_receipt(data, plan, self.labels) if self.labels else None
        if self.retry_after is not None:
            check_retry(self.path, plan["batch_sha256"], self.retry_after)
        return doc

    def record(self, data: FrozenDataset, plan: dict[str, Any], output: Path) -> None:
        from researchos.evaluation.launch import claim_launch

        doc = self.check(data, plan)
        if requires_review(data) and not doc:
            raise ValueError("独立题集须提供 --label-receipt")
        launch = claim_launch(self.path, plan["batch_sha256"], retry_after=self.retry_after)
        save_plan(
            output / "launch.json",
            {
                "launch_id": launch,
                "batch_sha256": plan["batch_sha256"],
                "label_receipt": doc,
                "retry_after": self.retry_after,
            },
        )


def inspect_receipt(
    root: Path,
    data: FrozenDataset,
    plan: dict[str, Any],
    decisions: dict[str, object],
    label_batch: str,
) -> dict[str, object]:
    path = root / "launch.json"
    if not path.exists() and not path.is_symlink():
        return {"label_receipt_status": "missing", "label_review_matches": None}
    if path.is_symlink():
        raise ValueError("启动记录不可为链接")
    row = read_record(path)
    if (
        set(row) != {"launch_id", "batch_sha256", "label_receipt", "retry_after"}
        or (row["retry_after"] is not None and not re.fullmatch("[0-9a-f]{32}", row["retry_after"]))
        or row["retry_after"] == row["launch_id"]
        or not re.fullmatch("[0-9a-f]{32}", row["launch_id"])
        or row["batch_sha256"] != plan["batch_sha256"]
        or not isinstance(row["label_receipt"], dict)
    ):
        raise ValueError("付费启动记录与批次不一致")
    doc = row["label_receipt"]
    check_receipt(data, plan, doc)
    reviewed = decisions.get("review_sha256")
    if doc["label_batch_sha256"] != label_batch or (reviewed and reviewed != doc["review_sha256"]):
        raise ValueError("复核人或复核记录与启动时不一致")
    return {
        "label_receipt_status": "present",
        "label_review_matches": True if reviewed else None,
        "label_receipt_sha256": doc["receipt_sha256"],
    }
