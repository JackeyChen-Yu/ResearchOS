"""Explicit, checksum-verified installation. No model downloads during retrieval."""

import argparse
from pathlib import Path
from tempfile import NamedTemporaryFile

import httpx

from researchos.tools import embedding, reranker
from researchos.tools.embedding import verify_file


def install(root: Path, *, cross_encoder: bool = False) -> None:
    model = reranker if cross_encoder else embedding
    root.mkdir(parents=True, exist_ok=True)
    for name, expected in model.FILES.items():
        dest = root / name
        if dest.exists():
            verify_file(dest, expected)
            print(f"{name} 已通过校验")
            continue
        source = f"onnx/{name}" if name.endswith(".onnx") else name
        url = f"https://huggingface.co/{model.MODEL}/resolve/{model.REVISION}/{source}"
        temporary = NamedTemporaryFile(dir=root, delete=False)
        path = Path(temporary.name)
        try:
            with temporary, httpx.stream("GET", url, follow_redirects=True, timeout=180) as reply:
                reply.raise_for_status()
                for chunk in reply.iter_bytes(1024 * 1024):
                    temporary.write(chunk)
            verify_file(path, expected)
            path.replace(dest)
            print(f"{name} 已安装并通过校验")
        finally:
            path.unlink(missing_ok=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="安装固定版本的本机检索模型")
    parser.add_argument("--reranker", action="store_true", help="安装重排模型，默认安装 E5")
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    folder = "mmarco-minilm" if args.reranker else "multilingual-e5-small"
    install(args.output or Path(".researchos/models") / folder, cross_encoder=args.reranker)
