#!/usr/bin/env bash
set -euo pipefail
unset CDPATH
umask 022

root="$(cd "$(dirname "$0")/.." && pwd -P)"
cd "$root"
output="dist/macos"
models=""
if [[ -n "${1:-}" && "$1" != -* ]]; then
  output="$1"
  shift
fi
if (( $# )); then
  if [[ $# != 2 || "$1" != --models || -z "${2:-}" ]]; then
    echo "用法: bash scripts/build_macos.sh [输出目录] [--models 本机模型根目录]" >&2
    exit 2
  fi
  models="$2"
  if [[ ! -d "$models/multilingual-e5-small" || ! -d "$models/mmarco-minilm" ]]; then
    echo "--models 目录中需要 multilingual-e5-small 和 mmarco-minilm 两个子目录" >&2
    exit 2
  fi
fi
[[ "$(uname -sm)" == "Darwin arm64" ]] || { echo "需要 Apple Silicon 构建机" >&2; exit 2; }
[[ ! -L "$output" ]] || { echo "请使用实际输出目录" >&2; exit 2; }
mkdir -p "$output"
output="$(cd "$output" && pwd -P)"
readonly output
require_new() {
  if [[ -e "$output/$1" || -L "$output/$1" ]]; then
    echo "输出目录已有 $1，请选择新目录" >&2
    exit 2
  fi
}
require_new ResearchOS.app

work="$(mktemp -d "$output/build.XXXXXX")"
readonly work
cleanup() {
  # Only remove this invocation's private staging tree, never the output root.
  if [[ "$work" == "$output"/build.?????? && -d "$work" && ! -L "$work" ]]; then
    /bin/rm -rf -- "$work"
  fi
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
export PYINSTALLER_CONFIG_DIR="$work/pyinstaller-cache"
# Use the target's wheel tags in a fresh environment. Wheels already installed on
# the build host can require a newer macOS even when their versions match the lock.
python_request="$(uv python find 3.12 2>/dev/null || printf '%s\n' '3.12')"
MACOSX_DEPLOYMENT_TARGET=14.0 UV_PROJECT_ENVIRONMENT="$work/venv" \
  uv sync --frozen --no-dev --extra retrieval --python "$python_request" \
    --python-platform aarch64-apple-darwin
python="$work/venv/bin/python"
version="$("$python" -c 'from scripts.audit_package import ROOT, project_version; print(project_version(ROOT))')"
disk="ResearchOS-$version-macOS-arm64.dmg"
require_new "$disk"
require_new "$disk.sha256"
uv pip install --python "$python" --target "$work/deps" --requirements macos/build-requirements.txt
npm --prefix web ci --prefer-offline --no-audit --no-fund
npm --prefix web run build
"$python" scripts/audit_package.py --web web/dist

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
  --hidden-import numpy --hidden-import tokenizers --hidden-import onnxruntime \
  --copy-metadata numpy --copy-metadata tokenizers --copy-metadata onnxruntime \
  --collect-binaries onnxruntime \
  --add-data "$root/fixtures/synthetic/corpus.json:researchos/data/synthetic" \
  "$root/src/researchos/desktop.py"

engine="$helpers/researchos-engine.app"
ditto "$work/engine-dist/researchos-engine.app" "$engine"
cp macos/Info.plist "$staged/Info.plist"
for info in "$engine/Contents/Info.plist" "$staged/Info.plist"; do
  for key in CFBundleShortVersionString CFBundleVersion; do
    if /usr/libexec/PlistBuddy -c "Print :$key" "$info" >/dev/null 2>&1; then
      /usr/libexec/PlistBuddy -c "Set :$key $version" "$info"
    else
      /usr/libexec/PlistBuddy -c "Add :$key string $version" "$info"
    fi
  done
done
/usr/bin/plutil -replace LSBackgroundOnly -bool YES "$engine/Contents/Info.plist"
codesign --force --sign - "$engine"
codesign --verify --deep --strict "$engine"

ditto web/dist "$resources/web"
"$python" macos/notices.py "$resources/ThirdPartyNotices" "$work/deps" "$root/web/node_modules"
"$python" scripts/audit_package.py --app "$work/image/ResearchOS.app"

codesign --force --sign - "$work/image/ResearchOS.app"
codesign --verify --deep --strict "$work/image/ResearchOS.app"
"$python" scripts/verify_macos.py "$work/image/ResearchOS.app"
if [[ -n "$models" ]]; then
  # Keep the clean first-run check above. Use external weights only for this extra check.
  "$python" scripts/verify_macos.py "$work/image/ResearchOS.app" --models "$models"
fi
ln -s /Applications "$work/image/Applications"
hdiutil create -fs HFS+ -volname ResearchOS -srcfolder "$work/image" \
  -format UDZO "$work/$disk"
(cd "$work" && /usr/bin/shasum -a 256 "$disk" > "$disk.sha256")
if [[ -n "$models" ]]; then
  "$python" scripts/verify_distribution.py "$work/$disk" --models "$models"
else
  "$python" scripts/verify_distribution.py "$work/$disk"
fi

# Same volume, no merging into old bundles or overwriting a previous build.
for name in ResearchOS.app "$disk" "$disk.sha256"; do require_new "$name"; done
for artifact in "$work/image/ResearchOS.app" "$work/$disk" "$work/$disk.sha256"; do
  /bin/mv -n "$artifact" "$output/"
  [[ ! -e "$artifact" ]] || { echo "输出文件冲突，已停止" >&2; exit 2; }
done
echo "$output/$disk"
