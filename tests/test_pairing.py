"""Artificial fixtures for task linkage and paired sampling. No saved runs or papers."""

import json
from pathlib import Path
from random import Random
from statistics import quantiles

import pytest
from pydantic import HttpUrl

from researchos.config import Settings
from researchos.evaluation.batch import (
    check_plan,
    digest_json,
    group_index,
    preview,
    read_plan,
    save_plan,
)
from researchos.evaluation.dataset import FILES, Corpus, DatasetManifest, FrozenDataset, PublicTask
from researchos.evaluation.pairing import paired_success, paper_groups
from researchos.tools.local import Fixture


def dataset(root: Path) -> FrozenDataset:
    links = [
        ("private-a", "p1"),
        ("paper-v1", "p2"),
        ("private-b", "p3"),
        ("private-a", "p3"),  # Links 1 and 3 after both have already been visited.
        ("paper-v2", "p4"),
        ("arXiv:2001.12345v1", "p5"),
        ("private-c", "p6"),
        ("private-d", "p7"),
        ("private-e", "2001.12345v9"),
        ("private-f", "p8"),
    ]
    tasks = tuple(
        PublicTask(
            id=f"private-{100 - i}",
            topic_group=topic,
            split="frozen",
            category="fact_check",
            question=f"Private question {i}",
            corpus_id=corpus,
        )
        for i, (topic, corpus) in enumerate(links)
    )
    sources = {
        "p6": "https://arxiv.org/pdf/2001.12345v2.pdf",
        "p7": "https://doi.org/10.48550/arXiv.2001.12345",
    }
    corpora = {}
    for _, key in links:
        text_id = "p2" if key == "p8" else key  # Same frozen snapshot under another ID.
        document = Fixture(
            id="fixture",
            title="Private fixture",
            text=f"Private passage {text_id}.",
            tags=(),
            source_type="paper",
            canonical_url=HttpUrl(sources.get(key, f"https://example.org/{text_id}")),
        )
        corpora[key] = Corpus(id=key, documents=(document,))
    manifest = DatasetManifest(
        version="test-v1",
        sha256={key: "a" * 64 for key in FILES},
        split_counts={"frozen": len(tasks), "dev": 0},
    )
    return FrozenDataset(root, manifest, tasks, corpora)


def test_preview_binds_only_anonymous_components_in_selected_order(tmp_path: Path) -> None:
    data = dataset(tmp_path)
    groups = [1, 2, 1, 1, 3, 4, 4, 4, 4, 2]
    assert paper_groups(data, data.tasks) == groups
    assert paper_groups(data, data.tasks[::-1]) == [1, 2, 2, 2, 2, 3, 4, 4, 1, 4]
    plan = preview(
        data,
        data.tasks,
        ("F", "A1"),
        suite="frozen",
        seed=7,
        repeats=2,
        retrieval="baseline",
        settings=Settings(_env_file=None, llm_model="test"),
        judge=False,
    )
    assert plan["paper_groups"] == groups
    public = json.dumps(plan).lower()
    assert all(s not in public for s in ("private", "arxiv", "2001.12345", "example.org"))
    ids = [task.id for task in data.tasks]
    assert group_index(plan, ids) == dict(zip(ids, groups, strict=True))
    with pytest.raises(ValueError, match="题序"):
        group_index(plan, ids[::-1])
    legacy = {
        k: v for k, v in plan.items() if k not in ("batch_sha256", "paper_groups", "report_files")
    }
    path = tmp_path / "legacy.json"
    save_plan(path, {**legacy, "batch_sha256": digest_json(legacy)})
    assert group_index(read_plan(path), ids) is None
    with pytest.raises(ValueError, match="paper_groups"):
        check_plan(path, plan)
    for i, names in enumerate((None, ["../private"], plan["report_files"][1:], [])):
        fields = {**legacy, "paper_groups": groups, "report_files": names}
        path = tmp_path / f"invalid-files-{i}.json"
        save_plan(path, {**fields, "batch_sha256": digest_json(fields)})
        with pytest.raises(ValueError):
            read_plan(path)
    for i, invalid in enumerate(
        (None, groups[:-1], *([x, *groups[1:]] for x in (True, 1.0, "1", -1, 0, 2)))
    ):
        changed = {**legacy, "paper_groups": invalid}
        path = tmp_path / f"invalid-{i}.json"
        save_plan(path, {**changed, "batch_sha256": digest_json(changed)})
        with pytest.raises(ValueError):
            read_plan(path)


def test_resampling_whole_papers_retains_question_weights_and_all_repeats() -> None:
    # One paper has 10 improved questions. Nineteen others have one tied question each.
    groups = {str(i): max(1, i - 8) for i in range(29)}
    baseline = {(key, repeat): False for key in groups for repeat in (1, 2, 3)}
    candidate = {key: groups[key[0]] == 1 and key[1] != 3 for key in baseline}
    stats = paired_success(baseline, candidate, 41, groups)
    assert stats.paired_groups == 20 and stats.paired_tasks == 29
    assert stats.success_delta_pp == pytest.approx(2000 / 87)
    assert stats.leave_one_group_out_pp == pytest.approx((0, 2000 / 84))
    assert stats.improved_tasks == 10 and stats.tied_tasks == 19
    rng = Random(41)
    draws = [rng.choices(range(20), k=20).count(0) for _ in range(2000)]
    values = [2000 * k / (3 * (20 + 9 * k)) for k in draws]
    limits = quantiles(values, n=40, method="inclusive")
    assert stats.bootstrap_95_pp == pytest.approx((limits[0], limits[-1]))
    reversed_stats = paired_success(candidate, baseline, 41, groups)
    assert reversed_stats.bootstrap_95_pp == pytest.approx((-limits[-1], -limits[0]))
    assert reversed_stats.leave_one_group_out_pp == pytest.approx((-2000 / 84, 0))
    groups["28"] = 19
    small = paired_success(baseline, candidate, 41, groups)
    assert small.paired_groups == 19 and small.bootstrap_95_pp is None
    assert small.bootstrap_status == "insufficient_groups" and small.leave_one_group_out_pp


def test_two_group_sensitivity_and_exact_cancellation_at_zero() -> None:
    groups = {"a": 1, "b": 1, "c": 2}
    original = {(task, repeat): task == "b" for task in groups for repeat in (1, 2, 3)}
    new = {(task, repeat): repeat != 1 if task == "b" else repeat == 1 for task, repeat in original}
    stats = paired_success(original, new, 42, groups)
    assert stats.leave_one_group_out_pp == (0, 100 / 3)
    assert stats.bootstrap_95_pp is None
    with pytest.raises(ValueError, match="分组"):
        paired_success(original, new, 42, {"a": 1, "b": 1})
    del original["a", 3], new["a", 3]
    with pytest.raises(ValueError, match="重复序号"):
        paired_success(original, new, 42, groups)
