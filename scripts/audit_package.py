"""Check ResearchOS versions and optional staged artifacts without building or extracting."""

import argparse
import json
import os
import plistlib
import re
import stat
import tomllib
import unicodedata
from collections.abc import Callable
from hashlib import file_digest, sha256
from html.parser import HTMLParser
from pathlib import Path, PureWindowsPath
from typing import IO
from urllib.parse import unquote, urlsplit
from zipfile import BadZipFile, ZipFile

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = (
    "audit_package.py",
    "build_macos.sh",
    "dev-windows.ps1",
    "install_e5.py",
    "package_release.py",
    "verify_distribution.py",
    "verify_macos.py",
    "verify_upgrade.py",
)
PRIVATE = {
    ".researchos",
    ".venv",
    ".conda",
    ".ssh",
    ".aws",
    ".git",
    ".git-credentials",
    ".netrc",
    ".npmrc",
    ".pypirc",
    "runs",
    "id_rsa",
    "id_dsa",
    "id_ed25519",
    "id_ecdsa",
    "private_key",
    "private-key",
    "credentials",
    "credentials.json",
    "secrets.json",
    "config.json",
    "preferences.json",
    "settings.json",
    "tokenizer.json",
    "grader_only.jsonl",
    "corpora.jsonl",
    "public.jsonl",
}
PRIVATE_SUFFIX = re.compile(
    r"\.(?:local\.html|reviewed\.json|draft\.json|env|key|pem|p12|pfx|ppk|pdf|onnx|zip|ris"
    r"|safetensors|gguf|bin|pt|pth|ckpt"
    r"|(?:db|sqlite3?)(?:-wal|-shm|-journal)?)$"
)
USER_EXPORT = re.compile(
    r"researchos-(?:library|[a-f0-9]{8}-(?:[a-f0-9]{4}-){3}[a-f0-9]{12})"
    r"(?: \(\d+\)| \d+)?\.(?:md|json)"
)
SECRET = re.compile(
    rb"(?<![A-Za-z0-9_])(?:sk-|ghp_|github_pat_|hf_)[a-zA-Z0-9_-]{28,}"
    rb"|-----BEGIN (?:[A-Z0-9]+ )*PRIVATE KEY-----[\r\n]+[a-zA-Z0-9+/=]{20,}"
)
# Vite emits hashed relative imports and an assets/ table for lazy Vue chunks.
CHUNK = re.compile(r"""["'](?:\./|/?assets/)([\w-][\w.-]*-[\w-]+\.(?:m?js|css))["']""")


def check_contents(stream: IO[bytes]) -> None:
    """Scan for common key formats across chunk boundaries. Never print the match."""
    tail = b""
    while block := stream.read(256 * 1024):
        data = tail + block
        if SECRET.search(data):
            raise ValueError("Private credential in artifact contents")
        tail = data[-160:]


def versions(read: Callable[[str], bytes]) -> str:
    project = tomllib.loads(read("pyproject.toml").decode())["project"]
    packages = tomllib.loads(read("uv.lock").decode())["package"]
    web = json.loads(read("web/package.json"))
    lock = json.loads(read("web/package-lock.json"))
    version = project["version"]
    if project["name"] != "researchos" or not re.fullmatch(r"[0-9][a-zA-Z0-9.+-]*", version):
        raise ValueError("Invalid ResearchOS project metadata")
    if [p["version"] for p in packages if p["name"] == "researchos"] != [version]:
        raise ValueError("Expected exactly one matching researchos version in uv.lock")
    if not version == web["version"] == lock["version"] == lock["packages"][""]["version"]:
        raise ValueError("Version mismatch in web/package.json or web/package-lock.json")
    return str(version)


def project_version(root: Path) -> str:
    root = root.resolve(strict=True)

    def read(name: str) -> bytes:
        path = root / name
        if path.resolve(strict=True) != path or not path.is_file():
            raise ValueError(f"Linked or missing metadata: {name}")
        return path.read_bytes()

    return versions(read)


def check_name(name: str) -> None:
    lower = name.casefold()
    if (
        lower.startswith((".env", ".connection"))
        or lower in PRIVATE
        or PRIVATE_SUFFIX.search(lower)
        or USER_EXPORT.fullmatch(lower)
    ):
        raise ValueError(f"Private file or directory: {name}")


def check_tree(root: Path, *, app: bool) -> None:
    if root.is_symlink() or root.is_junction():
        raise ValueError("Linked artifact root")
    root = root.resolve(strict=True)
    pending = [root]
    links = []
    engine = root / "Contents/Helpers/researchos-engine.app/Contents"
    while pending:
        for item in pending.pop().iterdir():
            # PyInstaller bundles certifi's public CA store and Python bytecode.
            ca = app and item.parts[-2:] == ("certifi", "cacert.pem")
            bytecode = (
                app
                and item.name == "base_library.zip"
                and item.parent in (engine / "Resources", engine / "Frameworks")
            )
            if not ca and not bytecode:
                check_name(item.name)
            if item.is_junction():
                raise ValueError("Junction in packaged tree")
            if item.is_symlink():
                if not app:
                    raise ValueError("Symlink in web distribution")
                target = Path(os.path.abspath(item.parent / item.readlink()))
                if not target.is_relative_to(root):
                    raise ValueError("Symlink outside application")
                links.append(item)
            elif item.is_dir():
                pending.append(item)
            elif not item.is_file():
                raise ValueError("Special file in packaged tree")
            elif ca and b"PRIVATE KEY-----" in item.read_bytes():
                raise ValueError("Private key in CA store")
            elif bytecode:
                # Inspect names only. A renamed, unencrypted library backup must
                # never pass just because it has the engine's archive name.
                try:
                    with ZipFile(item) as archive:
                        entries = archive.namelist()
                except BadZipFile:
                    raise ValueError("Invalid Python runtime archive") from None
                if not entries or any(not name.endswith(".pyc") for name in entries):
                    raise ValueError("Private or unexpected file in Python runtime archive")
            elif item.suffix.casefold() in {
                ".html",
                ".css",
                ".js",
                ".mjs",
                ".map",
                ".json",
                ".txt",
                ".plist",
                ".md",
            }:
                with item.open("rb") as stream:
                    check_contents(stream)
    for link in links:
        if not link.resolve(strict=True).is_relative_to(root):
            raise ValueError("Symlink outside application")


def required(path: Path) -> None:
    if not path.is_file() or not path.stat().st_size:
        raise ValueError(f"Missing or empty artifact: {path.name}")


class WorkbenchHTML(HTMLParser):
    """Only accept Vite links served by the local /assets mount."""

    def __init__(self) -> None:
        super().__init__()
        self.scripts: set[str] = set()
        self.styles: set[str] = set()
        self.preloads: set[str] = set()

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag not in ("base", "link", "script"):
            return
        values = {k: v or "" for k, v in attrs}
        if len(values) != len(attrs) or (tag == "base" and "href" in values):
            raise ValueError("Ambiguous workbench asset path")
        rel = values.get("rel", "").casefold().split()
        if tag == "script" and ("src" in values or values.get("type") == "module"):
            target = self.scripts
        elif tag == "link" and "stylesheet" in rel:
            target = self.styles
        elif tag == "link" and "modulepreload" in rel:
            target = self.preloads
        else:
            return

        # HTMLParser decodes character references. Keep URL queries/fragments out
        # of file paths and never resolve arbitrary URLs against a live client.
        raw = values.get("src" if tag == "script" else "href", "")
        if raw.startswith("//") or re.search(r"[\x00-\x20\\]", raw):
            raise ValueError("Invalid workbench asset path")
        url = urlsplit(raw)
        path = unquote(url.path, errors="strict").removeprefix("./").removeprefix("/")
        parts = path.split("/")
        suffixes = (".css",) if target is self.styles else (".js", ".mjs")
        if (
            url.scheme
            or url.netloc
            or not re.match(r"^(?:/|\./)?assets/", url.path)
            or not path.lower().endswith(suffixes)
            or re.search(r"%2f", url.path, re.I)
            or any(
                not re.fullmatch(r"[\w@+&~-][\w.@+&~-]*", part)
                or part.endswith(".")
                or PureWindowsPath(part).is_reserved()
                for part in parts
            )
        ):
            raise ValueError("Invalid workbench asset path")
        target.add(path)


def web_assets(dist: Path, html: str) -> list[str]:
    """Validate all entries. Return safe local paths for authenticated HTTP probes."""
    index = WorkbenchHTML()
    index.feed(html)
    index.close()
    if not index.scripts or not index.styles:
        raise ValueError("Missing workbench entry script or stylesheet")
    dist = dist.resolve(strict=True)
    probes = index.scripts | index.styles | index.preloads
    # PDF.js and the lazy reader chunks are not referenced directly by index.html.
    # Test one sample from each large resource directory over HTTP, not every CMap.
    for pattern in (
        "pdf.worker-*.mjs",
        "pdfjs/cmaps/*.bcmap",
        "pdfjs/standard_fonts/*.pfb",
        "pdfjs/standard_fonts/*.ttf",
        "pdfjs/wasm/*.wasm",
        "pdfjs/iccs/*.icc",
    ):
        files = sorted((dist / "assets").glob(pattern))
        if not files:
            raise ValueError(f"Missing PDF.js assets: {pattern}")
        for file in files:
            required(file)
        probes.add(files[0].relative_to(dist).as_posix())
    for file in (dist / "assets").iterdir():
        if file.suffix.casefold() not in {".js", ".mjs", ".css"}:
            continue
        check_name(file.name)
        if file.resolve() != file:
            raise ValueError("Linked workbench asset")
        required(file)
        probes.add(file.relative_to(dist).as_posix())
        if file.suffix.casefold() == ".js":
            for name in CHUNK.findall(file.read_text(encoding="utf-8")):
                probes.add("assets/" + name)
    for name in probes:
        asset = dist / name
        if asset.resolve() != asset:
            raise ValueError("Linked workbench asset")
        required(asset)
    return sorted(probes)


def check_web_entry(dist: Path) -> None:
    index = dist / "index.html"
    required(index)
    web_assets(dist, index.read_text(encoding="utf-8"))


WEB_STAMP = "workbench-build.json"


def web_fingerprint(
    base: Path, paths: list[Path], *, source: bool = False, mode: str = "production"
) -> str:
    rows = []
    for path in paths:
        if path.is_symlink() or path.resolve(strict=True) != path or not path.is_file():
            raise ValueError("Unexpected link or special file in workbench")
        name = path.relative_to(base).as_posix()
        data = path.read_bytes()
        if source:
            data = data.replace(b"\r\n", b"\n")
        rows.append(f"{name}\0{sha256(data).hexdigest()}\n".encode())
    # Keep the byte-level protocol in sync with web/vite.config.ts.
    prefix = b"" if source else f"mode\0{mode}\n".encode()
    return sha256(prefix + b"".join(sorted(rows))).hexdigest()


def web_inputs(web: Path) -> str:
    web = web.resolve(strict=True)
    names = ("package.json", "package-lock.json", "tsconfig.json", "vite.config.ts", "index.html")
    paths = [web / name for name in names]
    src = web / "src"
    if not src.is_dir() or src.resolve() != src:
        raise ValueError("Missing or linked workbench source")
    for path in src.rglob("*"):
        if path.is_symlink() or path.is_junction():
            raise ValueError("Linked workbench input")
        if path.suffix in {".css", ".ts", ".vue"} and not path.name.endswith(".test.ts"):
            paths.append(path)
    return web_fingerprint(web, paths, source=True)


def check_web_build(dist: Path, version: str | None = None, web: Path | None = None) -> None:
    """Bind every file including non-entry PDF.js resources, independent of HTTP sampling."""
    dist = dist.resolve(strict=True)
    stamp = dist / WEB_STAMP
    required(stamp)
    if stamp.resolve(strict=True) != stamp or stamp.stat().st_size > 1024:
        raise ValueError("Invalid workbench build metadata")
    meta = json.loads(stamp.read_bytes())
    keys = {"schema", "mode", "version", "files", "inputs_sha256", "assets_sha256"}
    if (
        not isinstance(meta, dict)
        or set(meta) != keys
        or type(meta["schema"]) is not int
        or meta["schema"] != 2
        or meta["mode"] != "production"
        or type(meta["files"]) is not int
        or not isinstance(meta["version"], str)
        or not meta["version"]
        or any(
            not isinstance(meta[k], str) or not re.fullmatch("[0-9a-f]{64}", meta[k])
            for k in ("inputs_sha256", "assets_sha256")
        )
    ):
        raise ValueError("Invalid workbench build metadata, rerun npm run build (production)")
    if version is not None and meta["version"] != version:
        raise ValueError("Workbench version differs from application")
    paths = []
    for path in dist.rglob("*"):
        if path.is_symlink() or path.is_junction():
            raise ValueError("Linked workbench directory or asset")
        if path != stamp and not path.is_dir():
            paths.append(path)
    if meta["files"] != len(paths) or meta["assets_sha256"] != web_fingerprint(dist, paths):
        raise ValueError("Workbench assets changed after build")
    if web is not None and meta["inputs_sha256"] != web_inputs(web):
        raise ValueError("Workbench sources changed after build, rebuild web/dist")


def audit_web(dist: Path, version: str | None = None, web: Path | None = None) -> None:
    check_tree(dist, app=False)
    check_web_entry(dist)
    check_web_build(dist, version, web)


def audit_app(app: Path, version: str) -> None:
    check_tree(app, app=True)
    contents = app / "Contents"
    info = plistlib.loads((contents / "Info.plist").read_bytes())
    if not info["CFBundleShortVersionString"] == info["CFBundleVersion"] == version:
        raise ValueError("Version mismatch in Info.plist")
    required(contents / "MacOS/ResearchOS")
    required(contents / "Helpers/researchos-engine.app/Contents/MacOS/researchos-engine")
    check_web_entry(contents / "Resources/web")
    check_web_build(contents / "Resources/web", version)


def audit_dmg(image: Path, version: str) -> None:
    """Verify the exact versioned pair without mounting or trusting a path from the sidecar."""
    if image.name != f"ResearchOS-{version}-macOS-arm64.dmg":
        raise ValueError("Unexpected DMG name or version")
    sidecar = image.with_suffix(".dmg.sha256")
    for path in (image, sidecar):
        if path.is_symlink() or path.is_junction():
            raise ValueError("Linked DMG or checksum")
        required(path)
    with image.open("rb") as stream:
        digest = file_digest(stream, "sha256").hexdigest()
    expected = f"{digest}  {image.name}\n".encode("ascii")
    if sidecar.stat().st_size != len(expected) or sidecar.read_bytes() != expected:
        raise ValueError("DMG checksum or filename mismatch")


def audit_zip(path: Path, version: str) -> None:
    if path.is_symlink() or path.is_junction() or not path.is_file():
        raise ValueError("Expected a regular source ZIP file")
    prefix = f"researchos-{version}/"
    files: set[str] = set()
    folders: set[str] = set()
    with ZipFile(path) as archive:
        for entry in archive.infolist():
            name = entry.orig_filename
            if not name.startswith(prefix) or stat.S_IFMT(entry.external_attr >> 16) not in (
                0,
                stat.S_IFREG,
            ):
                raise ValueError("Invalid source root or non-regular ZIP entry")
            parts = name.removeprefix(prefix).split("/")
            for part in parts:
                if (
                    not part
                    or part.endswith((" ", "."))
                    or re.search(r'[\\:<>"|?*\x00-\x1f]', part)
                    or PureWindowsPath(part).is_reserved()
                ):
                    raise ValueError("Unsafe source ZIP path")
                if len(parts) != 1 or part != ".env.example":
                    check_name(part)
            key = unicodedata.normalize("NFC", name).casefold()
            parents = {key.rsplit("/", n)[0] for n in range(1, len(parts))}
            if key in files or key in folders or parents & files:
                raise ValueError("Duplicate or conflicting ZIP path")
            files.add(key)
            folders.update(parents)
            with archive.open(entry) as stream:
                check_contents(stream)
        if versions(lambda name: archive.read(prefix + name)) != version:
            raise ValueError("Source ZIP version differs from project")
        for relative in ("README.md", *(f"scripts/{name}" for name in SCRIPTS)):
            if not archive.getinfo(prefix + relative).file_size:
                raise ValueError(f"Empty source ZIP entry: {relative}")
        shell = archive.getinfo(prefix + "scripts/build_macos.sh")
        if not (shell.external_attr >> 16) & stat.S_IXUSR or b"\r" in archive.read(shell):
            raise ValueError("macOS build script needs executable permissions and LF endings")
        if archive.testzip() is not None:
            raise ValueError("Source ZIP checksum error")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--web", type=Path, help="Built web/dist directory")
    parser.add_argument("--app", type=Path, help="Staged ResearchOS.app")
    parser.add_argument(
        "--dmg", type=Path, help="Check the DMG and adjacent .sha256 without mounting"
    )
    parser.add_argument("--zip", type=Path, help="Source archive from package_release.py")
    args = parser.parse_args()
    try:
        version = project_version(ROOT)
        if args.web:
            audit_web(args.web, version, ROOT / "web")
        if args.app:
            audit_app(args.app, version)
        if args.dmg:
            audit_dmg(args.dmg, version)
        if args.zip:
            audit_zip(args.zip, version)
    except (OSError, ValueError, KeyError, TypeError, RuntimeError, BadZipFile) as exc:
        parser.error(str(exc))
    print(f"ResearchOS {version}: package checks passed")


if __name__ == "__main__":
    main()
