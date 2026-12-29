"""Paper coverage in a search list must not take a slot in every writer queue."""

import pytest
from pydantic import ValidationError
from test_cross_encoder import Scorer
from test_hybrid_search import Axes

from researchos.contracts import SearchArgs, Task, TaskResult
from researchos.evidence.ledger import Ledger
from researchos.persistence.library import page_documents
from researchos.tools.hybrid import HybridIndex
from researchos.tools.local import RankedSearch, Ranking
from researchos.tools.pdf_index import PDFIndex, select_pdf_evidence, study_context_priorities


def pages():
    return [
        *page_documents("a" * 32, "A", "1" * 64, [f"strong term {n}" for n in range(1, 6)]),
        *page_documents("b" * 32, "B", "2" * 64, ["weak term 0 filler filler"]),
    ]


@pytest.mark.parametrize("mode", ["baseline", "bm25", "embedding", "rrf", "rerank"])
def test_final_rank_before_coverage_survives_serialization(mode):
    docs = pages()
    pdf = PDFIndex(docs)
    query = SearchArgs(terms=("term",), match="any", limit=5)
    if mode == "baseline":
        result = pdf.search_ranked(query)
    else:
        scorer = Scorer(lambda text: float(text.split()[2]))
        result = HybridIndex(docs, pdf, mode, Axes(), scorer).search(query)
    assert result.hits[1].document == docs[-1]
    assert result.ranking.relevance_ranks == (1, 6, 2, 3, 4)
    assert result.hits[0].document == docs[4 if mode == "rerank" else 0]
    assert RankedSearch.model_validate_json(result.model_dump_json()) == result
    broken = result.model_dump()
    broken["hits"][1]["relevance_rank"] = 2
    with pytest.raises(ValidationError):
        RankedSearch.model_validate(broken)
    swapped = result.model_dump()
    swapped["hits"][1]["document"] = swapped["hits"][0]["document"]
    with pytest.raises(ValidationError, match="快照"):
        RankedSearch.model_validate(swapped)
    for ranks in ((2, 1), (1, 7, 2, 3, 4), (1, 1, 2, 3, 4)):
        with pytest.raises(ValidationError):
            Ranking.model_validate({**result.ranking.model_dump(), "relevance_ranks": ranks})


def test_interleave_reserves_each_paper_once_and_falls_back_for_resumed_runs():
    ledger = Ledger()
    keys = tuple(ledger.register("task", doc) for doc in pages())
    a, b, c, d, e, other = keys
    entries = ledger.independent(keys)
    first = TaskResult(
        task_id="new",
        status="completed",
        evidence_ids=(a, other, b, c),
        relevance_ranks=(1, 6, 2, 3),
    )
    second = TaskResult(
        task_id="old",
        status="completed",
        evidence_ids=(d, other, e, b),
        relevance_ranks=(1, 5, 2, 3),
    )
    empty = TaskResult(task_id="empty", status="empty")

    def selected(*queues, limit):
        return tuple(row.evidence_id for row in select_pdf_evidence(entries, queues, limit))

    assert selected(first, empty, second, limit=2) == (a, other)
    assert selected(first, second, limit=4) == (a, d, b, other)
    assert selected(second, first, limit=4) == (d, a, e, other)
    assert selected(first, second, limit=8) == (a, d, b, e, c, other)
    legacy = TaskResult.model_validate(second.model_dump(exclude={"relevance_ranks"}))
    assert "relevance_ranks" not in legacy.model_dump()
    assert selected(first, legacy, limit=4) == (a, d, other, b)
    assert selected(empty, limit=2) == ()
    assert selected(first, limit=0) == ()
    assert select_pdf_evidence(entries[:-1], (first,), 2) == entries[:2]
    with pytest.raises(ValidationError):
        TaskResult.model_validate({**first.model_dump(), "relevance_ranks": (1, 1, 3, 4)})


def test_single_pdf_omits_optional_metadata():
    result = PDFIndex(pages()[:-1]).search_ranked(SearchArgs(terms=("term",), match="any"))
    assert result.hits and "relevance_rank" not in result.model_dump_json()


def test_study_keeps_test_results_and_training_settings_under_one_query_limit():
    docs = list(
        page_documents(
            "a" * 32,
            "Paper",
            "1" * 64,
            [
                "Reader benchmark dev accuracy. " * 25,
                "Development benchmark accuracy for the reader. " * 20,
                "During training, we retrieve the top k documents per query "
                "and consider k in {5, 10}.",
                "2.1 Models\nThe reader combines benchmark passages in the decoder.",
            ],
        )
    )
    pdf = docs[0].pdf
    assert pdf
    docs += [
        docs[0].model_copy(
            update={
                "id": "dev",
                "text": "Table 6: Ablations on the dev set\nReader benchmark accuracy 49.0",
                "pdf": pdf.model_copy(update={"table_index": 6}),
            }
        ),
        docs[0].model_copy(
            update={
                "id": "test",
                "text": "Table 1: Open-domain QA Test Scores\nReader benchmark accuracy 51.4",
                "pdf": pdf.model_copy(update={"table_index": 1}),
            }
        ),
    ]
    index = PDFIndex(docs)
    query = SearchArgs(
        terms=("reader", "benchmark", "accuracy", "training", "documents"), limit=3, match="any"
    )
    ranked = index.search_ranked(query, study_goal="Find test set accuracy and training documents")
    assert len(ranked.hits) == 3
    assert "test" in {hit.document.id for hit in ranked.hits}
    assert docs[2] in [hit.document for hit in ranked.hits]
    assert set(ranked.ranking.candidate_ids) == set(
        index.search_ranked(query).ranking.candidate_ids
    )

    task = Task(
        id="splits",
        objective="Explain how the model works and report test set accuracy",
        acceptance="Include dev set results and training documents",
        query=query,
    )
    mixed = index.search_ranked(
        query.model_copy(update={"limit": 4}), study_goal=f"{task.objective} {task.acceptance}"
    )
    assert docs[3] in [hit.document for hit in mixed.hits]
    ledger = Ledger()
    ids = {hit.document.id: ledger.register_pdf(task.id, hit) for hit in mixed.hits}
    ids["dev"] = ledger.register(task.id, docs[-2])
    result = TaskResult(task_id=task.id, status="completed", evidence_ids=tuple(ids.values()))
    preferred = study_context_priorities(
        ledger.independent(result.evidence_ids), [(task, result)], prefer_requirements=True
    )
    assert preferred[:4] == (ids["test"], ids["dev"], ids[docs[2].id], ids[docs[3].id])


def test_relevant_table_gets_a_slot_when_prose_fills_the_first_results():
    docs = list(page_documents("a" * 32, "Paper", "1" * 64, ["Orion GSM8K " * 12] * 7))
    page = docs[-1].pdf
    assert page is not None
    docs.extend(
        [
            docs[-1].model_copy(
                update={
                    "id": "grid",
                    "text": "Orion GSM8K 73.42",
                    "pdf": page.model_copy(update={"table_index": 1}),
                }
            ),
            docs[-1].model_copy(
                update={
                    "id": "native",
                    "text": "GSM8K accuracy\nOrion 73.42",
                    "pdf": page.model_copy(update={"table_index": 1, "native_table_text": True}),
                }
            ),
        ]
    )
    index = PDFIndex(docs)
    result = index.search_ranked(SearchArgs(terms=("Orion", "GSM8K"), match="any", limit=2))
    assert result.hits[0].document.pdf.table_index is None
    assert result.hits[1].document.id == "native"
    weak = index.search_ranked(SearchArgs(terms=("Orion",), match="any", limit=2))
    assert all(hit.document.pdf.table_index is None for hit in weak.hits)


def test_equal_logits_preserve_rrf_without_baking_in_coverage():
    docs = pages()
    pdf = PDFIndex(docs)
    query = SearchArgs(terms=("term",), match="any", limit=5)
    rrf = HybridIndex(docs, pdf, "rrf", Axes()).search(query)
    tied = HybridIndex(docs, pdf, "rerank", Axes(), Scorer(lambda text: 0)).search(query)
    assert tied.ranking.candidate_ids == rrf.ranking.candidate_ids
    assert tied.ranking.relevance_ranks == rrf.ranking.relevance_ranks == (1, 6, 2, 3, 4)


def test_bounded_role_context_preserves_counterevidence_and_exact_citations(tmp_path):
    import json
    from time import monotonic

    import httpx
    from test_phase2_live import output

    from researchos.contracts import PaperStudy, Request, Review
    from researchos.providers.chat import ChatClient
    from researchos.providers.library import LibraryAdapter
    from researchos.storage import Trace

    keys = ("a" * 32, "b" * 32)
    ledger = Ledger()
    docs = [
        doc
        for key, title in zip(keys, ("Alpha", "Beta"), strict=True)
        for doc in page_documents(
            key,
            title,
            key * 2,
            [f"{title} 条件 {page} " + "研究环境反馈" * 115 for page in range(4)],
        )
    ]
    evidence_ids = [ledger.register("feedback", doc) for doc in docs]
    evidence = tuple(ledger.evidence[key] for key in evidence_ids)
    counter_id = evidence_ids[-1]
    question = "比较反馈条件和反例"
    role_payloads = {}

    def respond(http):
        data = json.loads(http.content)
        assert (
            len(json.dumps(data, ensure_ascii=False, sort_keys=True).encode()) + data["max_tokens"]
            <= 12_000
        )
        system, user = data["messages"]
        role = system["content"].split("的 ")[1].split("。")[0]
        body = json.loads(user["content"])
        role_payloads[role] = body
        if role == "writer":
            assert body["question"] == question
            assert {row["title"] for row in body["evidence"]} == {"Alpha", "Beta"}
            first = next(row["evidence_id"] for row in body["evidence"] if row["title"] == "Alpha")
            assert counter_id in {row["evidence_id"] for row in body["evidence"]}
            assert body["review"]["counter_ids"] == [counter_id]
            return output(
                {
                    "summary_claims": [
                        {
                            "claim_id": "conditions",
                            "kind": "inference",
                            "text": "两篇的条件不同",
                            "evidence_ids": [first, counter_id],
                        }
                    ]
                }
            )
        assert role == "verify"
        assert {row["evidence_id"] for row in body["cited_evidence"]} == set(
            body["claims"][0]["evidence_ids"]
        )
        for row in body["cited_evidence"]:
            original = ledger.evidence[row["evidence_id"]]
            assert row["text"] == original.exact_span and row["page"] == original.locator.page
        return output(
            {
                "items": [
                    {"claim_id": "conditions", "verdict": "supported", "reason": "测试依据匹配"}
                ]
            }
        )

    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        chat = ChatClient(
            client,
            "https://api.deepseek.com",
            "test",
            "fixture",
            8,
            Trace("test", tmp_path / "events.jsonl"),
            monotonic() + 20,
            max_context_tokens=12_000,
        )
        request = Request(
            question=question,
            mode="live",
            library_ids=keys,
            paper_study=PaperStudy(
                identifiers=("2401.00001", "2401.00002"), max_context_tokens=12_000
            ),
        )
        titles = dict(zip(keys, ("Alpha", "Beta"), strict=True))
        adapter = LibraryAdapter(chat, ledger.sources, request, titles)
        review = Review(
            task_id="scope",
            verdict="conflict",
            support_ids=(evidence_ids[0],),
            counter_ids=(counter_id,),
            summary="需要保留反例",
            stop_recommendation=True,
        )
        draft = adapter.write(question, evidence, review)
        result = adapter.verify(draft, evidence, set())
    assert result.items[0].verdict == "supported"
    assert 2 <= len(role_payloads["writer"]["evidence"]) < len(evidence_ids)
    assert len(role_payloads["verify"]["cited_evidence"]) == 2
