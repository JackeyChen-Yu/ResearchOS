"""Only generated fixtures. Never read an experiment directory or start a provider."""

import json
from dataclasses import replace

import pytest
from pydantic import SecretStr
from test_phase2_live import settings
from test_phase4_evaluation import dataset as dataset

from researchos.evaluation.batch import digest_json, preview, read_plan, save_plan
from researchos.persistence.redact import Redactor


def plan(dataset, *, judge=False, tasks=None, config=None):
    return preview(
        dataset,
        tasks or dataset.tasks,
        ("F",),
        suite="frozen",
        seed=4,
        repeats=2,
        retrieval="baseline",
        settings=config,
        judge=judge,
    )


def replace_passage(dataset, **changes):
    key = dataset.tasks[0].corpus_id
    corpus = dataset.corpora[key]
    docs = (corpus.documents[0].model_copy(update=changes), *corpus.documents[1:])
    return replace(dataset, corpora={key: corpus.model_copy(update={"documents": docs})})


@pytest.mark.parametrize("field", ["question", "title", "text", "tags"])
def test_screen_before_launch_without_echoing_content(dataset, field):
    private = "/tmp/synthetic-unpublished"
    if field == "question":
        dataset = replace(dataset, tasks=(dataset.tasks[0].model_copy(update={field: private}),))
    else:
        dataset = replace_passage(dataset, **{field: (private,) if field == "tags" else private})
    with pytest.raises(ValueError, match="脱敏") as error:
        plan(dataset)
    assert private not in str(error.value) and "synthetic" not in str(error.value)


def test_bound_plan_rechecks_settings_without_including_values(dataset):
    token = "fixture-only-credential"
    dataset = replace_passage(dataset, text="Excerpt mentioning " + token)
    assert plan(dataset)["batch_sha256"] is None
    config = settings().model_copy(update={"llm_api_key": SecretStr(token)})
    with pytest.raises(ValueError, match="冻结语料") as error:
        plan(dataset, config=config)
    assert token not in str(error.value)


def test_scan_selected_corpus_once_even_for_repeated_questions(dataset, monkeypatch):
    first = dataset.tasks[0]
    second = first.model_copy(update={"id": "other"})
    third = first.model_copy(
        update={"id": "unselected", "corpus_id": "other", "question": "/tmp/excluded"}
    )
    corpus = replace_passage(dataset, text="/tmp/hidden").corpora[first.corpus_id]
    dataset = replace(
        dataset, tasks=(first, second, third), corpora={**dataset.corpora, "other": corpus}
    )
    calls = []
    original = Redactor.text

    def count(self, text):
        if text == "A pooling layer.":
            calls.append(text)
        return original(self, text)

    monkeypatch.setattr(Redactor, "text", count)
    assert plan(dataset, tasks=(first, second))["attempts"] == 4
    assert len(calls) == 1
    with pytest.raises(ValueError, match="缺少冻结语料"):
        plan(replace(dataset, corpora={}), tasks=(first,))


@pytest.mark.parametrize("judge", [False, True])
def test_budget_scope_and_unknown_judge_tokens(dataset, tmp_path, judge):
    data = plan(dataset, judge=judge, config=settings())
    total = dataset.tasks[0].max_tokens * 2
    assert data["max_estimated_tokens"] == total
    assert data["max_total_estimated_tokens"] == (None if judge else total)
    assert data["max_judge_estimated_tokens"] == (None if judge else 0)
    assert (
        data["max_total_model_requests"] == data["max_model_requests"] + data["max_judge_requests"]
    )
    file = tmp_path / "plan.json"
    save_plan(file, data)
    assert read_plan(file) == data
    for change in (
        {"max_judge_estimated_tokens": False},
        {"max_total_estimated_tokens": 0},
        {"estimated_token_scope": "all"},
        {"max_estimated_tokens": True},
    ):
        fields = {k: v for k, v in data.items() if k != "batch_sha256"} | change
        file.write_text(json.dumps({**fields, "batch_sha256": digest_json(fields)}))
        with pytest.raises(ValueError, match="预算"):
            read_plan(file)
