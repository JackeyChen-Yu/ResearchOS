"""Pinned local cross-encoder. Only scores the candidate pairs supplied by retrieval."""

import math
from collections.abc import Callable, Sequence
from functools import lru_cache
from importlib import import_module
from pathlib import Path
from threading import Lock
from typing import Protocol

from researchos.tools.embedding import EmbeddingError, runtime_available, verify_file

MODEL = "cross-encoder/mmarco-mMiniLMv2-L12-H384-v1"
REVISION = "1427fd652930e4ba29e8149678df786c240d8825"
WEIGHTS = "model_quint8_avx2.onnx"
FILES = {
    "tokenizer.json": "62c24cdc13d4c9952d63718d6c9fa4c287974249e16b7ade6d5a85e7bbb75626",
    WEIGHTS: "6c2513767fb63d008a4377bef7a7a3555433d9436342bb53e35a3a72ffc52d4b",
}
MODEL_ID = f"{MODEL}@{REVISION}/{WEIGHTS}"
_load_lock = Lock()
BATCH = 8


class Reranker(Protocol):
    def score(self, query: str, passages: Sequence[str]) -> list[float]: ...


def available(root: Path | None) -> bool:
    return (
        root is not None and all((root / name).is_file() for name in FILES) and runtime_available()
    )


class LocalCrossEncoder:
    def __init__(self, root: Path):
        for name, expected in FILES.items():
            verify_file(root / name, expected)
        ort = import_module("onnxruntime")
        options = ort.SessionOptions()
        options.intra_op_num_threads = 4
        options.log_severity_level = 3
        self.session = ort.InferenceSession(
            str(root / WEIGHTS), options, providers=["CPUExecutionProvider"]
        )
        self.inputs = {item.name for item in self.session.get_inputs()}
        self.tokenizer = import_module("tokenizers").Tokenizer.from_file(
            str(root / "tokenizer.json")
        )
        self.tokenizer.enable_truncation(max_length=512, strategy="longest_first")
        self.tokenizer.enable_padding(pad_id=self.tokenizer.token_to_id("<pad>"), pad_token="<pad>")

    def score(self, query: str, passages: Sequence[str]) -> list[float]:
        np = import_module("numpy")
        try:
            pairs = self.tokenizer.encode_batch([(query, passage) for passage in passages])
            feeds = {
                "input_ids": np.asarray([pair.ids for pair in pairs], dtype=np.int64),
                "attention_mask": np.asarray(
                    [pair.attention_mask for pair in pairs], dtype=np.int64
                ),
            }
            if "token_type_ids" in self.inputs:
                feeds["token_type_ids"] = np.asarray([p.type_ids for p in pairs], dtype=np.int64)
            logits = self.session.run(["logits"], feeds)[0]
            if logits.shape != (len(passages), 1):
                raise ValueError
            return [float(row[0]) for row in logits]
        except Exception:
            raise EmbeddingError("本机重排序失败，请检查模型文件和可用内存") from None


@lru_cache(maxsize=1)
def _load(root: Path, versions: tuple[tuple[int, int], ...]) -> LocalCrossEncoder:
    return LocalCrossEncoder(root)


def local_reranker(root: Path | None) -> Reranker:
    if root is None or not available(root):
        raise EmbeddingError("请安装本机重排序模型并配置 RERANKER_MODEL_DIR，或改用混合检索")
    try:
        with _load_lock:
            stats = [(root / name).stat() for name in FILES]
            return _load(root.resolve(), tuple((s.st_size, s.st_mtime_ns) for s in stats))
    except EmbeddingError:
        raise
    except Exception:
        raise EmbeddingError("无法载入本机重排序模型，请检查文件和依赖") from None


def pair_scores(
    model: Reranker,
    query: str,
    passages: Sequence[str],
    check: Callable[[], None] | None = None,
) -> list[float]:
    """Length buckets reduce padding. Restore RRF order before stable tie-breaking."""
    positions = sorted(range(len(passages)), key=lambda i: len(passages[i]))
    scores = [0.0] * len(positions)
    for start in range(0, len(positions), BATCH):
        if check:
            check()
        batch = positions[start : start + BATCH]
        values = model.score(query, [passages[i] for i in batch])
        if len(values) != len(batch) or not all(math.isfinite(v) for v in values):
            raise EmbeddingError("本机重排序分数无效，未使用不完整的排序结果")
        for i, value in zip(batch, values, strict=True):
            scores[i] = value
    if check:
        check()
    return scores
