"""Synthetic, network-free regressions for the shared online-paper boundary."""

import json
from contextlib import closing
from datetime import date
from types import SimpleNamespace

import httpx
import pytest

from researchos.contracts import PaperAction, PaperSearchArgs, Request, Task
from researchos.persistence.run import RunStore
from researchos.providers.papers import LiveAdapter
from researchos.providers.topic import TopicAdapter, topic_query
from researchos.storage import Trace
from researchos.tools.papers import PaperResult, PaperTools

OPEN = "search_openalex"
ARXIV = "search_arxiv"
SCOPE = (date(2020, 1, 1), date(2024, 12, 31))


def action(tool=OPEN, query="memory", **kwargs):
    return PaperAction(tool=tool, args=PaperSearchArgs(query=query, **kwargs))


def row(n, doi=None, *, day="2022-01-01", preprint=None, abstract=True):
    record = {
        "id": f"https://openalex.org/W{n}",
        "display_name": "Same title is not an alias",
        "doi": doi,
        "publication_date": day,
    }
    if preprint:
        record["primary_location"] = {"landing_page_url": f"https://arxiv.org/abs/{preprint}"}
    if abstract:
        record["abstract_inverted_index"] = {"Synthetic": [0], f"text{n}": [1]}
    return record


@pytest.mark.parametrize("years_first", [True, False])
def test_live_and_topic_date_scopes_match_before_and_after_caching(years_first):
    req = Request(
        mode="live", question="memory", paper_sources=(OPEN,), publication_years=(2020, 2024)
    )
    task = Task(
        id="t",
        objective="test",
        acceptance="test",
        search_intent="explore",
        allowed_tools=(OPEN,),
        query=topic_query("memory"),
    )
    live = LiveAdapter(SimpleNamespace(action=lambda *_: action()), {}, request=req)
    topic = TopicAdapter(None, {}, (), req.model_copy(update={"topic_study": True}), OPEN)
    queries = [adapter.choose(task, ()) for adapter in (live, topic)]
    if not years_first:
        queries.reverse()
    seen = []

    def handler(request):
        seen.append(request)
        assert request.url.params["filter"] == (
            "from_publication_date:2020-01-01,to_publication_date:2024-12-31"
        )
        return httpx.Response(
            200,
            json={
                "results": [
                    row(0, day="2020-01-01T00:00:00+01:00"),
                    row(1, day=None),
                    row(2, day="2019-12-31T23:59:59-01:00"),
                    row(3, day="2024-12-31"),
                    row(4, day="2025-01-01"),
                ]
            },
        )

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        tools = PaperTools(client)
        responses = [tools.search(q, float("inf")) for q in queries]
    assert len(seen) == 1 and responses[1].cache_hit
    for reply in responses:
        assert [p.abstract for p in reply.data] == ["Synthetic text2", "Synthetic text3"]
    assert responses[0].selection == responses[1].selection
    assert responses[0].selection.out_of_range == 3


def test_date_scope_and_selection_counts_survive_reopening_without_extra_calls(tmp_path):
    seen = []

    def handler(req):
        seen.append(req)
        rows = [
            row(0, day=None),
            row(1, "10.5555/x"),
            row(2, "10.5555/X"),
            row(3, "10.5555/x/"),
            row(4),
        ]
        return httpx.Response(200, json={"results": rows})

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        for n, query in enumerate((action(year_range=(2020, 2024)), action(date_range=SCOPE))):
            with closing(RunStore(tmp_path / "run.sqlite3")) as store:
                trace = Trace("synthetic", tmp_path / "events.jsonl", store)
                reply, used = PaperTools(client, trace=trace).research(
                    query, (OPEN,), trace.deadline, f"topic-{n}", 1
                )
                assert used == 1 - n and reply.cache_hit == bool(n)
                assert [p.abstract for p in reply.data] == [
                    "Synthetic text1",
                    "Synthetic text3",
                    "Synthetic text4",
                ]
                assert store.count("tool") == 1
                events = [json.loads(line) for line in store.events()]
    assert len(seen) == 1 and len(events) == 2
    assert "Synthetic text" not in json.dumps(events)
    for event in events:
        assert event["details"]["selection"] == {
            "parsed": 5,
            "out_of_range": 1,
            "duplicates": 1,
            "trimmed": 0,
            "returned": 3,
        }


def test_late_bridge_and_empty_abstract_do_not_take_multiple_slots_or_leak_dropped_data():
    seen = []
    rows = [
        row(0, "10.5555/A", abstract=False),
        row(1, preprint="9912.99991v1"),
        row(2, "10.5555/B"),
        row(3, "https://doi.org/10.5555/a", preprint="9912.99991v2"),
        row(4, "10.5555/C"),
    ]

    def handler(req):
        seen.append(req)
        return httpx.Response(200, json={"results": rows[: int(req.url.params["per_page"])]})

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        tools = PaperTools(client)
        reply = tools.search(action(), float("inf"))
    assert len(seen) == 1 and seen[0].url.params["per_page"] == "5"
    assert [p.doi for p in reply.data] == ["10.5555/a", "10.5555/b", "10.5555/c"]
    assert reply.data[0].abstract == "Synthetic text3" and reply.data[0].version == "v2"
    assert "text1" not in reply.model_dump_json()
    assert reply.selection.model_dump() == {
        "parsed": 5,
        "out_of_range": 0,
        "duplicates": 2,
        "trimmed": 0,
        "returned": 3,
    }


def test_bounded_single_page_preserves_metadata_leads_and_provider_order():
    seen = []

    def handler(req):
        size = int(req.url.params["per_page"])
        seen.append(size)
        return httpx.Response(200, json={"results": [row(i, abstract=i > 0) for i in range(size)]})

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        tools = PaperTools(client, pause=lambda _: None)
        for limit in (1, 3, 5):
            reply = tools.search(action(limit=limit), float("inf"))
            assert len(reply.data) == limit
            assert [p.abstract for p in reply.data] == [None] + [
                f"Synthetic text{i}" for i in range(1, limit)
            ]
            assert reply.selection.trimmed == seen[-1] - limit
    assert seen == [1, 5, 7]


def test_title_lookup_never_sends_incompatible_fallback_and_preserves_empty_success():
    seen = []

    def handler(req):
        seen.append(req.url.host)
        return httpx.Response(200, text='<feed xmlns="http://www.w3.org/2005/Atom"></feed>')

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        reply, physical = PaperTools(client).research(
            action(ARXIV, query="memory agent", title_only=True),
            (ARXIV, OPEN),
            float("inf"),
            "original",
            max_attempts=2,
        )
    assert seen == ["export.arxiv.org"] and physical == 1
    assert reply.ok and not reply.data and reply.error_code is None and reply.provider == ARXIV


def test_normal_fallback_still_respects_permissions_and_date_range():
    seen = []

    def handler(req):
        seen.append(req.url.host)
        if req.url.host == "export.arxiv.org":
            assert "submittedDate:" in req.url.params["search_query"]
            return httpx.Response(200, text='<feed xmlns="http://www.w3.org/2005/Atom"></feed>')
        return httpx.Response(200, json={"results": [row(0, day="2019-12-31"), row(1)]})

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        reply, physical = PaperTools(client).research(
            action(ARXIV, year_range=(2020, 2024)), (ARXIV, OPEN), float("inf"), "explore", 2
        )
    assert seen == ["export.arxiv.org", "api.openalex.org"] and physical == 2
    assert [p.abstract for p in reply.data] == ["Synthetic text1"]


def test_arxiv_discovery_deduplicates_versions_but_exact_lookup_never_hides_a_conflict():
    seen = []

    def handler(req):
        params = req.url.params
        seen.append(int(params["max_results"]))
        rows = [
            f"<entry><id>https://arxiv.org/abs/{key}</id><title>{key}</title>"
            "<summary>Content</summary></entry>"
            for key in ("9912.99991v1", "9912.99991v2", "9912.99992v1", "9912.99993v1")
        ]
        if "id_list" in params:
            assert params["id_list"] == "9912.99991v2" and "search_query" not in params
            rows = rows[:2]
        return httpx.Response(
            200,
            text='<feed xmlns="http://www.w3.org/2005/Atom">'
            + "".join(rows[: seen[-1]])
            + "</feed>",
        )

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        tools = PaperTools(client, pause=lambda _: None)
        args = action(ARXIV, query="9912.99991v2")
        search = tools.search(args, float("inf"))
        exact = tools.search(args, float("inf"), exact=True)
    assert seen == [5, 3]
    assert [p.arxiv_id for p in search.data] == ["9912.99991", "9912.99992", "9912.99993"]
    assert search.data[0].version == "v1"
    assert [p.version for p in exact.data] == ["v1", "v2"]
    assert exact.selection is None


def test_previous_provider_payloads_still_parse_and_do_not_invent_selection_counts():
    raw = '{"ok":true,"provider":"search_arxiv","data":[]}'
    result = PaperResult.model_validate_json(raw)
    assert result.selection is None and "selection" not in result.model_dump()
