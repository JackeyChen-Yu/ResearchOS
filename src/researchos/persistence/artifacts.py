"""Render persisted research outputs without running a graph or calling a provider."""

from __future__ import annotations

import json
from collections.abc import Iterable, Iterator
from hashlib import sha256
from typing import TYPE_CHECKING

from pydantic import BaseModel

from researchos.contracts import UNCONFIRMED_BEFORE_WRITING
from researchos.evidence.report import markdown
from researchos.retrieval import capture

if TYPE_CHECKING:
    from researchos.evidence.ledger import Ledger
    from researchos.graph.workflow import State
    from researchos.persistence.run import RunStore


def body(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, indent=2) + "\n"


def lines(rows: Iterable[BaseModel]) -> str:
    return "".join(row.model_dump_json() + "\n" for row in rows)


def artifacts(
    store: RunStore, state: State, ledger: Ledger, *, paper: bool, seconds: float
) -> Iterator[tuple[str, str]]:
    report = state["report"]
    usage = store.usage()
    approval = json.loads(store.get("approval_decision") or "null")
    earlier_wait = store.get("study_approval_wait")
    usage.update(
        {
            "rounds": len(state["plans"]),
            "supplement_plans": sum(p.gap_id is not None for p in state["plans"]),
            "active_seconds": seconds,
            "approval_wait_seconds": (float(earlier_wait) if earlier_wait else 0)
            + (approval["wait_seconds"] if approval else 0),
        }
    )
    yield "plan_versions.json", body([p.model_dump(mode="json") for p in state["plans"]])
    yield (
        "task_results.json",
        body({k: v.model_dump(mode="json") for k, v in state["results"].items()}),
    )
    yield "usage.json", body(usage)
    if paper:
        retrieval = capture(
            store,
            state["plans"],
            state["results"],
            ()
            if state.get("writer_error") or report.stop_reason in UNCONFIRMED_BEFORE_WRITING
            else tuple(ref.evidence.evidence_id for ref in report.references),
        )
        yield "retrieval.json", body(retrieval.model_dump(mode="json"))
    yield "sources.jsonl", lines(ledger.sources.values())
    yield "snapshots.jsonl", lines(ledger.snapshots.values())
    yield "evidence.jsonl", lines(ledger.evidence.values())
    yield "reviews.jsonl", lines(state["reviews"])
    yield "semantic_reviews.jsonl", lines(state.get("semantic_reviews", ()))
    yield "report.json", body(report.model_dump(mode="json"))
    yield (
        "report.md",
        markdown(
            report,
            int(usage["local_tool_calls"] or 0),
            int(usage["external_tool_calls"] or 0),
            int(usage["model_calls"] or 0),
        ),
    )


def pdf_receipt(
    store: RunStore,
    files: dict[str, str],
    meta: dict[str, object],
    events: list[str],
    seconds: float,
) -> dict[str, object]:
    """Only hashes and execution metadata enter the additional SQLite state row."""
    operations = store.db.execute("SELECT * FROM operations ORDER BY key")
    journal = sha256()
    for row in operations:
        journal.update(body(row).encode())
    return {
        "schema": 1,
        "active_seconds": seconds,
        "request_sha256": sha256((store.get("request") or "").encode()).hexdigest(),
        "events_sha256": sha256("\n".join(events).encode()).hexdigest(),
        "operations_sha256": journal.hexdigest(),
        "files": {k: sha256(v.encode()).hexdigest() for k, v in files.items()},
        "metadata_sha256": sha256(json.dumps(meta, sort_keys=True).encode()).hexdigest(),
    }
