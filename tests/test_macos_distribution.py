"""Local-only distribution checks. Use disposable files and never invoke Apple tools."""

import os
import plistlib
import runpy
import stat
import sys
from contextlib import contextmanager
from hashlib import sha256
from pathlib import Path

import pytest
from test_package_audit import put, sample_web

ROOT = Path(__file__).resolve().parents[1]
VERSION = "7.8.9"


@pytest.fixture
def dist(monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT / "scripts"))
    import verify_distribution

    def forbid(*args):
        raise AssertionError(f"Unexpected tool or service call: {args[0]}")

    monkeypatch.setattr(verify_distribution, "run", forbid)
    monkeypatch.setattr(verify_distribution, "verify", forbid)
    return verify_distribution


@pytest.fixture
def image(tmp_path):
    image = tmp_path / f"ResearchOS-{VERSION}-macOS-arm64.dmg"
    put(image, b"not a real image")
    digest = sha256(image.read_bytes()).hexdigest()
    put(image.with_suffix(".dmg.sha256"), f"{digest}  {image.name}\n".encode())
    return image


def test_exact_dmg_checksum_and_filename_without_invoking_a_tool(dist, image, monkeypatch):
    pair = image.with_suffix(".dmg.sha256")
    dist.audit_dmg(image, VERSION)
    with pytest.raises(ValueError, match="version"):
        dist.audit_dmg(image, "0.0.1")
    sidecar = pair.read_bytes()
    for bad in (
        sidecar + sidecar,
        sidecar.replace(b"  ", b"  ../"),
        sidecar.replace(b"  ", b"  /tmp/"),
        b"0" * 64 + sidecar[64:],
        b"",
    ):
        pair.write_bytes(bad)
        with pytest.raises(ValueError):
            dist.verify_distribution(image, VERSION)
    pair.write_bytes(sidecar)
    image.write_bytes(b"changed")
    with pytest.raises(ValueError, match="checksum"):
        dist.verify_distribution(image, VERSION)
    for linked in (image, pair):
        monkeypatch.setattr(Path, "is_symlink", lambda p, link=linked: p == link)
        with pytest.raises(ValueError, match="Linked"):
            dist.verify_distribution(image, VERSION)


def test_volume_layout_rejects_unexpected_files_and_redirected_shortcuts(
    dist, tmp_path, monkeypatch
):
    volume = tmp_path / "volume"
    app = volume / dist.APP
    shortcut = volume / "Applications"
    app.mkdir(parents=True)
    (volume / ".fseventsd").mkdir()
    put(shortcut)
    with pytest.raises(ValueError, match="shortcut"):
        dist.layout(volume)
    # No privilege for real symlinks is needed on Windows.
    monkeypatch.setattr(Path, "is_symlink", lambda p: p == shortcut)
    monkeypatch.setattr(os, "readlink", lambda p: "/Applications")
    assert dist.layout(volume) == app
    put(volume / ".unexpected")
    with pytest.raises(ValueError, match="root"):
        dist.layout(volume)
    (volume / ".unexpected").unlink()
    monkeypatch.setattr(os, "readlink", lambda p: "../Applications")
    with pytest.raises(ValueError, match="shortcut"):
        dist.layout(volume)
    monkeypatch.setattr(Path, "is_symlink", lambda p: p in {shortcut, app})
    with pytest.raises(ValueError, match="application directory"):
        dist.layout(volume)


def make_bundle(app, *, helper=False):
    name = "researchos-engine" if helper else "ResearchOS"
    info = {
        "CFBundleExecutable": name,
        "CFBundleIdentifier": "org.researchos.desktop" + (".engine" if helper else ""),
        "CFBundleVersion": VERSION,
        "CFBundleShortVersionString": VERSION,
        "CFBundlePackageType": "APPL",
    }
    if helper:
        info["LSBackgroundOnly"] = True
    else:
        info["CFBundleIconFile"] = "ResearchOS.icns"
        info["LSMinimumSystemVersion"] = "14.0"
    put(app / "Contents/Info.plist", plistlib.dumps(info))
    program = app / "Contents/MacOS" / name
    put(program)
    program.chmod(0o555)
    return program


@pytest.fixture
def app(tmp_path):
    app = tmp_path.resolve() / "ResearchOS.app"
    program = make_bundle(app)
    helper = make_bundle(app / "Contents/Helpers/researchos-engine.app", helper=True)
    resources = app / "Contents/Resources"
    sample_web(resources / "web")
    put(resources / "ResearchOS.icns")
    for name in ("CPython/LICENSE.txt", "Python/test/LICENSE", "JavaScript/test/NOTICE"):
        put(resources / "ThirdPartyNotices" / name)
    try:
        yield app
    finally:
        for file in (helper, program):
            file.chmod(0o644)


def test_both_bundles_must_be_arm64_executable_and_signed(dist, app, monkeypatch):
    commands = []
    monkeypatch.setattr(dist, "run", lambda *args: commands.append(args))
    dist.check_app(app, VERSION)
    helper = app / "Contents/Helpers/researchos-engine.app"
    assert commands == [
        ("/usr/bin/lipo", helper / "Contents/MacOS/researchos-engine", "-verify_arch", "arm64"),
        ("/usr/bin/codesign", "--verify", "--deep", "--strict", helper),
        ("/usr/bin/lipo", app / "Contents/MacOS/ResearchOS", "-verify_arch", "arm64"),
        ("/usr/bin/codesign", "--verify", "--deep", "--strict", app),
    ]
    with monkeypatch.context() as patch:
        patch.setattr(os, "access", lambda path, mode: False)
        with pytest.raises(ValueError, match="non-executable"):
            dist.check_app(app, VERSION)
    program = app / "Contents/MacOS/ResearchOS"
    program.chmod(stat.S_IRWXU | stat.S_IWOTH)
    with pytest.raises(ValueError, match="Unsafe permissions"):
        dist.check_app(app, VERSION)


@pytest.mark.parametrize(
    ("field", "wrong"),
    [
        ("CFBundleExecutable", "other"),
        ("CFBundleIdentifier", "other"),
        ("CFBundleVersion", "1.0"),
        ("CFBundleShortVersionString", "2.0"),
        ("CFBundlePackageType", "BNDL"),
        ("LSBackgroundOnly", False),
    ],
)
def test_helper_identity_and_version_are_required(dist, app, field, wrong):
    path = app / "Contents/Helpers/researchos-engine.app/Contents/Info.plist"
    info = plistlib.loads(path.read_bytes())
    path.write_bytes(plistlib.dumps({**info, field: wrong}))
    with pytest.raises(ValueError, match="identity|background"):
        dist.check_app(app, VERSION)


@pytest.mark.parametrize(
    ("helper", "key", "value"),
    [
        (False, "LSMinimumSystemVersion", None),
        (False, "LSMinimumSystemVersion", "13.0"),
        (False, "LSMinimumSystemVersion", "14.0.1"),
        (False, "LSMinimumSystemVersionByArchitecture", {"arm64": "15.0"}),
        (True, "LSMinimumSystemVersion", "14.1"),
        (True, "LSMinimumSystemVersionByArchitecture", {"arm64": "15.0"}),
        (True, "LSMinimumSystemVersionByArchitecture", "14.0"),
    ],
)
def test_launch_services_cannot_conflict_with_arm64_target(
    dist, app, monkeypatch, helper, key, value
):
    monkeypatch.setattr(dist, "run", lambda *args: None)
    bundle = app / "Contents/Helpers/researchos-engine.app" if helper else app
    path = bundle / "Contents/Info.plist"
    info = plistlib.loads(path.read_bytes())
    if value is None:
        del info[key]
    else:
        info[key] = value
    path.write_bytes(plistlib.dumps(info))
    with pytest.raises(ValueError, match="minimum"):
        dist.check_app(app, VERSION)


def test_older_helper_requirements_do_not_raise_main_app_target(dist, app, monkeypatch):
    monkeypatch.setattr(dist, "run", lambda *args: None)
    path = app / "Contents/Helpers/researchos-engine.app/Contents/Info.plist"
    info = plistlib.loads(path.read_bytes())
    info["LSMinimumSystemVersion"] = "11.0.0"
    info["LSMinimumSystemVersionByArchitecture"] = {"arm64": "12.3", "x86_64": "15.0"}
    path.write_bytes(plistlib.dumps(info))
    dist.check_app(app, VERSION)


@pytest.mark.parametrize(
    "missing",
    [
        "ResearchOS.icns",
        "ThirdPartyNotices/CPython/LICENSE.txt",
        "ThirdPartyNotices/Python/test/LICENSE",
        "ThirdPartyNotices/JavaScript/test/NOTICE",
    ],
)
def test_missing_icon_or_distribution_notices(dist, app, monkeypatch, missing):
    monkeypatch.setattr(dist, "run", lambda *args: None)
    (app / "Contents/Resources" / missing).unlink()
    with pytest.raises(ValueError, match="Missing"):
        dist.check_app(app, VERSION)


@pytest.mark.parametrize("failure", ["none", "attach", "readonly", "signature", "detach"])
def test_private_mount_is_detached_on_failure_without_recursive_deletion(
    dist, image, tmp_path, monkeypatch, failure
):
    parent = tmp_path.resolve() / "private"
    point = parent / "volume"
    parent.mkdir()
    attached = False
    commands = []

    def tool(*args):
        nonlocal attached
        commands.append(args)
        if args[1] == "attach":
            attached = True
            if failure == "attach":
                raise ValueError("attach")
        else:
            if failure == "detach":
                raise ValueError("detach")
            attached = False

    monkeypatch.setattr(dist, "mkdtemp", lambda **kwargs: str(parent))
    monkeypatch.setattr(Path, "is_mount", lambda p: p == point and attached)
    monkeypatch.setattr(dist, "readonly", lambda path: failure != "readonly")
    monkeypatch.setattr(dist, "run", tool)

    def exercise():
        with dist.mounted(image) as root:
            assert root == point and attached
            if failure == "signature":
                raise ValueError("signature")
            if failure == "detach":
                put(point / "must-survive")

    if failure == "none":
        exercise()
    else:
        with pytest.raises(ValueError, match="read-only" if failure == "readonly" else failure):
            exercise()
    assert commands[0] == (
        "/usr/bin/hdiutil",
        "attach",
        "-readonly",
        "-nobrowse",
        "-noautoopen",
        "-mountpoint",
        point,
        image,
    )
    assert commands[1:] == [("/usr/bin/hdiutil", "detach", point)]
    if failure == "detach":
        assert (point / "must-survive").is_file()
    else:
        assert not attached and not parent.exists()


@pytest.mark.parametrize("models", [False, True])
def test_engine_runs_only_from_rechecked_copy_after_detach(
    dist, image, tmp_path, monkeypatch, models
):
    volume = tmp_path / "volume"
    events, profiles = [], []
    supplied = tmp_path / "external-fixtures" if models else None

    @contextmanager
    def mount(path):
        assert path == image.resolve()
        events.append("attach")
        try:
            yield volume
        finally:
            events.append("detach")

    def tool(binary, *args):
        if binary == "/usr/bin/hdiutil":
            assert args == ("verify", image.resolve())
            events.append("verify image")
        else:
            assert binary == "/usr/bin/ditto" and args[0] == volume / dist.APP
            args[1].mkdir()
            events.append("copy")

    def check(app, version):
        assert version == VERSION
        if app == volume / dist.APP:
            events.append("source")
        else:
            assert app.is_dir() and events[-1] == "detach"
            events.append("installation")

    def smoke(app, profile, models=None):
        assert app.is_dir() and app != volume / dist.APP
        assert not any(profile.iterdir()) and profile not in profiles
        profiles.append(profile)
        events.append("dense" if models else "clean")
        if models:
            assert models == supplied

    monkeypatch.setattr(dist, "mounted", mount)
    monkeypatch.setattr(dist, "run", tool)
    monkeypatch.setattr(dist, "layout", lambda path: path / dist.APP)
    monkeypatch.setattr(dist, "check_app", check)
    monkeypatch.setattr(dist, "verify", smoke)
    dist.verify_distribution(image, VERSION, supplied)
    expected = ["verify image", "attach", "source", "copy", "detach", "installation", "clean"]
    assert events == expected + (["dense"] if models else [])
    assert all(not path.exists() for path in profiles)


def test_build_stages_all_outputs_until_distribution_verification():
    script = (ROOT / "scripts/build_macos.sh").read_bytes()
    assert b"\r" not in script
    assert b"trap cleanup EXIT" in script and b'! -L "$work"' in script
    assert b'require_new "$disk.sha256"' in script
    assert b'for info in "$engine/Contents/Info.plist" "$staged/Info.plist"' in script
    assert script.index(b"shasum -a 256") < script.index(b"scripts/verify_distribution.py")
    assert script.index(b"scripts/verify_distribution.py") < script.index(b"/bin/mv -n")
    assert b"gh release" not in script and b"git push" not in script


def test_notices_reject_stale_outputs_and_missing_cpython_license(tmp_path, monkeypatch):
    script = ROOT / "macos/notices.py"
    notices = runpy.run_path(str(script))
    target = tmp_path / "out"
    builder = tmp_path / "builder"
    modules = tmp_path / "node_modules"
    builder.mkdir()
    modules.mkdir()
    target.mkdir()
    monkeypatch.setattr(sys, "argv", list(map(str, [script, target, builder, modules])))
    monkeypatch.setattr("sysconfig.get_path", lambda name: str(tmp_path / name))
    monkeypatch.setattr(sys, "base_prefix", str(tmp_path))
    with pytest.raises(ValueError, match="fresh"):
        notices["main"]()
    target.rmdir()
    with pytest.raises(ValueError, match="CPython"):
        notices["main"]()
