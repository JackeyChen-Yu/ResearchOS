"""No live archive, model, or network is needed for replay boundary tests."""

import json
import runpy
import sys
from dataclasses import replace
from hashlib import sha256
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from researchos.contracts import SearchArgs, Task, TaskResult
from researchos.evidence.ledger import Ledger
from researchos.persistence.library import page_documents
from researchos.tools.local import Ranking
from researchos.tools.pdf_index import PDFIndex

type Module = dict[str, Any]
FOLDER = Path(__file__).resolve().parents[1] / "examples/phase13"


@pytest.fixture()
def module(monkeypatch: pytest.MonkeyPatch) -> Module:
    monkeypatch.syspath_prepend(str(FOLDER))
    return runpy.run_path(str(FOLDER / "scoped_replay.py"))


@pytest.mark.parametrize(("name", "total"), [("contrast", 10), ("summary", 8)])
def test_only_bound_archives_and_complete_locator_lists(
    module: Module, name: str, total: int
) -> None:
    case, receipt, labels = module["registration"](name)
    assert len(labels) == len(set(labels.values())) == total
    if name == "contrast":
        original = json.loads((FOLDER / "contrast-targets.json").read_bytes())["locations"]
        assert json.loads(json.dumps(labels)) == original
    else:
        assert labels == module["LOCATORS"]
    assert case["order"][-1] == "v15"
    assert receipt["runs"]["v15"]["usage"]["rounds"] == 2


@pytest.mark.parametrize("field", ["registration", "receipt", "targets_sha256"])
def test_mixed_case_receipt_or_targets_are_rejected(
    module: Module, field: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    records = module["BINDINGS"]
    mixed = replace(records["contrast"], **{field: getattr(records["summary"], field)})
    monkeypatch.setitem(records, "contrast", mixed)
    with pytest.raises(ValueError):
        module["registration"]("contrast")


def test_changed_objective_cannot_share_an_unchanged_trace(module: Module, tmp_path: Path) -> None:
    parts = []
    for filename in module["INPUTS"]:
        payload = json.dumps([filename]).encode()
        (tmp_path / filename).write_bytes(payload)
        parts.append(sha256(payload).digest())
    binding = replace(
        module["BINDINGS"]["summary"], inputs_sha256=sha256(b"".join(parts)).hexdigest()
    )
    verify = module["verify_inputs"]
    verify(tmp_path, binding)
    (tmp_path / "plan_versions.json").write_text("[]", encoding="utf-8")
    with pytest.raises(ValueError):
        verify(tmp_path, binding)


def test_equal_pool_allows_reordering_but_not_new_candidates_or_limits(module: Module) -> None:
    check = module["check_pool"]
    a, b, c, d = ("ev-" + key * 16 for key in "abcd")
    rank = Ranking(method="pdf_bm25", candidate_ids=(a, b, c), returned_ids=(a,), limit=1)
    check(rank, rank.model_copy(update={"candidate_ids": (c, b, a), "returned_ids": (c,)}))
    for update in (
        {"method": "lexical"},
        {"candidate_ids": (a, b, d)},
        {"candidate_ids": (a, b, b, c)},
        {"limit": 2, "returned_ids": (a, b)},
        {"returned_ids": (b,)},
        {"returned_ids": ()},
    ):
        with pytest.raises(ValueError):
            check(rank, rank.model_copy(update=update))


def test_invalid_archive_cli_returns_no_private_details(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    path = FOLDER / "scoped_replay.py"
    monkeypatch.syspath_prepend(str(FOLDER))
    missing = str(tmp_path / "do-not-expose")
    monkeypatch.setattr(
        sys, "argv", [str(path), "--case", "summary", "--v15", missing, "--pdfs", missing]
    )
    with pytest.raises(SystemExit) as error:
        runpy.run_path(str(path), run_name="__main__")
    captured = capsys.readouterr()
    assert error.value.code == 2
    assert not captured.out and "do-not-expose" not in captured.err
    assert not list(tmp_path.iterdir())


def test_visible_result_diagnostic_does_not_double_count_or_publish_ids(module: Module) -> None:
    compare = module["compare"]
    labels = {"moco_result_text": "secret-a", "moco_result_table": "secret-b", "other": "secret-c"}
    result = compare(labels, (2, {"secret-c", "noise"}), (2, {"secret-a", "secret-b"}))
    assert not result["v15"]["moco_result_either"]
    assert result["v16"]["moco_result_either"]
    assert result["v16"]["count"] == 2
    assert "secret" not in json.dumps(result)
    assert "noise" not in json.dumps(result)
    for left, right in (
        ((2, {"a"}), (3, {"a"})),
        ((2, {"a"}), (2, {"a", "b"})),
        ((1, {"a", "b"}), (1, {"a", "b"})),
    ):
        with pytest.raises(ValueError):
            compare(labels, left, right)
    with pytest.raises(ValueError):
        compare({"alias": "a", "another": "a"}, (1, {"a"}), (1, {"a"}))


def test_preselection_cannot_see_a_later_supplement(module: Module) -> None:
    docs = [
        doc
        for key, word in (("a", "marble"), ("b", "silver"))
        for doc in page_documents(key * 32, key, key * 64, [word])
    ]
    index = PDFIndex(docs)
    report = SimpleNamespace(study_papers=[SimpleNamespace(library_id=k * 32) for k in "ab"])
    locate = module["locate"]
    labels = locate(index, report, {"early": (0, 1, 0), "late": (1, 1, 0)})
    with pytest.raises(ValueError):
        locate(index, report, {"bad": (1, 1, 1)})
    with pytest.raises(ValueError):
        locate(index, report, {"two": (0, 1, 0), "same": (0, 1, 0)})

    ledger = Ledger()
    rows = []
    for number, word in enumerate(("marble", "silver"), 1):
        query = SearchArgs(terms=(word,), match="any", limit=2)
        task = Task(id=word, objective="Find the material", acceptance="", query=query)
        ranked = index.search_ranked(query)
        ids = tuple(ledger.register_pdf(task.id, hit) for hit in ranked.hits)
        rows.append(
            (
                number,
                task,
                TaskResult(
                    task_id=task.id,
                    status="completed",
                    evidence_ids=ids,
                    relevance_ranks=ranked.ranking.relevance_ranks,
                ),
            )
        )
    for scoped in (False, True):
        pick = module["preselect"]
        assert pick(ledger, rows, "Materials", 1, scoped)[1] == {labels["early"]}
        assert pick(ledger, rows, "Materials", 2, scoped)[1] == set(labels.values())
