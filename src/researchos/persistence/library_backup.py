"""Portable saved library records, never a copy of the raw SQLite file."""

import json
import re
import sqlite3
import stat
import struct
from contextlib import closing
from dataclasses import dataclass
from hashlib import sha256
from typing import IO
from zipfile import ZIP_STORED, BadZipFile, ZipFile

from pydantic import HttpUrl

from researchos.persistence.library import (
    MAX_METADATA_BYTES,
    METADATA_SQL,
    Library,
    LibraryConflict,
    LibraryPaper,
)
from researchos.tools.fulltext import MAX_PDF_BYTES, FullTextError, validate_pdf
from researchos.tools.papers import arxiv_parts

FORMAT = "researchos-library-v1"
MAX_ARCHIVE = 2 * 1024**3
MAX_CATALOG = MAX_METADATA_BYTES
MAX_RECORDS = 20_000
MAX_CONFLICT_PREVIEW = 50
type Plan = dict[str, int | str | list[dict[str, str]]]
_END = struct.Struct("<4s4H2IH")
_BAD = "论文库备份格式或校验值不正确，请使用原始备份。"
_LOCAL_BAD = "本机论文库记录与文件不匹配，请检查原件。"


class BackupError(ValueError):
    pass


@dataclass(frozen=True)
class Catalog:
    papers: list[LibraryPaper]
    raw: bytes
    digest: str

    def summary(self) -> dict[str, int | str]:
        return {
            "papers": len(self.papers),
            "pdfs": sum(p.has_pdf for p in self.papers),
            "pdf_bytes": sum(p.pdf_bytes for p in self.papers),
            "revision": self.digest,
        }


def _keys(paper: LibraryPaper) -> list[tuple[str, str]]:
    values = {
        "id": paper.id,
        "doi": paper.doi,
        "arxiv": arxiv_parts(paper.arxiv_id)[0],
        "url": paper.canonical_url,
        "pdf": paper.pdf_sha256,
    }
    return [(field, value) for field, value in values.items() if value is not None]


def _catalog(papers: list[LibraryPaper], *, allow_missing: bool = False) -> Catalog:
    if len(papers) > MAX_RECORDS:
        raise BackupError("单个备份最多包含 20,000 条记录。")
    seen: set[tuple[str, str]] = set()
    for paper in papers:
        if not re.fullmatch("[a-f0-9]{32}", paper.id) or not 0 <= paper.pdf_bytes <= MAX_PDF_BYTES:
            raise BackupError(_BAD)
        if paper.pdf_sha256 is None:
            # A missing local attachment still occupies its paper ID and bibliographic
            # identifiers. It has no verified digest to match against an incoming file.
            if paper.has_pdf and not allow_missing:
                raise BackupError(_BAD)
        elif not paper.has_pdf or not re.fullmatch("[a-f0-9]{64}", paper.pdf_sha256):
            raise BackupError(_BAD)
        if paper.canonical_url:
            try:
                url = HttpUrl(paper.canonical_url)
            except ValueError:
                raise BackupError(_BAD) from None
            if url.username or url.password:
                raise BackupError(_BAD)
        keys = _keys(paper)
        if seen.intersection(keys):
            raise BackupError(_BAD)
        seen.update(keys)
    raw = json.dumps(
        {
            "format": FORMAT,
            "papers": [
                p.model_dump(mode="json", exclude_computed_fields=True)
                for p in sorted(papers, key=lambda p: p.id)
            ],
        },
        ensure_ascii=False,
        separators=(",", ":"),
        sort_keys=True,
    ).encode()
    if len(raw) > MAX_CATALOG:
        raise BackupError("书目信息和笔记超过单个备份的 32 MiB 上限。")
    return Catalog(papers, raw, sha256(raw).hexdigest())


def _current(db: sqlite3.Connection, *, restoring: bool = False) -> Catalog:
    rows = db.execute(
        f"""SELECT CASE WHEN typeof(papers.id)='text' THEN CAST(papers.id AS BLOB) END,
                  CASE WHEN typeof(metadata)='text' THEN {METADATA_SQL} END,
                  CASE WHEN typeof(digest)='text' THEN CAST(digest AS BLOB) END,
                  CASE WHEN pdfs.id IS NULL THEN NULL
                       WHEN typeof(data)='blob' THEN length(data) ELSE -1 END
           FROM papers LEFT JOIN pdfs USING(id) ORDER BY papers.id LIMIT ?""",
        (MAX_CATALOG, MAX_RECORDS + 1),
    )
    papers = []
    size = 0
    # On early validation errors a traceback can retain an unfinished SELECT,
    # keeping a read lock alive even after sqlite3.Connection.close().
    with closing(rows):
        for ident, raw, digest, length in rows:
            if raw is None or (length is None) != (digest is None):
                raise BackupError(_LOCAL_BAD)
            size += len(raw)
            if size > MAX_CATALOG:
                raise BackupError("书目信息和笔记超过单个备份的 32 MiB 上限。")
            try:
                item = LibraryPaper.model_validate_json(raw)
                digest = digest.decode("ascii") if digest is not None else None
            except ValueError:
                raise BackupError(_LOCAL_BAD) from None
            # A damaged local attachment must not prevent recovery of unrelated records.
            # The restore plan inspects the actual bytes of every colliding PDF below.
            if item.id.encode() != ident or (not restoring and (length or 0) != item.pdf_bytes):
                raise BackupError(_LOCAL_BAD)
            papers.append(item.model_copy(update={"pdf_sha256": digest}))
    return _catalog(papers, allow_missing=restoring)


def _check_size(catalog: Catalog) -> None:
    pdfs = [p for p in catalog.papers if p.has_pdf]
    # Plain ZIP_STORED, 30-byte local and 46-byte central headers per member.
    sizes = 22 + len(catalog.raw) + 64 + sum(p.pdf_bytes for p in pdfs)
    names = ["library.json", "library.sha256", *(_name(p) for p in pdfs)]
    if sizes + sum(76 + 2 * len(n) for n in names) > MAX_ARCHIVE:
        raise BackupError("论文库超过单个备份的 2 GiB 上限。")


def backup_summary(store: Library) -> dict[str, int | str]:
    if not store.path.exists():
        return _catalog([]).summary()
    with store._db() as db:
        catalog = _current(db)
    _check_size(catalog)
    return catalog.summary()


def _name(item: LibraryPaper) -> str:
    return f"pdf/{item.id}.pdf"


def _validate(data: bytes, paper: LibraryPaper) -> None:
    if len(data) != paper.pdf_bytes or sha256(data).hexdigest() != paper.pdf_sha256:
        raise BackupError("PDF 与清单不匹配，请检查原始文件。")
    validate_pdf(data)


def _stored_pdf(db: sqlite3.Connection, paper: LibraryPaper) -> bytes:
    row = db.execute(
        """SELECT data FROM pdfs WHERE id=? AND typeof(data)='blob' AND length(data)=?""",
        (paper.id, paper.pdf_bytes),
    ).fetchone()
    if row is None or not isinstance(row[0], bytes):
        raise BackupError(_LOCAL_BAD)
    _validate(row[0], paper)
    return row[0]


def write_backup(store: Library, stream: IO[bytes], revision: str) -> None:
    """Read metadata and each attachment in the same database snapshot."""
    with store._db() as db:
        db.execute("BEGIN")
        catalog = _current(db)
        if not catalog.papers or revision != catalog.digest:
            raise LibraryConflict("论文库已变化，请重新打开备份预览。")
        _check_size(catalog)
        with ZipFile(stream, "w", compression=ZIP_STORED) as archive:
            archive.writestr("library.json", catalog.raw)
            archive.writestr("library.sha256", catalog.digest)
            for item in catalog.papers:
                if item.has_pdf:
                    archive.writestr(_name(item), _stored_pdf(db, item))
    stream.seek(0)


def _directory(stream: IO[bytes]) -> int:
    # Bound central-directory memory before ZipFile builds its in-memory list.
    size = stream.seek(0, 2)
    if not _END.size <= size <= MAX_ARCHIVE:
        raise BackupError(_BAD)
    stream.seek(-_END.size, 2)
    tag, disk, first, entries, count, length, offset, comment = _END.unpack(stream.read(_END.size))
    if (
        tag != b"PK\x05\x06"
        or disk
        or first
        or comment
        or entries != count
        or not 2 <= count <= MAX_RECORDS + 2
        or length > 100 * count
        or offset + length + _END.size != size
    ):
        raise BackupError(_BAD)
    return int(count)


def _read(archive: ZipFile, count: int) -> Catalog:
    members = archive.infolist()
    names = {m.filename for m in members}
    if len(members) != count or len(names) != count:
        raise BackupError(_BAD)
    for info in members:
        if (
            info.filename != info.orig_filename
            or info.flag_bits
            or info.compress_type != ZIP_STORED
            or info.compress_size != info.file_size
            or stat.S_IFMT(info.external_attr >> 16) not in (0, stat.S_IFREG)
        ):
            raise BackupError(_BAD)
    if (
        archive.getinfo("library.json").file_size > MAX_CATALOG
        or archive.getinfo("library.sha256").file_size != 64
    ):
        raise BackupError(_BAD)
    raw = archive.read("library.json")
    if archive.read("library.sha256") != sha256(raw).hexdigest().encode():
        raise BackupError(_BAD)
    data = json.loads(raw)
    if (
        not isinstance(data, dict)
        or data.get("format") != FORMAT
        or not isinstance(data.get("papers"), list)
        or not 1 <= len(data["papers"]) <= MAX_RECORDS
    ):
        raise BackupError(_BAD)
    catalog = _catalog([LibraryPaper.model_validate(p) for p in data["papers"]])
    if raw != catalog.raw:
        raise BackupError(_BAD)
    expected = {"library.json", "library.sha256"}
    for item in catalog.papers:
        if item.has_pdf:
            name = _name(item)
            expected.add(name)
            if archive.getinfo(name).file_size != item.pdf_bytes:
                raise BackupError(_BAD)
            _validate(archive.read(name), item)
    if expected != names:
        raise BackupError(_BAD)
    return catalog


def _plan(
    source: Catalog, db: sqlite3.Connection | None, *, conflict_titles: bool = False
) -> tuple[list[LibraryPaper], Plan]:
    target = _current(db, restoring=True) if db is not None else _catalog([])
    existing = {p.id: p for p in target.papers}
    incoming = {key for paper in source.papers for key in _keys(paper)}
    occupied: set[tuple[str, str]] = set()
    damaged_keys: set[tuple[str, str]] = set()
    damaged_ids: set[str] = set()
    for item in target.papers:
        keys = _keys(item)
        occupied.update(keys)
        if db is not None and item.has_pdf and not incoming.isdisjoint(keys):
            try:
                _stored_pdf(db, item)
            except (BackupError, FullTextError):
                damaged_ids.add(item.id)
                damaged_keys.update(keys)
    new: list[LibraryPaper] = []
    details: list[dict[str, str]] = []
    identical = damaged = 0
    for record in source.papers:
        keys = _keys(record)
        # A backup row may match multiple local papers. Never expose their
        # IDs, notes or metadata. The optional title comes from the upload.
        matches = [field for field, value in keys if (field, value) in occupied]
        if not matches:
            new.append(record)
        elif existing.get(record.id) == record and record.id not in damaged_ids:
            identical += 1
        else:
            broken = not damaged_keys.isdisjoint(keys)
            damaged += int(broken)
            if conflict_titles and len(details) < MAX_CONFLICT_PREVIEW:
                details.append(
                    {
                        "title": record.title[:180],
                        "reason": "damaged" if broken else matches[0],
                    }
                )
    if new:
        try:
            _check_size(
                _catalog(target.papers + new, allow_missing=True) if target.papers else source
            )
        except BackupError as exc:
            raise BackupError(f"恢复后的论文库将超出备份上限。{exc}") from None
    approval = sha256(f"{FORMAT}:{source.digest}:{target.digest}".encode())
    for ident in sorted(damaged_ids):
        approval.update(ident.encode())
    return new, {
        **source.summary(),
        "new": len(new),
        "identical": identical,
        "conflicts": len(source.papers) - len(new) - identical,
        "damaged": damaged,
        "approval": approval.hexdigest(),
        **({"conflict_titles": details} if conflict_titles else {}),
    }


def restore_backup(
    store: Library,
    stream: IO[bytes],
    approval: str | None = None,
    *,
    conflict_titles: bool = False,
) -> Plan:
    """Preview without writes, or add only previously absent records in a single transaction."""
    try:
        count = _directory(stream)
        with ZipFile(stream) as archive:
            source = _read(archive, count)
            if approval is None and not store.path.exists():
                return _plan(source, None, conflict_titles=conflict_titles)[1]
            with store._db(write=approval is not None) as db:
                if approval is None:
                    db.execute("BEGIN")
                new, plan = _plan(source, db, conflict_titles=conflict_titles and approval is None)
                if approval is None:
                    return plan
                if plan["approval"] != approval:
                    raise LibraryConflict("备份内容或当前论文库已变化，请重新预览。")
                for item in new:
                    db.execute(
                        "INSERT INTO papers (id,doi,arxiv,url,updated_at,metadata) "
                        "VALUES (?,?,?,?,?,?)",
                        (
                            item.id,
                            item.doi,
                            arxiv_parts(item.arxiv_id)[0],
                            item.canonical_url,
                            item.updated_at.isoformat(),
                            item.model_dump_json(
                                exclude_computed_fields=True, exclude={"pdf_sha256"}
                            ),
                        ),
                    )
                    if item.has_pdf:
                        data = archive.read(_name(item))
                        _validate(data, item)
                        db.execute(
                            "INSERT INTO pdfs VALUES (?,?,?)", (item.id, item.pdf_sha256, data)
                        )
                        del data
                return plan
    except (BackupError, LibraryConflict):
        raise
    except (BadZipFile, ValueError, KeyError, RecursionError, OverflowError, NotImplementedError):
        raise BackupError(_BAD) from None
