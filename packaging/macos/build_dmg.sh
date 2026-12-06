#!/bin/bash
# Build "Local Portrait Studio" as a normal Mac app inside a disk image (.dmg) for people who never use
# Terminal: they open the .dmg, drag the app to Applications and double-click it. No Python needed.
#
# Run once on an Apple Silicon Mac (the build itself needs the internet; the app does not):
#   ./packaging/macos/build_dmg.sh                    # app only (~0.7 GB); users get the model in the app
#   ./packaging/macos/build_dmg.sh --with-model       # + Stable Diffusion 1.5 Inpainting inside (~3.4 GB), fully offline
#   ./packaging/macos/build_dmg.sh --with-model dreamshaper8  # + DreamShaper 8 instead (~3.4 GB)
#   ./packaging/macos/build_dmg.sh --with-model sdxl  # + SDXL instead (~7.6 GB)
#
# Optional, with an Apple Developer account (removes the "cannot verify developer" warning):
#   export LPS_CODESIGN_IDENTITY="Developer ID Application: Your Name (TEAMID)"
#   export APPLE_ID=you@example.com APPLE_TEAM_ID=TEAMID APPLE_APP_PASSWORD=abcd-efgh-ijkl-mnop
#   ./packaging/macos/build_dmg.sh --with-model --notarize
set -euo pipefail
cd "$(dirname "$0")/../.."
ROOT="$(pwd)"
MODEL=""
NOTARIZE=0
SELF_TEST=1
while [[ $# -gt 0 ]]; do
  case "$1" in
    --with-model)
      if [[ "${2:-}" =~ ^(dreamshaper8|sd15|sdxl)$ ]]; then MODEL="$2"; shift; else MODEL="sd15"; fi ;;
    --notarize) NOTARIZE=1 ;;
    --skip-self-test) SELF_TEST=0 ;;
    -h|--help) sed -n '2,/^set -euo/p' "$0" | sed '$d'; exit 0 ;;
    *) echo "Unknown option: $1 (see --help)"; exit 2 ;;
  esac
  shift
done

step() { printf "\n\033[1m%s\033[0m\n" "$1"; }
fail() { printf "\n\033[31mBuild failed:\033[0m %s\n" "$1"; exit 1; }

[[ "$(uname)" == "Darwin" ]] || fail "this script must run on macOS."
ARCH="$(uname -m)"
[[ "$ARCH" == "arm64" ]] || echo "Note: building on $ARCH. The app will only run on $ARCH Macs."
for tool in hdiutil iconutil codesign ditto; do
  command -v "$tool" >/dev/null || fail "$tool not found (install Xcode Command Line Tools: xcode-select --install)."
done

PY=""
for c in python3.12 python3.11 python3.13 /opt/homebrew/bin/python3 /usr/local/bin/python3 python3; do
  if command -v "$c" >/dev/null 2>&1; then
    v=$("$c" -c 'import sys; print("%d.%d" % sys.version_info[:2])' 2>/dev/null || true)
    case "$v" in 3.11|3.12|3.13) PY="$(command -v "$c")"; break ;; esac
  fi
done
[[ -n "$PY" ]] || fail "Python 3.11-3.13 is needed to BUILD the app (users don't need it): brew install python@3.12"

BUILD="$ROOT/build/macos"
DIST="$ROOT/dist"
mkdir -p "$BUILD" "$DIST"
VERSION="$("$PY" -c 'import sys; sys.path.insert(0, "."); import portrait_studio; print(portrait_studio.__version__)')"
APP_NAME="Local Portrait Studio"

step "1/7  Build environment ($("$PY" --version))"
[[ -x "$BUILD/venv/bin/python" ]] || "$PY" -m venv "$BUILD/venv"
VPY="$BUILD/venv/bin/python"
export PIP_DISABLE_PIP_VERSION_CHECK=1 HF_HUB_DISABLE_TELEMETRY=1
"$VPY" -m pip install -q --upgrade pip wheel
"$VPY" -m pip install -q -r requirements.txt -r requirements-ai.txt "pyinstaller>=6.10"

step "2/7  App icon"
rm -rf "$BUILD/AppIcon.iconset"
"$VPY" scripts/make_icon.py "$BUILD/AppIcon.iconset" >/dev/null
iconutil -c icns "$BUILD/AppIcon.iconset" -o "$BUILD/AppIcon.icns"

step "3/7  Packaging Python, Qt, PyTorch and the app (several minutes)"
rm -rf "$BUILD/dist"
LPS_ICNS="$BUILD/AppIcon.icns" "$VPY" -m PyInstaller packaging/LocalPortraitStudio.spec --noconfirm --clean \
  --log-level WARN --distpath "$BUILD/dist" --workpath "$BUILD/work"
APP="$BUILD/dist/$APP_NAME.app"
[[ -d "$APP" ]] || fail "PyInstaller did not produce $APP"

SUFFIX=""
if [[ -n "$MODEL" ]]; then
  step "4/7  Bundling the AI model ($MODEL)"
  # Downloaded once into build/macos/models and reused by later builds (resumable, checksum-verified).
  "$VPY" -m portrait_studio.downloader --model "$MODEL" --dest "$BUILD/models" --installed-by "bundled with the app"
  mkdir -p "$APP/Contents/Resources/models"
  for m in "$BUILD/models"/*/; do       # the editing model + the portrait-analysis helper
    if [[ -f "$m/model_index.json" || -f "$m/config.json" ]]; then
      ditto "$m" "$APP/Contents/Resources/models/$(basename "$m")"
    fi
  done
  SUFFIX="-with-model"
else
  step "4/7  No model bundled (users download it with the in-app Setup Assistant)"
fi

if [[ "$SELF_TEST" == "1" ]]; then
  step "5/7  Self-test of the built app (engine start$([[ -n "$MODEL" ]] && echo ", real model on the Apple GPU"))"
  rm -rf "$BUILD/selftest-home"
  if ! QT_QPA_PLATFORM=offscreen LPS_HOME="$BUILD/selftest-home" "$APP/Contents/MacOS/LocalPortraitStudio" \
       --self-test --out "$BUILD/selftest.json"; then
    cat "$BUILD/selftest.json" 2>/dev/null || true
    fail "the self-test failed (details above, logs in $BUILD/selftest-home/Logs)."
  fi
else
  step "5/7  Self-test skipped"
fi

step "6/7  Code signing"
if [[ -n "${LPS_CODESIGN_IDENTITY:-}" ]]; then
  ENT="$ROOT/packaging/macos/entitlements.plist"
  # Inside-out: every Mach-O file, then the bundle (hardened runtime, as notarization requires).
  while IFS= read -r -d '' f; do
    if file "$f" | grep -q "Mach-O"; then
      codesign --force --timestamp --options runtime --entitlements "$ENT" --sign "$LPS_CODESIGN_IDENTITY" "$f"
    fi
  done < <(find "$APP/Contents" -type f \( -name "*.so" -o -name "*.dylib" -o -perm -u+x \) -print0)
  codesign --force --timestamp --options runtime --entitlements "$ENT" --sign "$LPS_CODESIGN_IDENTITY" "$APP"
  echo "Signed with: $LPS_CODESIGN_IDENTITY"
else
  codesign --force --deep --sign - "$APP"
  echo "Ad-hoc signature (no Apple Developer ID). Users confirm once via System Settings → Privacy & Security."
fi
codesign --verify --deep --strict "$APP" || fail "code signature verification failed."

step "7/7  Disk image"
STAGE="$BUILD/dmg"
rm -rf "$STAGE"
mkdir -p "$STAGE"
ditto "$APP" "$STAGE/$APP_NAME.app"
ln -s /Applications "$STAGE/Applications"
cp "$ROOT/packaging/macos/Read Me First.txt" "$STAGE/Read Me First.txt"
[[ -f "$ROOT/docs/USER_GUIDE.html" ]] && cp "$ROOT/docs/USER_GUIDE.html" "$STAGE/User Guide.html"
DMG="$DIST/LocalPortraitStudio-$VERSION-$ARCH$SUFFIX.dmg"
rm -f "$DMG"
hdiutil create -volname "$APP_NAME" -srcfolder "$STAGE" -ov -format ULFO "$DMG" >/dev/null
if [[ -n "${LPS_CODESIGN_IDENTITY:-}" ]]; then
  codesign --force --timestamp --sign "$LPS_CODESIGN_IDENTITY" "$DMG"
fi

if [[ "$NOTARIZE" == "1" ]]; then
  [[ -n "${APPLE_ID:-}" && -n "${APPLE_TEAM_ID:-}" && -n "${APPLE_APP_PASSWORD:-}" && -n "${LPS_CODESIGN_IDENTITY:-}" ]] \
    || fail "--notarize needs LPS_CODESIGN_IDENTITY, APPLE_ID, APPLE_TEAM_ID and APPLE_APP_PASSWORD."
  step "Notarizing with Apple (several minutes)"
  xcrun notarytool submit "$DMG" --apple-id "$APPLE_ID" --team-id "$APPLE_TEAM_ID" \
    --password "$APPLE_APP_PASSWORD" --wait
  xcrun stapler staple "$DMG"
fi

step "Done"
echo "  $DMG  ($(du -h "$DMG" | cut -f1))"
echo
echo "Give this file to users. They open it, drag '$APP_NAME' onto Applications, and double-click it."
echo "Test it yourself first: open the .dmg, install, and launch the app with Wi-Fi turned off."
