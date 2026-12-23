#!/usr/bin/env bash
set -euo pipefail

root="$(cd "$(dirname "$0")/.." && pwd)"
cd "$root"
output="${1:-dist/macos}"
mkdir -p "$output"
output="$(cd "$output" && pwd)"
[[ "$(uname -sm)" == "Darwin arm64" ]] || { echo "需要 Apple Silicon 构建机" >&2; exit 2; }
app="$output/ResearchOS.app"
[[ ! -e "$app" ]] || { echo "请选择没有 ResearchOS.app 的输出目录" >&2; exit 2; }

work="$(mktemp -d "$output/build.XXXXXX")"
export PYINSTALLER_CONFIG_DIR="$work/pyinstaller-cache"
uv sync --frozen --all-groups
python="$root/.venv/bin/python"
version="$("$python" -c 'from importlib.metadata import version; print(version("researchos"))')"
uv pip install --target "$work/deps" --requirements macos/build-requirements.txt
npm --prefix web ci --prefer-offline --no-audit --no-fund
npm --prefix web run build

staged="$work/image/ResearchOS.app/Contents"
executables="$staged/MacOS"
resources="$staged/Resources"
helpers="$staged/Helpers"
mkdir -p "$executables" "$resources" "$helpers" "$work/ResearchOS.iconset"
swiftc -parse-as-library -O -target arm64-apple-macos14.0 -module-cache-path "$work/swift-cache" \
  macos/ResearchOS.swift -o "$executables/ResearchOS"
swiftc -target arm64-apple-macos14.0 -module-cache-path "$work/swift-cache" \
  macos/Icon.swift -o "$work/draw-icon"
"$work/draw-icon" "$work/ResearchOS.iconset"
iconutil -c icns "$work/ResearchOS.iconset" -o "$resources/ResearchOS.icns"

PYTHONPATH="$work/deps" "$python" -m PyInstaller --onedir --windowed --noconfirm --target-arch arm64 \
  --name researchos-engine --osx-bundle-identifier org.researchos.desktop.engine \
  --distpath "$work/engine-dist" --workpath "$work/engine" --specpath "$work" \
  --paths "$root/src" \
  --add-data "$root/fixtures/synthetic/corpus.json:researchos/data/synthetic" \
  --add-data "$root/benchmarks/v1:researchos/data/benchmark-v1" \
  "$root/src/researchos/desktop.py"

engine="$helpers/researchos-engine.app"
ditto "$work/engine-dist/researchos-engine.app" "$engine"
/usr/libexec/PlistBuddy -c "Add :LSBackgroundOnly bool true" "$engine/Contents/Info.plist"
codesign --force --sign - "$engine"
codesign --verify --deep --strict "$engine"

cp macos/Info.plist "$staged/Info.plist"
/usr/libexec/PlistBuddy -c "Set :CFBundleShortVersionString $version" "$staged/Info.plist"
/usr/libexec/PlistBuddy -c "Set :CFBundleVersion $version" "$staged/Info.plist"
ditto web/dist "$resources/web"
"$python" macos/notices.py "$resources/ThirdPartyNotices" "$work/deps" "$root/web/node_modules"

codesign --force --sign - "$work/image/ResearchOS.app"
codesign --verify --deep --strict "$work/image/ResearchOS.app"
ln -s /Applications "$work/image/Applications"
disk="ResearchOS-$version-macOS-arm64.dmg"
[[ ! -e "$output/$disk" ]] || { echo "磁盘映像已存在，无法覆盖" >&2; exit 2; }
hdiutil create -fs HFS+ -volname ResearchOS -srcfolder "$work/image" \
  -format UDZO "$output/$disk"
hdiutil verify "$output/$disk"
ditto "$work/image/ResearchOS.app" "$app"
(cd "$output" && shasum -a 256 "$disk" > "$disk.sha256")
echo "$output/$disk"
