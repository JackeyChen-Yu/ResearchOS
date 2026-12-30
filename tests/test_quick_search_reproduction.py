"""Published Phase 31 counts and a tiny synthetic local PDF API test. No model calls."""

import json
import runpy
from hashlib import sha256
from importlib import import_module
from pathlib import Path

import pytest

EXAMPLES = Path(__file__).resolve().parents[1] / "examples/phase31"
stats = runpy.run_path(str(EXAMPLES / "reproduce.py"))
spans = runpy.run_path(str(EXAMPLES / "check_spans.py"))


def test_locked_totals_and_paper_paired_uncertainty(capsys: pytest.CaptureFixture[str]) -> None:
    assert stats["main"](["--all"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["criterion_met"] is False
    primary = data["independent_single_RRF_minus_E5"]
    assert primary["net"] == 10
    assert [primary[k] for k in ("wins", "ties", "losses")] == [8, 14, 2]
    assert primary["lo95_pp"] == pytest.approx(-0.34722222)
    assert primary["hi95_pp"] == pytest.approx(10.81835512)
    assert data["sensitivity_12"]["lo95_pp"] == pytest.approx(-0.1984127)
    analysis = data["descriptive"]
    assert analysis["discovery/1"]["methods"]["E5"]["hits_8"] == 123
    assert analysis["independent/1"]["methods"]["RRF"]["hits12"] == 97
    pooled = analysis["combined/both"]["methods"]
    route = pooled["client"]
    assert "hits12" not in route
    assert (route["papers"], route["questions"], route["eligible"]) == (44, 324, 300)
    assert (route["aligned"], route["evidence"], route["hits_8"]) == (760, 824, 409)
    assert route["any_8"] == pooled["CE"]["any_8"] == 234
    assert route["mrr_8"] == pytest.approx(0.46019, abs=1e-6)
    assert pooled["CE"]["warm"] == 308 and pooled["CE"]["warm_1s"] == 0
    assert pooled["RRF"]["any_1"] == 88
    effect = analysis["combined/3"]["paired"]["CE-RRF"]["hits_8"]
    assert (effect["net"], effect["wins"], effect["losses"]) == (31, 22, 5)
    assert effect["lo95_pp"] == pytest.approx(2.14, abs=0.01)


def test_checksum_before_computing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    path = tmp_path / "secret.csv"
    original = stats["DATA"].read_bytes().replace(b"\r\n", b"\n")
    path.write_bytes(original.replace(b"\n", b"\r\n"))
    monkeypatch.setitem(stats["load"].__globals__, "DATA", path)
    assert len(stats["load"]()) == 352
    path.write_bytes(original.replace(b",0,", b",1,", 1))
    assert stats["main"]([]) == 1
    result = capsys.readouterr()
    assert not result.out and str(path) not in result.err


@pytest.mark.allow_hosts(["127.0.0.1"], allow_unix_socket=True)
def test_actual_bm25_api_checks_exact_original_pages(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # Reuse the project's PDF writer and in-process library client.
    api = import_module("test_library")
    pdf = import_module("test_pdf_research").pdf
    files = []
    ids = []
    with api.app_client(tmp_path) as client:
        for i in range(2):
            path = tmp_path / f"private-{i}.pdf"
            body = pdf("", f"PrivateText matches science {i}.")
            path.write_bytes(body)
            files.append(str(path))
            item = client.post(
                "/api/library/import?title=PrivateTitle", headers=api.HEADERS, content=body
            )
            assert item.status_code == 200
            ids.append(item.json()["id"])
        reply = client.post(
            "/api/library/search",
            json={"query": "science", "paper_ids": ids, "automatic": True, "limit": 8},
        )
    assert reply.status_code == 200
    response = tmp_path / "private.json"
    response.write_bytes(reply.content)
    assert spans["main"]([str(response), *reversed(files)]) == 0
    output = capsys.readouterr()
    receipt = json.loads(output.out)
    assert receipt["response_sha256"] == sha256(reply.content).hexdigest()
    assert [x["page"] for x in receipt["hits"]] == [2, 2]
    for secret in ("PrivateText", "PrivateTitle", str(tmp_path), *ids):
        assert secret not in output.out + output.err
    for field, value in (
        ("start", False),
        ("page", 1),
        ("end", 999),
        ("excerpt", "changed"),
        ("sha256", "unknown"),
        ("ranks", {"display": 2}),
    ):
        changed = reply.json()
        changed["hits"][0][field] = value
        response.write_text(json.dumps(changed), encoding="utf8")
        assert spans["main"]([str(response), *files]) == 1
        output = capsys.readouterr()
        assert not output.out and "Private" not in output.err
    response.write_bytes(reply.content)
    assert spans["main"]([str(response), *files[:1]]) == 1
    assert spans["main"]([str(response), files[0], files[0]]) == 1


def test_untrusted_files_fail_without_echo(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    response = tmp_path / "private.json"
    for data in (b'{"hits":[],"hits":[1]}', b'{"hits":[]}', b"x" * ((1 << 20) + 1)):
        response.write_bytes(data)
        assert spans["main"]([str(response), "invalid.pdf"]) == 1
    output = capsys.readouterr()
    assert not output.out and "private" not in output.err
    with pytest.raises(ValueError):
        spans["local_file"](Path("//invalid/host/a.pdf"), ".pdf", 8)
    link = tmp_path / "linked.json"
    try:
        link.symlink_to(response)
    except OSError:
        # Unprivileged Windows CI cannot always create a link. Exercise the
        # same rejection branch before opening this otherwise valid file.
        link.write_bytes(b"{}")
        monkeypatch.setattr(Path, "is_symlink", lambda self: self == link)
    with pytest.raises(ValueError):
        spans["local_file"](link, ".json", 2 << 20)
