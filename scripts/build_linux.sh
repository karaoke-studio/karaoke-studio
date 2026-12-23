#!/usr/bin/env bash
# Build the Linux x86_64 package (4.5.0+): PyInstaller onedir + Skia sidecar
# + GUI Updater, packed as KaraokeStudio-linux.tar.xz (recommended for manual
# extraction, preserving POSIX modes/symlinks across desktop archive managers)
# and KaraokeStudio-linux.zip (used by the in-app updater).
#
# Build on the oldest supported glibc (CI: ubuntu-22.04); the package runs on
# that distribution or newer. Requirements on the build machine:
#   - Python 3.12 with pip, clang 21.1.8 (skia.lock.json), cmake/ninja
#   - Qt 6.11.0 gcc_64 SDK with qtbase + qtdeclarative (SKIA_QT_ROOT)
#   - libportaudio2 (bundled for users without it), patchelf, binutils, ffmpeg
#   - a default audio output (CI uses a PulseAudio null sink)
set -euo pipefail

PROJECT_ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$PROJECT_ROOT"

# Build tools (Skia build, downloads, uv) run on the machine Python; PyInstaller
# and every packaging step use build/pkg-venv, recreated from the hashed lock
# by scripts/build_env.py so nothing else installed here reaches the package.
BASE_PYTHON="${PYTHON_BIN:-python3}"
PYTHON_BIN="$PROJECT_ROOT/build/pkg-venv/bin/python"
APP_NAME="Lin-K Lyrics"
DIST_PATH="$PROJECT_ROOT/dist/linux"
WORK_PATH="$PROJECT_ROOT/build/pyinstaller-linux"
SPEC_PATH="$PROJECT_ROOT/build/spec-linux"
APP_DIST="$DIST_PATH/$APP_NAME"
APP_INTERNAL="$APP_DIST/_internal"
ASSET_NAME="KaraokeStudio-linux.zip"
TAR_ASSET_NAME="KaraokeStudio-linux.tar.xz"
SUG_SRC="$PROJECT_ROOT/krok_helper/lyrics_timing/src"
SUG_PACKAGE="$SUG_SRC/strange_uta_game"
PYQT6_BINDING_VERSION="6.11.0"
PYQT6_QT_VERSION="6.11.0"
ARCH="$(uname -m)"
if [ "$ARCH" = "aarch64" ] || [ "$ARCH" = "arm64" ]; then
  SKIA_ARCH=arm64
  QT_ARCH=gcc_arm64
  ASSET_NAME="KaraokeStudio-linux-arm64.zip"
  TAR_ASSET_NAME="KaraokeStudio-linux-arm64.tar.xz"
  DIST_PATH="$PROJECT_ROOT/dist/linux-arm64"
  WORK_PATH="$PROJECT_ROOT/build/pyinstaller-linux-arm64"
  SPEC_PATH="$PROJECT_ROOT/build/spec-linux-arm64"
else
  SKIA_ARCH=x64
  QT_ARCH=gcc_64
fi
APP_DIST="$DIST_PATH/$APP_NAME"
APP_INTERNAL="$APP_DIST/_internal"
SKIA_QT_ROOT="${SKIA_QT_ROOT:-$HOME/qt-krok/$PYQT6_QT_VERSION/$QT_ARCH}"
SKIA_NATIVE_DIR="$HOME/.cache/krok-helper/skia-deps/native/linux-$SKIA_ARCH-vulkan"
SKIA_RENDERER_NAME="krok_skia_subtitle_renderer"

if [ "$ARCH" != "x86_64" ] && [ "$ARCH" != "aarch64" ] && [ "$ARCH" != "arm64" ]; then
  echo "Unsupported Linux architecture: $ARCH"
  exit 1
fi

EXCLUDED_MODULES=(
  krok_helper.updater.macos_controller
  krok_helper.updater.macos_transport
  krok_helper.updater.macos_sparkle
  krok_helper.updater.macos_feed
  krok_helper.updater.macos_metadata
  objc
  Foundation
  AppKit
  winrt
  winrt.windows.globalization
  winrt.windows.foundation
  winrt.windows.foundation.collections
  PySide6
  PyQt5
  PyQt6.Qt3DAnimation
  PyQt6.Qt3DCore
  PyQt6.Qt3DExtras
  PyQt6.Qt3DInput
  PyQt6.Qt3DLogic
  PyQt6.Qt3DRender
  PyQt6.QtCharts
  PyQt6.QtDataVisualization
  PyQt6.QtDesigner
  PyQt6.QtNetworkAuth
  PyQt6.QtPdf
  PyQt6.QtPdfWidgets
  PyQt6.QtQuick3D
  PyQt6.QtQuickControls2
  PyQt6.QtQuickTest
  PyQt6.QtRemoteObjects
  PyQt6.QtScxml
  PyQt6.QtSensors
  PyQt6.QtSerialPort
  PyQt6.QtSql
  PyQt6.QtStateMachine
  PyQt6.QtTest
  PyQt6.QtTextToSpeech
  PyQt6.QtWebEngineQuick
  PyQt6.QtWebSockets
  PyQt6.QtWebView
  sudachidict_core
  sudachidict_full
  scipy
  matplotlib
  pandas
  pytest
  torch
  pymss
  pymss_core
  pip
)

echo "Checking Python..."
if ! command -v "$BASE_PYTHON" >/dev/null 2>&1; then
  echo "Python 3 not found. Please install Python 3.12 first."
  exit 1
fi

# Packaging dependencies come only from scripts/build-requirements.lock (shared
# by all platforms, hashes required). hdiffpatch goes into the Updater only.
echo "Preparing the packaging environment..."
"$BASE_PYTHON" scripts/build_env.py
"$BASE_PYTHON" scripts/fetch_deno.py

echo "Checking bundled SUG source path..."
"$PYTHON_BIN" - <<PY
import sys
from pathlib import Path
src = Path(r"$SUG_SRC").resolve()
sys.path.insert(0, str(src))
import strange_uta_game
actual = Path(strange_uta_game.__file__).resolve()
expected = src / "strange_uta_game" / "__init__.py"
print(f"  strange_uta_game: {actual}")
raise SystemExit(0 if actual == expected else f"Expected {expected}, got {actual}")
PY

# sounddevice finds PortAudio through the system; the package ships a copy for
# users who have not installed libportaudio2 (see linux_portaudio_rthook.py).
# Consume all of ldconfig -p so set -o pipefail does not fail on SIGPIPE.
PORTAUDIO_LIB="${PORTAUDIO_LIB:-$(/sbin/ldconfig -p | awk '/libportaudio\.so\.2/ && !p {p=$NF} END {if (p) print p}')}"
if [ -z "$PORTAUDIO_LIB" ] || [ ! -f "$PORTAUDIO_LIB" ]; then
  echo "libportaudio.so.2 not found. Install libportaudio2 or set PORTAUDIO_LIB."
  exit 1
fi
PORTAUDIO_LIB="$(readlink -f "$PORTAUDIO_LIB")"
echo "  PortAudio: $PORTAUDIO_LIB"
# Bundle it under its soname, the name the runtime hook looks for.
PORTAUDIO_STAGE="$PROJECT_ROOT/build/vendor/portaudio"
mkdir -p "$PORTAUDIO_STAGE"
cp -f "$PORTAUDIO_LIB" "$PORTAUDIO_STAGE/libportaudio.so.2"
PORTAUDIO_LIB="$PORTAUDIO_STAGE/libportaudio.so.2"

if [ "${SKIP_SKIA_BUILD:-}" = "1" ]; then
  # Local use: the sidecar in $SKIA_NATIVE_DIR was just built from this tree.
  echo "Using the existing Skia subtitle renderer in $SKIA_NATIVE_DIR"
else
  echo "Building Skia subtitle renderer..."
  if [ ! -f "$SKIA_QT_ROOT/lib/cmake/Qt6Quick/Qt6QuickConfig.cmake" ]; then
    echo "Qt $PYQT6_QT_VERSION SDK not found at $SKIA_QT_ROOT (set SKIA_QT_ROOT)."
    exit 1
  fi
  "$BASE_PYTHON" scripts/build_skia_renderer.py --platform linux --arch "$SKIA_ARCH" --gpu-api vulkan --qt-root "$SKIA_QT_ROOT"
fi

echo "Building GUI Updater..."
"$PYTHON_BIN" krok_helper/updater_app/build_updater.py

echo "Checking Linux packaging tools..."
for tool in patchelf objdump ffmpeg; do
  command -v "$tool" >/dev/null || { echo "$tool is required."; exit 1; }
done

mkdir -p "$DIST_PATH" "$WORK_PATH" "$SPEC_PATH"
rm -rf "$APP_DIST"

PYINSTALLER_ARGS=(
  --noconfirm
  --clean
  --windowed
  --onedir
  --name "$APP_NAME"
  --distpath "$DIST_PATH"
  --workpath "$WORK_PATH"
  --specpath "$SPEC_PATH"
  --paths "$SUG_SRC"
  --add-data "$PROJECT_ROOT/krok_helper/assets:krok_helper/assets"
  --add-data "$PROJECT_ROOT/krok_helper/subtitle_render/frontend/preview/*.qml:krok_helper/subtitle_render/frontend/preview"
  --add-data "$SUG_PACKAGE/config:strange_uta_game/config"
  --add-data "$SUG_PACKAGE/resource:strange_uta_game/resource"
  --collect-all qfluentwidgets
  --collect-all yt_dlp
  --collect-all yt_dlp_ejs
  --add-binary "$PROJECT_ROOT/build/vendor/deno/deno:tools/deno"
  --add-data "$PROJECT_ROOT/build/vendor/deno/LICENSE:tools/deno"
  --add-binary "$PORTAUDIO_LIB:."
  --runtime-hook "$PROJECT_ROOT/scripts/linux_library_path_rthook.py"
  --runtime-hook "$PROJECT_ROOT/scripts/linux_portaudio_rthook.py"
  --collect-all sounddevice
  --collect-all soundfile
  --collect-all pedalboard
  --collect-all pykakasi
  --collect-all sudachipy
  --collect-all pyphen
  --collect-all jieba
  --collect-all pypinyin
  --collect-data sudachidict_small
  --collect-binaries soundfile
  --collect-submodules strange_uta_game
  --hidden-import sounddevice
  --hidden-import soundfile
  --hidden-import pedalboard
  --hidden-import pedalboard.io
  --hidden-import pedalboard.io.AudioFile
  --hidden-import pedalboard.io.StreamResampler
  --hidden-import pedalboard.time_stretch
  --hidden-import numpy
  --hidden-import pykakasi
  --hidden-import pykakasi.kakasi
  --hidden-import jaconv
  --hidden-import sudachipy
  --hidden-import sudachidict_small
  --hidden-import PyQt6.sip
  --hidden-import PyQt6.QtMultimedia
  --hidden-import PyQt6.QtMultimediaWidgets
  --hidden-import PyQt6.QtWebEngineCore
  --hidden-import PyQt6.QtWebEngineWidgets
  --hidden-import encodings.idna
  --hidden-import colorsys
  --hidden-import krok_helper.updater.posix_zip
)
for module in "${EXCLUDED_MODULES[@]}"; do
  PYINSTALLER_ARGS+=(--exclude-module "$module")
done

echo "Building Linux package..."
"$PYTHON_BIN" -m PyInstaller "${PYINSTALLER_ARGS[@]}" app.py

# Qt 6.11's FFmpeg requests vaMapBuffer2, but its bundled VA stub only exports
# vaMapBuffer. Add the ABI-compatible default-flags entry point beside Qt's
# libavutil and make it an explicit dependency so the loader resolves it before
# multimedia initialization (including software decoding).
echo "Adding the Qt FFmpeg VA compatibility shim..."
if command -v cc >/dev/null 2>&1; then
  C_COMPILER=cc
elif command -v gcc-12 >/dev/null 2>&1; then
  C_COMPILER=gcc-12
else
  echo "A C compiler (cc or gcc-12) is required for the Qt VA compatibility shim."
  exit 1
fi
FFMPEG_AVUTIL="$APP_INTERNAL/PyQt6/Qt6/lib/libavutil.so.59"
if [ ! -f "$FFMPEG_AVUTIL" ]; then
  echo "Qt FFmpeg libavutil.so.59 was not collected."
  exit 1
fi
VA_COMPAT_LIB="$(dirname "$FFMPEG_AVUTIL")/libkrok-va-compat.so"
"$C_COMPILER" -shared -fPIC -O2 -Wl,-soname,libkrok-va-compat.so \
  "$PROJECT_ROOT/scripts/linux_va_compat.c" -o "$VA_COMPAT_LIB"
install -m 0755 "$VA_COMPAT_LIB" "$APP_INTERNAL/libkrok-va-compat.so"
patchelf --add-needed libkrok-va-compat.so "$FFMPEG_AVUTIL"
patchelf --set-rpath '$ORIGIN:$ORIGIN/../../..' "$FFMPEG_AVUTIL"

# The embedded AI timing worker runs SUG sources in an external interpreter
# (runpy), so the bundle needs the real .py tree, as on macOS.
echo "Copying SUG source tree for the AI timing worker..."
SUG_DST="$APP_INTERNAL/strange_uta_game"
mkdir -p "$SUG_DST"
(cd "$SUG_PACKAGE" && find . -type d -name __pycache__ -prune -o -type f ! -name '*.pyc' -print0 \
  | while IFS= read -r -d '' file; do
      mkdir -p "$SUG_DST/$(dirname "$file")"
      cp -f "$file" "$SUG_DST/$file"
    done)

echo "Adding Updater and Skia sidecar..."
install -m 0755 "$PROJECT_ROOT/krok_helper/updater_app/dist/Updater" "$APP_DIST/Updater"
install -m 0755 "$SKIA_NATIVE_DIR/$SKIA_RENDERER_NAME" "$APP_DIST/$SKIA_RENDERER_NAME"
"$PYTHON_BIN" -m scripts.skia_build.deployment "$SKIA_NATIVE_DIR" "$APP_DIST"

# Build on Ubuntu 22.04 (oldest supported glibc); newer distros ship a
# backward-compatible libstdc++.so.6 and libgcc_s.so.1. Keeping the older
# Ubuntu 22.04 copies in _internal/ breaks in-process dlopen() of host Mesa/
# Vulkan/PipeWire plugins that require newer GLIBCXX/CXXABI symbols.
echo "Removing bundled libstdc++.so.6 and libgcc_s.so.1..."
rm -f "$APP_INTERNAL"/libstdc++.so.6* "$APP_INTERNAL"/libgcc_s.so.1*

# ALSA plugins are selected at runtime using distribution-specific paths. A
# build-host libasound.so.2 makes ALSA search the builder's path on every host.
echo "Using the host ALSA library and plugin set..."
rm -f "$APP_INTERNAL/libasound.so.2"

echo "Validating Linux package contents..."
REQUIRED_ROOT=("$APP_NAME" "Updater" "$SKIA_RENDERER_NAME")
REQUIRED_INTERNAL=(
  "libportaudio.so.2"
  "libkrok-va-compat.so"
  "PyQt6/Qt6/lib/libkrok-va-compat.so"
  "krok_helper/assets/logo/logo.jpg"
  "krok_helper/assets/platforms/youtube.svg"
  "krok_helper/assets/i18n/workbench.en_US.qm"
  "krok_helper/assets/i18n/embedded_sug.en_US.qm"
  "krok_helper/assets/i18n/workbench.ja_JP.qm"
  "strange_uta_game/frontend/localization/translations/app.en_US.qm"
  "strange_uta_game/frontend/localization/translations/app.ja_JP.qm"
  "strange_uta_game/frontend/localization/translations/app.en_US.ts"
  "strange_uta_game/frontend/localization/translations/app.ja_JP.ts"
  "jieba/dict.txt"
  "strange_uta_game/config/config.json"
  "strange_uta_game/config/dictionary.json"
  "strange_uta_game/backend/application/ai_timing/worker/client.py"
  "strange_uta_game/resource/sounds/press.wav"
  "tools/deno/deno"
)
missing=0
for rel in "${REQUIRED_ROOT[@]}"; do
  if [ ! -x "$APP_DIST/$rel" ]; then echo "Missing executable: $APP_DIST/$rel"; missing=1; fi
done
for rel in "${REQUIRED_INTERNAL[@]}"; do
  if [ ! -e "$APP_INTERNAL/$rel" ]; then echo "Missing package file: $APP_INTERNAL/$rel"; missing=1; fi
done
for forbidden_dir in torch functorch torchgen pymss pymss_core pip; do
  if find "$APP_INTERNAL" -type d -name "$forbidden_dir" -print -quit | grep -q .; then
    echo "$forbidden_dir must not be bundled in $APP_NAME"; missing=1
  fi
done
for forbidden_lib in libstdc++.so.6 libgcc_s.so.1; do
  if [ -e "$APP_INTERNAL/$forbidden_lib" ]; then
    echo "$forbidden_lib must not be bundled in $APP_NAME"; missing=1
  fi
done
if [ "$missing" -ne 0 ]; then
  exit 1
fi
if [ -e "$APP_INTERNAL/libasound.so.2" ]; then
  echo "Host ALSA library must not be shadowed by a bundled libasound.so.2."
  exit 1
fi
if ! objdump -T "$FFMPEG_AVUTIL" | grep 'DF \*UND\*.*vaMapBuffer2' >/dev/null; then
  echo "Qt FFmpeg no longer needs vaMapBuffer2; revalidate the compatibility shim."
  exit 1
fi
ldd -r "$APP_INTERNAL/PyQt6/Qt6/plugins/multimedia/libffmpegmediaplugin.so" 2>&1 \
  | tee "$PROJECT_ROOT/build/linux-multimedia-link-check.log"
if grep -q 'undefined symbol: vaMapBuffer2' "$PROJECT_ROOT/build/linux-multimedia-link-check.log"; then
  echo "Qt FFmpeg VA symbol validation failed."
  exit 1
fi
echo "Package content validation passed."

# Build machines are usually headless; the smoke checks need no window.
echo "Validating packaged multiprocessing spawn..."
QT_QPA_PLATFORM=offscreen "$APP_DIST/$APP_NAME" --package-spawn-smoke
echo "Validating packaged Skia subtitle renderer..."
QT_QPA_PLATFORM=offscreen "$APP_DIST/$APP_NAME" --package-skia-smoke
echo "Validating packaged PortAudio..."
QT_QPA_PLATFORM=offscreen "$APP_DIST/$APP_NAME" --package-audio-smoke
echo "Validating packaged Qt plugin loading and system FFmpeg decoding..."
QT_QPA_PLATFORM=offscreen "$APP_DIST/$APP_NAME" --package-multimedia-smoke
echo "Packaged smoke checks passed."

echo "Creating $ASSET_NAME and $TAR_ASSET_NAME..."
rm -f "$PROJECT_ROOT/dist/$ASSET_NAME" "$PROJECT_ROOT/dist/$ASSET_NAME.sha256" \
  "$PROJECT_ROOT/dist/$TAR_ASSET_NAME" "$PROJECT_ROOT/dist/$TAR_ASSET_NAME.sha256"
"$PYTHON_BIN" -m krok_helper.updater.posix_zip "$APP_DIST" "$PROJECT_ROOT/dist/$ASSET_NAME" --prefix "$APP_NAME"
# tar natively preserves symlinks and executable bits in desktop archive managers
# (e.g. KDE Dolphin/Ark, whose libzip plugin turns ZIP symlinks into plain files).
XZ_OPT="${XZ_OPT:--T0}" tar -C "$DIST_PATH" -cJf "$PROJECT_ROOT/dist/$TAR_ASSET_NAME" "$APP_NAME"
(cd "$PROJECT_ROOT/dist" && sha256sum "$ASSET_NAME" > "$ASSET_NAME.sha256" && sha256sum "$TAR_ASSET_NAME" > "$TAR_ASSET_NAME.sha256")

echo
echo "Build complete:"
echo "$PROJECT_ROOT/dist/$TAR_ASSET_NAME"
echo "$PROJECT_ROOT/dist/$ASSET_NAME"
