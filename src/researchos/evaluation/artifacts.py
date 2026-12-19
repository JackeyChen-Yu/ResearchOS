import csv
from collections.abc import Iterable
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

VERSION = "phase4-v1"


@dataclass(frozen=True)
class Metric:
    strategy: str
    name: str
    value: float | int | None
    numerator: int | None = None
    denominator: int | None = None
    samples: int | None = None
    layer: str = "rule"


def fraction(numerator: int, denominator: int) -> float | None:
    return numerator / denominator if denominator else None


def output_directory(root: Path, suite: str) -> Path:
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    folder = root.absolute() / f"{suite}-{stamp}-{uuid4().hex[:8]}"
    folder.mkdir(parents=True, mode=0o700)
    return folder


def write_metrics(path: Path, metrics: Iterable[Metric]) -> None:
    fields = ["strategy", "name", "layer", "value", "numerator", "denominator", "samples"]
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fields)
        writer.writeheader()
        for row in metrics:
            writer.writerow({k: v if v is not None else "N/A" for k, v in asdict(row).items()})
