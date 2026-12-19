from datetime import date

import httpx
import pytest

from researchos.contracts import PaperAction, PaperSearchArgs
from researchos.publication_dates import relative_publication_dates
from researchos.tools.papers import PaperTools, query_parameters


@pytest.mark.parametrize(
    ("question", "today", "start"),
    [
        ("近三个月有关记忆方面的agent论文", date(2026, 12, 19), date(2026, 9, 19)),
        ("过去３个月有哪些论文", date(2024, 5, 31), date(2024, 2, 29)),
        ("最近两周的论文", date(2026, 1, 6), date(2025, 12, 23)),
        ("papers from the past three months", date(2026, 3, 31), date(2025, 12, 31)),
        ("过去10天", date(2026, 1, 6), date(2025, 12, 27)),
    ],
)
def test_relative_publication_range_matches_calendar(question, today, start):
    assert relative_publication_dates(question, today) == (start, today)
    assert relative_publication_dates("比较这三篇论文", today) is None


def test_arxiv_date_filter_excludes_outside_and_undated_entries():
    def feed_entry(index, published):
        return (
            f"<entry><id>https://arxiv.org/abs/2612.{index:05d}v1</id>"
            f"<title>Candidate {index}</title>{published}<summary>Memory</summary></entry>"
        )

    def respond(request):
        assert "submittedDate:[202609190000 TO 202612192359]" in request.url.params["search_query"]
        assert request.url.params["sortOrder"] == "descending"
        rows = [
            feed_entry(1, "<published>2026-09-18T23:59:59Z</published>"),
            feed_entry(2, "<published>2026-09-19T00:00:00Z</published>"),
            feed_entry(3, "<published>2026-12-19T23:59:59Z</published>"),
            feed_entry(4, "<published>2026-12-20T00:00:00Z</published>"),
            feed_entry(5, ""),
        ]
        return httpx.Response(
            200, text='<feed xmlns="http://www.w3.org/2005/Atom">' + "".join(rows) + "</feed>"
        )

    args = PaperSearchArgs(
        query="agent memory", date_range=(date(2026, 9, 19), date(2026, 12, 19)), sort="recent"
    )
    assert query_parameters("search_openalex", args)["filter"] == (
        "from_publication_date:2026-09-19,to_publication_date:2026-12-19"
    )
    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        result = PaperTools(client).search(
            PaperAction(tool="search_arxiv", args=args), float("inf")
        )
    assert [paper.title for paper in result.data] == ["Candidate 2", "Candidate 3"]
