"""Check internal consistency of public summaries. These tests do not score study quality."""

import json
from hashlib import sha256
from pathlib import Path

from researchos.topic_coverage import ReadingList

ROOT = Path(__file__).resolve().parents[1] / "examples/phase14"


def test_work_coverage_matches_its_reference_and_selection():
    record = json.loads((ROOT / "rag-replay.json").read_bytes())
    source = (ROOT / "rag-diagnostic.json").read_bytes()
    assert sha256(source).hexdigest() == record["reference_sha256"]
    reference = ReadingList.model_validate_json(source)
    assert reference.purpose == record["purpose"] == "diagnostic"
    assert [x["version"] for x in record["registries"]] == [2, 3, 5, 6, 7]
    for run in record["registries"]:
        assert len(run["works"]) == len(reference.works)
        for work, ref in zip(run["works"], reference.works, strict=True):
            assert work["tier"] == ref.tier and work["dispute"] == ref.dispute
            assert work["identifier"].removeprefix("arxiv:") == ref.identifier.removeprefix(
                "arxiv:"
            )
            for key in ("shortlist", "evidence_shortlist", "rank_baseline"):
                assert len(set(run[key])) == len(run[key]) <= record["limit"]
                assert (work["work_id"] in run[key]) == (key in work["stages"])
        for tier, fields in run["counts"].items():
            selected = [
                w
                for w in run["works"]
                if (w["dispute"] if tier == "disputes" else w["tier"] == tier)
            ]
            for field, n in fields.items():
                assert n == sum(field == "expected" or field in w["stages"] for w in selected)


def test_reading_audit_has_matching_papers_and_locators():
    raw = (ROOT / "reading-case.json").read_bytes()
    report = json.loads((ROOT / "reading-audit.json").read_bytes())
    assert sha256(raw).hexdigest() == report["case_sha256"]
    papers = {p["id"]: p["sha256"] for p in json.loads(raw)["papers"]}
    assert {p["id"]: p["sha256"] for p in report["papers"]} == papers
    counts = report["counts"]
    assert len(report["references"]) == counts["reference_entries"]
    snapshots = set()
    for index, ref in enumerate(report["references"], 1):
        assert ref["number"] == index and ref["paper"] in papers
        assert 0 <= ref["start"] < ref["end"] and ref["page"] > 0
        snapshots.add((ref["paper"], ref["page"], ref["page_sha256"]))
    assert len(snapshots) == counts["distinct_cited_page_snapshots"]
    assert counts["raw_returns"] == sum(x["k"] for x in report["search_order"])
