"""Local study updates use exported synthetic records and never contact a provider."""

import json
from datetime import UTC, datetime
from uuid import uuid4

import pytest

from researchos.cli import main
from researchos.contracts import (
    Claim,
    Paper,
    Plan,
    Report,
    ReportDraft,
    Request,
    Review,
    SearchArgs,
    Task,
    TaskResult,
)
from researchos.evidence.ledger import Ledger
from researchos.evidence.report import references
from researchos.research_update import ResearchUpdate, compare_runs, export_bibtex
from researchos.service import run_offline
from researchos.storage import write_json, write_jsonl
from researchos.tools.local import LocalCorpus, default_corpus
from researchos.topic_registry import read_registry


def test_cli_does_not_disclose_paths_or_replace_existing_bibliography(tmp_path, capsys):
    before, after = archive(tmp_path, 1), archive(tmp_path, 2)
    target = tmp_path / "PRIVATE-DRAFT.bib"
    target.write_text("keep")
    assert (
        main(
            [
                "research-update",
                "--before",
                str(before),
                "--after",
                str(after),
                "--bibtex",
                str(target),
            ]
        )
        == 2
    )
    error = capsys.readouterr().err
    assert "书目文件已存在" in error and "PRIVATE" not in error and str(tmp_path) not in error
    assert target.read_text() == "keep"


def archive(
    tmp_path, day, *, version="v1", review=True, change_text=False, later_metadata=False, **updates
):
    directory = tmp_path / str(uuid4())
    directory.mkdir()
    request = Request.model_validate(
        {"mode": "live", "question": "Synthetic research", "topic_study": True} | updates
    )
    ledger = Ledger()

    def register(name, text, *, arxiv=None, edition=None, title=None):
        return ledger.register_paper(
            "find",
            Paper(
                title=title or name,
                authors=("Lee & Chen",) if name == "A" else (),
                canonical_url=(
                    f"https://arxiv.org/abs/{arxiv}{edition or ''}"
                    if arxiv
                    else f"https://doi.org/10.5555/{name}"
                ),
                doi=f"10.5555/{name}",
                arxiv_id=arxiv,
                version=edition,
                published_at=datetime(2020, 1, 1, tzinfo=UTC) if name == "A" else None,
                abstract=text,
                provider="search_arxiv" if arxiv else "search_openalex",
            ),
        )

    baseline = "Changed test protocol." if change_text else "Synthetic result."
    a = register("A", baseline, title="A%} & B_{C} \\input{demo}\n@misc{bogus")
    b = register(
        "B",
        "Same title, another experiment.",
        arxiv="9912.99991",
        edition=None if later_metadata else version,
    )
    if later_metadata:
        register("B", None, arxiv="9912.99991", edition=version)
    assert a and b
    cited = [a, b]
    reviews = []
    if day == 1:
        register("old", "Earlier material")
    else:
        # Same work and text now observed through two providers. The arXiv
        # alias changes the registry key, but not the number of independent works.
        register("A", baseline, arxiv="9912.99992")
        c = register("C", "Opposite result.")
        assert c
        cited.append(c)
        if review:
            reviews.append(
                Review(
                    task_id="find",
                    verdict="conflict",
                    summary="Contrasting evidence",
                    support_ids=(a,),
                    counter_ids=(c,),
                    stop_recommendation=True,
                )
            )
    register("lead", None)
    draft = ReportDraft(
        summary_claims=tuple(
            Claim(claim_id=f"result-{n}", text=f"Text {n}", kind="fact", evidence_ids=(key,))
            for n, key in enumerate(cited)
        ),
        limitations=(Claim(claim_id="limits", text="Scope", kind="limitation", evidence_ids=(a,)),),
    )
    report = Report(
        **draft.model_dump(),
        mode=request.mode,
        question=request.question,
        title="Fixture",
        status="completed",
        stop_reason="evidence_sufficient",
        references=references(draft, ledger),
        leads=ledger.leads(),
        publication_dates=request.publication_dates,
    )
    plan = Plan(
        version=1,
        tasks=(
            Task(
                id="find",
                objective="find",
                acceptance="evidence",
                query=SearchArgs(terms=("synthetic",)),
                search_intent="counterexample",
            ),
        ),
    )
    result = TaskResult(task_id="find", status="completed", evidence_ids=tuple(ledger.evidence))
    write_json(
        directory / "manifest.json",
        {
            "run_id": directory.name,
            "mode": request.mode,
            "status": "completed",
            "retrieval": "online_papers",
            "finished_at": datetime(2025, 1, day, tzinfo=UTC).isoformat(),
        },
    )
    write_json(directory / "request.json", request.model_dump(mode="json"))
    write_json(directory / "report.json", report.model_dump(mode="json"))
    write_json(directory / "plan_versions.json", [plan.model_dump(mode="json")])
    write_json(directory / "task_results.json", {"find": result.model_dump(mode="json")})
    write_jsonl(directory / "sources.jsonl", ledger.sources.values())
    write_jsonl(directory / "snapshots.jsonl", ledger.snapshots.values())
    write_jsonl(directory / "evidence.jsonl", ledger.evidence.values())
    write_jsonl(directory / "reviews.jsonl", reviews)
    return directory


def limited_archive(tmp_path, day, results, *, metadata=False):
    """Create a synthetic export with planned tasks and no citable passage."""
    directory = archive(tmp_path, day)
    report = Report.model_validate_json((directory / "report.json").read_bytes())
    leads = report.leads if metadata else ()
    empty = Report(
        title=report.title,
        question=report.question,
        mode=report.mode,
        status="insufficient_evidence",
        stop_reason="model_budget",
        leads=leads,
    )
    manifest = json.loads((directory / "manifest.json").read_bytes())
    write_json(directory / "manifest.json", manifest | {"status": empty.status})
    write_json(directory / "report.json", empty.model_dump(mode="json"))
    (plan,) = json.loads((directory / "plan_versions.json").read_bytes())
    (task,) = plan["tasks"]
    rows = {}
    for n, (status, reason) in enumerate(results):
        key = f"find-{n}"
        rows[key] = TaskResult(
            task_id=key,
            status=status,
            reason=reason,
            source_ids=tuple(s.source_id for s in leads) if status == "empty" else (),
        ).model_dump(mode="json")
    plan["tasks"] = [task | {"id": key} for key in rows]
    write_json(directory / "plan_versions.json", [plan])
    write_json(directory / "task_results.json", rows)
    write_jsonl(directory / "sources.jsonl", leads)
    for name in ("snapshots", "evidence", "reviews"):
        write_jsonl(directory / f"{name}.jsonl", ())
    return directory


def test_failed_baseline_preserves_work_deltas_and_warns_about_first_detection(tmp_path, capsys):
    old = limited_archive(tmp_path, 1, [("failed", "timeout")] * 3 + [("failed", "http_429")])
    new = archive(tmp_path, 2)
    assert main(["research-update", "--before", str(old), "--after", str(new)]) == 0
    data = json.loads(capsys.readouterr().out)
    earlier, later = data["before_health"], data["after_health"]
    assert earlier["status"] == "insufficient_evidence" and earlier["stop_reason"] == "model_budget"
    assert earlier["outcome"] == "failed" and earlier["failed_tasks"] == 4
    assert earlier["failure_reasons"] == {"timeout": 3, "http_429": 1}
    assert earlier["evidence_count"] == earlier["abstract_count"] == earlier["work_count"] == 0
    assert later["status"] == "completed" and later["outcome"] == "with_evidence"
    assert later["work_count"] == len(data["added"]) == 4
    assert later["abstract_count"] == len(read_registry(new).evidence)
    assert not data["challenges"] and data["bibtex_entries"] == 3
    (notice,) = data["warnings"]
    assert "前次" in notice and "首次检出" in notice and "新发表" in notice

    # Archived v1 deltas lacked health fields. Never invent a failed baseline for them.
    legacy = {
        k: v for k, v in data.items() if k not in ("before_health", "after_health", "warnings")
    }
    saved = ResearchUpdate.model_validate(legacy)
    assert saved.before_health is saved.after_health is None and not saved.warnings
    assert saved.model_dump(mode="json") == legacy


@pytest.mark.parametrize(
    ("rows", "outcome", "message"),
    [
        ([("empty", None)], "no_hits", "没有命中"),
        ([("empty", None), ("failed", "timeout")], "no_hits", "部分检索失败"),
        ([("skipped", "tool_budget")], "not_run", "没有已执行"),
        ([("failed", "unknown_operation")], "unconfirmed", "未确认"),
        ([("failed", "untrusted detail")], "failed", "均未成功"),
    ],
)
def test_limited_current_search_warns_against_inferring_withdrawal(
    tmp_path, rows, outcome, message
):
    result = compare_runs(archive(tmp_path, 1), limited_archive(tmp_path, 2, rows))
    health = result.after_health
    assert health.outcome == outcome and health.work_count == 0
    assert health.failed_tasks + health.empty_tasks + health.skipped_tasks == len(rows)
    assert result.not_rediscovered and not result.added and not result.bibtex_entries
    (notice,) = result.warnings
    assert "本次" in notice and message in notice and "撤稿" in notice
    assert "untrusted detail" not in result.model_dump_json()


def test_metadata_survives_without_becoming_abstract_evidence(tmp_path):
    old = limited_archive(tmp_path, 1, [("empty", None)], metadata=True)
    new = limited_archive(tmp_path, 2, [("failed", "timeout")])
    result = compare_runs(old, new)
    assert result.before_health.outcome == "metadata_only"
    assert result.before_health.work_count == 1 and result.before_health.abstract_count == 0
    assert result.before_health.empty_tasks == 1 and result.before_health.failed_tasks == 0
    assert len(result.not_rediscovered) == 1 and len(result.warnings) == 2
    assert "仅有题录" in result.warnings[0] and "首次检出" in result.warnings[0]
    later = limited_archive(tmp_path, 3, [("empty", None)], metadata=True)
    detected = compare_runs(new, later)
    assert len(detected.added) == 1 and not detected.added[0].added_evidence_ids
    assert not detected.bibtex_entries and "首次检出题录" in detected.warnings[1]


def test_failed_task_does_not_erase_partial_evidence(tmp_path):
    old = archive(tmp_path, 1)
    new = archive(tmp_path, 2)
    (plan,) = json.loads((new / "plan_versions.json").read_bytes())
    plan["tasks"].append(plan["tasks"][0] | {"id": "second"})
    rows = json.loads((new / "task_results.json").read_bytes())
    rows["second"] = {"task_id": "second", "status": "failed", "reason": "timeout"}
    write_json(new / "plan_versions.json", [plan])
    write_json(new / "task_results.json", rows)
    comparison = compare_runs(old, new)
    assert comparison.after_health.outcome == "with_evidence"
    assert comparison.after_health.completed_tasks == comparison.after_health.failed_tasks == 1
    assert comparison.added and comparison.challenges and comparison.bibtex_entries == 3
    assert "部分检索失败" in comparison.warnings[0]


def test_bridged_duplicate_new_evidence_and_conflicting_work(tmp_path):
    old = archive(tmp_path, 1)
    new = archive(tmp_path, 2, version="v2")
    saved = {f: f.read_bytes() for d in (old, new) for f in d.iterdir()}
    bib = tmp_path / "result.bib"
    result = compare_runs(old, new, bibtex=bib)
    assert not result.warnings
    assert [item.work_id for item in result.added] == ["doi:10.5555/c"]
    assert [item.work_id for item in result.not_rediscovered] == ["doi:10.5555/old"]
    assert len(result.repeated) == 2
    a = next(w for w in result.repeated if "doi:10.5555/a" in w.before_ids)
    assert a.after_ids == ("arxiv:9912.99992",)
    assert a.added_evidence_ids == ()
    (b,) = result.revised
    assert b.before_versions == ("arxiv:v1",)
    assert b.after_versions == ("arxiv:v2",)
    assert b.prior_claim_ids == ("result-1",)
    assert len(b.added_evidence_ids) == 1
    (challenge,) = result.challenges
    assert challenge.counter_evidence_id == result.added[0].added_evidence_ids[0]
    assert challenge.prior_claim_ids == ("result-0",)
    assert not result.unlinked_counter_ids
    assert all(path.read_bytes() == data for path, data in saved.items())
    text = bib.read_text(encoding="utf-8")
    assert text == export_bibtex(read_registry(new))
    assert text.count("@misc{") == result.bibtex_entries == 3
    assert text.count("author =") == text.count("year =") == 1
    assert "doi = {10.5555/a}" in text
    assert "lead" not in text and "9912.99991v2" in text and "9912.99991v1" not in text
    assert r"Lee \& Chen" in text and r"A\%\textbraceright{}" in text
    assert r"\input" not in text and "@misc{bogus" not in text
    with pytest.raises(FileExistsError):
        compare_runs(old, new, bibtex=bib)
    for path in (old / "x.bib", new / "x.bib", tmp_path / "other.json"):
        with pytest.raises(ValueError, match="运行目录之外"):
            compare_runs(old, new, bibtex=path)
        assert not path.exists()


def test_unlinked_counter_and_intent_are_not_imputed_to_a_previous_claim(tmp_path):
    old = archive(tmp_path, 1)
    changed = archive(tmp_path, 2, change_text=True)
    result = compare_runs(old, changed)
    assert not result.challenges and len(result.unlinked_counter_ids) == 1
    assert not result.revised  # A changed abstract does not prove a new publication version.
    without_review = archive(tmp_path, 3, review=False)
    unreviewed = compare_runs(old, without_review)
    assert not unreviewed.challenges and not unreviewed.unlinked_counter_ids
    repeated = compare_runs(without_review, archive(tmp_path, 4))
    assert not repeated.challenges and not repeated.added


@pytest.mark.parametrize(
    "changes",
    [
        {"user_id": "elsewhere"},
        {"project_id": "other-project"},
        {"question": "Changed question"},
        {"publication_years": (2020, 2021)},
        {"publication_dates": ("2020-01-01", "2021-01-01")},
        {"paper_sources": ("search_arxiv",)},
        {"topic_study": False, "mode": "papers"},
    ],
)
def test_incompatible_studies_cannot_be_compared_or_exported(tmp_path, changes):
    old = archive(tmp_path, 1)
    other = archive(tmp_path, 2, **changes)
    target = tmp_path / "invalid.bib"
    with pytest.raises(ValueError, match="筛选范围"):
        compare_runs(old, other, bibtex=target)
    assert not target.exists()


def test_rejects_reversed_and_stale_runs_and_accepts_actual_graph_exports(tmp_path, capsys):
    request = Request(question="甲和乙哪个更好？请检查实验条件是否一致。")
    corpus = LocalCorpus.load(default_corpus())
    old, new = (run_offline(request, corpus, tmp_path).directory for _ in range(2))
    assert main(["research-update", "--before", str(old), "--after", str(new)]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["bibtex_entries"] == 0
    assert result["before_health"]["abstract_count"] == 0
    assert result["before_health"]["outcome"] == "with_evidence" and not result.get("warnings")
    assert result["repeated"] and not result["added"] and not result["challenges"]
    with pytest.raises(ValueError):
        compare_runs(old, old)
    with pytest.raises(ValueError):
        compare_runs(new, old)
    path = new / "request.json"
    broken = json.loads(path.read_bytes())
    broken.pop("user_id")
    write_json(path, broken)
    with pytest.raises(ValueError, match="清单"):
        compare_runs(old, new)


def test_citation_usage_counts_work_once_by_claim_kind(tmp_path):
    old = archive(tmp_path, 1)
    new = archive(tmp_path, 2)
    path = new / "report.json"
    report = json.loads(path.read_bytes())
    first, second, third = report["summary_claims"]
    first["kind"] = "inference"  # Also cited in a limitation.
    second["kind"] = "limitation"  # Claim kind takes precedence over section.
    third["kind"] = "proposal"
    report["limitations"].append(third | {"claim_id": "more-limits", "kind": "limitation"})
    write_json(path, report)

    result = compare_runs(old, new)
    earlier, later = result.before_health, result.after_health
    # The first run also contains an uncited abstract and a metadata-only lead.
    assert earlier.work_count == 4 and earlier.cited_work_count == 2
    assert earlier.fact_or_inference_work_count == 2 and earlier.limitation_only_work_count == 0
    # Proposal + limitation belongs only to the total. Every cited edition still exports.
    assert later.work_count == 4 and later.cited_work_count == result.bibtex_entries == 3
    assert later.fact_or_inference_work_count == 1 and later.limitation_only_work_count == 1
    assert not result.warnings


def test_historical_health_distinguishes_missing_citation_counts_from_zero(tmp_path):
    old = limited_archive(tmp_path, 1, [("empty", None)], metadata=True)
    new = archive(tmp_path, 2)
    data = compare_runs(old, new).model_dump(mode="json")
    for key in ("cited_work_count", "fact_or_inference_work_count", "limitation_only_work_count"):
        assert data["before_health"].pop(key) == 0
        del data["after_health"][key]
    restored = ResearchUpdate.model_validate(data)
    for health in (restored.before_health, restored.after_health):
        assert health.cited_work_count is None
        assert health.fact_or_inference_work_count is None
        assert health.limitation_only_work_count is None
    assert restored.model_dump(mode="json") == data
