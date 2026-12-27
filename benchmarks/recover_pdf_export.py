"""Repair a completed PDF comparison's interrupted export. Never resume the graph."""

import argparse
import json
import math
import shutil
import sqlite3
from contextlib import closing
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any, cast
from uuid import UUID

from audit_pdf_launches import audit_launch
from check_pdf_annotations import load_pages
from run_pdf_comparison import Case

from researchos.contracts import Event, Report, Request
from researchos.evaluation.batch import read_record
from researchos.evidence.ledger import Ledger
from researchos.graph.workflow import State
from researchos.persistence.artifacts import artifacts, pdf_receipt
from researchos.persistence.checkpoint import checkpointer
from researchos.persistence.library import page_documents
from researchos.persistence.run import RunStore, exclusive_run
from researchos.service import finish_export, publication_metadata
from researchos.storage import Trace, publish_new_file
from researchos.tools.local import LocalCorpus
from researchos.tools.pdf_index import EXTRACTION_VERSION


def require(ok: bool) -> None:
    if not ok:
        raise ValueError("不能确认图已结束，或预算、论文、终态记录不一致")


def real(path: Path) -> Path:
    require(not path.is_symlink() and path.is_file() and path.stat().st_nlink == 1)
    return path


def copy_database(run: Path, name: str, temp: Path) -> Path:
    # Even a SQLite read-only open can create -wal and -shm sidecars. Work
    # under the exclusive run lock and replay any WAL in an isolated copy.
    source = real(run / name)
    parts = (source, run / (name + "-wal"), run / (name + "-journal"))
    shm = run / (name + "-shm")
    if shm.exists() or shm.is_symlink():
        real(shm)

    def versions() -> dict[str, tuple[int, int, int]]:
        recorded = {}
        for path in parts:
            if path.exists() or path.is_symlink():
                st = real(path).stat()
                recorded[path.name] = (st.st_size, st.st_mtime_ns, st.st_ino)
        return recorded

    before = versions()
    for entry in before:
        shutil.copyfile(run / entry, temp / entry)
    require(versions() == before)
    return temp / name


def corpus_for(
    run: Path, case: Case, paths: list[Path], plan: Path | None, meta: dict[str, object]
) -> tuple[Request, LocalCorpus]:
    path = real(run.parent / "budget.json")
    budget = read_record(path)
    request = Request.model_validate_json(real(run / "request.json").read_bytes())
    require(sha256(path.read_bytes()).hexdigest() == meta.get("pdf_budget_sha256"))
    require(sha256(request.model_dump_json().encode()).hexdigest() == budget.get("request_sha256"))
    require(
        request.mode == "live"
        and request.question == case.question
        and budget["case_sha256"] == case.fingerprint()
        and budget["extraction_version"] == EXTRACTION_VERSION
        and budget["pages_changed_by_redaction"] == 0
        and budget["retrieval"] == request.retrieval
    )
    launch = audit_launch(run.parent, budget, plan)
    if budget["plan_verified"]:
        require(launch["launch_status"] == "verified")
        if plan is not None:
            require(launch["launch_history_matches"] is True)
    else:
        require(
            case.purpose == "regression" and launch["launch_status"] == "unplanned" and plan is None
        )
    pages = load_pages(case, paths)
    corpus = LocalCorpus(
        [
            page
            for ident, paper in zip(request.library_ids or (), case.papers, strict=True)
            for page in page_documents(ident, paper.title, paper.sha256, pages[paper.arxiv])
        ]
    )
    require(corpus.pdf_index_fingerprint() == meta["pdf_index_sha256"])
    return request, corpus


@dataclass(frozen=True)
class Ready:
    files: dict[str, str]
    manifest: dict[str, object]
    events: list[str]
    saved: bool


def recover_state(
    store: RunStore,
    checkpoint: Path,
    meta: dict[str, object],
    request: Request,
    corpus: LocalCorpus,
) -> Ready:
    seal = json.loads(store.get("pdf_terminal_export") or "null")
    require(isinstance(seal, dict))
    require(Request.model_validate_json(store.get("request") or "null") == request)
    require(json.loads(store.get("pdf_budget_sha256") or "null") == meta["pdf_budget_sha256"])
    require(json.loads(store.get("pdf_index_sha256") or "null") == meta["pdf_index_sha256"])
    thread = json.loads(store.get("thread_id") or "null")
    require(isinstance(thread, str) and thread == meta["thread_id"])
    # The receipt is written by drive() only after invoke returned a report.
    # Deserialize the last checkpoint via the same allowlisted SQLite saver.
    with checkpointer(checkpoint) as saver:
        saved = saver.get_tuple({"configurable": {"thread_id": thread}})
        if not saved or saved.pending_writes:
            raise ValueError("没有可验证的完整终态")
        values = saved.checkpoint["channel_values"]
        require(not any(k.startswith("branch:to:") for k in values))
        state = cast(State, values)
    require(state.get("request") == request and isinstance(state.get("report"), Report))
    ledger = Ledger()
    persisted = store.get("ledger")
    if persisted:
        ledger.restore(json.loads(persisted))
    final = publication_metadata(
        meta, state["report"], ledger, corpus, "LibraryAdapter", ("search_local",), True
    )
    events = store.events()
    require(bool(events))
    parsed = [Event.model_validate_json(line) for line in events]
    require(all(e.event_id == i and e.run_id == meta["run_id"] for i, e in enumerate(parsed, 1)))
    done = parsed[-1].event_type == "artifacts_saved"
    require(not any(e.event_type == "artifacts_saved" for e in parsed[:-1]))
    if done:
        require(
            store.db.execute("SELECT dedupe FROM events WHERE id=?", (len(events),)).fetchone()
            == ("exported",)
        )
    seconds = seal["active_seconds"]
    require(type(seconds) in (int, float) and math.isfinite(seconds) and seconds >= 0)
    files = dict(artifacts(store, state, ledger, paper=True, seconds=seconds))
    expected = pdf_receipt(store, files, final, events[:-1] if done else events, seconds)
    require(json.dumps(expected, sort_keys=True) == json.dumps(seal, sort_keys=True))
    return Ready(files, final, events, done)


def preflight(run: Path, ready: Ready) -> list[str]:
    missing = []
    for name, content in ready.files.items():
        path = run / name
        if not path.exists() and not path.is_symlink():
            missing.append(name)
        else:
            require(real(path).read_bytes() == content.encode())
    event_file = run / "events.jsonl"
    if event_file.exists() or event_file.is_symlink():
        old = real(event_file).read_text("utf-8").splitlines()
        require(old == ready.events or (ready.saved and old == ready.events[:-1]))
    return missing


def recover(
    run: Path, case: Case, paths: list[Path], *, plan: Path | None = None, apply: bool = False
) -> dict[str, Any]:
    require(
        not run.is_symlink()
        and not run.is_junction()
        and run.is_dir()
        and str(UUID(run.name)) == run.name
    )
    run = run.resolve(strict=True)
    with exclusive_run(run), TemporaryDirectory(prefix="researchos-rebuild-") as workspace:
        tmp = Path(workspace)
        manifest = real(run / "manifest.json")
        before = manifest.read_bytes()
        meta = read_record(manifest)
        require(
            meta.pop("status") == "running"
            and meta["run_id"] == run.name
            and meta["retrieval"] == "library_pdf"
        )
        request, corpus = corpus_for(run, case, paths, plan, meta)
        db = copy_database(run, "run.sqlite3", tmp)
        checkpoints = copy_database(run, "checkpoints.sqlite3", tmp)
        with closing(RunStore(db)) as store:
            ready = recover_state(store, checkpoints, meta, request, corpus)
        missing = preflight(run, ready)
        if apply:
            # Install only complete staged files. Never replace an existing result.
            with TemporaryDirectory(dir=run, prefix=".recover-") as staging:
                root = Path(staging)
                for name in missing:
                    (root / name).write_bytes(ready.files[name].encode())
                require(manifest.read_bytes() == before and preflight(run, ready) == missing)
                for name in missing:
                    publish_new_file(root / name, run / name)
            require(not preflight(run, ready))
            with closing(RunStore(real(run / "run.sqlite3"))) as journal:
                require(journal.events() == ready.events and manifest.read_bytes() == before)
                trace = Trace(run.name, run / "events.jsonl", journal)
                finish_export(
                    run,
                    {
                        **ready.manifest,
                        "recovered_from_terminal": True,
                        "recovery_model_requests": 0,
                    },
                    trace,
                )
        return {
            "status": "recovered" if apply else "ready",
            "missing": missing,
            "report_status": ready.manifest["status"],
            "saved_event_reused": ready.saved,
            "new_model_requests": 0,
            "graph_invocations": 0,
        }


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--case", type=Path, required=True)
    parser.add_argument("--pdf", type=Path, action="append", required=True)
    parser.add_argument("--run", type=Path, required=True)
    parser.add_argument("--plan", type=Path)
    parser.add_argument(
        "--apply", action="store_true", help="显式补齐缺失文件并完成原归档。默认仅核对。"
    )
    args = parser.parse_args(argv)
    try:
        data = recover(
            args.run,
            Case.model_validate_json(args.case.read_bytes()),
            args.pdf,
            plan=args.plan,
            apply=args.apply,
        )
    except (
        OSError,
        TypeError,
        ValueError,
        KeyError,
        IndexError,
        AttributeError,
        RuntimeError,
        sqlite3.Error,
    ):
        parser.error(
            "无法安全补导出。请核对原件、运行目录、预算、检查点和现有文件。没有发起模型请求。"
        )
    print(json.dumps(data, allow_nan=False))


if __name__ == "__main__":
    main()
