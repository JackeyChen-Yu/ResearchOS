"""Only synthetic plans, temporary archives and distribution metadata. No model is loaded."""

import json
from importlib.metadata import PackageNotFoundError
from pathlib import Path

import pytest
from test_batch_control import batch
from test_compare_live_runs import archive, change
from test_compare_live_runs import tool as tool
from test_phase2_live import settings
from test_phase4_evaluation import dataset as dataset

from researchos.evaluation import quality
from researchos.evaluation.batch import check_plan, digest_json, read_plan, save_plan
from researchos.tools import embedding, inference, reranker
from researchos.tools.hybrid import profile


def test_only_neural_modes_read_optional_distribution_metadata(monkeypatch):
    def missing(name):
        raise PackageNotFoundError(name)

    monkeypatch.setattr(inference, "version", lambda _: pytest.fail("unnecessary metadata"))
    for mode in ("baseline", "bm25"):
        assert inference.inference_fields(mode) == {}
        assert inference.inference_status(mode, None) == "not_applicable"
    monkeypatch.setattr(inference, "version", missing)
    data = inference.inference_fields("rerank")["inference"]
    assert data["engine"] == "CPUExecutionProvider" and data["intra_op_num_threads"] == 4
    assert data["runtime"] == dict.fromkeys(("onnxruntime", "tokenizers", "numpy"), "unavailable")
    assert inference.inference_status("rerank", data) == "runtime_unavailable"
    assert data["embedding"]["batch_size"] == embedding.BATCH
    assert data["reranker"]["batch_size"] == reranker.BATCH
    assert data["embedding"]["length_buckets"] == "ascending_passage_characters"
    assert data["reranker"]["length_buckets"] == "ascending_passage_characters"
    assert "inference" not in profile("rerank")
    for mode in ("rrf", "embedding"):
        assert "reranker" not in inference.inference_fields(mode)["inference"]


def test_archived_inference_is_strict_and_does_not_replay_private_fields():
    config = inference.inference_fields("rrf")["inference"]
    for mode, value in (
        ("rrf", None),
        ("rrf", dict(config, reranker=None)),
        ("rrf", dict(config, frozen_search=None)),
        ("rrf", dict(config, frozen_search="unknown")),
        ("rrf", dict(config, private="SECRET")),
        ("rrf", dict(config, runtime=dict(config["runtime"], numpy="PRIVATE"))),
        ("rrf", dict(config, embedding=dict(config["embedding"], batch_size=True))),
        ("rerank", config),
        ("baseline", config),
    ):
        with pytest.raises(ValueError, match="本机推理配置") as error:
            inference.recorded_inference(mode, {"inference": value})
        assert "SECRET" not in str(error.value) and "PRIVATE" not in str(error.value)


def test_neural_batch_drift_and_read_only_compatibility(dataset, tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "benchmarks"))
    from check_qasper_batch import validate_plan

    path = tmp_path / "plan.json"
    plan = batch(dataset, retrieval="rerank")
    save_plan(path, plan)
    assert validate_plan(dataset, plan) == "rerank"
    monkeypatch.setattr(reranker, "BATCH", reranker.BATCH + 1)
    current = batch(dataset, retrieval="rerank")
    assert current["batch_sha256"] != plan["batch_sha256"]
    with pytest.raises(ValueError, match="inference"):
        check_plan(path, current)
    with pytest.raises(ValueError, match="预算"):
        validate_plan(dataset, plan)
    assert validate_plan(dataset, read_plan(path), archived=True) == "rerank"
    monkeypatch.setattr(embedding, "local_encoder", lambda _: pytest.fail("model"))
    with pytest.raises(ValueError, match="预算预览"):
        quality.evaluate(
            tmp_path / "out",
            dataset,
            dataset.tasks,
            ("A1", "F"),
            mode="live",
            retrieval="rerank",
            suite="frozen",
            settings=settings(),
            seed=1,
            repeats=1,
            expected_batch_sha256=plan["batch_sha256"],
        )
    assert not (tmp_path / "out").exists()
    del plan["inference"], plan["batch_sha256"]
    path.write_text(json.dumps(dict(plan, batch_sha256=digest_json(plan))))
    assert validate_plan(dataset, read_plan(path), archived=True) == "rerank"
    with pytest.raises(ValueError, match="inference"):
        check_plan(path, current)
    plan["inference"] = {}
    path.write_text(json.dumps(dict(plan, batch_sha256=digest_json(plan))))
    with pytest.raises(ValueError, match="预算"):
        read_plan(path)


def test_pair_requires_same_shared_runtime_and_pinned_manifest(tool, tmp_path, monkeypatch):
    monkeypatch.setattr(inference, "version", lambda _: "1.2.3")
    left = archive(tmp_path / "left", "rrf", bound=True)
    right = archive(tmp_path / "right", "rerank", bound=True)
    result = tool.compare(left, right)
    assert result["unavailable_controls"] == []
    assert result["candidate"]["inference_status"] == "recorded"
    assert "reranker" in result["candidate"]["inference"]
    assert "reranker" not in result["baseline"]["inference"]
    monkeypatch.setattr(inference, "version", lambda _: "1.2.4")
    other = archive(tmp_path / "other", "embedding", bound=True)
    with pytest.raises(ValueError, match="本机推理配置"):
        tool.compare(left, other)
    change(left, **inference.inference_fields("rrf"))
    with pytest.raises(ValueError, match="摘要"):
        tool.compare(left, right)


def test_grouping_is_bound_to_new_neural_plans_and_compared_on_both_sides(
    tool, tmp_path, monkeypatch
):
    from researchos.evaluation import batch as plans

    current = archive(tmp_path / "current", "rrf", bound=True)
    plan = read_plan(current / "batch.json")
    assert plan["inference"]["frozen_search"] == "group-equal-inputs-v1"
    # Build a fully bound pre-grouping archive, including its own journal.
    monkeypatch.setattr(
        plans, "inference_fields", lambda mode, **_: inference.inference_fields(mode)
    )
    older = archive(tmp_path / "older", "rerank", bound=True)
    assert "frozen_search" not in read_plan(older / "batch.json")["inference"]
    for left, right in ((current, older), (older, current)):
        with pytest.raises(ValueError, match="本机推理配置"):
            tool.compare(left, right)


def test_untracked_neural_pairs_explicitly_unknown(tool, tmp_path):
    left = archive(tmp_path / "left", "embedding")
    right = archive(tmp_path / "right", "rrf")
    result = tool.compare(left, right)
    assert "inference" in result["unavailable_controls"]
    assert result["baseline"]["inference_status"] == "legacy_unknown"
    assert result["candidate"]["inference"] is None
    change(left, **inference.inference_fields("embedding"))
    with pytest.raises(ValueError, match="本机推理配置"):
        tool.compare(left, right)
