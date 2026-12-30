"""Specified-paper retrieval. Synthetic contract doubles, never model or API evaluations."""

import json
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing

import httpx
import pytest
from test_hybrid_search import Axes
from test_library import app_client, intercept
from test_paper_study import ALPHA, BETA, add_alpha, study
from test_pdf_research import model_contract, pdf
from test_phase2_live import settings
from test_phase5_api import wait_state

from researchos import cli, service
from researchos.contracts import Request, SearchArgs
from researchos.persistence.library import Library, LibraryPaper
from researchos.persistence.run import RunStore
from researchos.tools import embedding, inference, reranker
from researchos.tools.hybrid import DEPTH, profile
from researchos.tools.local import Fixture, LocalCorpus, PDFPage
from researchos.tools.pdf_index import PROCEDURE_CONTEXT_POLICY

pytestmark = pytest.mark.allow_hosts(["127.0.0.1"], allow_unix_socket=True)


@pytest.fixture
def models(monkeypatch):
    encoder = Axes()
    pairs = []

    class Ranker:
        def score(self, query, passages):
            pairs.extend(passages)
            return [1.0] * len(passages)

    monkeypatch.setattr(embedding, "local_encoder", lambda _: encoder)
    monkeypatch.setattr(reranker, "local_reranker", lambda _: Ranker())
    return encoder, pairs


def page(key, n, text):
    return Fixture(
        id=f"pdf-{key}-{n}",
        title="Synthetic",
        text=text,
        tags=(),
        source_type="paper",
        pdf=PDFPage(paper_id=key * 32, sha256=key * 64, page=n, total=50),
    )


@pytest.mark.parametrize("mode", ["embedding", "rrf", "rerank"])
def test_scope_applies_before_encoding_channel_depth_and_pair_scoring(models, mode):
    encoder, pairs = models
    first = [page("a", i, f"strong feedback feedback {i}") for i in range(1, DEPTH + 3)]
    last = [page("b", 1, "feedback method"), page("b", 2, "other observations")]
    corpus = LocalCorpus(first + last).with_retrieval(mode)
    query = SearchArgs(terms=("feedback",), match="any", limit=2)
    scope = ("b" * 32,)
    expected = tuple(p.evidence_id for p in corpus.pdf_index.passages[-2:])

    for invalid in ((), ("c" * 32,), (*scope, "c" * 32)):
        with pytest.raises(ValueError, match="未选中"):
            corpus.search_ranked(query, paper_ids=invalid)
    assert not encoder.seen and not pairs
    scoped = corpus.search_ranked(query, paper_ids=scope)
    assert set(scoped.ranking.candidate_ids) == set(expected)
    assert set(scoped.ranking.channels.embedding) == set(expected)
    assert scoped.ranking.channels.bm25 == (() if mode == "embedding" else expected[:1])
    assert set(encoder.seen) == {doc.text for doc in last}
    if mode == "rerank":
        assert set(pairs) == set(encoder.seen)
        assert set(scoped.ranking.rerank.before_ids) == set(expected)
    strict = corpus.search_ranked(query.model_copy(update={"match": "all"}), paper_ids=scope)
    assert strict.ranking.candidate_ids == expected[:1]
    assert not strict.ranking.channels.encoded_passages
    wider = corpus.search_ranked(query)
    assert wider.ranking.channels.encoded_passages == len(first)
    assert len(encoder.seen) == len(first + last)
    repeated = corpus.search_ranked(query, paper_ids=scope)
    assert not repeated.ranking.channels.encoded_passages and repeated.hits == scoped.hits


@pytest.mark.parametrize("mode", ["embedding", "rrf", "rerank"])
def test_procedure_priority_respects_hybrid_paper_filter(models, mode):
    encoder, pairs = models
    docs = [page("a", i, f"feedback feedback feedback {i}") for i in range(1, 6)]
    direct = "The feedback score is computed by averaging repeated measurements."
    corpus = LocalCorpus(
        [*docs, page("a", 6, direct), page("b", 1, "strong feedback score is defined as 1")]
    ).with_retrieval(mode)
    query = SearchArgs(terms=("feedback score",), match="any", limit=3)
    scope = ("a" * 32,)
    full = corpus.search_ranked(query.model_copy(update={"limit": 6}), paper_ids=scope)
    assert len(full.hits) == 6
    chosen = corpus.search_ranked(query, paper_ids=scope, procedure_goal="如何计算？")
    assert direct in {h.document.text for h in chosen.hits}
    assert all(h in full.hits for h in chosen.hits)
    assert set(chosen.ranking.candidate_ids) == set(full.ranking.candidate_ids)
    assert chosen.ranking.candidate_ids[:3] == chosen.ranking.returned_ids
    assert all("strong" not in text for text in (*encoder.seen, *pairs))


def test_concurrent_overlapping_study_scopes_are_batch_stable_after_resume(monkeypatch):
    batches = []

    class BatchSensitive(Axes):
        def encode(self, texts, *, query):
            if query:
                return super().encode(texts, query=True)
            batches.append(tuple(texts))
            return [(1.0, float(i)) for i, _ in enumerate(texts)]

    monkeypatch.setattr(embedding, "local_encoder", lambda _: BatchSensitive())
    docs = [page(key, i, f"{key} item {i}") for key in "abc" for i in range(1, 11)]
    base = LocalCorpus(docs)
    corpus = base.with_retrieval("embedding", study=True)
    a, b, c = corpus.pdf_index.versions
    scopes = [(a, b), (b, c), (a,), (b,), None]
    query = SearchArgs(terms=("item",), match="any")
    with ThreadPoolExecutor(max_workers=3) as pool:
        results = list(pool.map(lambda ids: corpus.search_ranked(query, paper_ids=ids), scopes))
    assert sum(r.ranking.channels.encoded_passages for r in results) == len(docs)
    assert all(len({text[0] for text in batch}) == 1 for batch in batches)
    for scope, result in zip(scopes, results, strict=True):
        restored = base.with_retrieval("embedding", study=True)
        assert restored.search_ranked(query, paper_ids=scope).hits == result.hits


def request(mode):
    return Request.model_validate(
        {**study(ALPHA, BETA, sources=(), max_model_calls=8).model_dump(), "retrieval": mode}
    )


@pytest.mark.parametrize("mode", ["bm25", "embedding", "rrf", "rerank"])
def test_study_api_real_graph_and_continuation_keep_policy_and_read_only_added_pdf(
    tmp_path, monkeypatch, models, mode
):
    library = Library(tmp_path / "data")
    alpha = add_alpha(library)
    roles = []
    with app_client(tmp_path) as api:
        intercept(monkeypatch, model_contract(roles, assign_facts=True))
        body = request(mode).model_dump(
            mode="json",
            include={
                "question",
                "mode",
                "paper_study",
                "retrieval",
                "max_tools",
                "max_model_calls",
            },
        )
        if mode == "bm25":
            body["paper_study"]["procedure_focus"] = True
        response = api.post("/api/runs", json={**body, "allow_external": True})
        assert response.status_code == 202, response.text
        run_id = response.json()["run_id"]
        path = "/api/runs/" + run_id
        assert wait_state(api, path, {"partial", "failed"})["status"] == "partial"
        directory = tmp_path / "runs" / run_id
        manifest = json.loads((directory / "manifest.json").read_bytes())
        assert manifest["retriever"] == profile(mode)
        if mode == "bm25":
            assert manifest["context_policy"] == PROCEDURE_CONTEXT_POLICY
        assert manifest.get("inference") == inference.inference_fields(mode).get("inference")
        assert {
            ref["source"]["library_id"] for ref in api.get(path + "/report").json()["references"]
        } == {alpha.id}
        beta = library.add(LibraryPaper(title="Beta", arxiv_id=BETA + "v1"))
        library.put_pdf(pdf("Beta feedback methods"), paper_id=beta.id)
        if mode != "bm25":
            with monkeypatch.context() as changed:
                changed.setattr(inference, "version", lambda _: "9999.0.1")
                with pytest.raises(ValueError, match="本机推理配置"):
                    service.continue_study(
                        directory,
                        settings().model_copy(
                            update={
                                "researchos_data_dir": tmp_path / "data",
                                "llm_model": manifest["model"],
                            }
                        ),
                        None,
                        {},
                    )
            assert len(roles) == 4
        response = api.post(path + "/continue-study", json={"allow_external": True, "choices": {}})
        assert response.status_code == 202, response.text
        final = wait_state(api, path, {"completed", "failed"})
        assert final["status"] == "completed" and final["retriever"] == profile(mode)
        if mode == "bm25":
            resumed = json.loads((directory / "manifest.json").read_bytes())
            assert resumed["context_policy"] == PROCEDURE_CONTEXT_POLICY
        searches = json.loads((directory / "retrieval.json").read_bytes())["searches"]
        assert [s["method"] for s in searches] == ["pdf_bm25" if mode == "bm25" else mode] * 2
        assert set(searches[0]["candidate_ids"]).isdisjoint(searches[1]["candidate_ids"])
        assert len(roles) == 7
        if mode != "bm25":
            assert models[0].seen == ["Alpha feedback methods", "Beta feedback methods"]


def test_missing_weights_fail_before_lookup_or_queue(tmp_path, monkeypatch):
    def missing(root):
        raise embedding.EmbeddingError("未安装本机模型")

    monkeypatch.setattr(embedding, "local_encoder", missing)
    req = request("rrf")
    with app_client(tmp_path) as api:
        result = api.post(
            "/api/runs",
            json={
                "mode": "live",
                "paper_study": req.paper_study.model_dump(mode="json"),
                "retrieval": "rrf",
                "question": "Compare",
                "allow_external": True,
            },
        )
        assert result.status_code == 422 and "未安装" in result.text
        assert api.get("/api/runs").json() == []

    def unexpected(_):
        pytest.fail("no lookup or model request allowed")

    with httpx.Client(transport=httpx.MockTransport(unexpected)) as client:
        with pytest.raises(embedding.EmbeddingError, match="未安装"):
            service.execute(
                study(ALPHA, allow_download=True).model_copy(update={"retrieval": "rrf"}),
                tmp_path / "runs",
                settings=settings(),
                client=client,
            )


def test_pre_lookup_resume_rejects_changed_model_or_runtime_including_an_empty_report(
    tmp_path, monkeypatch, models
):
    config = settings().model_copy(update={"researchos_data_dir": tmp_path / "data"})
    directory = service.reserve_run_directory(tmp_path / "runs")
    with closing(RunStore(directory / "run.sqlite3")) as store:
        service.initialize_study(directory, store, request("rerank"), config)
    with httpx.Client(
        transport=httpx.MockTransport(lambda _: pytest.fail("unexpected HTTP"))
    ) as client:
        with monkeypatch.context() as changed:
            changed.setattr(inference, "version", lambda _: "9999.0.1")
            with pytest.raises(ValueError, match="本机推理配置"):
                service.resume_run(directory.name, directory.parent, config, client=client)
        result = service.resume_run(directory.name, directory.parent, config, client=client)
        assert result.report.status == "insufficient_evidence"
        with monkeypatch.context() as changed:
            changed.setattr(service, "profile", lambda mode: {**profile(mode), "version": 42})
            with pytest.raises(ValueError, match="检索策略"):
                service.continue_study(directory, config, client, {})


def test_study_approval_restores_neural_index_and_keeps_previous_ranking(tmp_path, models):
    config = settings().model_copy(update={"researchos_data_dir": tmp_path / "data"})
    add_alpha(Library(config.researchos_data_dir))
    req = study(ALPHA, sources=(), max_model_calls=5).model_copy(
        update={"retrieval": "rrf", "require_approval": True}
    )
    roles = []
    with httpx.Client(
        transport=httpx.MockTransport(model_contract(roles, supplement=True))
    ) as client:
        run = service.execute(req, tmp_path / "runs", settings=config, client=client)
        assert run.report is None and roles == ["planner", "critic"]
        done = service.resume_run(
            run.run_id, run.directory.parent, config, decision="approve", client=client
        )
    assert done.report.status == "completed"
    searches = json.loads((run.directory / "retrieval.json").read_bytes())["searches"]
    assert [s["method"] for s in searches] == ["rrf", "rrf"]
    assert [s["supplement"] for s in searches] == [False, True]
    assert models[0].queries == ["feedback", "protocol"]


def test_cli_preview_and_resolved_run_keep_retrieval(tmp_path, monkeypatch, models, capsys):
    config = settings().model_copy(update={"researchos_data_dir": tmp_path / "data"})
    monkeypatch.setattr(cli, "load_settings", lambda: config)
    args = [
        "run",
        "--mode",
        "live",
        "--retrieval",
        "rerank",
        "--question",
        "Feedback",
        "--runs-dir",
        str(tmp_path / "runs"),
    ]
    assert cli.main([*args, "--dry-run"]) != 0
    assert "--paper" in capsys.readouterr().err
    args += ["--paper", ALPHA]
    roles = []
    intercept(monkeypatch, model_contract(roles))
    add_alpha(Library(config.researchos_data_dir))
    assert cli.main([*args, "--dry-run"]) == 0
    assert json.loads(capsys.readouterr().out)["retrieval"] == "rerank"
    assert not roles and not models[0].seen
    assert cli.main(args) == 0
    run_id = json.loads(capsys.readouterr().out)["run_id"]
    manifest = json.loads((tmp_path / "runs" / run_id / "manifest.json").read_bytes())
    assert manifest["retriever"] == profile("rerank")
    assert roles == ["planner", "critic", "writer", "verify"] and models[1]
