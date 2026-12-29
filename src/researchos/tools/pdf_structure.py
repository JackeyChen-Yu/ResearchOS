"""Run Docling locally and retain its document structure with PDF provenance."""

import json
import os
import subprocess
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Literal

from pydantic import BaseModel, Field

from researchos.tools.fulltext import FullTextError, validate_pdf
from researchos.tools.pdf_index import MAX_PAGES

MAX_STRUCTURE_BYTES = 16 * 1024**2
MAX_MARKDOWN_BYTES = 4 * 1024**2
MAX_TABLE_PASSAGES = 1_000

# The converter's isolated environment also supplies pdfplumber. Use it only
# inside detected table bounds, where it can independently recover text lines.
_NATIVE_TABLE_TEXT = """
import json
from pathlib import Path

import pdfplumber

document = json.loads(Path('paper.json').read_bytes())
results = {}
budget = 400_000
with pdfplumber.open('paper.pdf') as pdf:
    for index, table in enumerate(document['tables'], 1):
        parts = []
        for item in table.get('prov', []):
            number = item['page_no']
            page = pdf.pages[number - 1]
            width, height = page.width, page.height
            size = document['pages'][str(number)]['size']
            if page.rotation or abs(size['width'] - width) > 1 or abs(size['height'] - height) > 1:
                continue
            if page.bbox[:2] != (0, 0):
                continue
            box = item['bbox']
            top, bottom = box['t'], box['b']
            if box['coord_origin'] == 'BOTTOMLEFT':
                top, bottom = height - top, height - bottom
            elif box['coord_origin'] != 'TOPLEFT':
                continue
            left, right = max(0, box['l']), min(width, box['r'])
            top, bottom = max(0, top), min(height, bottom)
            if right <= left or bottom <= top:
                continue
            lines = page.crop((left, top, right, bottom)).extract_text_lines(
                x_tolerance=1, y_tolerance=3, return_chars=False,
            )
            text = '\\n'.join(line['text'] for line in lines).strip()
            if text and len(text) <= budget:
                parts.append({'page_no': number, 'text': text})
                budget -= len(text)
        if parts:
            results[index] = parts
        if budget <= 0:
            break
Path('native-tables.json').write_text(json.dumps(results, ensure_ascii=False), encoding='utf-8')
"""


class Provenance(BaseModel):
    page_no: int = Field(ge=1, le=MAX_PAGES)


class DocumentText(BaseModel):
    self_ref: str
    text: str
    prov: list[Provenance] = Field(default_factory=list)


class Cell(BaseModel):
    text: str
    start_row_offset_idx: int = Field(ge=0)
    end_row_offset_idx: int = Field(gt=0)
    start_col_offset_idx: int = Field(ge=0)
    end_col_offset_idx: int = Field(gt=0)
    column_header: bool = False
    row_header: bool = False


class TableData(BaseModel):
    num_rows: int = Field(ge=0)
    num_cols: int = Field(ge=0)
    table_cells: list[Cell]


class Reference(BaseModel):
    ref: str = Field(alias="$ref")


class Table(BaseModel):
    prov: list[Provenance] = Field(default_factory=list)
    captions: list[Reference] = Field(default_factory=list)
    data: TableData


class TableSummary(BaseModel):
    index: int
    pages: list[int]
    caption: str
    rows: int
    columns: int


class NativeTableText(Provenance):
    text: str


class Document(BaseModel):
    schema_name: Literal["DoclingDocument"]
    pages: dict[int, object]
    texts: list[DocumentText]
    tables: list[Table]


class Structure(BaseModel):
    schema_version: Literal[1] = 1
    pdf_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    ocr: Literal[False] = False
    document: Document
    native_table_text: dict[int, list[NativeTableText]] = Field(default_factory=dict)

    def evidence_passages(
        self, *, check: Callable[[], None] | None = None
    ) -> Iterator[tuple[int, int, str, bool]]:
        """Project bounded table excerpts onto the physical pages they can support."""
        by_ref = {item.self_ref: item.text for item in self.document.texts}
        seen: set[tuple[int, int, str, bool]] = set()
        for index, table in enumerate(self.document.tables, 1):
            if check:
                check()
            pages = {item.page_no for item in table.prov}
            if not pages or not pages <= self.document.pages.keys():
                continue
            caption = " ".join(table_caption(table, by_ref).split())[:280]
            for page, text, native in table_excerpts(
                table, caption, pages, self.native_table_text.get(index, [])
            ):
                entry = page, index, text, native
                if entry in seen:
                    continue
                seen.add(entry)
                yield entry
                if len(seen) >= MAX_TABLE_PASSAGES:
                    return

    def table_summaries(self, query: str) -> list[TableSummary]:
        by_ref = {item.self_ref: item.text for item in self.document.texts}
        tokens = query.casefold().split()
        result: list[TableSummary] = []
        for index, table in enumerate(self.document.tables, 1):
            caption = table_caption(table, by_ref)
            native = self.native_table_text.get(index, ())
            text = " ".join(
                [
                    caption,
                    *(cell.text for cell in table.data.table_cells),
                    *(p.text for p in native),
                ]
            ).casefold()
            if all(token in text for token in tokens):
                result.append(
                    TableSummary(
                        index=index,
                        pages=sorted({prov.page_no for prov in table.prov}),
                        caption=caption,
                        rows=table.data.num_rows,
                        columns=table.data.num_cols,
                    )
                )
        return result


def table_caption(table: Table, texts: dict[str, str]) -> str:
    return " ".join(texts.get(item.ref, "") for item in table.captions).strip()


def _row_chunks(lead: str, rows: list[str], *, opening: str = "") -> Iterator[str]:
    """Split between rows and carry the header into each search passage."""
    parts = [lead]
    size = len(lead)
    for row in rows:
        if len(row) > 3_000:
            continue
        if len(parts) > 1 and size + 1 + len(row) > 1_000:
            yield "\n".join(parts)
            parts = [lead + opening]
            size = len(parts[0])
        parts.append(row)
        size += 1 + len(row)
    if len(parts) > 1:
        yield "\n".join(parts)


def table_excerpts(
    table: Table, caption: str, pages: set[int], native: list[NativeTableText]
) -> Iterator[tuple[int, str, bool]]:
    def heading(kind: str) -> str:
        return f"{kind}\n{caption}" if caption else kind

    for part in native:
        if part.page_no not in pages:
            continue
        lines = [line.strip() for line in part.text.splitlines() if line.strip()]
        opening = "\n表格区域开头：\n" + "\n".join(lines[:2])[:350] if lines else ""
        for text in _row_chunks(
            heading("PDF 表格原生文字行，按原页核对列的对应关系"), lines, opening=opening
        ):
            yield part.page_no, text, True

    data = table.data
    if len(pages) != 1 or not 1 <= data.num_cols <= 64:
        # Docling's combined grid cannot be attributed to one physical page.
        return
    slots: dict[int, dict[int, str]] = {}
    header_rows: set[int] = set()
    for cell in data.table_cells:
        row, col = cell.start_row_offset_idx, cell.start_col_offset_idx
        if not (
            row < cell.end_row_offset_idx <= data.num_rows
            and col < cell.end_col_offset_idx <= data.num_cols
        ):
            continue
        value = " ".join(cell.text.split()).replace("|", "\\|")
        if not value:
            continue
        if cell.end_col_offset_idx - col > 1:
            value += f" [跨列 {col + 1}–{cell.end_col_offset_idx}]"
        if cell.end_row_offset_idx - row > 1:
            value += f" [跨行 {row + 1}–{cell.end_row_offset_idx}]"
        row_cells = slots.setdefault(row, {})
        if col in row_cells and row_cells[col] != value:
            return  # Two different values claimed the same cell. Keep the native excerpt only.
        row_cells[col] = value
        if cell.column_header:
            header_rows.add(row)
    if not slots:
        return
    rows = {
        row: "| " + " | ".join(values.get(col, "") for col in range(data.num_cols)) + " |"
        for row, values in sorted(slots.items())
    }
    first_rows = tuple(rows)[:3]
    headers = tuple(row for row in first_rows if row in header_rows)
    body = [line for row, line in rows.items() if row not in headers]
    heading_rows = "\n".join(rows[row] for row in headers)
    if len(heading_rows) > 1_000:
        return
    lead = heading("PDF 表格版面重建，按原页核对表头及合并单元格")
    if body and heading_rows:
        lead += "\n" + heading_rows
    for text in _row_chunks(lead, body or list(rows.values())):
        yield next(iter(pages)), text, False


@dataclass(frozen=True)
class DoclingParser:
    executable: Path
    models: Path

    @property
    def available(self) -> bool:
        return (
            self.executable.is_file()
            and os.access(self.executable, os.X_OK)
            and self.models.is_dir()
        )

    def native_table_text(self, work: Path, env: dict[str, str]) -> object:
        python = self.executable.absolute().with_name("python.exe" if os.name == "nt" else "python")
        if not python.is_file():
            return {}
        try:
            subprocess.run(
                [str(python), "-I", "-c", _NATIVE_TABLE_TEXT],
                cwd=work,
                env=env,
                check=True,
                timeout=60,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            path = work / "native-tables.json"
            if path.stat().st_size <= MAX_MARKDOWN_BYTES:
                return json.loads(path.read_bytes())
        except (OSError, subprocess.SubprocessError, ValueError, RecursionError):
            pass
        return {}

    def parse(self, pdf: bytes, digest: str) -> tuple[bytes, bytes]:
        if not self.available:
            raise FullTextError("本机尚未配置 Docling 和模型权重")
        from pypdf import PdfReader

        validate_pdf(pdf)
        try:
            reader = PdfReader(BytesIO(pdf))
            if reader.is_encrypted:
                raise FullTextError("PDF 已加密，请先导入解密后的副本")
            count = len(reader.pages)
        except FullTextError:
            raise
        except Exception:
            raise FullTextError("无法读取 PDF 页码，请确认文件完整") from None
        if not 1 <= count <= MAX_PAGES:
            raise FullTextError(f"结构化解析支持 1 至 {MAX_PAGES} 页")

        with TemporaryDirectory(prefix="researchos-docling-") as directory:
            work = Path(directory)
            source = work / "paper.pdf"
            source.write_bytes(pdf)
            command = [
                str(self.executable.absolute()),
                "convert",
                str(source),
                "--from",
                "pdf",
                "--to",
                "json",
                "--to",
                "md",
                "--no-ocr",
                "--no-enable-remote-services",
                "--no-allow-external-plugins",
                "--tables",
                "--table-mode",
                "accurate",
                "--image-export-mode",
                "placeholder",
                "--artifacts-path",
                str(self.models.resolve()),
                "--output",
                directory,
                "--device",
                "cpu",
                "--num-threads",
                "4",
                "--abort-on-error",
            ]
            # Pass only the runtime environment required by the local worker.
            env = {
                key: os.environ[key]
                for key in ("PATH", "SYSTEMROOT", "WINDIR")
                if key in os.environ
            }
            env.update(
                HF_HUB_OFFLINE="1",
                HF_HUB_DISABLE_TELEMETRY="1",
                HF_HOME=directory,
                DO_NOT_TRACK="1",
                TMPDIR=directory,
            )
            try:
                subprocess.run(
                    command,
                    cwd=work,
                    env=env,
                    check=True,
                    timeout=300,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
                json_file, md_file = work / "paper.json", work / "paper.md"
                if (
                    json_file.stat().st_size > MAX_STRUCTURE_BYTES
                    or md_file.stat().st_size > MAX_MARKDOWN_BYTES
                ):
                    raise FullTextError("结构化结果过大，请拆分 PDF 后重试")
                document = json.loads(json_file.read_bytes())
                markdown = md_file.read_bytes()
                markdown.decode("utf-8")
                payload = json.dumps(
                    {
                        "schema_version": 1,
                        "pdf_sha256": digest,
                        "ocr": False,
                        "document": document,
                        "native_table_text": self.native_table_text(work, env),
                    },
                    ensure_ascii=False,
                    separators=(",", ":"),
                ).encode()
                parsed = Structure.model_validate_json(payload)
                if parsed.document.pages.keys() != set(range(1, count + 1)):
                    raise FullTextError("Docling 未解析完整页码，请核对原件后重试")
                if len(payload) > MAX_STRUCTURE_BYTES:
                    raise FullTextError("结构化结果过大，请拆分 PDF 后重试")
            except FullTextError:
                raise
            except subprocess.TimeoutExpired:
                raise FullTextError("本机 PDF 结构化解析超时，请拆分文件后重试") from None
            except (OSError, subprocess.CalledProcessError, ValueError, RecursionError):
                raise FullTextError("Docling 解析失败，请检查本机程序、模型权重和原件") from None
        return payload, markdown
