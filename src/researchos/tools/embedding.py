"""Local E5 inference only. Downloads are explicit and separate from research."""

import hashlib
from collections.abc import Sequence
from functools import lru_cache
from importlib import import_module
from importlib.util import find_spec
from pathlib import Path
from threading import Lock
from typing import Protocol

MODEL = "Xenova/multilingual-e5-small"
REVISION = "761b726dd34fb83930e26aab4e9ac3899aa1fa78"
FILES = {
    "tokenizer.json": "0b44a9d7b51c3c62626640cda0e2c2f70fdacdc25bbbd68038369d14ebdf4c39",
    "model_quantized.onnx": "f80102d3f2a1229f387d3c81909990d8945513e347b0eab049f7de3c6f98c193",
}
MODEL_ID = f"{MODEL}@{REVISION}/int8-mean-512"
BATCH = 8
_load_lock = Lock()


class EmbeddingError(ValueError):
    """Safe for a local API caller. Never echo text, tokens or file paths."""


class Encoder(Protocol):
    def encode(self, texts: Sequence[str], *, query: bool) -> list[tuple[float, ...]]: ...


def runtime_available() -> bool:
    return all(find_spec(module) is not None for module in ("numpy", "onnxruntime", "tokenizers"))


def available(root: Path | None) -> bool:
    return (
        root is not None and all((root / name).is_file() for name in FILES) and runtime_available()
    )


def verify_file(path: Path, expected: str) -> None:
    with path.open("rb") as stream:
        if hashlib.file_digest(stream, "sha256").hexdigest() != expected:
            raise EmbeddingError("本机检索模型文件校验失败，请重新安装")


class LocalE5:
    """E5 query/passage prefixes and attention-masked mean pooling."""

    def __init__(self, root: Path):
        for name, expected in FILES.items():
            verify_file(root / name, expected)
        # Keep the baseline free of optional native dependencies.
        ort = import_module("onnxruntime")
        options = ort.SessionOptions()
        options.intra_op_num_threads = 4
        options.log_severity_level = 3
        self.session = ort.InferenceSession(
            str(root / "model_quantized.onnx"), options, providers=["CPUExecutionProvider"]
        )
        self.inputs = {item.name for item in self.session.get_inputs()}
        self.tokenizer = import_module("tokenizers").Tokenizer.from_file(
            str(root / "tokenizer.json")
        )
        self.tokenizer.enable_truncation(max_length=512)
        self.tokenizer.enable_padding(pad_id=self.tokenizer.token_to_id("<pad>"), pad_token="<pad>")

    def encode(self, texts: Sequence[str], *, query: bool) -> list[tuple[float, ...]]:
        np = import_module("numpy")
        prefix = "query: " if query else "passage: "
        rows: list[tuple[float, ...]] = []
        try:
            for start in range(0, len(texts), BATCH):
                batch = texts[start : start + BATCH]
                tokens = self.tokenizer.encode_batch([prefix + text for text in batch])
                ids = np.asarray([token.ids for token in tokens], dtype=np.int64)
                masks = np.asarray([token.attention_mask for token in tokens], dtype=np.int64)
                feeds = {"input_ids": ids, "attention_mask": masks}
                if "token_type_ids" in self.inputs:
                    feeds["token_type_ids"] = np.zeros_like(ids)
                hidden = self.session.run(["last_hidden_state"], feeds)[0]
                weights = masks[:, :, None].astype(np.float32)
                pooled = (hidden * weights).sum(axis=1) / weights.sum(axis=1)
                if pooled.shape != (len(batch), 384):
                    raise EmbeddingError("本机 E5 模型输出维度错误")
                rows.extend(tuple(row) for row in pooled.tolist())
        except Exception:
            raise EmbeddingError("本机 E5 编码失败，请检查模型和运行内存") from None
        return rows


@lru_cache(maxsize=1)
def _load(root: Path, versions: tuple[tuple[int, int], ...]) -> LocalE5:
    # The cache holds the model only. Passage embeddings belong to one corpus.
    return LocalE5(root)


def local_encoder(root: Path | None) -> Encoder:
    if root is None or not available(root):
        raise EmbeddingError("请先安装 retrieval 依赖并配置本机 E5 模型，或选择默认检索")
    try:
        with _load_lock:
            stats = [(root / name).stat() for name in FILES]
            return _load(root.resolve(), tuple((s.st_size, s.st_mtime_ns) for s in stats))
    except EmbeddingError:
        raise
    except Exception:
        raise EmbeddingError("无法载入本机 E5 模型，请检查文件和依赖") from None
