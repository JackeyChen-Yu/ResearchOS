import sqlite3
from collections.abc import Iterator
from contextlib import closing, contextmanager
from pathlib import Path
from threading import Event, Thread

from langgraph.checkpoint.serde.jsonplus import JsonPlusSerializer
from langgraph.checkpoint.sqlite import SqliteSaver

from researchos.persistence.run import RunStore
from researchos.persistence.sqlite_paths import sqlite_path


@contextmanager
def checkpointer(path: Path) -> Iterator[SqliteSaver]:
    allowed = [
        ("researchos.contracts", name)
        for name in (
            "Request",
            "SearchArgs",
            "Task",
            "Plan",
            "PaperSearchArgs",
            "PaperAction",
            "Paper",
            "ToolCall",
            "TaskResult",
            "Source",
            "Snapshot",
            "Locator",
            "Evidence",
            "Gap",
            "Review",
            "StudyAction",
            "Claim",
            "Section",
            "Reference",
            "ReportDraft",
            "Report",
        )
    ]
    allowed.extend(
        [
            ("researchos.graph.researcher", "Job"),
            ("researchos.graph.researcher", "Outcome"),
            ("researchos.providers.papers", "PaperTask"),
            ("researchos.providers.papers", "SemanticReview"),
            ("researchos.providers.papers", "StudySemanticReview"),
            ("researchos.providers.papers", "Verdict"),
            ("researchos.tools.local", "Fixture"),
            ("researchos.tools.local", "PDFPage"),
            ("researchos.tools.local", "Hit"),
            ("researchos.tools.papers", "PaperResult"),
        ]
    )
    serializer = JsonPlusSerializer(allowed_msgpack_modules=allowed)
    with closing(sqlite3.connect(sqlite_path(path), timeout=10, check_same_thread=False)) as conn:
        conn.execute("PRAGMA synchronous=FULL")
        yield SqliteSaver(conn, serde=serializer)


@contextmanager
def heartbeat(store: RunStore, started: float) -> Iterator[None]:
    done = Event()

    def tick() -> None:
        while not done.wait(0.25):
            store.heartbeat(started)

    thread = Thread(target=tick, name="researchos-active-budget", daemon=True)
    thread.start()
    try:
        yield
    finally:
        done.set()
        thread.join()
        store.heartbeat(started)
