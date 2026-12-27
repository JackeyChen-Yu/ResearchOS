"""The upgrade verifier accepts only a pinned local service and disposable profiles."""

import json
import subprocess
import sys
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from unittest.mock import patch
from zipfile import ZipFile

import pytest

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
with patch.object(sys, "path", [str(SCRIPTS), *sys.path]):
    import verify_upgrade as upgrade


def source(data: dict[str, bytes]) -> bytes:
    blob = BytesIO()
    with ZipFile(blob, "w") as z:
        for name, body in data.items():
            z.writestr(name, body)
    return blob.getvalue()


def test_changed_legacy_application_is_not_executed(tmp_path, monkeypatch):
    def archive(cmd, **opts):
        assert cmd[0] == "git" and "--no-replace-objects" in cmd
        assert opts["cwd"] == tmp_path and opts["env"]["GIT_NO_LAZY_FETCH"] == "1"
        assert upgrade.COMMIT in cmd
        return subprocess.CompletedProcess(
            cmd, 0, stdout=source({"src/researchos/desktop.py": b"raise SystemExit"})
        )

    monkeypatch.setattr(subprocess, "run", archive)
    with pytest.raises(ValueError, match="pinned snapshot"):
        upgrade.historical_files(tmp_path)
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize(
    "bad",
    ["src/researchos/../../outside.py", "src/researchos//other.py", "src/researchos/C:drive.py"],
)
def test_no_traversal_in_probe(bad):
    with pytest.raises(ValueError, match="path"):
        upgrade.inputs(source({bad: b"a"}))


def test_cross_platform_digest_and_omitted_legacy_modules(monkeypatch):
    name = "src/researchos/desktop.py"
    data = b"line\n"
    expected = sha256(name.encode() + b"\0" + sha256(data).digest()).hexdigest()
    monkeypatch.setattr(upgrade, "APPLICATION", expected)
    selected = upgrade.inputs(
        source(
            {
                name: b"line\r\n",
                "src/researchos/cli.py": b"not imported",
                "src/researchos/evaluation/cli.py": b"not imported",
                "data.sqlite3": b"ignored",
            }
        )
    )
    assert selected == {name: data}


def test_existing_receipt_never_overwritten(tmp_path, monkeypatch):
    path = tmp_path / "result.json"
    path.write_text("existing", encoding="utf8")
    monkeypatch.setattr(upgrade, "check", lambda *args: pytest.fail("should stop before checking"))
    with pytest.raises(SystemExit):
        upgrade.main(["--output", str(path)])
    assert path.read_bytes() == b"existing"


def test_upgrade_receipt_emitted_only_on_success(tmp_path, monkeypatch, capsys):
    path = tmp_path / "receipt.json"

    def fail(*args):
        raise ValueError("PRIVATE")

    monkeypatch.setattr(upgrade, "check", fail)
    with pytest.raises(SystemExit):
        upgrade.main(["--output", str(path)])
    assert not path.exists()
    assert "PRIVATE" not in capsys.readouterr().err
    monkeypatch.setattr(upgrade, "check", lambda *args: {"unit_test": True})
    upgrade.main(["--output", str(path)])
    assert json.loads(path.read_bytes()) == {"unit_test": True}
