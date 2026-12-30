"""Real local PDF parsing with synthetic text and verifiable study records."""

import json
import runpy
from hashlib import sha256
from pathlib import Path

import pytest
from test_pdf_research import pdf

from researchos.contracts import Claim, Report, SearchArgs, StudyPaper
from researchos.evidence.ledger import Ledger
from researchos.evidence.report import references
from researchos.persistence.library import page_documents
from researchos.storage import write_json, write_jsonl
from researchos.tools.local import Hit
from researchos.tools.pdf_index import PDFIndex, extract_pages

SCRIPT = Path(__file__).resolve().parents[1] / "examples/phase15/inspect_gap.py"
module = runpy.run_path(str(SCRIPT))
inspect_gap = module["inspect_gap"]
main = module["main"]


@pytest.fixture
def sample(tmp_path):
    run = tmp_path / "run"
    run.mkdir()
    path = tmp_path / "private-paper.pdf"
    data = pdf(
        "Study reports an important finding.",
        "",
        "Study examines a local\nmodel under new conditions.",
        "Study studies a local prototype with an alternative model.",
        "Study has a protected password=secretpass.",
    )
    path.write_bytes(data)
    sha, key = sha256(data).hexdigest(), "b" * 32
    docs = list(page_documents(key, "Synthetic paper", sha, extract_pages(data)))
    index = PDFIndex(docs)
    ledger = Ledger()
    matches = index.search(SearchArgs(terms=("Study",), limit=5))
    first, second = [
        ledger.register_pdf("task", h) for h in matches if h.document.pdf.page in (1, 4)
    ]
    # An overlapping interval is not the index passage.
    ledger.register_pdf("task", Hit(document=docs[1], start=1, end=20, score=1, matched_terms=()))
    claim = Claim(claim_id="fact", kind="fact", text="Synthetic statement.", evidence_ids=(first,))
    report = Report(
        title="Report",
        question="Synthetic question",
        summary_claims=(claim,),
        sections=(),
        limitations=(),
        status="partial",
        stop_reason="incomplete_comparison",
        study_papers=(
            StudyPaper(
                identifier="arxiv:2201.00001v1",
                library_id=key,
                sha256=sha,
                version="v1",
                status="local",
            ),
        ),
    )
    report = report.model_copy(update={"references": references(report, ledger)})
    write_json(run / "report.json", report.model_dump(mode="json"))
    for name in ("evidence", "sources", "snapshots"):
        write_jsonl(run / f"{name}.jsonl", getattr(ledger, name).values())
    return run, path, first, second


def test_exact_phrase_precedes_partial_matches_and_never_adopts_overlap(sample):
    run, path, *_ = sample
    before = {p: p.read_bytes() for p in run.iterdir()}
    result = inspect_gap(run, path, ["LOCAL model"], limit=1, text=True)
    assert result["candidate_count"] == 2
    (hit,) = result["hits"]
    assert hit["page"] == 3 and hit["matched_phrases"] == [1]
    assert hit["text"] == extract_pages(path.read_bytes())[2][hit["start"] : hit["end"]]
    assert hit["status"] == "not_registered"
    assert "evidence_id" not in hit and "reference" not in hit
    assert before == {p: p.read_bytes() for p in run.iterdir()}


def test_only_exact_matches_have_ids_and_output_is_private(sample, capsys):
    run, path, first, second = sample
    assert main(["--run-dir", str(run), "--pdf", str(path), "--phrase", "study"]) == 0
    raw = capsys.readouterr().out
    result = json.loads(raw)
    assert "secretpass" not in raw and path.name not in raw and "text" not in raw
    assert result["external_requests"] == result["model_requests"] == 0
    hits = {h.get("evidence_id"): h for h in result["hits"]}
    assert hits[first]["status"] == "cited" and hits[first]["reference"] == 1
    assert hits[second]["status"] == "registered_uncited" and "reference" not in hits[second]
    assert inspect_gap(run, path, ["absentword"])["hits"] == []
    with pytest.raises(ValueError, match="敏感"):
        inspect_gap(run, path, ["protected"], text=True)


@pytest.mark.parametrize("case", ["pdf", "missing", "version", "unselected", "snapshot", "link"])
def test_reject_other_versions_corrupt_materials_and_redirects(sample, case, capsys, monkeypatch):
    run, path, *_ = sample
    report = json.loads((run / "report.json").read_bytes())
    if case == "pdf":
        path.write_bytes(pdf("Different content"))
    elif case == "missing":
        report["study_papers"][0]["status"] = "missing"
    elif case == "version":
        report["study_papers"][0]["version"] = "v2"
    elif case == "unselected":
        report["study_papers"] = []
    elif case == "snapshot":
        raw = (run / "snapshots.jsonl").read_bytes()
        (run / "snapshots.jsonl").write_bytes(raw.replace(b"Study", b"Changed"))
    elif case == "link":
        monkeypatch.setattr(Path, "is_symlink", lambda p: p == path)
    write_json(run / "report.json", report)
    assert main(["--run-dir", str(run), "--pdf", str(path), "--phrase", "Study"]) == 2
    streams = capsys.readouterr()
    assert not streams.out and streams.err and str(run) not in streams.err
    assert path.name not in streams.err and "secretpass" not in streams.err


@pytest.mark.parametrize("phrases", [[], ["!"], ["a", "A"], ["x" * 161], ["a " * 49]])
def test_query_limits(sample, phrases):
    with pytest.raises(ValueError):
        inspect_gap(*sample[:2], phrases)
