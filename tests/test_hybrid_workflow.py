"""Exercise real PDF extraction, API jobs, graph interrupts and retrieval artifacts.

The encoders and HTTP transport are contract doubles. No model quality is measured.
"""

import json

import pytest
from fastapi.testclient import TestClient
from test_library import intercept
from test_pdf_research import model_contract, pdf
from test_phase2_live import settings
from test_phase5_api import start, wait_state

from researchos import service
from researchos.api.app import create_app
from researchos.persistence.library import Library
from researchos.tools import embedding, inference
from researchos.tools.hybrid import profile

pytestmark = pytest.mark.allow_hosts(["127.0.0.1"], allow_unix_socket=True)


@pytest.fixture
def config(tmp_path):
    # The existing HTTP contract fixture explicitly disables .env loading.
    return settings().model_copy(
        update={
            "researchos_data_dir": tmp_path / "data",
            "embedding_model_dir": tmp_path / "weights",
            "reranker_model_dir": tmp_path / "cross-weights",
        }
    )


@pytest.fixture
def client(config, tmp_path):
    with TestClient(create_app(config, tmp_path / "runs"), base_url="http://127.0.0.1") as api:
        yield api


@pytest.fixture
def encoder(config, monkeypatch):
    batches = []

    class TestEncoder:
        def encode(self, texts, *, query):
            assert all("PRIVATE" not in text for text in texts)
            batches.append((query, tuple(texts)))
            return [
                (1.0, 0.0) if text.casefold() in {"procedure", "protocol"} else (0.0, 1.0)
                for text in texts
            ]

    def load(root):
        assert root == config.embedding_model_dir
        return TestEncoder()

    monkeypatch.setattr(embedding, "available", lambda root: root == config.embedding_model_dir)
    monkeypatch.setattr(embedding, "local_encoder", load)
    return batches


def enable_reranker(config, monkeypatch):
    from researchos.tools import reranker

    calls = []

    class CrossEncoder:
        def score(self, query, passages):
            # Accept only the six selected spans, without title, notes or grading context.
            assert 0 < len(passages) <= 8 and query in {"feedback", "protocol"}
            assert set(passages) == {*(f"Feedback {i}" for i in range(5)), "Protocol"}
            calls.append((query, tuple(passages)))
            protocol_score = 10.0 if query == "protocol" else -1.0
            return [protocol_score if text == "Protocol" else float(text[-1]) for text in passages]

    def load(root):
        assert root == config.reranker_model_dir
        return CrossEncoder()

    monkeypatch.setattr(reranker, "available", lambda root: root == config.reranker_model_dir)
    monkeypatch.setattr(reranker, "local_reranker", load)
    return calls


def test_library_search_shares_only_passage_vectors_and_detects_replacement(
    config, client, monkeypatch
):
    from test_hybrid_search import Axes

    store = Library(config.researchos_data_dir)
    raw = pdf("Feedback method", "Procedure")
    paper = store.put_pdf(raw, title="Original")
    encoder = Axes()
    monkeypatch.setattr(embedding, "local_encoder", lambda _: encoder)
    route = "/api/library/search"
    body = {
        "paper_ids": [paper.id],
        "pdf_versions": {paper.id: paper.pdf_sha256},
        "query": "feedback",
        "retrieval": "rrf",
    }
    first = client.post(route, json=body).raise_for_status().json()
    assert first["hits"] and first["encoding"] == {"passages": 2, "queries": 1, "scored_pairs": 0}
    assert first["inference"]["embedding"]["batch_size"] == 8
    assert "reranker" not in first["inference"]
    assert set(first["inference"]["runtime"]) == {"numpy", "tokenizers", "onnxruntime"}
    body.update(query="procedure", retrieval="embedding")
    path = f"/api/library/{paper.id}"
    client.patch(path, json={"title": "Renamed"}).raise_for_status()
    result = client.post(route, json=body).raise_for_status().json()
    assert all(row["title"] == "Renamed" for row in result["hits"])
    assert result["encoding"] == {"passages": 0, "queries": 1, "scored_pairs": 0}
    assert len(encoder.seen) == 2 and encoder.queries == ["feedback", "procedure"]
    client.delete(path + "/pdf").raise_for_status()
    assert client.post(route, json=body).status_code == 404
    store.put_pdf(raw, paper_id=paper.id)
    client.post(route, json=body).raise_for_status()
    assert len(encoder.seen) == 4  # same bytes, previous matrix was released
    store.remove_pdf(paper.id)
    new = store.put_pdf(pdf("Completely different"), paper_id=paper.id)
    assert client.post(route, json=body).status_code == 409
    body["pdf_versions"] = {paper.id: new.pdf_sha256}
    result = client.post(route, json=body).raise_for_status().json()
    assert [row["excerpt"] for row in result["hits"]] == ["Completely different"]
    assert len(encoder.seen) == 5
    encoder = Axes()
    client.post(route, json=body).raise_for_status()
    assert len(encoder.seen) == 1  # model instance changed


def test_preview_vectors_do_not_publish_removed_or_oversized_searches(config, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor

    from test_hybrid_search import Axes

    from researchos.api.library import PreviewVectors
    from researchos.contracts import SearchArgs

    store = Library(config.researchos_data_dir)
    paper = store.put_pdf(pdf("Feedback method", "Procedure"), title="Title")
    corpus = store.corpus((paper.id,))
    encoder = Axes()
    monkeypatch.setattr(embedding, "local_encoder", lambda _: encoder)
    cache = PreviewVectors()
    old = cache.generation
    cache.clear()
    first = corpus.with_retrieval("rrf")
    cache.attach(first.index, old)
    assert not cache.matrices
    first.index.ids = ["id"] * 1025
    cache.attach(first.index, cache.generation)
    assert not cache.matrices

    def search(mode):
        current = corpus.with_retrieval(mode)
        cache.attach(current.index, cache.generation)
        return current.search_ranked(SearchArgs(terms=("feedback",), match="any"))

    with ThreadPoolExecutor(max_workers=2) as executor:
        results = list(executor.map(search, ["rrf", "embedding"]))
    assert sorted(r.ranking.channels.encoded_passages for r in results) == [0, 2]
    separate = corpus.with_retrieval("rrf")
    separate.search(SearchArgs(terms=("feedback",), match="any"))
    assert len(encoder.seen) == 4  # no preview sharing in a research run


def test_preview_revisits_preserve_complete_selections(config, client, monkeypatch):
    from test_hybrid_search import Axes

    store = Library(config.researchos_data_dir)
    first = store.put_pdf(pdf("Feedback method", "Procedure"), title="One")
    second = store.put_pdf(pdf("Feedback method", "Results"), title="Two")
    encoder = Axes()
    monkeypatch.setattr(embedding, "local_encoder", lambda _: encoder)

    def lookup(*papers, mode="rrf"):
        data = {
            "paper_ids": [p.id for p in papers],
            "pdf_versions": {p.id: p.pdf_sha256 for p in papers},
            "query": "feedback",
            "retrieval": mode,
        }
        result = client.post("/api/library/search", json=data).raise_for_status().json()
        assert result["encoding"]["queries"] == 1
        return result["encoding"]["passages"], result["hits"]

    a = lookup(first)
    b = lookup(second)
    ab = lookup(first, second)
    assert [a[0], b[0], ab[0]] == [2, 2, 4]
    assert lookup(first) == (0, a[1])
    assert lookup(second, mode="embedding")[0] == 0
    assert lookup(first, second) == (0, ab[1])
    assert len(encoder.seen) == 8 and len(encoder.queries) == 6
    client.delete(f"/api/library/{first.id}/pdf").raise_for_status()
    assert lookup(second)[0] == 2


def test_preview_evicts_least_recently_used_with_two_bounds(config, monkeypatch):
    from test_hybrid_search import Axes

    from researchos.api.library import PreviewVectors

    library = Library(config.researchos_data_dir)
    docs = [library.put_pdf(pdf(f"Feedback {n}"), title=f"Paper {n}") for n in range(5)]
    encoder = Axes()
    monkeypatch.setattr(embedding, "local_encoder", lambda _: encoder)
    cache = PreviewVectors()

    def use(*positions):
        corpus = library.corpus(tuple(docs[i].id for i in positions)).with_retrieval("rrf")
        cache.attach(corpus.index, cache.generation)
        return corpus.index.vectors

    a, b = use(0), use(1)
    use(2)
    use(3)
    assert use(0) is a
    use(4)
    assert use(0) is a and use(1) is not b
    cache.clear()
    monkeypatch.setattr(cache, "MAX_PASSAGES", 3)
    ab = use(0, 1)
    c = use(2)
    assert use(0, 1) is ab
    use(3)
    assert use(0, 1) is ab and use(2) is not c
    assert use(2, 1) is not use(1, 2)
    old = use(3)
    encoder = Axes()
    assert use(3) is not old


@pytest.fixture
def paper(config):
    library = Library(config.researchos_data_dir)
    library.put_pdf(pdf("PRIVATE unselected"), title="PRIVATE")
    return library.put_pdf(pdf(*(f"Feedback {i}" for i in range(5)), "Protocol"), title="Alpha")


@pytest.mark.parametrize("mode", ["rrf", "embedding"])
def test_missing_weights_fail_before_creating_a_job(client, paper, monkeypatch, mode):
    roles = []
    intercept(monkeypatch, model_contract(roles))
    assert client.get("/api/config").json()["retrieval_modes"] == ["baseline"]
    preview = client.post(
        "/api/library/search",
        json={"paper_ids": [paper.id], "retrieval": mode, "query": "feedback"},
    )
    run = client.post(
        "/api/runs",
        json={
            "library_ids": [paper.id],
            "retrieval": mode,
            "question": "review feedback",
            "mode": "live",
            "allow_external": True,
        },
    )
    for response in (preview, run):
        assert response.status_code == 422
        assert "E5" in response.json()["detail"]
        assert "weights" not in response.text
    assert client.get("/api/runs").json() == [] and not roles


def test_rrf_preview_is_local_opt_in_and_bound_to_selected_versions(
    client, encoder, paper, monkeypatch
):
    roles = []
    intercept(monkeypatch, model_contract(roles))
    assert "rrf" in client.get("/api/config").json()["retrieval_modes"]
    client.patch(f"/api/library/{paper.id}", json={"notes": "PRIVATE notes"})
    search = {"paper_ids": [paper.id], "query": "procedure", "limit": 1}
    assert client.post("/api/library/search", json=search).json()["hits"] == []
    assert not encoder
    hybrid = {**search, "retrieval": "rrf", "pdf_versions": {paper.id: paper.pdf_sha256}}
    response = client.post("/api/library/search", json=hybrid)
    assert response.status_code == 200
    (hit,) = response.json()["hits"]
    assert hit["paper_id"] == paper.id and hit["page"] == 6
    assert hit["matched_terms"] == [] and hit["excerpt"] == "Protocol"
    outdated = {**hybrid, "pdf_versions": {paper.id: "0" * 64}}
    assert client.post("/api/library/search", json=outdated).status_code == 409
    base = {"retrieval": "rrf", "question": "compare", "mode": "live", "allow_external": True}
    assert client.post("/api/runs", json=base).status_code == 422
    external = {**base, "library_ids": [paper.id], "paper_sources": ["search_arxiv"]}
    assert client.post("/api/runs", json=external).status_code == 422
    assert len(encoder) == 2 and encoder[-1] == (True, ("procedure",))
    assert not roles and client.get("/api/runs").json() == []


def test_rerank_needs_both_models_and_rescores_before_preview_limit(
    client, encoder, paper, config, monkeypatch
):
    roles = []
    intercept(monkeypatch, model_contract(roles))
    modes = client.get("/api/config").json()["retrieval_modes"]
    assert "rrf" in modes and "rerank" not in modes
    preview = {"paper_ids": [paper.id], "query": "feedback", "limit": 1, "retrieval": "rerank"}
    run = {
        "mode": "live",
        "question": "Review protocol",
        "allow_external": True,
        "library_ids": [paper.id],
        "retrieval": "rerank",
    }
    for route, body in (("/api/library/search", preview), ("/api/runs", run)):
        error = client.post(route, json=body)
        assert error.status_code == 422 and "重排序" in error.json()["detail"]
        assert "cross-weights" not in error.text
    assert not roles and not encoder and client.get("/api/runs").json() == []
    calls = enable_reranker(config, monkeypatch)
    assert "rerank" in client.get("/api/config").json()["retrieval_modes"]
    (hit,) = client.post("/api/library/search", json=preview).json()["hits"]
    assert len(calls) == 1 and not roles
    assert hit["page"] == 5 and hit["excerpt"] == "Feedback 4"


@pytest.mark.parametrize("mode", ["rrf", "rerank"])
def test_rrf_graph_approval_pins_profile_and_preserves_channels(
    client, encoder, paper, config, tmp_path, monkeypatch, mode
):
    calls = enable_reranker(config, monkeypatch) if mode == "rerank" else []
    roles = []
    intercept(monkeypatch, model_contract(roles, supplement=True))
    client.patch(f"/api/library/{paper.id}", json={"notes": "PRIVATE notes"})
    url = start(
        client,
        mode="live",
        question="Review protocol",
        allow_external=True,
        retrieval=mode,
        library_ids=[paper.id],
        pdf_versions={paper.id: paper.pdf_sha256},
        require_approval=True,
        max_tools=2,
        max_model_calls=5,
    )
    paused = wait_state(client, url, {"awaiting_approval"})
    assert roles == ["planner", "critic"] and paused["retriever"] == profile(mode)
    runs = tmp_path / "runs"
    manifest = runs / paused["run_id"] / "manifest.json"
    pinned = inference.inference_fields(mode)["inference"]
    assert json.loads(manifest.read_bytes())["inference"] == pinned
    with monkeypatch.context() as changed:
        changed.setattr(inference, "version", lambda _: "9999.0.1")
        with pytest.raises(ValueError, match="本机推理配置"):
            service.resume_run(paused["run_id"], runs, config, decision="approve")
    with monkeypatch.context() as legacy:
        original = service.RunStore.get
        legacy.setattr(
            service.RunStore,
            "get",
            lambda store, key: None if key == "inference" else original(store, key),
        )
        with pytest.raises(ValueError, match="旧检查点.*新建研究"):
            service.resume_run(paused["run_id"], runs, config, decision="approve")
    with monkeypatch.context() as conflict:
        meta = json.loads(manifest.read_bytes())
        meta["inference"]["embedding"]["batch_size"] += 1
        conflict.setattr(service, "read_manifest", lambda _: meta)
        with pytest.raises(ValueError, match="本机推理配置"):
            service.resume_run(paused["run_id"], runs, config, decision="approve")
    with monkeypatch.context() as changed:
        changed.setattr(service, "profile", lambda mode: {**profile(mode), "version": -1})
        with pytest.raises(ValueError, match="检索策略"):
            service.resume_run(paused["run_id"], runs, config, decision="approve")
    assert roles == ["planner", "critic"]
    approve = {"decision": "approve", "allow_external": True}
    with monkeypatch.context() as missing:

        def deleted(_root):
            raise embedding.EmbeddingError("缺少本机检索模型")

        if mode == "rerank":
            missing.setattr("researchos.tools.reranker.local_reranker", deleted)
        else:
            missing.setattr(embedding, "local_encoder", deleted)
        assert client.post(url + "/resume", json=approve).status_code == 422
        assert roles == ["planner", "critic"]
    assert (
        client.post(url + "/resume", json={**approve, "retrieval": "baseline"}).status_code == 422
    )
    assert client.post(url + "/resume", json=approve).status_code == 202
    done = wait_state(client, url, {"completed"})
    assert done["thread_id"] == paused["thread_id"] and done["retriever"] == paused["retriever"]
    assert json.loads(manifest.read_bytes())["inference"] == pinned
    with monkeypatch.context() as changed:
        changed.setattr(inference, "version", lambda _: pytest.fail("already completed"))
        assert service.resume_run(done["run_id"], runs, config).report
    assert roles == ["planner", "critic", "critic", "writer", "verify"]
    assert done["tools"] == ["search_local"] and done["usage"]["external_tool_calls"] == 0
    assert done["usage"]["local_tool_calls"] == 2 and done["usage"]["model_calls"] == 5
    assert [batch for query, batch in encoder if query] == [("feedback",), ("protocol",)]
    if mode == "rerank":
        assert [query for query, _ in calls] == ["feedback", "protocol"]
    raw = (runs / done["run_id"] / "retrieval.json").read_text(encoding="utf-8")
    assert all(term not in raw.casefold() for term in ("alpha", "feedback", "protocol", "private"))
    trace = json.loads(raw)
    first, second = trace["searches"]
    assert trace["complete_ranking"] and not first["supplement"] and second["supplement"]
    for step in (first, second):
        channels = step["channels"]
        assert step["method"] == mode and channels["rrf_k"] == 60
        assert len(channels["embedding"]) == 6 and channels["encoded_queries"] == 1
        assert step["returned_ids"] == step["merged_ids"] == step["candidate_ids"][:5]
        if mode == "rerank":
            rerank = step["rerank"]
            assert rerank["pairs"] == 6 and rerank["duration_ms"] >= 0
            before = rerank["before_ids"]
            assert before == channels["embedding"]
            assert before != step["candidate_ids"] and set(before) == set(step["candidate_ids"])
    (added,) = set(second["merged_ids"]) - set(first["merged_ids"])
    assert second["channels"]["bm25"] == [added] and added in trace["published_ids"]
    card = client.get(f"{url}/evidence/{added}").json()
    assert card["verified"] and card["evidence"]["locator"]["page"] == 6
