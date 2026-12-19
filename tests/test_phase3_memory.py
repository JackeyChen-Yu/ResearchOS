import json
from time import time

import pytest

from researchos.cli import main
from researchos.persistence.memory import DAY, Memory, Scope

QUESTION = "甲和乙哪个更好？请检查实验条件是否一致。"


@pytest.mark.parametrize(
    ("next_scope", "enabled", "override", "change", "expected"),
    [
        (("alice", "one"), True, None, None, 1),
        (("alice", "one"), True, 2, None, 2),
        (("alice", "one"), False, None, None, 18),
        (("bob", "one"), True, None, None, 18),
        (("alice", "two"), True, None, None, 18),
        (("alice", "one"), True, None, "expire", 18),
        (("alice", "one"), True, None, "delete", 18),
    ],
)
def test_two_run_budget_preference_inheritance_override_optin_isolation_and_removal(
    tmp_path, monkeypatch, capsys, next_scope, enabled, override, change, expected
):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("RESEARCHOS_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("ENABLE_LONG_TERM_MEMORY", "true")
    assert (
        main(
            [
                "memory",
                "set",
                "--user-id",
                "alice",
                "--project-id",
                "one",
                "max_tools",
                "1",
            ]
        )
        == 0
    )
    capsys.readouterr()
    assert (
        main(
            [
                "run",
                "--question",
                QUESTION,
                "--mode",
                "offline",
                "--user-id",
                "alice",
                "--project-id",
                "one",
            ]
        )
        == 0
    )
    first = json.loads(capsys.readouterr().out)
    first_dir = tmp_path / "runs" / first["run_id"]
    assert json.loads((first_dir / "request.json").read_text())["max_tools"] == 1
    if change == "expire":
        import sqlite3

        with sqlite3.connect(tmp_path / "data" / "memory.sqlite3") as db:
            db.execute("UPDATE preferences SET expires=?", (time() - DAY,))
    if change == "delete":
        assert (
            main(
                [
                    "memory",
                    "delete",
                    "--user-id",
                    "alice",
                    "--project-id",
                    "one",
                    "max_tools",
                ]
            )
            == 0
        )
        assert json.loads(capsys.readouterr().out)["deleted"]
    monkeypatch.setenv("ENABLE_LONG_TERM_MEMORY", "true" if enabled else "false")
    command = [
        "run",
        "--question",
        QUESTION,
        "--mode",
        "offline",
        "--user-id",
        next_scope[0],
        "--project-id",
        next_scope[1],
    ]
    if override is not None:
        command.extend(["--max-tools", str(override)])
    assert main(command) == 0
    second = json.loads(capsys.readouterr().out)
    second_dir = tmp_path / "runs" / second["run_id"]
    assert json.loads((second_dir / "request.json").read_text())["max_tools"] == expected
    assert first["run_id"] != second["run_id"]
    if expected > 2:
        assert json.loads((second_dir / "usage.json").read_text())["local_tool_calls"] == 3


def test_experiences_rank_by_overlap_and_age_skip_expired_and_delete_by_scope(tmp_path):
    now = time()
    memory = Memory(tmp_path / "memory.sqlite3")
    scope = Scope("alice", "project")
    for n in range(5):
        memory.record(
            scope,
            "live",
            f"run-{n}",
            "react feedback",
            f"react feedback budget query-{n}",
            "verified",
            instant=now - n * DAY,
            lifetime_days=3,
        )
    memory.record(
        scope,
        "offline",
        "off",
        "react",
        "react",
        "verified",
        instant=now,
    )
    matches = memory.related(scope, "live", "react feedback with budget", now=now)
    assert [item.run_id for item in matches] == ["run-0", "run-1", "run-2"]
    assert memory.related(Scope("bob", "project"), "live", "react feedback", now=now) == ()
    assert not memory.delete(Scope("alice", "other"), str(matches[0].memory_id))
    assert memory.delete(scope, str(matches[0].memory_id))
    assert not memory.related(scope, "live", "react feedback with budget", now=now + 4 * DAY)


def test_remember_requires_opt_in_and_saves_only_reusable_strategy(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("RESEARCHOS_DATA_DIR", str(tmp_path / "data"))
    args = ["run", "--mode", "offline", "--question", QUESTION, "--remember"]
    monkeypatch.setenv("ENABLE_LONG_TERM_MEMORY", "false")
    assert main(args) == 2
    assert "ENABLE_LONG_TERM_MEMORY" in capsys.readouterr().err
    assert not (tmp_path / "data").exists()
    monkeypatch.setenv("ENABLE_LONG_TERM_MEMORY", "true")
    assert main(args) == 0
    capsys.readouterr()
    assert main(["memory", "list"]) == 0
    records = json.loads(capsys.readouterr().out)["experiences"]
    assert len(records) >= 2
    assert all(item["outcome"] == "verified" and item["run_id"] for item in records)
    assert all("exact_span" not in item and "evidence_id" not in item for item in records)
