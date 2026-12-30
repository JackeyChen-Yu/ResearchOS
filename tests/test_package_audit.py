"""Run the package checks only against disposable project and artifact trees."""

import json
import plistlib
import runpy
import shutil
import stat
import subprocess
import sys
from pathlib import Path
from zipfile import ZipFile, ZipInfo

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts/audit_package.py"
AUDIT = runpy.run_path(str(SCRIPT))
VERSION = "7.8.9"


def put(path, content=b"fixture"):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)


def sample_web(dist, source=None):
    put(
        dist / "index.html",
        b"""<title>ResearchOS</title>
        <script type=module crossorigin src="/assets/index-a.js?x=1&amp;y=2"></script>
        <link href='assets/main-a.css#css' rel='stylesheet'>
        <link rel="modulepreload" href="./assets/mod&#45;a.mjs">""",
    )
    put(dist / "assets/index-a.js", b'const deps=["assets/reader-c.css"];import("./reader-b.js")')
    put(dist / "assets/reader-b.js", b'const worker="/assets/pdf.worker-f.mjs"')
    for asset in (
        "reader-c.css",
        "mod-a.mjs",
        "main-a.css",
        "pdf.worker-f.mjs",
        "pdfjs/cmaps/78-H.bcmap",
        "pdfjs/standard_fonts/FoxitFixed.pfb",
        "pdfjs/standard_fonts/LiberationSans-Regular.ttf",
        "pdfjs/wasm/openjpeg.wasm",
        "pdfjs/iccs/CGATS001Compat-v2-micro.icc",
    ):
        put(dist / "assets" / asset, asset.encode())
    stamp_web(dist, source)


def stamp_web(dist, source=None, *, mode="production"):
    stamp = dist / "workbench-build.json"
    files = [p for p in dist.rglob("*") if p.is_file() and p != stamp]
    record = {
        "schema": 2,
        "mode": mode,
        "version": VERSION,
        "files": len(files),
        "inputs_sha256": AUDIT["web_inputs"](source) if source else "0" * 64,
        "assets_sha256": AUDIT["web_fingerprint"](dist, files, mode=mode),
    }
    put(stamp, json.dumps(record).encode())


@pytest.fixture
def project(tmp_path):
    root = tmp_path / "source"
    package = f'name="researchos"\nversion="{VERSION}"\n'.encode()
    put(root / "pyproject.toml", b"[project]\n" + package)
    put(root / "uv.lock", b'[[package]]\nname="other"\nversion="1"\n[[package]]\n' + package)
    put(root / "web/package.json", json.dumps({"version": VERSION}).encode())
    lock = {"version": VERSION, "packages": {"": {"version": VERSION}}}
    put(root / "web/package-lock.json", json.dumps(lock).encode())
    for name in ("index.html", "tsconfig.json", "vite.config.ts", "src/App.vue"):
        put(root / "web" / name)
    put(root / "README.md")
    put(root / ".env.example")
    for script in AUDIT["SCRIPTS"]:
        put(root / "scripts" / script)
    put(root / "scripts/build_macos.sh", b"#!/bin/sh\nexit 0\n")
    shutil.copyfile(SCRIPT, root / "scripts/audit_package.py")
    return root


@pytest.fixture
def app(tmp_path):
    path = tmp_path / "ResearchOS.app"
    contents = path / "Contents"
    info = {"CFBundleVersion": VERSION, "CFBundleShortVersionString": VERSION}
    put(contents / "Info.plist", plistlib.dumps(info, fmt=plistlib.FMT_BINARY))
    put(contents / "MacOS/ResearchOS")
    put(contents / "Helpers/researchos-engine.app/Contents/MacOS/researchos-engine")
    sample_web(contents / "Resources/web")
    put(contents / "Resources/certifi/cacert.pem", b"-----BEGIN CERTIFICATE-----")
    return path


def package(project, *, extra=None, mode=stat.S_IFREG, version=VERSION, executable=True):
    path = project.parent / "source.zip"
    prefix = f"researchos-{version}/"
    with ZipFile(path, "w") as archive:
        for file in project.rglob("*"):
            if file.is_file():
                entry = ZipInfo(prefix + file.relative_to(project).as_posix())
                if executable and file.suffix == ".sh":
                    entry.external_attr = 0o100755 << 16
                archive.writestr(entry, file.read_bytes())
        if extra:
            entry = ZipInfo(prefix + extra)
            # Preserve literal backslashes on disk despite ZipInfo's Windows normalization.
            entry.filename = prefix + extra
            entry.external_attr = mode << 16
            archive.writestr(entry, b"fixture")
    return path


def test_audit_cli_combines_stages_without_extracting_or_building(project, app, tmp_path):
    dist = tmp_path / "dist"
    sample_web(dist, project / "web")
    archive = package(project)
    before = set(tmp_path.rglob("*"))
    result = subprocess.run(
        [
            sys.executable,
            project / "scripts/audit_package.py",
            "--app",
            app,
            "--web",
            dist,
            "--zip",
            archive,
        ],
        cwd=tmp_path,
        check=True,
        capture_output=True,
    )
    assert VERSION.encode() in result.stdout
    assert before == set(tmp_path.rglob("*"))


@pytest.mark.parametrize(
    "name",
    [
        "index-a.js",
        "reader-b.js",
        "reader-c.css",
        "mod-a.mjs",
        "main-a.css",
        "pdf.worker-f.mjs",
        "pdfjs/cmaps/78-H.bcmap",
        "pdfjs/standard_fonts/FoxitFixed.pfb",
        "pdfjs/standard_fonts/LiberationSans-Regular.ttf",
        "pdfjs/wasm/openjpeg.wasm",
        "pdfjs/iccs/CGATS001Compat-v2-micro.icc",
    ],
)
def test_required_web_asset_cannot_be_missing_or_empty(app, name):
    dist = app / "Contents/Resources/web"
    file = dist / "assets" / name
    file.write_bytes(b"")
    for absent in (False, True):
        if absent:
            file.unlink()
        with pytest.raises(ValueError, match="Missing"):
            AUDIT["audit_web"](dist)
        with pytest.raises(ValueError, match="Missing"):
            AUDIT["audit_app"](app, VERSION)


@pytest.mark.parametrize(
    "src",
    [
        "//example.org/assets/index-a.js",
        "https://example.org/assets/index-a.js",
        "/assets/../index-a.js",
        "/assets/%2e%2e/index-a.js",
        "/assets/&#46;&#46;/index-a.js",
        "/assets/%2findex-a.js",
        "/assets/./index-a.js",
        "/assets//index-a.js",
        "assets/C:/index-a.js",
        "assets\\index-a.js",
        "assets/NUL.js",
        "assets/main-a.css",
        "index-a.js",
    ],
)
def test_html_rejects_nonlocal_and_ambiguous_scripts(app, src):
    dist = app / "Contents/Resources/web"
    index = dist / "index.html"
    put(index, index.read_bytes() + f'<script src="{src}"></script>'.encode())
    with pytest.raises(ValueError, match="asset path"):
        AUDIT["audit_web"](dist)


def test_html_requires_both_entry_tags_and_rejects_base_override(app):
    dist = app / "Contents/Resources/web"
    index = dist / "index.html"
    page = index.read_bytes()
    for bad in (
        b"<title>ResearchOS</title>",
        b"<script src='/assets/index-a.js'></script>",
        b"<link rel='stylesheet' href='/assets/main-a.css'>",
        b"<base href='//example.org/'>" + page,
    ):
        put(index, bad)
        with pytest.raises(ValueError, match="workbench"):
            AUDIT["audit_web"](dist)


@pytest.mark.parametrize(
    ("path", "index"),
    [
        ("pyproject.toml", 0),
        ("uv.lock", 0),
        ("web/package.json", 0),
        ("web/package-lock.json", 0),
        ("web/package-lock.json", 1),
    ],
)
def test_version_drift_in_source_or_archive(project, path, index):
    file = project / path
    pieces = file.read_bytes().split(VERSION.encode())
    pieces[index] += b"1"
    file.write_bytes(VERSION.encode().join(pieces))
    with pytest.raises(ValueError, match="version|Version"):
        AUDIT["project_version"](project)
    with pytest.raises(ValueError, match="version|Version"):
        AUDIT["audit_zip"](package(project), VERSION)


@pytest.mark.parametrize("missing", ["README.md", "scripts/audit_package.py"])
def test_zip_requires_readme_and_packaging_scripts(project, missing):
    (project / missing).unlink()
    with pytest.raises(KeyError):
        AUDIT["audit_zip"](package(project), VERSION)


def test_zip_rejects_wrong_root_or_broken_shell(project):
    with pytest.raises(ValueError, match="root"):
        AUDIT["audit_zip"](package(project, version="2.0"), VERSION)
    with pytest.raises(ValueError, match="executable"):
        AUDIT["audit_zip"](package(project, executable=False), VERSION)
    put(project / "scripts/build_macos.sh", b"#!/bin/sh\r\n")
    with pytest.raises(ValueError, match="LF"):
        AUDIT["audit_zip"](package(project), VERSION)


@pytest.mark.parametrize(
    "bad",
    [
        "../escape",
        "/etc/passwd",
        "web//data",
        "./path",
        "C:/file",
        "web\\file",
        "notes:stream",
        "NUL.txt",
        "folder./name",
        "README.md/other",
        "readme.MD",
    ],
)
def test_zip_rejects_ambiguous_and_nonportable_paths(project, bad):
    with pytest.raises(ValueError, match="path"):
        AUDIT["audit_zip"](package(project, extra=bad), VERSION)


def test_zip_cannot_contain_symlinks(project):
    with pytest.raises(ValueError, match="non-regular"):
        AUDIT["audit_zip"](package(project, extra="link", mode=stat.S_IFLNK), VERSION)


@pytest.mark.parametrize(
    "private",
    [
        ".env",
        ".env.local",
        ".env.example",
        ".connection.json",
        ".connection-001.tmp",
        "id_ed25519",
        "client.PEM",
        ".researchos/preferences",
        "settings.json",
        "runs/notes.md",
        "data/library.sqlite3",
        "data/run.sqlite3-wal",
        "weights.onnx",
        "case.local.html",
        "paper.reviewed.json",
        "labels.draft.json",
        "personal.PDF",
        "ResearchOS-library-20260102-030405Z.zip",
        "renamed.ZIP",
        "ResearchOS-library.ris",
        "ResearchOS-library (1).md",
        "researchos-7b9f7762-1a4b-4bc9-ab83-a09b991a5f12.json",
        "researchos-7b9f7762-1a4b-4bc9-ab83-a09b991a5f12.md",
    ],
)
def test_private_paths_rejected_from_every_artifact(project, app, private):
    dist = app / "Contents/Resources/web"
    put(dist / "assets" / private)
    with pytest.raises(ValueError, match="Private"):
        AUDIT["audit_web"](dist)
    with pytest.raises(ValueError, match="Private"):
        AUDIT["audit_app"](app, VERSION)
    with pytest.raises(ValueError, match="Private"):
        AUDIT["audit_zip"](package(project, extra=f"assets/{private}"), VERSION)


def test_only_engine_bytecode_can_use_the_runtime_archive_name(app):
    helper = app / "Contents/Helpers/researchos-engine.app/Contents"
    archive = helper / "Resources/base_library.zip"
    archive.parent.mkdir(parents=True)
    with ZipFile(archive, "w") as runtime:
        runtime.writestr("encodings/__init__.pyc", b"synthetic bytecode")
    AUDIT["audit_app"](app, VERSION)
    other = app / "Contents/Resources/web/assets/base_library.zip"
    shutil.copyfile(archive, other)
    with pytest.raises(ValueError, match="Private"):
        AUDIT["audit_app"](app, VERSION)
    other.unlink()
    with ZipFile(archive, "a") as runtime:
        runtime.writestr("library.json", '{"notes":"fixture only"}')
        runtime.writestr("pdf/fixture.pdf", b"%PDF-1.4")
    with pytest.raises(ValueError, match="Private"):
        AUDIT["audit_app"](app, VERSION)


def test_app_requires_web_entry_consistent_plist_and_public_ca_only(app):
    with pytest.raises(ValueError, match="Info.plist"):
        AUDIT["audit_app"](app, "9")
    ca = app / "Contents/Resources/certifi/cacert.pem"
    put(ca, b"-----BEGIN RSA " + b"PRIVATE KEY-----")
    with pytest.raises(ValueError, match="Private key"):
        AUDIT["audit_app"](app, VERSION)
    ca.unlink()
    dist = app / "Contents/Resources/web"
    (dist / "index.html").unlink()
    with pytest.raises(ValueError, match="index.html"):
        AUDIT["audit_app"](app, VERSION)
    with pytest.raises(ValueError, match="index.html"):
        AUDIT["audit_web"](dist)


def test_audit_does_not_leak_a_credential_split_across_chunks(project, app):
    sample = b"sk-" + b"z" * 32
    payload = b" " * (256 * 1024 - 10) + sample
    put(project / "README.md", payload)
    put(app / "Contents/Resources/web/index.html", payload)
    for check, target in (("audit_app", app), ("audit_zip", package(project))):
        with pytest.raises(ValueError, match="Private credential") as error:
            AUDIT[check](target, VERSION)
        assert sample.decode() not in str(error.value)


@pytest.mark.parametrize("internal", [False, True])
@pytest.mark.parametrize("web", [False, True])
def test_only_internal_non_web_application_links_are_allowed(app, internal, web, monkeypatch):
    dist = app / "Contents/Resources/web"
    folder = dist if web else dist.parent
    link = folder / "shortcut"
    target = (
        Path("index.html" if web else "web/index.html") if internal else Path("../../../../outside")
    )
    try:
        link.symlink_to(target)
    except OSError as exc:
        if sys.platform != "win32" or exc.winerror != 1314:
            raise
        # Windows may require Developer Mode. Simulate link metadata on that host.
        put(link)
        monkeypatch.setattr(Path, "is_symlink", lambda path: path == link)
        monkeypatch.setattr(Path, "readlink", lambda _: target)
    with pytest.raises(ValueError, match="Symlink"):
        AUDIT["audit_web"](folder)
    if internal and not web:
        AUDIT["audit_app"](app, VERSION)
    elif internal:
        with pytest.raises(ValueError, match="Linked workbench"):
            AUDIT["audit_app"](app, VERSION)
    else:
        with pytest.raises(ValueError, match="outside"):
            AUDIT["audit_app"](app, VERSION)


@pytest.mark.parametrize("change", ["replace", "delete", "rename", "extra"])
def test_unchanged_entry_points_do_not_hide_an_incomplete_reader(app, change):
    dist = app / "Contents/Resources/web"
    other = dist / "assets/pdfjs/cmaps/marked.bcmap"
    put(other, b"expected")
    stamp_web(dist)
    AUDIT["audit_app"](app, VERSION)
    if change == "replace":
        put(other, b"replaced")
    elif change == "delete":
        other.unlink()
    elif change == "rename":
        other.rename(other.with_name("renamed.bcmap"))
    else:
        put(dist / "unlisted.js")
    with pytest.raises(ValueError, match="assets changed"):
        AUDIT["audit_app"](app, VERSION)


def test_source_binding_ignores_only_line_endings_and_unit_tests(project, tmp_path):
    web = project / "web"
    dist = tmp_path / "built"
    put(web / "src/App.vue", b"current\n")
    sample_web(dist, web)
    put(web / "src/App.vue", b"current\r\n")
    put(web / "src/App.test.ts")
    AUDIT["audit_web"](dist, VERSION, web)
    with pytest.raises(ValueError, match="version differs"):
        AUDIT["audit_web"](dist, "7.8.10", web)
    put(web / "src/App.vue", b"new\n")
    with pytest.raises(ValueError, match="sources changed"):
        AUDIT["audit_web"](dist, VERSION, web)


@pytest.mark.parametrize(
    "field,value",
    [("schema", True), ("schema", 1), ("files", 0.0), ("unexpected", 1), ("inputs_sha256", "x")],
)
def test_build_metadata_is_strict(app, field, value):
    path = app / "Contents/Resources/web/workbench-build.json"
    record = json.loads(path.read_bytes())
    record[field] = value
    put(path, json.dumps(record).encode())
    with pytest.raises(ValueError, match="build metadata"):
        AUDIT["audit_app"](app, VERSION)


@pytest.mark.parametrize("mode", ["benchmark", "development", "Production", "", None])
def test_nonproduction_workbench_rejected_before_and_after_packaging(app, project, mode):
    dist = app / "Contents/Resources/web"
    web = project / "web"
    stamp_web(dist, web, mode=mode)
    with pytest.raises(ValueError, match="production"):
        AUDIT["audit_web"](dist, VERSION, web)
    with pytest.raises(ValueError, match="production"):
        AUDIT["audit_app"](app, VERSION)


@pytest.mark.parametrize("schema", [1, 2])
def test_workbench_without_mode_cannot_demonstrate_production_build(app, schema):
    path = app / "Contents/Resources/web/workbench-build.json"
    record = json.loads(path.read_bytes())
    record["schema"] = schema
    del record["mode"]
    put(path, json.dumps(record).encode())
    with pytest.raises(ValueError, match="production"):
        AUDIT["audit_app"](app, VERSION)


def test_benchmark_stamp_cannot_be_relabelled_as_production(app):
    dist = app / "Contents/Resources/web"
    stamp_web(dist, mode="benchmark")
    path = dist / "workbench-build.json"
    record = json.loads(path.read_bytes())
    record["mode"] = "production"
    put(path, json.dumps(record).encode())
    with pytest.raises(ValueError, match="assets changed"):
        AUDIT["audit_app"](app, VERSION)
