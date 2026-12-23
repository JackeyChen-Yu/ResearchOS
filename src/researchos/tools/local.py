import re
from pathlib import Path
from typing import Literal

from pydantic import Field, TypeAdapter, model_validator

from researchos.contracts import Contract, SearchArgs, SerializedURL

TOKEN = re.compile(r"[a-zA-Z][a-zA-Z0-9_-]*|[\u3400-\u9fff]+")


class Fixture(Contract):
    id: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")
    title: str = Field(min_length=1)
    text: str = Field(min_length=1, max_length=4000)
    tags: tuple[str, ...]
    source_type: Literal["fictitious", "paper"] = "fictitious"
    canonical_url: SerializedURL | None = Field(None, exclude_if=lambda value: value is None)

    @model_validator(mode="after")
    def check_source(self) -> "Fixture":
        if (self.source_type == "paper") != (self.canonical_url is not None):
            raise ValueError("真实论文段落需要来源 URL")
        return self


class Hit(Contract):
    document: Fixture
    matched_terms: tuple[str, ...]
    score: int


class SearchResult(Contract):
    ok: Literal[True] = True
    data: tuple[Hit, ...]
    error_code: None = None
    retryable: Literal[False] = False
    duration_ms: float = Field(ge=0)
    cache_hit: Literal[False] = False
    provider: Literal["local"] = "local"


def default_corpus() -> Path:
    package = Path(__file__).resolve().parents[1]
    included = package / "data" / "synthetic" / "corpus.json"
    if included.is_file():
        return included
    return package.parents[1] / "fixtures" / "synthetic" / "corpus.json"


class LocalCorpus:
    def __init__(self, documents: list[Fixture]) -> None:
        self.documents = tuple(documents)
        if len({document.id for document in documents}) != len(documents):
            raise ValueError("语料中有重复的文档 ID")

    @classmethod
    def load(cls, path: Path) -> "LocalCorpus":
        return cls(TypeAdapter(list[Fixture]).validate_json(path.read_bytes()))

    def search(self, query: SearchArgs) -> tuple[Hit, ...]:
        terms = tuple(sorted(set(query.signature[1])))
        hits: list[Hit] = []
        for document in self.documents:
            tags = {tag.casefold() for tag in document.tags}
            words = set(TOKEN.findall(f"{document.title} {document.text}".casefold()))
            if query.match == "all":
                matches = tuple(term for term in terms if term in tags)
                if len(matches) != len(terms):
                    continue
            else:
                matches = tuple(term for term in terms if term in tags or term in words)
                if not matches:
                    continue
            score = sum(2 if term in tags else 1 for term in matches)
            hits.append(Hit(document=document, matched_terms=matches, score=score))
        return tuple(sorted(hits, key=lambda hit: (-hit.score, hit.document.id))[: query.limit])
