"""Local PDF conversion and table browsing for a selected library attachment."""

import os
from threading import Lock
from typing import Annotated, Literal

from fastapi import APIRouter, HTTPException, Query, Response

from researchos.config import Settings
from researchos.contracts import LibraryID
from researchos.persistence.library import Library, LibraryConflict
from researchos.tools.pdf_structure import DoclingParser, Structure

PDFDigest = Annotated[str, Query(alias="sha256", pattern=r"^[a-f0-9]{64}$")]


def structure_routes(store: Library, settings: Settings) -> APIRouter:
    root = settings.researchos_data_dir
    binary = "Scripts/docling.exe" if os.name == "nt" else "bin/docling"
    parser = DoclingParser(
        settings.docling_executable or root / "tools" / "docling" / binary,
        settings.docling_model_dir or root / "models" / "docling",
    )
    router = APIRouter(prefix="/{paper_id}/structure")
    converting = Lock()

    def verified(content: bytes, digest: str) -> Structure:
        parsed = Structure.model_validate_json(content)
        if parsed.pdf_sha256 != digest:
            raise LibraryConflict("结构化结果与原 PDF 版本不一致")
        return parsed

    def summary(content: bytes, digest: str, query: str = "") -> dict[str, object]:
        parsed = verified(content, digest)
        doc = parsed.document
        text_pages = {prov.page_no for item in doc.texts if item.text.strip() for prov in item.prov}
        text_pages.update(
            prov.page_no
            for table in doc.tables
            if any(cell.text.strip() for cell in table.data.table_cells)
            for prov in table.prov
        )
        return {
            "pages": len(doc.pages),
            "pages_without_text": sorted(doc.pages.keys() - text_pages),
            "table_count": len(doc.tables),
            "tables": parsed.table_summaries(query),
        }

    @router.get("")
    def status(
        paper_id: LibraryID, digest: PDFDigest, query: Annotated[str, Query(max_length=100)] = ""
    ) -> dict[str, object]:
        artifact = store.structure(paper_id, digest)
        return {
            "available": parser.available,
            "result": summary(artifact[0], digest, query) if artifact else None,
        }

    @router.post("")
    def parse(paper_id: LibraryID, digest: PDFDigest) -> dict[str, object]:
        if not converting.acquire(blocking=False):
            raise HTTPException(409, "本机已有一份 PDF 正在结构化解析，请稍后重试")
        try:
            content = store.parse_structure(paper_id, digest, parser)
        finally:
            converting.release()
        return {"available": parser.available, "result": summary(content, digest)}

    def artifact_for(paper_id: str, digest: str) -> tuple[bytes, bytes]:
        artifact = store.structure(paper_id, digest)
        if artifact is None:
            raise HTTPException(404, "请先运行结构化解析")
        return artifact

    @router.get("/table/{index}")
    def table(paper_id: LibraryID, digest: PDFDigest, index: int) -> dict[str, object]:
        content, _ = artifact_for(paper_id, digest)
        parsed = verified(content, digest)
        tables = parsed.document.tables
        if not 1 <= index <= len(tables):
            raise HTTPException(404, "未找到这张表格")
        return {
            "data": tables[index - 1].data,
            "native_text": parsed.native_table_text.get(index, []),
        }

    @router.get("/export")
    def export(paper_id: LibraryID, digest: PDFDigest, format: Literal["json", "md"]) -> Response:
        content, markdown = artifact_for(paper_id, digest)
        verified(content, digest)
        return Response(
            content if format == "json" else markdown,
            media_type="application/json" if format == "json" else "text/markdown",
            headers={
                "Content-Disposition": f'attachment; filename="ResearchOS-{digest[:12]}.{format}"',
                "Cache-Control": "no-store",
                "Content-Security-Policy": "default-src 'none'; sandbox",
                "X-Content-Type-Options": "nosniff",
            },
        )

    return router
