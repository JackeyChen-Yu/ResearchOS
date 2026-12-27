"""Check real search work and stable PDF locations across changes of retrieval method."""

import argparse
import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter

from fastapi.testclient import TestClient

from researchos.api.app import create_app
from researchos.config import Settings
from researchos.persistence.library import Library

ROOT = Path(__file__).resolve().parent


def profile_preview(paths: list[Path], models: Path) -> list[dict]:
    case = json.loads((ROOT / "feedback.json").read_bytes())
    with TemporaryDirectory() as temp:
        root = Path(temp)
        config = Settings(
            _env_file=None,
            researchos_data_dir=root,
            embedding_model_dir=models / "multilingual-e5-small",
            reranker_model_dir=models / "mmarco-minilm",
        )
        library = Library(root)
        versions, names = {}, {}
        for src, path in zip(case["papers"], paths, strict=True):
            raw = path.read_bytes()
            if hashlib.sha256(raw).hexdigest() != src["sha256"]:
                raise ValueError("PDF 版本或顺序与记录不一致")
            item = library.put_pdf(raw, title=src["title"])
            versions[item.id] = src["sha256"]
            names[item.id] = src["arxiv"]
        recorded = json.loads((ROOT / "preview.json").read_bytes())["runs"]["after"]
        out = []
        with TestClient(create_app(config, root / "runs"), base_url="http://127.0.0.1") as api:
            for row in recorded:
                start = perf_counter()
                result = (
                    api.post(
                        "/api/library/search",
                        json={
                            "query": case["question"],
                            "paper_ids": list(versions),
                            "pdf_versions": versions,
                            "retrieval": row["mode"],
                            "limit": 5,
                        },
                    )
                    .raise_for_status()
                    .json()
                )
                elapsed = round((perf_counter() - start) * 1000, 3)
                observed = {
                    "mode": row["mode"],
                    "spans": [
                        [names[h["paper_id"]], h["page"], h["start"], h["end"]]
                        for h in result["hits"]
                    ],
                    "encoded": result["encoding"]["passages"],
                    "queries": result["encoding"]["queries"],
                }
                if any(row[k] != v for k, v in observed.items()):
                    raise ValueError("位置、顺序或实际编码次数发生变化，请检查运行版本")
                out.append({"api_ms": elapsed, **observed})
        return out


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("pdf", nargs=2, type=Path)
    parser.add_argument("--models", type=Path, default=Path(".researchos/models"))
    args = parser.parse_args()
    print(json.dumps(profile_preview(args.pdf, args.models), indent=2))
