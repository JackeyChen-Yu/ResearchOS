"""Personal paper library. One transaction covers both the record and its optional PDF."""

import json
import sqlite3
from collections.abc import Iterator
from contextlib import closing, contextmanager
from datetime import UTC, datetime
from hashlib import sha256
from pathlib import Path
from typing import Annotated, Literal
from uuid import uuid4

from pydantic import Field, HttpUrl, computed_field, field_validator

from researchos.contracts import Contract
from researchos.tools.fulltext import FullTextError
from researchos.tools.local import Fixture, LocalCorpus, PDFPage
from researchos.tools.papers import arxiv_parts
from researchos.tools.pdf_index import EXTRACTION_VERSION, extract_pages

type ReadingStatus = Literal["unread", "reading", "read"]
type Tag = Annotated[str, Field(min_length=1, max_length=40)]
type Author = Annotated[str, Field(min_length=1, max_length=200)]


class PaperEdit(Contract):
    title: str = Field(default="未命名论文", min_length=1, max_length=500)
    authors: tuple[Author, ...] = Field(default=(), max_length=100)
    tags: tuple[Tag, ...] = Field(default=(), max_length=20)
    notes: str = Field(default="", max_length=20_000)
    status: ReadingStatus = "unread"
    page: int = Field(default=1, ge=1, le=1_000_000, strict=True)

    @field_validator("tags")
    @classmethod
    def unique_tags(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        return tuple(dict.fromkeys(value))


class LibraryPaper(PaperEdit):
    id: str = Field(default_factory=lambda: uuid4().hex)
    doi: str | None = None
    arxiv_id: str | None = None
    canonical_url: str | None = None
    published_at: datetime | None = None
    abstract: str = ""
    added_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    updated_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    pdf_bytes: int = 0
    pdf_sha256: str | None = None

    @computed_field  # type: ignore[prop-decorator]
    @property
    def has_pdf(self) -> bool:
        return self.pdf_bytes > 0


class PaperMissing(LookupError):
    pass


class LibraryConflict(ValueError):
    pass


class Library:
    def __init__(self, root: Path):
        self.path = root / "library.sqlite3"

    @contextmanager
    def _db(self, *, write: bool = False) -> Iterator[sqlite3.Connection]:
        self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        if self.path.is_symlink():
            raise OSError("论文库不能使用符号链接")
        with closing(sqlite3.connect(self.path, timeout=10)) as db, db:
            self.path.chmod(0o600)
            db.execute("PRAGMA foreign_keys = ON")
            db.execute("PRAGMA secure_delete = ON")
            db.executescript("""
                CREATE TABLE IF NOT EXISTS papers(
                    id TEXT PRIMARY KEY, doi TEXT UNIQUE, arxiv TEXT UNIQUE,
                    url TEXT UNIQUE, updated_at TEXT NOT NULL, metadata TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS pdfs(
                    id TEXT PRIMARY KEY REFERENCES papers(id) ON DELETE CASCADE,
                    digest TEXT NOT NULL UNIQUE, data BLOB NOT NULL
                );
                CREATE TABLE IF NOT EXISTS pdf_text(
                    id TEXT PRIMARY KEY REFERENCES pdfs(id) ON DELETE CASCADE,
                    digest TEXT NOT NULL, version INTEGER NOT NULL, pages TEXT NOT NULL
                );
            """)
            if write:
                db.execute("BEGIN IMMEDIATE")
            yield db

    @staticmethod
    def _read(db: sqlite3.Connection, paper_id: str) -> LibraryPaper:
        row = db.execute(
            "SELECT metadata, digest FROM papers LEFT JOIN pdfs USING(id) WHERE id=?", (paper_id,)
        ).fetchone()
        if row is None:
            raise PaperMissing("未找到这篇论文")
        return LibraryPaper.model_validate_json(row[0]).model_copy(update={"pdf_sha256": row[1]})

    @staticmethod
    def _save(db: sqlite3.Connection, paper: LibraryPaper) -> LibraryPaper:
        paper = paper.model_copy(update={"updated_at": datetime.now(UTC)})
        db.execute(
            """INSERT INTO papers VALUES (?,?,?,?,?,?)
               ON CONFLICT(id) DO UPDATE SET doi=excluded.doi, arxiv=excluded.arxiv,
               url=excluded.url, updated_at=excluded.updated_at, metadata=excluded.metadata""",
            (
                paper.id,
                paper.doi,
                arxiv_parts(paper.arxiv_id)[0],
                paper.canonical_url,
                paper.updated_at.isoformat(),
                paper.model_dump_json(exclude={"has_pdf", "pdf_sha256"}),
            ),
        )
        return paper

    def papers(self) -> list[LibraryPaper]:
        if not self.path.exists():
            return []
        with self._db() as db:
            return [
                LibraryPaper.model_validate_json(raw).model_copy(update={"pdf_sha256": digest})
                for raw, digest in db.execute(
                    "SELECT metadata, digest FROM papers LEFT JOIN pdfs USING(id) "
                    "ORDER BY updated_at DESC"
                )
            ]

    def get(self, paper_id: str) -> LibraryPaper:
        with self._db() as db:
            return self._read(db, paper_id)

    def add(self, paper: LibraryPaper, *, from_report: bool = False) -> LibraryPaper:
        with self._db(write=True) as db:
            rows = db.execute(
                "SELECT id FROM papers WHERE doi=? OR arxiv=? OR url=?",
                (paper.doi, arxiv_parts(paper.arxiv_id)[0], paper.canonical_url),
            ).fetchall()
            if len(rows) > 1:
                raise LibraryConflict("编号分别对应库中的不同论文，请先核对已有条目")
            if rows:
                previous = self._read(db, rows[0][0])
                # Fill in identifiers/abstract from a later report without discarding user edits.
                changes = {
                    name: getattr(paper, name)
                    for name in ("doi", "arxiv_id", "published_at", "abstract", "authors")
                    if not getattr(previous, name) and getattr(paper, name)
                }
                if from_report and previous.title in (
                    previous.doi,
                    f"arXiv {previous.arxiv_id}",
                    (previous.canonical_url or "").removeprefix("https://openalex.org/"),
                ):
                    changes["title"] = paper.title
                if not changes:
                    return previous
                paper = previous.model_copy(update=changes)
            return self._save(db, paper)

    def edit(self, paper_id: str, changes: PaperEdit) -> LibraryPaper:
        with self._db(write=True) as db:
            paper = self._read(db, paper_id)
            return self._save(db, paper.model_copy(update=changes.model_dump(exclude_unset=True)))

    def put_pdf(self, data: bytes, *, paper_id: str | None = None, title: str = "") -> LibraryPaper:
        digest = sha256(data).hexdigest()
        with self._db(write=True) as db:
            existing = db.execute("SELECT id FROM pdfs WHERE digest=?", (digest,)).fetchone()
            if existing:
                if paper_id and paper_id != existing[0]:
                    raise LibraryConflict("此 PDF 已关联到另一篇论文，请核对后重试")
                return self._read(db, existing[0])
            paper = self._read(db, paper_id) if paper_id else LibraryPaper(title=title)
            if paper.has_pdf:
                raise LibraryConflict("已有 PDF，请先移除旧文件再关联")
            saved = self._save(
                db,
                paper.model_copy(update={"pdf_bytes": len(data), "pdf_sha256": digest, "page": 1}),
            )
            db.execute("INSERT INTO pdfs VALUES (?,?,?)", (saved.id, digest, data))
            return saved

    def pdf(self, paper_id: str, expected_digest: str | None = None) -> tuple[str, bytes]:
        with self._db() as db:
            row = db.execute(
                "SELECT metadata, data, digest FROM papers JOIN pdfs USING(id) WHERE id=?",
                (paper_id,),
            ).fetchone()
            if row is None:
                raise PaperMissing("未找到 PDF，请先下载或导入")
            if expected_digest and (
                row[2] != expected_digest or sha256(row[1]).hexdigest() != expected_digest
            ):
                raise LibraryConflict("PDF 已更换，无法跳转到原始版本")
            return LibraryPaper.model_validate_json(row[0]).title, bytes(row[1])

    def _pages(self, paper_id: str) -> tuple[LibraryPaper, str, list[str]]:
        with self._db() as db:
            row = db.execute(
                """SELECT metadata, pdfs.digest, pages FROM papers JOIN pdfs USING(id)
                   LEFT JOIN pdf_text ON pdf_text.id=pdfs.id AND pdf_text.digest=pdfs.digest
                    AND pdf_text.version=? WHERE papers.id=?""",
                (EXTRACTION_VERSION, paper_id),
            ).fetchone()
        if row is None:
            raise PaperMissing("所选论文缺少 PDF，请刷新论文库后重试")
        paper = LibraryPaper.model_validate_json(row[0])
        digest = str(row[1])
        if row[2] is not None:
            return paper, digest, json.loads(row[2])
        # Extract outside the transaction. Never save an index under a replacement file.
        _, blob = self.pdf(paper_id, digest)
        try:
            pages = extract_pages(blob)
        except FullTextError as exc:
            raise FullTextError(f"《{paper.title}》{exc}") from None
        with self._db(write=True) as db:
            if not db.execute(
                """INSERT OR REPLACE INTO pdf_text
                   SELECT id,digest,?,? FROM pdfs WHERE id=? AND digest=?""",
                (EXTRACTION_VERSION, json.dumps(pages, ensure_ascii=False), paper_id, digest),
            ).rowcount:
                raise LibraryConflict("建立索引时 PDF 已更换，请重新选择")
        return paper, digest, pages

    def corpus(self, paper_ids: tuple[str, ...]) -> LocalCorpus:
        if not 1 <= len(paper_ids) <= 3 or len(set(paper_ids)) != len(paper_ids):
            raise LibraryConflict("请选择 1 至 3 篇不同论文")
        documents = []
        for key in paper_ids:
            paper, digest, pages = self._pages(key)
            for number, text in enumerate(pages, 1):
                if text:
                    documents.append(
                        Fixture(
                            id=f"pdf-{key}-{number}",
                            title=paper.title,
                            canonical_url=HttpUrl(paper.canonical_url)
                            if paper.canonical_url
                            else None,
                            source_type="paper",
                            tags=(),
                            text=text,
                            pdf=PDFPage(paper_id=key, sha256=digest, page=number, total=len(pages)),
                        )
                    )
        return LocalCorpus(documents)

    def remove_pdf(self, paper_id: str) -> LibraryPaper:
        with self._db(write=True) as db:
            paper = self._read(db, paper_id)
            db.execute("DELETE FROM pdfs WHERE id=?", (paper_id,))
            return self._save(
                db, paper.model_copy(update={"pdf_bytes": 0, "pdf_sha256": None, "page": 1})
            )

    def delete(self, paper_id: str) -> None:
        with self._db(write=True) as db:
            if not db.execute("DELETE FROM papers WHERE id=?", (paper_id,)).rowcount:
                raise PaperMissing("未找到这篇论文")
