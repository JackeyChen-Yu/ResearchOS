"""Exercise the packaging notice collector with disposable wheel layouts."""

import csv
import runpy
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "macos/notices.py"
NOTICES = runpy.run_path(str(SCRIPT))


def put(path, text="notice"):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def record(root, name, *entries):
    info = root / f"{name}-1.0.dist-info"
    info.mkdir(parents=True, exist_ok=True)
    with (info / "RECORD").open("w", encoding="utf-8", newline="") as stream:
        csv.writer(stream).writerows((entry, "", "") for entry in entries)
    return info


def test_native_and_metadata_layouts_with_separate_platform_packages(tmp_path, monkeypatch):
    dirs = {key: tmp_path / key for key in ("stdlib", "purelib", "platlib")}
    target, builder, node = (tmp_path / name for name in ("out", "builder", "node"))
    put(dirs["stdlib"] / "LICENSE.txt")
    for root, package, names in (
        (
            dirs["platlib"],
            "onnxruntime",
            ("onnxruntime/LICENSE", "onnxruntime/ThirdPartyNotices.txt"),
        ),
        (
            dirs["platlib"],
            "numpy",
            ("numpy/random/LICENSE.md", "numpy-1.0.dist-info/licenses/vendor/AUTHORS"),
        ),
        (dirs["purelib"], "tokenizers", ("tokenizers-1.0.dist-info/licenses/LICENSE",)),
        (
            builder,
            "builder",
            ("builder-1.0.dist-info/LICENCE", "builder-1.0.dist-info/ThirdPartyNotices.txt"),
        ),
    ):
        record(root, package, *names)
        for name in names:
            put(root / name, name)
    put(node / "example/LICENSE_FOXIT")
    put(node / "another/ThirdPartyNoticeText.txt")
    monkeypatch.setattr("sysconfig.get_path", lambda name: str(dirs[name]))
    monkeypatch.setattr(sys, "argv", list(map(str, (SCRIPT, target, builder, node))))
    NOTICES["main"]()
    assert (target / "CPython/LICENSE.txt").is_file()
    assert (target / "JavaScript/example/LICENSE_FOXIT").is_file()
    assert (target / "JavaScript/another/ThirdPartyNoticeText.txt").is_file()
    notices = [file for file in (target / "Python").rglob("*") if file.is_file()]
    assert len(notices) == 7
    for path in notices:
        assert path.read_text(encoding="utf-8") == path.relative_to(target / "Python").as_posix()


def test_reject_unrecorded_files_unrelated_packages_and_escaping_record_paths(tmp_path):
    root, output = tmp_path / "site", tmp_path / "output"
    for name in ("onnxruntime/LICENSE", "other/NOTICE", "onnxruntime/LICENSE.bin", "numpy/LICENSE"):
        put(root / name)
    put(tmp_path / "private/NOTICE")
    record(
        root,
        "onnxruntime",
        "onnxruntime/LICENSE.bin",
        "onnxruntime/../../private/NOTICE",
        "onnxruntime/../other/NOTICE",
        "onnxruntime/..\\other/NOTICE",
        "onnxruntime/C:/private/NOTICE",
        "onnxruntime-1.0.dist-info/../../private/NOTICE",
        str(tmp_path / "private/NOTICE"),
        "numpy/LICENSE",
        "",
    )
    record(root, "other", "other/NOTICE", "onnxruntime/LICENSE")
    NOTICES["python_notices"](root, output)
    assert not output.exists()


def test_tokenizers_metadata_fallback_only_carries_public_classifier_and_source(tmp_path):
    root = tmp_path / "site"
    info = record(root, "tokenizers", "tokenizers-1.0.dist-info/METADATA")
    url = "https://github.com/huggingface/tokenizers/blob/master/LICENSE"
    put(
        info / "METADATA",
        f"Classifier: License :: OSI Approved :: Apache Software License\n\n{url}\nprivate",
    )
    output = tmp_path / "output"
    NOTICES["python_notices"](root, output)
    note = (output / info.name / "NOTICE-metadata.txt").read_text(encoding="utf-8")
    assert url in note and "Apache Software License" in note and "private" not in note
    record(root, "tokenizers", "tokenizers/LICENSE.txt")
    put(root / "tokenizers/LICENSE.txt")
    destination = tmp_path / "other"
    NOTICES["python_notices"](root, destination)
    assert (destination / "tokenizers/LICENSE.txt").is_file()
    assert not (destination / info.name / "NOTICE-metadata.txt").exists()


def link_directory(link, original, monkeypatch):
    if sys.platform != "win32":
        link.symlink_to(original, target_is_directory=True)
        return

    # Windows CI may prohibit creating junctions. Simulate a redirected directory.
    put(link / "LICENSE")
    resolve = Path.resolve

    def redirected(path, *args, **kwargs):
        if path.is_relative_to(link):
            return original / path.relative_to(link)
        return resolve(path, *args, **kwargs)

    monkeypatch.setattr(Path, "resolve", redirected)


def test_linked_source_or_output_must_not_follow_the_link(tmp_path, monkeypatch):
    root, output, private = (tmp_path / key for key in ("site", "output", "private"))
    put(private / "LICENSE", "private data")
    record(root, "onnxruntime", "onnxruntime/LICENSE")
    link_directory(root / "onnxruntime", private, monkeypatch)
    NOTICES["python_notices"](root, output)
    assert not output.exists()
    record(root, "numpy", "numpy/LICENSE")
    put(root / "numpy/LICENSE")
    output.mkdir()
    link_directory(output / "numpy", private, monkeypatch)
    with pytest.raises(ValueError, match="Linked notice destination"):
        NOTICES["python_notices"](root, output)
    assert (private / "LICENSE").read_text(encoding="utf-8") == "private data"
