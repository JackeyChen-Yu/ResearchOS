"""Synthetic Mach-O headers only. Never build, execute or sign native code in these tests."""

import struct
from pathlib import Path

import pytest
from test_macos_distribution import VERSION, make_bundle
from test_package_audit import put, sample_web

ROOT = Path(__file__).resolve().parents[1]
ARM64 = 0x0100000C
X86_64 = 0x01000007
TARGET = 14 << 16
NEWER = 15 << 16


@pytest.fixture
def dist(monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT / "scripts"))
    import verify_distribution

    def forbid(*_):
        pytest.fail("Unexpected external tool call")

    monkeypatch.setattr(verify_distribution, "run", forbid)
    return verify_distribution


def build(minimum=TARGET, platform=1):
    # A new SDK and a linker version must not change the deployment requirement.
    return struct.pack("<8I", 0x32, 32, platform, minimum, 26 << 16, 1, 3, 42)


def thin(*commands, cpu=ARM64, subtype=0):
    table = b"".join(commands)
    return struct.pack("<8I", 0xFEEDFACF, cpu, subtype, 8, len(commands), len(table), 0, 0) + table


def universal(*parts, order=">", wide=False):
    fat = struct.pack(order + "II", 0xCAFEBABF if wide else 0xCAFEBABE, len(parts))
    encoder = struct.Struct(order + ("IIQQII" if wide else "IIIII"))
    start = len(fat) + encoder.size * len(parts)
    for cpu, subtype, data in parts:
        fat += encoder.pack(cpu, subtype, start, len(data), 0, *([0] if wide else []))
        start += len(data)
    return fat + b"".join(data for _, _, data in parts)


@pytest.mark.parametrize("wide", [False, True])
@pytest.mark.parametrize("order", [">", "<"])
def test_universal_uses_only_mac_arm64_deployment_not_sdk_or_other_slices(
    dist, tmp_path, wide, order
):
    program = tmp_path / "Python.framework/Versions/3.12/Python"
    intel = (X86_64, 3, thin(build(NEWER), cpu=X86_64, subtype=3))
    arm = (ARM64, 0, thin(build(TARGET), build(NEWER, platform=6)))
    put(program, universal(intel, arm, order=order, wide=wide))
    dist.check_runtime(tmp_path)
    newer = (ARM64, 0, thin(build(NEWER)))
    put(program, universal(newer, intel, order=order, wide=wide))
    with pytest.raises(ValueError, match=r"Python requires macOS 15\.0\.0 on arm64"):
        dist.check_runtime(tmp_path)


def test_old_minimum_command_patch_versions_resources_and_links(dist, tmp_path, monkeypatch):
    def old(minimum):
        return struct.pack("<4I", 0x24, 16, minimum, NEWER)

    runtime = tmp_path / "Contents/Helpers/runtime.dylib"
    put(runtime, thin(old((13 << 16) + 0x0607)))
    put(tmp_path / "file.class", b"\xca\xfe\xba\xbe\x00\x00\x00\x34")
    put(tmp_path / "assets/empty.css", b"")
    put(tmp_path / "assets/start.js", b"const magic = 'mach-o'")
    # Model an already audited internal alias on hosts without symlink privileges.
    alias = tmp_path / "alias"
    put(alias)
    original = Path.is_symlink
    monkeypatch.setattr(Path, "is_symlink", lambda path: path == alias or original(path))
    opened = Path.open

    def check_link(path, *args, **kwargs):
        assert path != alias
        return opened(path, *args, **kwargs)

    monkeypatch.setattr(Path, "open", check_link)
    dist.check_runtime(tmp_path)
    put(tmp_path / "file.class", universal((ARM64, 0, thin(build(NEWER)))))
    with pytest.raises(ValueError, match="file.class requires macOS 15"):
        dist.check_runtime(tmp_path)
    (tmp_path / "file.class").unlink()
    put(runtime, thin(old(TARGET + 1)))
    with pytest.raises(ValueError, match=r"runtime.dylib requires macOS 14\.0\.1"):
        dist.check_runtime(tmp_path)


@pytest.mark.parametrize(
    ("binary", "message"),
    [
        (thin(build(), cpu=X86_64), "missing arm64"),
        (thin(build(), subtype=2), "missing arm64"),
        (universal((X86_64, 0, thin(build(), cpu=X86_64))), "missing arm64"),
        (universal((ARM64, 0, thin(build(), cpu=X86_64))), "missing arm64"),
        (universal((ARM64, 0, thin(build())), (ARM64, 0, thin(build()))), "duplicate arm64"),
        (thin(build(platform=2)), "macOS minimum"),
        (thin(build(0)), "macOS minimum"),
        (thin(struct.pack("<II", 123, 8)), "macOS minimum"),
        (thin(build(), build(TARGET + 0x0100)), r"14\.1\.0"),
        (thin(build())[:12], "header"),
        (thin(build())[:-1], "command table"),
        (thin(struct.pack("<II", 0x32, 0)), "command size"),
        (thin(struct.pack("<II", 0x32, 8)), "LC_BUILD_VERSION"),
        (thin(struct.pack("<6I", 0x32, 24, 1, TARGET, NEWER, 1)), "tool list"),
        (thin(struct.pack("<II", 0x24, 8)), "LC_VERSION_MIN_MACOSX"),
        (universal((ARM64, 0, thin(build())))[:-1], "universal binary slice"),
        (struct.pack(">II", 0xCAFEBABE, 0xFFFFFFFF), "universal binary header"),
        # Truncation must not allow reading commands out of the next slice.
        (universal((ARM64, 0, thin(build())[:-8]), (X86_64, 0, b"X" * 8)), "command table"),
    ],
)
def test_reject_unusable_or_ambiguous_runtime(dist, tmp_path, binary, message):
    put(tmp_path / "native.so", binary)
    with pytest.raises(ValueError, match="native.so:?.*" + message):
        dist.check_runtime(tmp_path)


def test_bundle_audit_checks_nested_extensions_after_signature_checks(dist, tmp_path, monkeypatch):
    app = tmp_path.resolve() / dist.APP
    engine = app / "Contents/Helpers/researchos-engine.app"
    make_bundle(app)
    make_bundle(engine, helper=True)
    resources = app / "Contents/Resources"
    sample_web(resources / "web")
    put(resources / "ResearchOS.icns")
    extension = engine / "Contents/Frameworks/lib/math.cpython-312-darwin.so"
    put(extension, thin(build(NEWER)))
    commands = []
    monkeypatch.setattr(dist, "run", lambda *args: commands.append(args))
    with pytest.raises(ValueError, match=r"math.cpython-312-darwin.so requires macOS 15"):
        dist.check_app(app, VERSION)
    assert [args[-1] for args in commands if args[0] == "/usr/bin/codesign"] == [engine, app]
