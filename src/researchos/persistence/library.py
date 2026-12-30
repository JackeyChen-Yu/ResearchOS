"""Personal paper library. One transaction covers both the record and its optional PDF."""

import json
import sqlite3
from collections.abc import Callable, Iterator
from contextlib import closing, contextmanager
from datetime import UTC, datetime
from hashlib import sha256
from pathlib import Path
from typing import Annotated, Literal
from uuid import uuid4

from pydantic import Field, HttpUrl, ValidationError, computed_field, field_validator

from researchos.contracts import Contract
from researchos.persistence.sqlite_paths import sqlite_path
from researchos.tools.fulltext import MAX_PDF_BYTES, FullTextError
from researchos.tools.local import Fixture, LocalCorpus, PDFPage
from researchos.tools.papers import arxiv_parts, normalize_doi, valid_arxiv_version
from researchos.tools.pdf_index import EXTRACTION_VERSION, MAX_PAGES, MAX_TEXT, extract_pages
from researchos.tools.pdf_structure import (
    MAX_MARKDOWN_BYTES,
    MAX_STRUCTURE_BYTES,
    DoclingParser,
    Structure,
)

type ReadingStatus = Literal["unread", "reading", "read"]
ARXIV_DOI = "10.48550/arxiv."
type Tag = Annotated[str, Field(min_length=1, max_length=40)]
type Author = Annotated[str, Field(min_length=1, max_length=200)]

# A single paper must fit within the portable catalog limit. Newer SQLite versions
# can check its UTF-8 byte count without loading the entire text into memory.
MAX_METADATA_BYTES = 32 * 1024**2
_METADATA_SIZE = (
    "octet_length(metadata)"
    if sqlite3.sqlite_version_info >= (3, 43, 0)
    else "length(CAST(metadata AS BLOB))"
)
METADATA_SQL = f"CASE WHEN {_METADATA_SIZE} <= ? THEN CAST(metadata AS BLOB) END"


def _page_checksum(paper_id: str, digest: str, payload: bytes) -> bytes:
    checksum = sha256(f"{paper_id}:{digest}:{EXTRACTION_VERSION}:".encode())
    checksum.update(payload)
    return checksum.digest()


def _cached_pages(
    paper_id: str, digest: str, payload: bytes | None, checksum: bytes | None
) -> list[str] | None:
    if payload is None or checksum is None or checksum != _page_checksum(paper_id, digest, payload):
        return None
    try:
        pages = json.loads(payload)
    except (ValueError, RecursionError):
        return None
    if (
        not isinstance(pages, list)
        or len(pages) > MAX_PAGES
        or not any(pages)
        or any(
            not isinstance(p, str) or len(p) > 50_000 or "\x00" in p or p.strip() != p
            for p in pages
        )
        or sum(map(len, pages)) > MAX_TEXT
    ):
        return None
    return pages


def page_documents(
    key: str, title: str, digest: str, pages: list[str], url: str | None = None
) -> Iterator[Fixture]:
    """Keep physical page numbers, including when a preceding page is empty."""
    for number, text in enumerate(pages, 1):
        if text:
            yield Fixture(
                id=f"pdf-{key}-{number}",
                title=title,
                canonical_url=HttpUrl(url) if url else None,
                source_type="paper",
                tags=(),
                text=text,
                pdf=PDFPage(paper_id=key, sha256=digest, page=number, total=len(pages)),
            )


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

    @property
    def arxiv_version(self) -> str | None:
        base, version = arxiv_parts(self.arxiv_id)
        linked, suffix = arxiv_parts(self.canonical_url)
        return version or (suffix if base and base == linked else None)

    def at_version(self, value: str) -> "LibraryPaper":
        """Pin an identified download without replacing edited titles or unrelated links."""
        base, version = arxiv_parts(value)
        previous, _ = arxiv_parts(self.arxiv_id)
        linked, _ = arxiv_parts(self.canonical_url)
        if (
            not base
            or not version
            or not valid_arxiv_version(version)
            or any(v and v != base for v in (previous, linked))
        ):
            raise LibraryConflict("下载的 arXiv 版本与论文条目标识不一致，请核对原件")
        identifier = base + version.lower()
        changes = {"arxiv_id": identifier}
        doi = normalize_doi(self.doi)
        if doi and doi.startswith(ARXIV_DOI):
            alias, suffix = arxiv_parts(doi.removeprefix(ARXIV_DOI))
            if alias != base:
                raise LibraryConflict("版本化 DOI 与下载的论文编号不一致")
            if suffix:
                changes["doi"] = ARXIV_DOI + identifier
        if linked == base or not self.canonical_url:
            changes["canonical_url"] = f"https://arxiv.org/abs/{identifier}"
        if self.title == f"arXiv {self.arxiv_id}":
            changes["title"] = f"arXiv {identifier}"
        return self.model_copy(update=changes)

    @computed_field  # type: ignore[prop-decorator]
    @property
    def revision(self) -> str:
        """Content revision for editors. A scroll in another reader is not a text edit."""
        payload = self.model_dump_json(exclude_computed_fields=True, exclude={"updated_at", "page"})
        return sha256(payload.encode()).hexdigest()

    def check_revision(self, expected: str | None) -> None:
        if expected is not None and self.revision != expected:
            raise LibraryConflict("这篇论文已在其他窗口更新，请核对最新版本")


class PaperMissing(LookupError):
    pass


class LibraryConflict(ValueError):
    pass


def _metadata(raw: bytes | None, paper_id: str) -> LibraryPaper:
    if raw is None:
        raise LibraryConflict("单条论文信息超过 32 MiB，请检查本机论文库")
    try:
        item = LibraryPaper.model_validate_json(raw)
    except ValidationError:
        raise LibraryConflict("论文信息损坏，请检查本机论文库") from None
    # The UUID default is only for new papers. An unchecked id here could
    # redirect an editor's next upsert to an entirely different library row.
    if "id" not in item.model_fields_set or item.id != paper_id:
        raise LibraryConflict("论文信息与本机记录的标识不一致，请检查论文库")
    # Earlier downloads could retain the placeholder link of another revision.
    # Fix the view without migrating archives or writing to the library on reads.
    base, version = arxiv_parts(item.arxiv_id)
    linked, suffix = arxiv_parts(item.canonical_url)
    if base and version and linked == base and suffix and suffix != version:
        if item.title == f"arXiv {base}{suffix}":
            item = item.model_copy(update={"title": f"arXiv {base}{version}"})
        return item.at_version(base + version)
    return item


class Library:
    def __init__(self, root: Path, *, on_pdf_repair: Callable[[], None] | None = None):
        self.path = sqlite_path(root / "library.sqlite3")
        self._on_pdf_repair = on_pdf_repair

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
                -- Older clients insert four values into pdf_text without a column list.
                CREATE TABLE IF NOT EXISTS pdf_text_checks(
                    id TEXT PRIMARY KEY REFERENCES pdf_text(id) ON DELETE CASCADE,
                    checksum BLOB NOT NULL
                );
                CREATE TABLE IF NOT EXISTS pdf_structure(
                    id TEXT PRIMARY KEY REFERENCES pdfs(id) ON DELETE CASCADE,
                    digest TEXT NOT NULL, json BLOB NOT NULL, markdown BLOB NOT NULL
                );
                CREATE TRIGGER IF NOT EXISTS invalidate_pdf_structure_update
                AFTER UPDATE OF data, digest ON pdfs
                WHEN OLD.data IS NOT NEW.data OR OLD.digest IS NOT NEW.digest
                BEGIN
                    DELETE FROM pdf_structure WHERE id=OLD.id;
                END;
                CREATE TRIGGER IF NOT EXISTS invalidate_pdf_structure_insert
                AFTER INSERT ON pdfs
                BEGIN
                    DELETE FROM pdf_structure WHERE id=NEW.id;
                END;
                CREATE TRIGGER IF NOT EXISTS invalidate_pdf_structure_delete
                AFTER DELETE ON pdfs
                BEGIN
                    DELETE FROM pdf_structure WHERE id=OLD.id;
                END;
                -- Also invalidate on direct SQL writes, including INSERT OR REPLACE
                -- from a connection without foreign keys enabled.
                CREATE TRIGGER IF NOT EXISTS invalidate_pdf_update
                AFTER UPDATE OF data, digest ON pdfs
                WHEN OLD.data IS NOT NEW.data OR OLD.digest IS NOT NEW.digest
                BEGIN
                    DELETE FROM pdf_text_checks WHERE id=OLD.id;
                    DELETE FROM pdf_text WHERE id=OLD.id;
                END;
                CREATE TRIGGER IF NOT EXISTS invalidate_pdf_insert
                AFTER INSERT ON pdfs
                BEGIN
                    DELETE FROM pdf_text_checks WHERE id=NEW.id;
                    DELETE FROM pdf_text WHERE id=NEW.id;
                END;
                CREATE TRIGGER IF NOT EXISTS invalidate_pdf_delete
                AFTER DELETE ON pdfs
                BEGIN
                    DELETE FROM pdf_text_checks WHERE id=OLD.id;
                    DELETE FROM pdf_text WHERE id=OLD.id;
                END;
                -- A metadata-only restore can reclaim a previously deleted paper ID
                -- without ever inserting a PDF. Do not inherit an orphaned index.
                CREATE TRIGGER IF NOT EXISTS invalidate_paper_insert
                AFTER INSERT ON papers WHEN NOT EXISTS (SELECT 1 FROM pdfs WHERE id=NEW.id)
                BEGIN
                    DELETE FROM pdf_text_checks WHERE id=NEW.id;
                    DELETE FROM pdf_text WHERE id=NEW.id;
                END;
            """)
            if write:
                db.execute("BEGIN IMMEDIATE")
            yield db

    @staticmethod
    def _read(db: sqlite3.Connection, paper_id: str) -> LibraryPaper:
        row = db.execute(
            f"SELECT {METADATA_SQL}, digest FROM papers LEFT JOIN pdfs USING(id) WHERE id=?",
            (MAX_METADATA_BYTES, paper_id),
        ).fetchone()
        if row is None:
            raise PaperMissing("未找到这篇论文")
        return _metadata(row[0], paper_id).model_copy(update={"pdf_sha256": row[1]})

    @staticmethod
    def _save(db: sqlite3.Connection, paper: LibraryPaper) -> LibraryPaper:
        paper = paper.model_copy(update={"updated_at": datetime.now(UTC)})
        metadata = paper.model_dump_json(exclude_computed_fields=True, exclude={"pdf_sha256"})
        if len(metadata.encode()) > MAX_METADATA_BYTES:
            raise LibraryConflict("单条论文信息超过 32 MiB，请缩减内容")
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
                metadata,
            ),
        )
        return paper

    def papers(self) -> list[LibraryPaper]:
        if not self.path.exists():
            return []
        sql = (
            f"SELECT {METADATA_SQL}, digest, papers.id FROM papers LEFT JOIN pdfs USING(id) "
            "ORDER BY updated_at DESC"
        )
        with self._db() as db, closing(db.execute(sql, (MAX_METADATA_BYTES,))) as rows:
            return [
                _metadata(raw, key).model_copy(update={"pdf_sha256": digest})
                for raw, digest, key in rows
            ]

    def get(self, paper_id: str) -> LibraryPaper:
        with self._db() as db:
            return self._read(db, paper_id)

    def find(self, *, doi: str | None = None, arxiv_id: str | None = None) -> LibraryPaper | None:
        if not self.path.exists():
            return None
        with self._db() as db:
            rows = db.execute(
                "SELECT id FROM papers WHERE doi=? OR arxiv=?", (doi, arxiv_parts(arxiv_id)[0])
            ).fetchall()
            if len(rows) > 1:
                raise LibraryConflict("编号分别对应库中的不同论文，请先核对已有条目")
            return self._read(db, rows[0][0]) if rows else None

    def add(self, paper: LibraryPaper, *, from_report: bool = False) -> LibraryPaper:
        base, version = arxiv_parts(paper.arxiv_id)
        linked, suffix = arxiv_parts(paper.canonical_url)
        if (version and not valid_arxiv_version(version)) or (
            suffix and not valid_arxiv_version(suffix)
        ):
            raise LibraryConflict("请核对 arXiv 版本号")
        if base and linked and (base != linked or (suffix and version and version != suffix)):
            raise LibraryConflict("arXiv 编号与原文链接不一致，请核对后重试")
        with self._db(write=True) as db:
            rows = db.execute(
                "SELECT id FROM papers WHERE doi=? OR arxiv=? OR url=?",
                (paper.doi, arxiv_parts(paper.arxiv_id)[0], paper.canonical_url),
            ).fetchall()
            if len(rows) > 1:
                raise LibraryConflict("编号分别对应库中的不同论文，请先核对已有条目")
            if rows:
                previous = self._read(db, rows[0][0])
                original = previous
                previous_base, _ = arxiv_parts(previous.arxiv_id)
                if base and previous_base and base != previous_base:
                    raise LibraryConflict("编号与已有条目不一致，请核对后重试")
                old_doi, new_doi = normalize_doi(previous.doi), normalize_doi(paper.doi)
                if (
                    old_doi
                    and new_doi
                    and old_doi != new_doi
                    and not old_doi.startswith(ARXIV_DOI)
                    and not new_doi.startswith(ARXIV_DOI)
                ):
                    raise LibraryConflict("同一 arXiv 编号对应不同 DOI，请核对后重试")
                pinned = paper.arxiv_version
                if pinned and previous.arxiv_version != pinned:
                    if previous.has_pdf or previous.arxiv_version:
                        raise LibraryConflict(
                            "论文库已有不同版本或版本未确认的条目，请先在论文库核对原件"
                        )
                    if base:
                        previous = previous.at_version(base + pinned)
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
                if not changes and previous is original:
                    return previous
                paper = previous.model_copy(update=changes)
            return self._save(db, paper)

    def edit(
        self,
        paper_id: str,
        changes: PaperEdit,
        *,
        revision: str | None = None,
        pdf_sha256: str | None = None,
    ) -> LibraryPaper:
        with self._db(write=True) as db:
            paper = self._read(db, paper_id)
            paper.check_revision(revision)
            if pdf_sha256 is not None and pdf_sha256 != paper.pdf_sha256:
                raise LibraryConflict("PDF 已移除或更换，无法保存旧文件的阅读进度")
            return self._save(db, paper.model_copy(update=changes.model_dump(exclude_unset=True)))

    def put_pdf(
        self,
        data: bytes,
        *,
        paper_id: str | None = None,
        title: str = "",
        revision: str | None = None,
        arxiv_version: str | None = None,
    ) -> LibraryPaper:
        digest = sha256(data).hexdigest()
        with self._db(write=True) as db:
            target = self._read(db, paper_id) if paper_id else None
            if target is not None:
                target.check_revision(revision)
            existing = db.execute("SELECT id FROM pdfs WHERE digest=?", (digest,)).fetchone()
            if existing:
                if paper_id and paper_id != existing[0]:
                    raise LibraryConflict("此 PDF 已关联到另一篇论文，请核对后重试")
                saved = self._read(db, existing[0])
                if (
                    arxiv_version
                    and saved.at_version(arxiv_version).arxiv_version != saved.arxiv_version
                ):
                    raise LibraryConflict("相同 PDF 已关联其他版本，请核对原件标识")
                # A matching original can restore a damaged blob. Healthy duplicates leave
                # both the user's metadata and derived caches intact.
                repaired = db.execute(
                    "UPDATE pdfs SET data=?1 WHERE id=?2 AND digest=?3 AND data IS NOT ?1",
                    (data, saved.id, digest),
                ).rowcount
            else:
                paper = target or LibraryPaper(title=title)
                if paper.has_pdf:
                    raise LibraryConflict("已有 PDF，请先移除旧文件再关联")
                if arxiv_version:
                    paper = paper.at_version(arxiv_version)
                saved = self._save(
                    db,
                    paper.model_copy(
                        update={
                            "pdf_bytes": len(data),
                            "pdf_sha256": digest,
                            "page": 1,
                        }
                    ),
                )
                db.execute("INSERT INTO pdfs VALUES (?,?,?)", (saved.id, digest, data))
                return saved
        if repaired and self._on_pdf_repair:
            self._on_pdf_repair()
        return saved

    def check_pdf_versions(self, versions: dict[str, str]) -> None:
        """Recheck a preview without loading blobs unless its page cache disappeared."""
        if not 1 <= len(versions) <= 3:
            raise LibraryConflict("请选择 1 至 3 篇不同论文")
        slots = ",".join("?" for _ in versions)
        with self._db() as db:
            rows = db.execute(
                f"""SELECT pdfs.id, pdfs.digest, pdf_text.id FROM pdfs
                    LEFT JOIN pdf_text USING(id) WHERE pdfs.id IN ({slots})""",
                tuple(versions),
            ).fetchall()
        current = {key: digest for key, digest, _ in rows}
        if current.keys() != versions.keys():
            raise PaperMissing("查找期间 PDF 已移除，请重新选择论文")
        if current != versions:
            raise LibraryConflict("查找期间 PDF 已更换，请确认后重新查找")
        for key, digest, cached in rows:
            if cached is None:
                self.pdf(key, digest)

    def pdf(self, paper_id: str, expected_digest: str | None = None) -> tuple[str, bytes]:
        with self._db() as db:
            row = db.execute(
                f"""SELECT {METADATA_SQL},
                          CASE WHEN typeof(data)='blob' AND length(data)<=? THEN data END, digest
                   FROM papers JOIN pdfs USING(id) WHERE id=?""",
                (MAX_METADATA_BYTES, MAX_PDF_BYTES, paper_id),
            ).fetchone()
            if row is None:
                raise PaperMissing("未找到 PDF，请先下载或导入")
            if (
                row[1] is None
                or (expected_digest is not None and row[2] != expected_digest)
                or sha256(row[1]).hexdigest() != row[2]
            ):
                raise LibraryConflict("PDF 已更换或损坏，无法使用原始版本")
            return _metadata(row[0], paper_id).title, bytes(row[1])

    def structure(self, paper_id: str, digest: str) -> tuple[bytes, bytes] | None:
        with self._db() as db:
            row = db.execute(
                """SELECT pdfs.digest, pdf_structure.json, pdf_structure.markdown
                   FROM pdfs LEFT JOIN pdf_structure ON pdf_structure.id=pdfs.id
                     AND pdf_structure.digest=pdfs.digest
                     AND typeof(json)='blob' AND length(json)<=?
                     AND typeof(markdown)='blob' AND length(markdown)<=?
                   WHERE pdfs.id=?""",
                (MAX_STRUCTURE_BYTES, MAX_MARKDOWN_BYTES, paper_id),
            ).fetchone()
        if row is None:
            raise PaperMissing("未找到 PDF，请先下载或导入")
        if row[0] != digest:
            raise LibraryConflict("PDF 已更换，请重新打开并确认原文")
        return (row[1], row[2]) if row[1] is not None else None

    def parse_structure(self, paper_id: str, digest: str, parser: DoclingParser) -> bytes:
        _, source = self.pdf(paper_id, digest)
        cached = self.structure(paper_id, digest)
        if cached is not None:
            return cached[0]
        document, markdown = parser.parse(source, digest)
        # Conversion runs outside the write transaction. The saved file must still match.
        with self._db(write=True) as db:
            if not db.execute(
                """INSERT OR REPLACE INTO pdf_structure
                   SELECT id,digest,?,? FROM pdfs WHERE id=? AND digest=? AND data IS ?""",
                (document, markdown, paper_id, digest, source),
            ).rowcount:
                raise LibraryConflict("结构化解析期间 PDF 已更换，请重新选择")
        return document

    def _pages(
        self,
        paper_id: str,
        *,
        preview: bool = False,
        check: Callable[[], None] | None = None,
    ) -> tuple[LibraryPaper, str, list[str]]:
        if check:
            check()
        with self._db() as db:
            row = db.execute(
                f"""SELECT {METADATA_SQL}, pdfs.digest, CAST(pages AS BLOB), checksum
                   FROM papers JOIN pdfs USING(id)
                   LEFT JOIN pdf_text ON pdf_text.id=pdfs.id AND pdf_text.digest=pdfs.digest
                    AND pdf_text.version=? AND typeof(pages)='text'
                    AND length(CAST(pages AS BLOB))<=?
                   LEFT JOIN pdf_text_checks ON pdf_text_checks.id=pdf_text.id
                    AND typeof(checksum)='blob' AND length(checksum)=32
                   WHERE papers.id=?""",
                # At most six UTF-8 bytes per JSON-escaped character plus delimiters.
                (MAX_METADATA_BYTES, EXTRACTION_VERSION, 6 * MAX_TEXT + 4 * MAX_PAGES, paper_id),
            ).fetchone()
        if row is None:
            raise PaperMissing("所选论文缺少 PDF，请刷新论文库后重试")
        paper = _metadata(row[0], paper_id)
        digest = str(row[1])
        cached = _cached_pages(paper_id, digest, row[2], row[3])
        if check:
            check()
        if cached is not None:
            if not preview:
                # SQL triggers cannot observe out-of-band damage or incremental blob writes.
                # Research and checkpoint recovery always verify the actual source bytes.
                self.pdf(paper_id, digest)
            return paper, digest, cached
        # Extract outside the transaction. Never save an index under a replacement file.
        _, blob = self.pdf(paper_id, digest)
        try:
            pages = extract_pages(blob, check=check)
        except FullTextError as exc:
            raise FullTextError(f"《{paper.title}》{exc}") from None
        payload = json.dumps(pages, ensure_ascii=False)
        checksum = _page_checksum(paper_id, digest, payload.encode())
        if check:
            check()
        with self._db(write=True) as db:
            if check:
                check()
            if not db.execute(
                """INSERT OR REPLACE INTO pdf_text
                   SELECT id,digest,?,? FROM pdfs WHERE id=? AND digest=? AND data IS ?""",
                (EXTRACTION_VERSION, payload, paper_id, digest, blob),
            ).rowcount:
                raise LibraryConflict("建立索引时 PDF 已更换，请重新选择")
            db.execute("INSERT OR REPLACE INTO pdf_text_checks VALUES (?,?)", (paper_id, checksum))
            # A cancellation during the write rolls back the pages and their checksum together.
            if check:
                check()
        return paper, digest, pages

    def corpus(
        self,
        paper_ids: tuple[str, ...],
        *,
        preview: bool = False,
        check: Callable[[], None] | None = None,
        table_papers: tuple[str, ...] = (),
    ) -> LocalCorpus:
        if not 1 <= len(paper_ids) <= 3 or len(set(paper_ids)) != len(paper_ids):
            raise LibraryConflict("请选择 1 至 3 篇不同论文")
        documents: list[Fixture] = []
        for key in paper_ids:
            paper, digest, pages = self._pages(key, preview=preview, check=check)
            documents.extend(page_documents(key, paper.title, digest, pages, paper.canonical_url))
            if key in table_papers and (artifact := self.structure(key, digest)) is not None:
                try:
                    parsed = Structure.model_validate_json(artifact[0])
                except ValidationError:
                    continue  # A damaged optional extraction must not hide readable PDF text.
                if parsed.pdf_sha256 != digest or parsed.document.pages.keys() != set(
                    range(1, len(pages) + 1)
                ):
                    continue
                url = HttpUrl(paper.canonical_url) if paper.canonical_url else None
                for part, (page, table, text, native) in enumerate(
                    parsed.evidence_passages(check=check), 1
                ):
                    documents.append(
                        Fixture(
                            id=f"table-{key}-{part}",
                            title=paper.title,
                            canonical_url=url,
                            source_type="paper",
                            tags=(),
                            text=text,
                            pdf=PDFPage(
                                paper_id=key,
                                sha256=digest,
                                page=page,
                                total=len(pages),
                                table_index=table,
                                native_table_text=native,
                            ),
                        )
                    )
        corpus = LocalCorpus(documents, check=check)
        indexed = {key for key, _ in corpus.pdf_index.indexed_pages} if corpus.pdf_index else set()
        for number, key in enumerate(paper_ids, 1):
            if key not in indexed:
                raise FullTextError(
                    f"第 {number} 篇 PDF 没有可检索的文字。"
                    "仍可在论文库阅读，请先进行 OCR 或更换原件"
                )
        return corpus

    @staticmethod
    def _remove_attachment(db: sqlite3.Connection, paper_id: str) -> None:
        if not db.execute("DELETE FROM pdfs WHERE id=?", (paper_id,)).rowcount:
            # Older databases may already lack the parent row. Neither cascading
            # foreign keys nor a DELETE trigger will fire in that case.
            db.execute("DELETE FROM pdf_text_checks WHERE id=?", (paper_id,))
            db.execute("DELETE FROM pdf_text WHERE id=?", (paper_id,))
            db.execute("DELETE FROM pdf_structure WHERE id=?", (paper_id,))

    def remove_pdf(self, paper_id: str, *, revision: str | None = None) -> LibraryPaper:
        with self._db(write=True) as db:
            paper = self._read(db, paper_id)
            paper.check_revision(revision)
            self._remove_attachment(db, paper_id)
            return self._save(
                db, paper.model_copy(update={"pdf_bytes": 0, "pdf_sha256": None, "page": 1})
            )

    def delete(self, paper_id: str, *, revision: str | None = None) -> None:
        with self._db(write=True) as db:
            if revision is not None:
                self._read(db, paper_id).check_revision(revision)
            self._remove_attachment(db, paper_id)
            if not db.execute("DELETE FROM papers WHERE id=?", (paper_id,)).rowcount:
                raise PaperMissing("未找到这篇论文")
