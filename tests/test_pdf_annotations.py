"""Annotation format and source anchoring on temporary PDF streams only."""

import json
from hashlib import sha256
from pathlib import Path

import pytest
from test_pdf_research import pdf


@pytest.fixture
def checker(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "benchmarks"))
    import check_pdf_annotations

    return check_pdf_annotations


def inputs(checker, tmp_path, count=2, *, first_pages=None):
    papers, paths = [], []
    for index, title in enumerate(("Alpha", "Beta", "Gamma")[:count]):
        raw = (
            pdf(*first_pages) if not index and first_pages else pdf("", f"Heading\n{title} sample")
        )
        path = tmp_path / f"{title}.pdf"
        path.write_bytes(raw)
        paths.append(path)
        papers.append(
            {"title": title, "arxiv": f"0000.000{index}v2", "sha256": sha256(raw).hexdigest()}
        )
    case = checker.Case(id="test", question="Test question", papers=papers)
    return case, paths


def cli_args(tmp_path, case, paths):
    source = tmp_path / "case.json"
    source.write_text(case.model_dump_json(), encoding="utf-8")
    args = ["--case", str(source)]
    for path in paths:
        args.extend(["--pdf", str(path)])
    return args


@pytest.mark.parametrize("count", [2, 3])
def test_local_workspace_embeds_only_blank_template_and_escaped_pages(
    checker, tmp_path, capsys, monkeypatch, count
):
    shell = checker.WORKSPACE_HTML.read_text(encoding="utf-8")
    before, after = shell.split(checker.PAYLOAD_MARKER)
    assert before.rstrip().endswith('<script type="application/json" id="payload">')
    assert after.lstrip().startswith("</script>")
    monkeypatch.setenv("LLM_API_KEY", "test-key-do-not-include")
    monkeypatch.setenv("LLM_MODEL", "test-model-do-not-include")
    injection = '</script><img src="test"> & <script>'
    case, paths = inputs(checker, tmp_path, count, first_pages=("", injection))
    case = case.model_copy(update={"question": "中文 & </ScRiPt> 📝"})
    args = cli_args(tmp_path, case, paths)
    template, output = tmp_path / "draft.json", tmp_path / "local/notes.local.html"
    assert checker.main([*args, "--template", str(template)]) == 0
    capsys.readouterr()
    assert checker.main([*args, "--workspace", str(output)]) == 0
    captured = capsys.readouterr()
    assert not captured.err
    assert json.loads(captured.out) == {"status": "draft", "papers": count, "local_only": True}
    html = output.read_text(encoding="utf-8")
    assert html.startswith(before) and html.endswith(after)
    assert "do-not-include" not in html and tmp_path.name not in html
    encoded = html[len(before) : -len(after)]
    assert not any(char in encoded for char in "<>&")
    data = json.loads(encoded)
    assert data == {
        "template": json.loads(template.read_bytes()),
        "pages": checker.load_pages(case, paths),
    }
    assert data["pages"][case.papers[0].arxiv] == ["", injection]
    assert data["template"]["status"] == "draft"
    output.write_text("keep edits", encoding="utf-8")
    with pytest.raises(SystemExit, match="2"):
        checker.main([*args, "--workspace", str(output)])
    assert output.read_text(encoding="utf-8") == "keep edits"


def test_workspace_rejects_unsafe_paths_modes_or_template_before_writing(
    checker, tmp_path, monkeypatch, capsys
):
    case, paths = inputs(checker, tmp_path)
    args = cli_args(tmp_path, case, paths)
    wrong, output = tmp_path / "notes.html", tmp_path / "notes.local.html"
    with pytest.raises(SystemExit, match="2"):
        checker.main([*args, "--workspace", str(wrong)])
    assert ".local.html" in capsys.readouterr().err
    with pytest.raises(SystemExit, match="2"):
        checker.main([*args, "--workspace", str(output), "--template", str(wrong)])
    shell = tmp_path / "shell.html"
    monkeypatch.setattr(checker, "WORKSPACE_HTML", shell)
    marker = checker.PAYLOAD_MARKER
    duplicate = f'<script type="application/json" id="payload">{marker}</script>' * 2
    for content in ("missing", f"<script>{marker}</script>", duplicate):
        shell.write_text(content, encoding="utf-8")
        with pytest.raises(SystemExit, match="2"):
            checker.main([*args, "--workspace", str(output)])
        assert "数据插槽" in capsys.readouterr().err
    assert not wrong.exists() and not output.exists()


@pytest.mark.parametrize("count", [2, 3])
def test_cli_blank_template_offsets_and_redacted_check(checker, tmp_path, capsys, count):
    case, paths = inputs(checker, tmp_path, count)
    args = cli_args(tmp_path, case, paths)
    template = tmp_path / "draft.json"
    assert checker.main([*args, "--template", str(template)]) == 0
    assert json.loads(capsys.readouterr().out) == {"status": "draft", "papers": count}
    data = json.loads(template.read_bytes())
    assert data["status"] == "draft" and data["reviewer_id"] == ""
    assert all(not fact["text"] for fact in data["facts"])
    condition = data["conditions"][0]
    assert not condition["text"] and condition["comparable"] is None
    with pytest.raises(SystemExit, match="2"):
        checker.main([*args, "--annotations", str(template)])
    assert "Test question" not in capsys.readouterr().err

    # Exercise both hash-only and verbatim annotations on the second physical page.
    data.update(status="human_reviewed", reviewer_id="test-only")
    condition.update(text="condition fixture", comparable=False)
    for i, paper in enumerate(case.papers):
        assert checker.main([*args, "--page", paper.arxiv, "2"]) == 0
        view = json.loads(capsys.readouterr().out)
        assert view["arxiv"] == paper.arxiv and view["page"] == 2
        heading, line = view["lines"]
        assert line["start"] == heading["end"] + 1
        assert line["quote"] == f"{paper.title} sample"
        assert line["excerpt_sha256"] == sha256(line["quote"].encode()).hexdigest()
        fact = data["facts"][i]
        fact["text"] = "fact fixture"
        fact["evidence"][0].update(page=2, **{k: v for k, v in line.items() if k != "quote"})
        condition["evidence"][i].update(
            page=2, start=line["start"], end=line["end"], quote=line["quote"]
        )
    filled = tmp_path / "filled.json"
    filled.write_text(json.dumps(data), encoding="utf-8")
    assert checker.main([*args, "--annotations", str(filled)]) == 0
    raw = capsys.readouterr().out
    assert all(text not in raw for text in ("test-only", "fixture", "Alpha", "Test question"))
    receipt = checker.AnnotationReceipt.model_validate_json(raw)
    assert receipt.matches(case)
    assert not receipt.matches(case.model_copy(update={"purpose": "regression"}))
    from run_pdf_comparison import run_case
    from test_phase2_live import settings

    out = tmp_path / "runs"
    with pytest.raises(ValueError, match="请先完成人工标注"):
        run_case(case, paths, settings(), out, paid=True)
    different = case.model_copy(update={"question": "Another question"})
    with pytest.raises(ValueError, match="记录与当前题目"):
        run_case(different, paths, settings(), out, paid=True, receipt=receipt)
    preview = run_case(case, paths, settings(), out, paid=False, receipt=receipt)
    assert preview["requires_annotations"] and not out.exists()
    assert preview["annotations_sha256"] == receipt.annotations_sha256
    assert all(text not in json.dumps(preview) for text in ("test-only", "fact fixture"))
    assert json.loads(raw) == {
        "scope": "anchors_only",
        "case_sha256": case.fingerprint(),
        "extraction_version": checker.EXTRACTION_VERSION,
        "annotations_sha256": sha256(filled.read_bytes()).hexdigest(),
        "papers": count,
        "facts": count,
        "conditions": 1,
        "anchors": count * 2,
        "unique_excerpts": count,
    }
    with pytest.raises(SystemExit, match="2"):
        checker.main([*args, "--template", str(filled)])
    assert json.loads(filled.read_bytes()) == data


def test_find_preserves_physical_offsets_and_does_not_quote_the_pdf(checker, tmp_path, capsys):
    case, paths = inputs(
        checker, tmp_path, first_pages=("", "Private\nAlpha\nsample", "Alpha sample here")
    )
    args = cli_args(tmp_path, case, paths)
    arxiv = case.papers[0].arxiv
    query = [*args, "--find", arxiv, "  Alpha \t   sample  "]
    assert checker.main(query) == 1
    raw = capsys.readouterr().out
    assert all(value not in raw for value in ("Private", "Alpha", "sample", "here", "quote"))
    both = json.loads(raw)
    assert both["status"] == "ambiguous" and both["match_count"] == 2 and not both["truncated"]
    pages = checker.load_pages(case, paths)
    first, second = [checker.Anchor.model_validate(a) for a in both["matches"]]
    assert (first.page, first.start, first.end) == (2, 8, 20)
    assert first.check(pages) == sha256(b"Alpha\nsample").hexdigest()
    assert second.page == 3 and second.check(pages) == sha256(b"Alpha sample").hexdigest()
    assert checker.main([*query, "--on-page", "2"]) == 0
    one = json.loads(capsys.readouterr().out)
    assert one["status"] == "unique" and one["matches"] == both["matches"][:1]
    for missing in ("sample Alpha", "alpha sample", "Beta sample", "Alpha.*sample"):
        assert checker.main([*args, "--find", arxiv, missing]) == 1
        assert json.loads(capsys.readouterr().out) == {
            "status": "not_found",
            "match_count": 0,
            "truncated": False,
            "matches": [],
        }


def test_find_counts_overlaps_and_marks_truncated_results(checker):
    key = "0000.0001v1"
    text = "A" * 30
    result = checker.find_anchors({key: [text]}, key, "AAAA")
    assert result["status"] == "ambiguous" and result["truncated"]
    assert result["match_count"] == 27
    assert [a["start"] for a in result["matches"]] == list(range(20))
    original = "左  A+B.\r\n\t [例] 右"
    result = checker.find_anchors({key: [original]}, key, "A+B. [例]")
    (match,) = result["matches"]
    assert (match["start"], match["end"]) == (3, len(original) - 2)
    checker.Anchor.model_validate(match).check({key: [original]})


def test_find_requires_a_specific_quote_and_valid_scope(checker, tmp_path, capsys):
    case, paths = inputs(checker, tmp_path)
    args = cli_args(tmp_path, case, paths)
    key = case.papers[0].arxiv
    for extra, message in (
        (["--find", key, " \n "], "空白"),
        (["--find", key, " A  B C "], "过短"),
        (["--find", "0000.0000v1", "Heading"], "论文标识"),
        (["--find", key, "Heading", "--on-page", "0"], "页码"),
        (["--find", key, "Heading", "--on-page", "3"], "页码"),
        (["--page", key, "2", "--on-page", "2"], "仅可与 --find"),
    ):
        with pytest.raises(SystemExit, match="2"):
            checker.main([*args, *extra])
        output = capsys.readouterr()
        assert not output.out and message in output.err


def test_pdf_versions_order_and_evidence_boundaries(checker, tmp_path):
    case, paths = inputs(checker, tmp_path)
    for files in (paths[:1], paths[::-1]):
        with pytest.raises(ValueError):
            checker.load_pages(case, files)
    pages = checker.load_pages(case, paths)
    paths[0].write_bytes(pdf("Changed"))
    with pytest.raises(ValueError, match="原件摘要"):
        checker.load_pages(case, paths)
    anchor = dict(arxiv=case.papers[0].arxiv, page=2, start=0, end=7, quote="Heading")
    assert checker.Anchor(**anchor).check(pages) == sha256(b"Heading").hexdigest()
    for change in (
        {"page": 1},
        {"page": 3},
        {"page": 0},
        {"page": True},
        {"start": -1},
        {"start": 7},
        {"end": 999},
        {"end": 6},
        {"arxiv": "0000.0000v1"},
        {"quote": None},
        {"quote": " Heading"},
        {"excerpt_sha256": "0" * 64},
        {"start": 7, "end": 8, "quote": "\n"},
    ):
        with pytest.raises(ValueError):
            checker.Anchor(**(anchor | change)).check(pages)


def test_missing_manual_fields_or_incomplete_coverage_rejected(checker, tmp_path):
    case, paths = inputs(checker, tmp_path)
    pages = checker.load_pages(case, paths)
    evidence = [dict(arxiv=p.arxiv, page=2, start=0, end=7, quote="Heading") for p in case.papers]
    facts = [dict(text="fixture", evidence=[a]) for a in evidence]
    condition = dict(text="fixture", evidence=evidence, comparable=True)
    data = dict(
        case=case.model_dump(),
        extraction_version=checker.EXTRACTION_VERSION,
        reviewer_id="test-only",
        status="human_reviewed",
        facts=facts,
        conditions=[condition],
    )
    for change in (
        {"status": "draft"},
        {"reviewer_id": " "},
        {"extraction_version": 0},
        {"case": {**data["case"], "question": "other question"}},
        {"facts": facts[:1]},
        {"facts": [{"text": "fixture", "evidence": evidence}]},
        {"conditions": []},
        {"conditions": [condition | {"text": " "}]},
        {"conditions": [condition | {"comparable": "false"}]},
        {"conditions": [condition | {"evidence": evidence[:1]}]},
    ):
        with pytest.raises(ValueError):
            checker.check(case, pages, json.dumps(data | change).encode())
