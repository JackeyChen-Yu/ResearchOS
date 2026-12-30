"""Check a saved ranked /api/library/search response against local original PDFs."""

import argparse
import json
import logging
import sys
from collections.abc import Sequence
from hashlib import sha256
from pathlib import Path

from researchos.tools.fulltext import MAX_PDF_BYTES, FullTextError
from researchos.tools.pdf_index import WINDOW, extract_pages


def local_file(path: Path, suffix: str, limit: int) -> bytes:
    # Reject UNC paths and device paths before any filesystem operation.
    if str(path).replace("\\", "/").startswith("//") or path.suffix.lower() != suffix:
        raise ValueError
    target = path.absolute()
    if any(part in ("..", ".") or ":" in part for part in target.parts[1:]):
        raise ValueError
    for item in (*reversed(target.parents), target):
        if item.is_symlink() or item.is_junction():
            raise ValueError
    if not target.is_file() or target.stat().st_size > limit:
        raise ValueError
    with target.open("rb") as stream:
        data = stream.read(limit + 1)
    if not 0 < len(data) <= limit:
        raise ValueError
    return data


def integer(value: object) -> int:
    if type(value) is not int:
        raise ValueError
    return value


def locate(pages: list[str], page: int, start: int, end: int) -> str:
    if (
        not 1 <= page <= len(pages)
        or not 0 <= start < end <= len(pages[page - 1])
        or end - start > WINDOW
    ):
        raise ValueError
    return pages[page - 1][start:end]


def fields(pairs: list[tuple[str, object]]) -> dict[str, object]:
    data = dict(pairs)
    if len(data) != len(pairs):
        raise ValueError
    return data


def check(response: Path, originals: Sequence[Path]) -> dict[str, object]:
    if not 1 <= len(originals) <= 3:
        raise ValueError
    raw = local_file(response, ".json", 1 << 20)
    data = json.loads(raw.decode("utf-8-sig"), object_pairs_hook=fields)
    if not isinstance(data, dict) or not isinstance(data.get("ranking"), dict):
        raise ValueError
    ranking = data["ranking"]
    method = ranking["method"]
    if method not in ("pdf_bm25", "embedding", "rrf", "rerank"):
        raise ValueError
    hits = data["hits"]
    limit = integer(ranking["limit"])
    if not isinstance(hits, list) or not 1 <= len(hits) <= limit <= 10:
        raise ValueError
    if min(integer(ranking["pool"]), limit) != len(hits):
        raise ValueError
    documents = {}
    for path in originals:
        body = local_file(path, ".pdf", MAX_PDF_BYTES)
        digest = sha256(body).hexdigest()
        if digest in documents:
            raise ValueError
        documents[digest] = extract_pages(body)
    if integer(data["total_pages"]) != sum(map(len, documents.values())):
        raise ValueError
    if ranking["coverage"] is not (len(documents) > 1):
        raise ValueError
    locations = []
    seen = set()
    for rank, hit in enumerate(hits, 1):
        if integer(hit["ranks"]["display"]) != rank:
            raise ValueError
        key = hit["sha256"]
        page, start, end = (integer(hit[k]) for k in ("page", "start", "end"))
        text = locate(documents[key], page, start, end)
        span = (key, page, start, end)
        if span in seen or hit["excerpt"] != text:
            raise ValueError
        seen.add(span)
        locations.append(
            {
                "rank": rank,
                "sha256": key,
                "page": page,
                "start": start,
                "end": end,
                "text_sha256": sha256(text.encode("utf8")).hexdigest(),
            }
        )
    return {"response_sha256": sha256(raw).hexdigest(), "method": method, "hits": locations}


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("response", type=Path)
    parser.add_argument("originals", nargs="+", type=Path)
    args = parser.parse_args(argv)
    previous = logging.root.manager.disable
    try:
        logging.disable(logging.CRITICAL)
        result = check(args.response, args.originals)
    except (OSError, FullTextError, ValueError, TypeError, KeyError, RecursionError):
        print("Cannot verify this ranked response and its local PDFs.", file=sys.stderr)
        return 1
    finally:
        logging.disable(previous)
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
