"""Local inference provenance, kept separate from retrieval and model identity."""

import re
from collections.abc import Mapping
from importlib.metadata import PackageNotFoundError, version
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from researchos.tools import embedding, reranker

NEURAL = ("embedding", "rrf", "rerank")
_VERSION = r"^(?:unavailable|[0-9]+(?:\.[0-9]+){1,3}(?:(?:a|b|rc|\.post|\.dev)[0-9]+)?)$"
type Version = Annotated[str, Field(pattern=_VERSION)]
type Positive = Annotated[int, Field(gt=0)]


class _Record(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class _Runtime(_Record):
    onnxruntime: Version
    tokenizers: Version
    numpy: Version


class _Stage(_Record):
    batch_size: Positive
    length_buckets: Literal["ascending_passage_characters"]
    max_length: Positive


class _Inference(_Record):
    engine: Literal["CPUExecutionProvider"]
    intra_op_num_threads: Positive
    runtime: _Runtime
    embedding: _Stage
    reranker: _Stage | None = None
    frozen_search: Literal["group-equal-inputs-v1"] | None = None


def _version(name: str) -> str:
    # Distribution metadata is available without loading any optional native library.
    try:
        value = version(name)
    except PackageNotFoundError:
        return "unavailable"
    return value if isinstance(value, str) and re.fullmatch(_VERSION, value) else "unavailable"


def inference_fields(mode: str, *, frozen_graph: bool = False) -> dict[str, Any]:
    if mode not in NEURAL:
        return {}
    common = {"length_buckets": "ascending_passage_characters", "max_length": 512}
    data: dict[str, Any] = {
        "engine": "CPUExecutionProvider",
        "intra_op_num_threads": 4,
        "runtime": {name: _version(name) for name in _Runtime.model_fields},
        "embedding": {**common, "batch_size": embedding.BATCH},
    }
    if mode == "rerank":
        data["reranker"] = {**common, "batch_size": reranker.BATCH}
    if frozen_graph:
        data["frozen_search"] = "group-equal-inputs-v1"
    return {"inference": data}


def recorded_inference(mode: object, record: Mapping[str, object]) -> dict[str, Any] | None:
    """Validate archived values independently of the current machine. Absence predates tracking."""
    if "inference" not in record:
        return None
    try:
        parsed = _Inference.model_validate(record["inference"])
    except ValueError:
        raise ValueError("本机推理配置格式无效") from None
    if (
        mode not in NEURAL
        or ("reranker" in parsed.model_fields_set) != (mode == "rerank")
        or (parsed.reranker is not None) != (mode == "rerank")
        or ("frozen_search" in parsed.model_fields_set and parsed.frozen_search is None)
    ):
        raise ValueError("本机推理配置与检索方式不一致")
    return parsed.model_dump(exclude_none=True)


def inference_status(mode: str, config: dict[str, Any] | None) -> str:
    if mode not in NEURAL:
        return "not_applicable"
    if config is None:
        return "legacy_unknown"
    return "runtime_unavailable" if "unavailable" in config["runtime"].values() else "recorded"
