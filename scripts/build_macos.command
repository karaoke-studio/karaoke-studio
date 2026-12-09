#!/usr/bin/env bash
set -euo pipefail

PROJECT_ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$PROJECT_ROOT"

PYTHON_BIN="${PYTHON_BIN:-python3}"
APP_NAME="Lin-K Lyrics"
APP_BUNDLE_ID="io.github.karaoke-studio.lin-k-lyrics"
DIST_PATH="$PROJECT_ROOT/dist/macos"
WORK_PATH="$PROJECT_ROOT/build/pyinstaller-macos"
SPEC_PATH="$PROJECT_ROOT/build/spec-macos"
SPARKLE_SDK_DIR="$PROJECT_ROOT/build/sparkle-2.9.6"
APP_DIST="$DIST_PATH/$APP_NAME.app"
SUG_SRC="$PROJECT_ROOT/krok_helper/lyrics_timing/src"
SUG_PACKAGE="$SUG_SRC/strange_uta_game"
SUG_VERSION_FILE="$SUG_PACKAGE/__version__.py"
SUG_VERSION_BACKUP=""
PYQT6_BINDING_VERSION="6.11.0"
PYQT6_QT_VERSION="6.11.0"
case "$(uname -m)" in
  arm64) SKIA_ARCH="arm64" ;;
  *) SKIA_ARCH="x64" ;;
esac
# Skia sidecar（4.5.0 起随包且默认启用）链接与 PyQt6 同版本的 Qt SDK
# （aqt：clang_64，含 qtbase + qtdeclarative）。
SKIA_QT_ROOT="${SKIA_QT_ROOT:-$HOME/qt-krok/$PYQT6_QT_VERSION/macos}"
SKIA_NATIVE_DIR="$HOME/.cache/krok-helper/skia-deps/native/macos-$SKIA_ARCH-metal"

EXCLUDED_MODULES=(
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
  winrt
  winrt.windows.globalization
  winrt.windows.foundation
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

KEEP_TRANSLATIONS=(
  qtbase_zh_CN.qm
  qtbase_zh_TW.qm
  qtbase_ja.qm
  qt_zh_CN.qm
  qt_zh_TW.qm
  qt_ja.qm
)

REMOVE_PLUGIN_FILES=(
  "platforms/libqminimal.dylib"
  "platforms/libqoffscreen.dylib"
  "imageformats/libqicns.dylib"
  "imageformats/libqpdf.dylib"
  "imageformats/libqtga.dylib"
  "imageformats/libqwbmp.dylib"
  "tls/libqcertonlybackend.dylib"
  "tls/libqopensslbackend.dylib"
  "generic/libqtuiotouchplugin.dylib"
  "networkinformation/libqnetworklistmanager.dylib"
  "platforminputcontexts/libqtvirtualkeyboardplugin.dylib"
)

REMOVE_PLUGIN_DIRS=(
  generic
  networkinformation
  platforminputcontexts
)

REMOVE_QT_LIBS=(
  "QtPdf.framework"
  "QtVirtualKeyboard.framework"
)

ensure_pyqt6() {
  echo "Checking PyQt6 $PYQT6_BINDING_VERSION with Qt $PYQT6_QT_VERSION..."
  if ! "$PYTHON_BIN" -c "from PyQt6.QtCore import PYQT_VERSION_STR, qVersion; raise SystemExit(0 if PYQT_VERSION_STR == '$PYQT6_BINDING_VERSION' and qVersion() == '$PYQT6_QT_VERSION' else 1)" >/dev/null 2>&1; then
    echo "Installing PyQt6 $PYQT6_BINDING_VERSION with Qt $PYQT6_QT_VERSION..."
    if ! "$PYTHON_BIN" -m pip install --upgrade "PyQt6==$PYQT6_BINDING_VERSION" "PyQt6-Qt6==$PYQT6_QT_VERSION"; then
      echo "Failed to install PyQt6 $PYQT6_BINDING_VERSION with Qt $PYQT6_QT_VERSION."
      if [ -z "${CI:-}" ]; then
        read -r -p "Press Enter to close..."
      fi
      exit 1
    fi
  fi
}

ensure_pkg() {
  local module="$1"
  local pip_name="$2"
  echo "Checking $module..."
  if ! "$PYTHON_BIN" -c "import $module" >/dev/null 2>&1; then
    echo "$module not found, installing $pip_name..."
    if ! "$PYTHON_BIN" -m pip install "$pip_name"; then
      echo "Failed to install $pip_name."
      if [ -z "${CI:-}" ]; then
        read -r -p "Press Enter to close..."
      fi
      exit 1
    fi
  fi
}

echo "Checking Python..."
if ! command -v "$PYTHON_BIN" >/dev/null 2>&1; then
  echo "Python 3 not found. Please install Python 3.10+ first."
  if [ -z "${CI:-}" ]; then
    read -r -p "Press Enter to close..."
  fi
  exit 1
fi

ensure_pkg PyInstaller pyinstaller
ensure_pkg PIL pillow
ensure_pyqt6
ensure_pkg fontTools fonttools
ensure_pkg qfluentwidgets "PyQt6-Fluent-Widgets"
# Keep bindings and browser runtime aligned with the host Qt.
"$PYTHON_BIN" -m pip install "PyQt6==$PYQT6_BINDING_VERSION" "PyQt6-Qt6==$PYQT6_QT_VERSION" "PyQt6-WebEngine==6.11.0" "PyQt6-WebEngine-Qt6==6.11.0"
"$PYTHON_BIN" -m pip install "yt-dlp[default]"
"$PYTHON_BIN" scripts/fetch_deno.py
ensure_pkg requests requests
ensure_pkg segno segno==1.6.6
ensure_pkg objc "pyobjc-core==12.2.2"
ensure_pkg AppKit "pyobjc-framework-Cocoa==12.2.2"
ensure_pkg psutil psutil

export KROK_SPARKLE_PUBLIC_ED_KEY="$("$PYTHON_BIN" -c 'import os; print(os.environ.get("KROK_SPARKLE_PUBLIC_ED_KEY", "").strip())')"
echo "Preparing signed macOS updater support..."
"$PYTHON_BIN" "$PROJECT_ROOT/scripts/prepare_macos_updater.py" --sdk-dir "$SPARKLE_SDK_DIR"
ensure_pkg sounddevice sounddevice
ensure_pkg soundfile soundfile
ensure_pkg pedalboard pedalboard
ensure_pkg numpy numpy
ensure_pkg pykakasi pykakasi
ensure_pkg jaconv jaconv
ensure_pkg pyphen pyphen
ensure_pkg sudachipy sudachipy
ensure_pkg sudachidict_small sudachidict_small
ensure_pkg jieba jieba
ensure_pkg pypinyin pypinyin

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

SUG_VERSION_BACKUP="$(mktemp)"
cp "$SUG_VERSION_FILE" "$SUG_VERSION_BACKUP"
restore_sug_version() {
  if [ -n "$SUG_VERSION_BACKUP" ] && [ -f "$SUG_VERSION_BACKUP" ]; then
    cp "$SUG_VERSION_BACKUP" "$SUG_VERSION_FILE"
    rm -f "$SUG_VERSION_BACKUP"
  fi
}
trap restore_sug_version EXIT

echo "Setting SUG package variant for this build..."
"$PYTHON_BIN" - <<PY
from pathlib import Path
import platform
import re
variant = {"arm64": "mac-arm64", "x86_64": "mac-intel"}.get(platform.machine())
if variant is None:
    raise SystemExit(f"Unsupported macOS build architecture: {platform.machine()}")
path = Path(r"$SUG_VERSION_FILE")
text = path.read_text(encoding="utf-8")
patched = re.sub(r'^(VARIANT\s*=\s*)"[^"]*"', rf'\1"{variant}"', text, flags=re.MULTILINE)
if patched == text:
    raise SystemExit("Could not patch VARIANT in strange_uta_game/__version__.py")
path.write_text(patched, encoding="utf-8")
print(f"  SUG variant: {variant}")
PY

mkdir -p "$DIST_PATH" "$WORK_PATH" "$SPEC_PATH"

PYINSTALLER_ARGS=(
  --noconfirm
  --clean
  --windowed
  --onedir
  --name "$APP_NAME"
  --icon "$PROJECT_ROOT/krok_helper/assets/logo/logo.ico"
  --osx-bundle-identifier "$APP_BUNDLE_ID"
  --distpath "$DIST_PATH"
  --workpath "$WORK_PATH"
  --specpath "$SPEC_PATH"
  --paths "$SUG_SRC"
  --add-data "$PROJECT_ROOT/krok_helper/assets:krok_helper/assets"
  --add-data "$PROJECT_ROOT/krok_helper/subtitle_render/frontend/preview/*.qml:krok_helper/subtitle_render/frontend/preview"
  --add-data "$SUG_PACKAGE/config:strange_uta_game/config"
  --add-data "$SUG_PACKAGE/resource:strange_uta_game/resource"
  --add-data "$SUG_PACKAGE/bass:strange_uta_game/bass"
  --collect-all qfluentwidgets
  --collect-all yt_dlp
  --collect-all yt_dlp_ejs
  --add-binary "$PROJECT_ROOT/build/vendor/deno/deno:tools/deno"
  --add-data "$PROJECT_ROOT/build/vendor/deno/LICENSE:tools/deno"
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
  --hidden-import objc
  --hidden-import Foundation
  --hidden-import AppKit
  --hidden-import colorsys
)

for module in "${EXCLUDED_MODULES[@]}"; do
  PYINSTALLER_ARGS+=(--exclude-module "$module")
done

echo "Building macOS package..."
if ! "$PYTHON_BIN" -m PyInstaller "${PYINSTALLER_ARGS[@]}" app.py; then
  echo
  echo "Build failed."
  if [ -z "${CI:-}" ]; then
    read -r -p "Press Enter to close..."
  fi
  exit 1
fi

echo "Trimming macOS package..."
PYQT_DIR="$(find "$APP_DIST" -type d \( -name PyQt6 -o -name PySide6 \) -print -quit || true)"
if [ -z "$PYQT_DIR" ] || [ ! -d "$PYQT_DIR" ]; then
  echo "PyQt6 directory not found inside $APP_DIST, skipping trim."
else
  TRANSLATIONS_DIR="$(find "$PYQT_DIR" -type d -name translations -print -quit || true)"
  if [ -n "$TRANSLATIONS_DIR" ] && [ -d "$TRANSLATIONS_DIR" ]; then
    while IFS= read -r -d '' file; do
      keep_file=0
      # Chromium locale packs are required by the login helper.
      case "$file" in */qtwebengine_locales/*.pak) continue ;; esac
      for keep in "${KEEP_TRANSLATIONS[@]}"; do
        if [ "$(basename "$file")" = "$keep" ]; then
          keep_file=1
          break
        fi
      done
      if [ "$keep_file" -eq 0 ]; then
        rm -f "$file"
      fi
    done < <(find "$TRANSLATIONS_DIR" -type f -print0)
  fi

  PLUGINS_DIR="$PYQT_DIR/Qt6/plugins"
  if [ -n "$PLUGINS_DIR" ] && [ -d "$PLUGINS_DIR" ]; then
    for rel in "${REMOVE_PLUGIN_FILES[@]}"; do
      target="$PLUGINS_DIR/$rel"
      if [ -e "$target" ]; then
        rm -f "$target"
      fi
    done

    for rel in "${REMOVE_PLUGIN_DIRS[@]}"; do
      target="$PLUGINS_DIR/$rel"
      if [ -d "$target" ] && [ -z "$(find "$target" -mindepth 1 -print -quit)" ]; then
        rmdir "$target"
      fi
    done
  fi
fi

for rel in "${REMOVE_QT_LIBS[@]}"; do
  while IFS= read -r -d '' target; do
    rm -rf "$target"
  done < <(find "$APP_DIST" -name "$rel" -print0)
  # PyInstaller also links framework binaries into both Contents directories.
  for content_dir in Frameworks Resources; do
    alias_path="$APP_DIST/Contents/$content_dir/${rel%.framework}"
    if [ -L "$alias_path" ]; then
      rm -f "$alias_path"
    fi
  done
done

# 嵌入的 AI 打轴 worker 以外部解释器子进程运行，runpy 引导要求 bundle
# 内 strange_uta_game 下有真实 .py 源码；--collect-submodules 只服务
# frozen 应用自身（PYZ），数据 add-data 只落了 config/resource/bass。
# 打包末尾补复制 submodule 源码树到同相对路径（剔除 __pycache__/.pyc）。
echo "Copying SUG source tree for the AI timing worker..."
APP_INTERNAL="$APP_DIST/Contents/Frameworks"
if [ ! -d "$APP_INTERNAL" ]; then
  APP_INTERNAL="$APP_DIST/Contents/Resources"
fi
if [ ! -d "$APP_INTERNAL" ]; then
  echo "Could not locate PyInstaller internal directory in $APP_DIST"
  exit 1
fi
SUG_DST="$APP_INTERNAL/strange_uta_game"
mkdir -p "$SUG_DST"
if ! rsync -a --exclude '__pycache__' --exclude '*.pyc' "$SUG_PACKAGE"/ "$SUG_DST"/; then
  echo "Failed to copy the SUG source tree."
  exit 1
fi
if [ ! -f "$SUG_DST/backend/application/ai_timing/worker/client.py" ]; then
  echo "SUG worker source missing after copy."
  exit 1
fi

echo "Validating macOS package contents..."
REQUIRED_FILES=(
  "krok_helper/assets/logo/logo.jpg"
  "krok_helper/assets/logo/start.jpg"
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
  "strange_uta_game/config/cmudict-0.7b"
  "strange_uta_game/config/e2k.txt"
  "strange_uta_game/config/g2p_en_checkpoint20.npz"
  "strange_uta_game/config/kanji_readings.json"
  "strange_uta_game/config/hanja_korean.json"
  "strange_uta_game/backend/application/ai_timing/worker/client.py"
  "strange_uta_game/resource/icon.ico"
  "strange_uta_game/resource/sounds/press.wav"
)
missing=0
for rel in "${REQUIRED_FILES[@]}"; do
  if [ ! -f "$APP_INTERNAL/$rel" ]; then
    echo "Missing package file: $APP_INTERNAL/$rel"
    missing=1
  fi
done
if [ "$missing" -ne 0 ]; then
  exit 1
fi
for component in "QtMultimedia.framework" "QtMultimediaWidgets.framework" "libffmpegmediaplugin.dylib"; do
  if ! find "$APP_DIST" -name "$component" -print -quit | grep -q .; then
    echo "Missing Qt Multimedia component: $component"
    missing=1
  fi
done
if [ "$missing" -ne 0 ]; then
  exit 1
fi
for forbidden_dir in torch functorch torchgen pymss pymss_core pip; do
  if find "$APP_INTERNAL" -type d -name "$forbidden_dir" -print -quit | grep -q .; then
    echo "$forbidden_dir must not be bundled in $APP_NAME"
    exit 1
  fi
done
if find "$APP_INTERNAL" -type d \( -name 'torch-*' -o -name 'pymss-*' -o -name 'pymss_core-*' -o -name 'pip-*' \) -print -quit | grep -q .; then
  echo "PyMSS/torch/pip package metadata must not be bundled in $APP_NAME"
  exit 1
fi
warn_file="$(find "$WORK_PATH" -name 'warn-*.txt' -type f -print -quit || true)"
if [ -n "$warn_file" ]; then
  echo "PyInstaller warnings were written to: $warn_file"
fi
echo "Package content validation passed."

echo "Building Skia subtitle renderer..."
if [ ! -f "$SKIA_QT_ROOT/lib/cmake/Qt6Quick/Qt6QuickConfig.cmake" ]; then
  echo "Qt $PYQT6_QT_VERSION SDK not found at $SKIA_QT_ROOT (set SKIA_QT_ROOT)."
  exit 1
fi
if ! "$PYTHON_BIN" "$PROJECT_ROOT/scripts/build_skia_renderer.py" --platform macos --arch "$SKIA_ARCH"     --gpu-api metal --qt-root "$SKIA_QT_ROOT"; then
  echo "Skia subtitle renderer build failed."
  exit 1
fi
# The app looks for the sidecar next to its own executable; copy it before
# the bundle is signed inside out below.
cp -f "$SKIA_NATIVE_DIR/krok_skia_subtitle_renderer" "$APP_DIST/Contents/MacOS/krok_skia_subtitle_renderer"
chmod +x "$APP_DIST/Contents/MacOS/krok_skia_subtitle_renderer"
"$PYTHON_BIN" -m scripts.skia_build.deployment --macos-bundle --qt-root "$SKIA_QT_ROOT" "$SKIA_NATIVE_DIR" "$APP_DIST"

echo "Updating macOS package version and language metadata..."
"$PYTHON_BIN" "$PROJECT_ROOT/scripts/update_macos_version.py" "$APP_DIST/Contents/Info.plist"

# Embed Sparkle unchanged (including framework symlinks and installer helpers),
# then sign inside out after all package contents/metadata have been finalized.
"$PYTHON_BIN" "$PROJECT_ROOT/scripts/prepare_macos_updater.py" \
  --sdk-dir "$SPARKLE_SDK_DIR" --app "$APP_DIST"

echo "Validating packaged multiprocessing spawn..."
if ! "$APP_DIST/Contents/MacOS/$APP_NAME" --package-spawn-smoke; then
  echo "Packaged multiprocessing validation failed."
  exit 1
fi
echo "Packaged multiprocessing spawn passed."

echo "Validating packaged Skia subtitle renderer..."
if ! QML_IMPORT_TRACE=1 "$APP_DIST/Contents/MacOS/$APP_NAME" --package-skia-smoke; then
  echo "Packaged Skia subtitle renderer validation failed."
  exit 1
fi
echo "Packaged Skia subtitle renderer passed."

if [ -n "$KROK_SPARKLE_PUBLIC_ED_KEY" ]; then
  echo "Validating packaged Sparkle loading..."
  "$APP_DIST/Contents/MacOS/$APP_NAME" --package-updater-smoke
fi

echo
echo "Build complete:"
echo "$APP_DIST"
if [ -z "${CI:-}" ]; then
  read -r -p "Press Enter to close..."
fi
