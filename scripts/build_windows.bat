@echo off
chcp 65001 >nul
setlocal

cd /d "%~dp0\.."

rem 构建工具（Skia 构建、下载脚本、uv）用机器自带的 Python；PyInstaller 等打包步骤只用
rem scripts\build_env.py 按锁文件新建的 build\pkg-venv（见该脚本说明）。
set "BASE_PYTHON=python"
set "PYTHON_BIN=%CD%\build\pkg-venv\Scripts\python.exe"
set "BUILD_NAME=LinKLyrics"
set "APP_NAME=Lin-K Lyrics"
rem 改名前的 EXE 名。仅在 build_parts 判定仍处迁移期（APP_VERSION < 4.4.0，即
rem 4.3.x 及更早）时复制一份同内容副本，供存量客户端的 Updater 校验更新包并在
rem 更新后重启（见 docs/auto_update.md §8）。停发判定与 APP_TARGETS / SystemExit
rem 护栏同源（scripts/build_parts.py 的 SHIP_LEGACY_APP_EXE），两端口径不会分叉。
set "LEGACY_APP_NAME=Karaoke Studio"
set "WORK_PATH=build\pyinstaller-windows"
set "SPEC_PATH=build\spec-windows"
set "SUG_SRC=%CD%\krok_helper\lyrics_timing\src"
set "SUG_PACKAGE=%SUG_SRC%\strange_uta_game"
set "PYQT6_BINDING_VERSION=6.11.0"
set "PYQT6_QT_VERSION=6.11.0"
set "IS_CI="
if defined CI set "IS_CI=1"
set "UPDATER_LOG=build\updater-build.log"
set "UPDATER_RC=build\updater-build.rc"
if "%~1"==":build_updater_bg" goto build_updater_bg

echo Checking Python...
where %BASE_PYTHON% >nul 2>&1
if errorlevel 1 (
    echo Python not found. Please install Python 3.12 first.
    if not defined IS_CI pause
    exit /b 1
)

rem The package follows this Python: ARM64 Python builds the separate ARM64 package, x64 Python
rem builds the original one with unchanged paths and names, also on Windows on ARM.
rem Keep the comments added for ARM64 in ASCII: cmd can lose its place in UTF-8 text.
set "TARGET_ARCH="
for /f "delims=" %%A in ('%BASE_PYTHON% -c "import sysconfig; print('arm64' if sysconfig.get_platform() == 'win-arm64' else 'x64')"') do set "TARGET_ARCH=%%A"
if not defined TARGET_ARCH (
    echo Failed to detect the Python architecture.
    if not defined IS_CI pause
    exit /b 1
)
set "DIST_PATH=dist\windows"
set "ASSET_BASE=KaraokeStudio-windows"
set "QT_SDK_DIR=msvc2022_64"
set "BASS_DATA=%SUG_PACKAGE%\bass;strange_uta_game\bass"
set "VC_RUNTIME='msvcp140.dll','msvcp140_1.dll','msvcp140_2.dll','vcruntime140.dll','vcruntime140_1.dll'"
if "%TARGET_ARCH%"=="arm64" (
    set "DIST_PATH=dist\windows-arm64"
    set "ASSET_BASE=KaraokeStudio-windows-arm64"
    set "QT_SDK_DIR=msvc2022_arm64"
    set "BASS_DATA=%CD%\native\bass\windows-arm64;strange_uta_game\bass\x64"
    rem vcruntime140_1.dll only exists for x64; ARM64 programs never import it.
    set "VC_RUNTIME='msvcp140.dll','msvcp140_1.dll','msvcp140_2.dll','vcruntime140.dll'"
)
set "APP_DIST=%DIST_PATH%\%APP_NAME%"
set "BUILD_DIST=%DIST_PATH%\%BUILD_NAME%"
echo Building the Windows %TARGET_ARCH% package...

rem 打包依赖全部来自 scripts\build-requirements.lock（三平台共用、带哈希）。每次构建都
rem 重建 build\pkg-venv 并精确同步：机器上的 Python 装过什么（例如 Qt 缓存未命中时
rem 装的 aqtinstall）都进不了安装包。hdiffpatch 只进 Updater.exe，不进主程序。
echo Preparing the packaging environment...
%BASE_PYTHON% scripts\build_env.py
if errorlevel 1 (
    echo Failed to prepare the packaging environment.
    if not defined IS_CI pause
    exit /b 1
)
%BASE_PYTHON% scripts\fetch_deno.py || exit /b 1
REM 刻意不安装/收集 winrt：工作台选择 Sudachi 作为日语注音引擎
REM （与 SUG main 变体的 WinRT IME 互为平替，见 ruby_analyzer 回退链）。

echo Checking bundled SUG source path...
%PYTHON_BIN% -c "import sys; from pathlib import Path; src=Path(r'%SUG_SRC%').resolve(); sys.path.insert(0, str(src)); import strange_uta_game; actual=Path(strange_uta_game.__file__).resolve(); expected=src/'strange_uta_game'/'__init__.py'; print('  strange_uta_game:', actual); raise SystemExit(0 if actual == expected else f'Expected {expected}, got {actual}')" || exit /b 1

rem Updater.exe 与 Skia 编译互不依赖：先在后台打包，下面改 SUG VARIANT 之前等它结束
rem （Updater 也收集 strange_uta_game，必须在原 VARIANT 下完成分析）。
echo Building GUI Updater.exe in the background (log: %UPDATER_LOG%)...
if not exist build mkdir build
if exist "%UPDATER_RC%" del /q "%UPDATER_RC%"
start "" /b cmd /c ""%~f0" :build_updater_bg"

REM Skia 渲染器使用的 aqt Qt SDK（与 PyQt6 同版本，含 qtdeclarative）。
echo Preparing Qt SDK for native subtitle renderers...
powershell -NoProfile -ExecutionPolicy Bypass -File scripts\ensure_qt_sdk.ps1 -QtVersion %PYQT6_QT_VERSION% -Arch %TARGET_ARCH% -InstallQtIfMissing
if errorlevel 1 (
    echo.
    echo Qt SDK installation failed.
    if not defined IS_CI pause
    exit /b 1
)

REM Skia sidecar（4.5.0 起随包且默认启用）。链接与 PyQt6 同版本的 aqt Qt SDK，
REM 该 SDK 由前面的 ensure_qt_sdk.ps1 安装（含 qtdeclarative）。
REM 同一构建还产出已退役 Direct2D sidecar 的占位 krok_subtitle_renderer.exe：
REM 退役前安装的 Updater 要求完整包含有该文件（docs/auto_update.md §8.2）。
echo Building Skia subtitle renderer...
set "SKIA_QT_ROOT=%LOCALAPPDATA%\krok-helper\qt\%PYQT6_QT_VERSION%\%QT_SDK_DIR%"
set "SKIA_NATIVE_DIR=%USERPROFILE%\.cache\krok-helper\skia-deps\native\windows-%TARGET_ARCH%-vulkan"
%BASE_PYTHON% scripts\build_skia_renderer.py --platform windows --arch %TARGET_ARCH% --gpu-api vulkan --qt-root "%SKIA_QT_ROOT%"
if errorlevel 1 (
    echo.
    echo Skia subtitle renderer build failed.
    if not defined IS_CI pause
    exit /b 1
)

echo Fetching aria2c (bundled multi-connection downloader for Bilibili)...
%BASE_PYTHON% scripts\fetch_aria2.py
if errorlevel 1 (
    echo.
    echo aria2c fetch/verify failed.
    if not defined IS_CI pause
    exit /b 1
)

if not exist "%DIST_PATH%" mkdir "%DIST_PATH%"
if not exist "%WORK_PATH%" mkdir "%WORK_PATH%"
if not exist "%SPEC_PATH%" mkdir "%SPEC_PATH%"
powershell -NoProfile -ExecutionPolicy Bypass -Command ^
    "Get-ChildItem -LiteralPath '%SPEC_PATH%' -Filter '*.spec' -File -ErrorAction SilentlyContinue | Remove-Item -Force"

echo Waiting for the background Updater.exe build...
:wait_updater
if exist "%UPDATER_RC%" goto updater_finished
ping -n 2 127.0.0.1 >nul
goto wait_updater
:updater_finished
set "UPDATER_EXIT="
set /p UPDATER_EXIT=<"%UPDATER_RC%"
type "%UPDATER_LOG%"
if not "%UPDATER_EXIT%"=="0" (
    echo.
    echo Updater build failed.
    if not defined IS_CI pause
    exit /b 1
)

echo Setting SUG package variant to noWinIME for this build...
copy /Y "%SUG_PACKAGE%\__version__.py" "%SUG_PACKAGE%\__version__.py.bak" >nul
%PYTHON_BIN% -c "import re; q=chr(34); p=r'%SUG_PACKAGE%\__version__.py'; t=open(p,encoding='utf-8').read(); n=re.sub('^(VARIANT *= *)'+q+'[^'+q+']*'+q, r'\1'+q+'noWinIME'+q, t, flags=re.M); open(p,'w',encoding='utf-8').write(n); raise SystemExit(0 if n!=t else 1)"
if errorlevel 1 (
    echo Failed to patch VARIANT in strange_uta_game\__version__.py.
    copy /Y "%SUG_PACKAGE%\__version__.py.bak" "%SUG_PACKAGE%\__version__.py" >nul
    del "%SUG_PACKAGE%\__version__.py.bak" >nul
    if not defined IS_CI pause
    exit /b 1
)

echo Building Windows package...
%PYTHON_BIN% -m PyInstaller ^
    --noconfirm ^
    --clean ^
    --windowed ^
    --onedir ^
    --name "%BUILD_NAME%" ^
    --icon "%CD%\krok_helper\assets\logo\logo.ico" ^
    --distpath "%DIST_PATH%" ^
    --workpath "%WORK_PATH%" ^
    --specpath "%SPEC_PATH%" ^
    --paths "%SUG_SRC%" ^
    --add-data "%CD%\krok_helper\assets;krok_helper\assets" ^
    --add-data "%CD%\krok_helper\subtitle_render\frontend\preview\*.qml;krok_helper/subtitle_render/frontend/preview" ^
    --add-data "%SUG_PACKAGE%\config;strange_uta_game\config" ^
    --add-data "%SUG_PACKAGE%\resource;strange_uta_game\resource" ^
    --add-data "%BASS_DATA%" ^
    --add-binary "%CD%\build\vendor\aria2\aria2c.exe;tools\aria2" ^
    --add-data "%CD%\build\vendor\aria2\COPYING;tools\aria2" ^
    --add-data "%CD%\build\vendor\aria2\LICENSE.OpenSSL;tools\aria2" ^
    --add-data "%CD%\build\vendor\aria2\AUTHORS;tools\aria2" ^
    --upx-exclude "aria2c.exe" ^
    --collect-all qfluentwidgets ^
    --collect-all yt_dlp ^
    --collect-all yt_dlp_ejs ^
    --add-binary "%CD%\build\vendor\deno\deno.exe;tools\deno" ^
    --add-data "%CD%\build\vendor\deno\LICENSE;tools\deno" ^
    --upx-exclude "deno.exe" ^
    --collect-all sounddevice ^
    --collect-all soundfile ^
    --collect-all pedalboard ^
    --collect-all pykakasi ^
    --collect-all sudachipy ^
    --collect-data sudachidict_small ^
    --collect-all pyphen ^
    --collect-all jieba ^
    --collect-all pypinyin ^
    --collect-binaries soundfile ^
    --collect-submodules strange_uta_game ^
    --hidden-import sounddevice ^
    --hidden-import soundfile ^
    --hidden-import pedalboard ^
    --hidden-import pedalboard.io ^
    --hidden-import pedalboard.io.AudioFile ^
    --hidden-import pedalboard.io.StreamResampler ^
    --hidden-import pedalboard.time_stretch ^
    --hidden-import numpy ^
    --hidden-import pkg_resources ^
    --hidden-import pykakasi ^
    --hidden-import pykakasi.kakasi ^
    --hidden-import jaconv ^
    --hidden-import PyQt6.sip ^
    --hidden-import PyQt6.QtMultimedia ^
    --hidden-import PyQt6.QtMultimediaWidgets ^
    --hidden-import PyQt6.QtWebEngineCore ^
    --hidden-import PyQt6.QtWebEngineWidgets ^
    --hidden-import encodings.idna ^
    --hidden-import colorsys ^
    --hidden-import sudachipy ^
    --hidden-import sudachidict_small ^
    --exclude-module krok_helper.updater.macos_controller ^
    --exclude-module krok_helper.updater.macos_transport ^
    --exclude-module krok_helper.updater.macos_sparkle ^
    --exclude-module krok_helper.updater.macos_feed ^
    --exclude-module krok_helper.updater.macos_metadata ^
    --exclude-module objc ^
    --exclude-module Foundation ^
    --exclude-module AppKit ^
    --exclude-module winrt ^
    --exclude-module winrt.windows.globalization ^
    --exclude-module winrt.windows.foundation ^
    --exclude-module winrt.windows.foundation.collections ^
    --exclude-module sudachidict_core ^
    --exclude-module sudachidict_full ^
    --exclude-module scipy ^
    --exclude-module matplotlib ^
    --exclude-module pandas ^
    --exclude-module pytest ^
    --exclude-module torch ^
    --exclude-module pymss ^
    --exclude-module pymss_core ^
    --exclude-module pip ^
    --exclude-module PySide6 ^
    --exclude-module PyQt5 ^
    --exclude-module PyQt6.Qt3DAnimation ^
    --exclude-module PyQt6.Qt3DCore ^
    --exclude-module PyQt6.Qt3DExtras ^
    --exclude-module PyQt6.Qt3DInput ^
    --exclude-module PyQt6.Qt3DLogic ^
    --exclude-module PyQt6.Qt3DRender ^
    --exclude-module PyQt6.QtCharts ^
    --exclude-module PyQt6.QtDataVisualization ^
    --exclude-module PyQt6.QtDesigner ^
    --exclude-module PyQt6.QtNetworkAuth ^
    --exclude-module PyQt6.QtPdf ^
    --exclude-module PyQt6.QtPdfWidgets ^
    --exclude-module PyQt6.QtQuick3D ^
    --exclude-module PyQt6.QtQuickControls2 ^
    --exclude-module PyQt6.QtQuickTest ^
    --exclude-module PyQt6.QtRemoteObjects ^
    --exclude-module PyQt6.QtScxml ^
    --exclude-module PyQt6.QtSensors ^
    --exclude-module PyQt6.QtSerialPort ^
    --exclude-module PyQt6.QtSql ^
    --exclude-module PyQt6.QtStateMachine ^
    --exclude-module PyQt6.QtTest ^
    --exclude-module PyQt6.QtTextToSpeech ^
    --exclude-module PyQt6.QtWebEngineQuick ^
    --exclude-module PyQt6.QtWebSockets ^
    --exclude-module PyQt6.QtWebView ^
    app.py

set "BUILD_RC=%errorlevel%"
echo Restoring SUG __version__.py...
copy /Y "%SUG_PACKAGE%\__version__.py.bak" "%SUG_PACKAGE%\__version__.py" >nul
del "%SUG_PACKAGE%\__version__.py.bak" >nul

if not "%BUILD_RC%"=="0" (
    echo.
    echo Build failed.
    if not defined IS_CI pause
    exit /b 1
)

REM 精简 Qt 插件时注意：imageformats\qwebp.dll 必须留着。YouTube 2026-08 起把
REM 封面给成 vi_webp/*.webp，删掉这个插件 QPixmap 就只能拿到空图，视频下载页的
REM 封面直接消失（日志里是 QPixmap::scaled: Pixmap is a null pixmap）。
REM 行背景带的动图预设是 animated WebP（qwebp.dll），用户导入的动图背景是 GIF
REM （qgif.dll）：两个 imageformats 插件都必须留着，删掉会让动图带子退化成静帧。
REM imageformats\qtiff.dll 也必须留着：字幕页的图片选择框都列出 *.tif/*.tiff，
REM Skia sidecar 用 QImageReader 读素材，没有它 TIFF 指示灯/图片填充一律读不出。
echo Trimming Windows package...
powershell -NoProfile -ExecutionPolicy Bypass -Command ^
    "$root = Resolve-Path '%BUILD_DIST%\_internal';" ^
    "$qtRoot = @(Get-ChildItem -LiteralPath $root -Directory -Filter 'PyQt6' -ErrorAction SilentlyContinue) + @(Get-ChildItem -LiteralPath $root -Directory -Filter 'PySide6' -ErrorAction SilentlyContinue) | Select-Object -First 1;" ^
    "if (-not $qtRoot) { Write-Host 'PyQt6 directory not found, skipping trim.'; exit 0 };" ^
    "$qt6 = Join-Path $qtRoot.FullName 'Qt6';" ^
    "if (-not (Test-Path $qt6)) { $qt6 = $qtRoot.FullName };" ^
    "$translations = Join-Path $qt6 'translations';" ^
    "if (Test-Path $translations) { Get-ChildItem $translations -File | Where-Object { $_.Name -notin @('qtbase_zh_CN.qm','qtbase_zh_TW.qm','qtbase_ja.qm','qt_zh_CN.qm','qt_zh_TW.qm','qt_ja.qm') } | Remove-Item -Force };" ^
    "$plugins = Join-Path $qt6 'plugins';" ^
    "$removeFiles = @('platforms\qdirect2d.dll','platforms\qminimal.dll','platforms\qoffscreen.dll','imageformats\qicns.dll','imageformats\qpdf.dll','imageformats\qtga.dll','imageformats\qwbmp.dll','iconengines\qsvgicon.dll','tls\qopensslbackend.dll','tls\qcertonlybackend.dll','generic\qtuiotouchplugin.dll','networkinformation\qnetworklistmanager.dll','platforminputcontexts\qtvirtualkeyboardplugin.dll');" ^
    "foreach ($rel in $removeFiles) { $path = Join-Path $plugins $rel; if (Test-Path $path) { Remove-Item -LiteralPath $path -Force } };" ^
    "$removeDirs = @('generic','networkinformation','platforminputcontexts');" ^
    "foreach ($rel in $removeDirs) { $path = Join-Path $plugins $rel; if ((Test-Path $path -PathType Container) -and -not (Get-ChildItem $path -Force)) { Remove-Item -LiteralPath $path -Force } };" ^
    "$dlls = @('Qt6Pdf.dll','Qt6VirtualKeyboard.dll');" ^
    "foreach ($base in @($qt6, (Join-Path $qt6 'bin'), $root)) { if (-not (Test-Path $base)) { continue }; foreach ($name in $dlls) { $path = Join-Path $base $name; if (Test-Path $path) { Remove-Item -LiteralPath $path -Force } } }"
if errorlevel 1 (
    echo.
    echo Package trimming failed.
    if not defined IS_CI pause
    exit /b 1
)

REM Qt 官方 Windows 二进制（如 6.10.2）在 Qt6\bin 自带 VS2019 时代的
REM MSVC 运行时（MSVCP140/VCRUNTIME140 14.26 vcwrkspc）。Qt6 按同目录优先
REM 加载这份旧运行时后，全进程同名唯一，VS2022 编译的 pedalboard_native 等
REM C++ 扩展在运行新代码路径（如 MP3 编码）时会在旧 MSVCP140.dll 内访问冲突
REM （0xc0000005，windowed 应用表现为无声闪退）。这里用构建机 System32 的
REM 新版运行时覆盖，并设版本下限防止未来 PyQt6 升级再次带入旧文件。
echo Refreshing bundled MSVC runtime DLLs...
powershell -NoProfile -ExecutionPolicy Bypass -Command ^
    "$qtBin = '%BUILD_DIST%\_internal\PyQt6\Qt6\bin';" ^
    "if (-not (Test-Path -LiteralPath $qtBin -PathType Container)) { Write-Host 'Qt6 bin not found, skipping MSVC runtime refresh.'; exit 0 };" ^
    "$minVersion = [version]'14.38.0.0';" ^
    "$names = @('MSVCP140.dll','MSVCP140_1.dll','MSVCP140_2.dll','VCRUNTIME140.dll','VCRUNTIME140_1.dll');" ^
    "foreach ($name in $names) {" ^
    "  $dst = Join-Path $qtBin $name;" ^
    "  if (-not (Test-Path -LiteralPath $dst -PathType Leaf)) { continue };" ^
    "  $oldRaw = (Get-Item -LiteralPath $dst).VersionInfo.FileVersion;" ^
    "  $oldVer = [version][regex]::Match($oldRaw, '^\d+(\.\d+)+').Value;" ^
    "  if ($oldVer -ge $minVersion) { continue };" ^
    "  $sys = Join-Path $env:SystemRoot ('System32\' + $name.ToLower());" ^
    "  if (-not (Test-Path -LiteralPath $sys -PathType Leaf)) { Write-Host ('System MSVC runtime missing: ' + $sys); exit 1 };" ^
    "  Copy-Item -LiteralPath $sys -Destination $dst -Force;" ^
    "  $newRaw = (Get-Item -LiteralPath $dst).VersionInfo.FileVersion;" ^
    "  $newVer = [version][regex]::Match($newRaw, '^\d+(\.\d+)+').Value;" ^
    "  Write-Host ('  ' + $name + ': ' + $oldVer + ' -> ' + $newVer);" ^
    "  if ($newVer -lt $minVersion) { Write-Host ('MSVC runtime still below floor after refresh: ' + $name); exit 1 }" ^
    "}"
if errorlevel 1 (
    echo.
    echo MSVC runtime refresh failed.
    if not defined IS_CI pause
    exit /b 1
)

echo Renaming Windows package...
powershell -NoProfile -ExecutionPolicy Bypass -Command ^
    "$distRoot = Resolve-Path '%DIST_PATH%';" ^
    "$buildDir = Join-Path $distRoot '%BUILD_NAME%';" ^
    "$targetDir = Join-Path $distRoot '%APP_NAME%';" ^
    "if (-not (Test-Path $buildDir -PathType Container)) { throw 'Build output directory not found.' };" ^
    "if (Test-Path $targetDir) { Remove-Item -LiteralPath $targetDir -Recurse -Force };" ^
    "if (Test-Path $targetDir) { throw 'Existing target directory could not be removed.' };" ^
    "$buildExe = Join-Path $buildDir ('%BUILD_NAME%' + '.exe');" ^
    "function Invoke-WithRetry($block, $label) { for ($i = 1; $i -le 8; $i++) { try { & $block; return } catch { if ($i -eq 8) { throw } ; Write-Host (\"  ${label}: locked, retrying ($i/7)...\"); Start-Sleep -Milliseconds 800 } } };" ^
    "if (Test-Path $buildExe -PathType Leaf) { Invoke-WithRetry { Rename-Item -LiteralPath $buildExe -NewName ('%APP_NAME%' + '.exe') -Force -ErrorAction Stop } 'exe' };" ^
    "Invoke-WithRetry { Rename-Item -LiteralPath $buildDir -NewName '%APP_NAME%' -Force -ErrorAction Stop } 'dir'"
if errorlevel 1 (
    echo.
    echo Package rename failed.
    if not defined IS_CI pause
    exit /b 1
)

rem 与 build_parts 的停发判定同一事实源：迁移期（< 4.4.0）复制旧名副本，
rem 之后只打 Lin-K Lyrics.exe。探测失败（非零退出码）按「停发」处理——
rem 若判定与实际不符，后续 build_parts 的 SystemExit 护栏会让构建响亮失败。
rem LEGACY_APP_REQUIRED 同时驱动下方包内容校验：停发期不能再要求旧名 EXE，
rem 否则 4.4.0+ 的构建会在校验阶段必然失败（2026-10 v4.4.0 发布首踩）。
set "LEGACY_APP_REQUIRED=0"
%PYTHON_BIN% -c "import sys; import scripts.build_parts as bp; sys.exit(0 if bp.SHIP_LEGACY_APP_EXE else 1)"
if errorlevel 1 goto SkipLegacyCopy
set "LEGACY_APP_REQUIRED=1"

echo Creating legacy-name EXE copy for existing installs...
powershell -NoProfile -ExecutionPolicy Bypass -Command ^
    "$targetDir = Resolve-Path '%APP_DIST%';" ^
    "$primary = Join-Path $targetDir ('%APP_NAME%' + '.exe');" ^
    "$legacy = Join-Path $targetDir ('%LEGACY_APP_NAME%' + '.exe');" ^
    "if (-not (Test-Path $primary -PathType Leaf)) { throw 'Primary EXE not found.' };" ^
    "Copy-Item -LiteralPath $primary -Destination $legacy -Force"
if errorlevel 1 (
    echo.
    echo Failed to create the legacy-name EXE copy.
    echo Existing installs cannot auto-update without it - aborting.
    if not defined IS_CI pause
    exit /b 1
)
goto AfterLegacyCopy

:SkipLegacyCopy
echo Skipping legacy-name EXE copy - versions from 4.4.0 ship Lin-K Lyrics.exe only.

:AfterLegacyCopy

echo Copying Updater.exe...
powershell -NoProfile -ExecutionPolicy Bypass -Command ^
    "$targetDir = Resolve-Path '%APP_DIST%';" ^
    "$updater = Resolve-Path 'krok_helper\updater_app\dist\Updater.exe';" ^
    "$skiaDir = Resolve-Path '%SKIA_NATIVE_DIR%';" ^
    "$renderer = Join-Path $skiaDir 'krok_subtitle_renderer.exe';" ^
    "if ((Get-Item -LiteralPath $renderer).Length -gt 1MB) { throw 'krok_subtitle_renderer.exe must be the retired-renderer placeholder' };" ^
    "Copy-Item -LiteralPath $updater -Destination (Join-Path $targetDir 'Updater.exe') -Force;" ^
    "Copy-Item -LiteralPath $renderer -Destination (Join-Path $targetDir 'krok_subtitle_renderer.exe') -Force;" ^
    "Copy-Item -LiteralPath (Join-Path $skiaDir 'krok_skia_subtitle_renderer.exe') -Destination (Join-Path $targetDir 'krok_skia_subtitle_renderer.exe') -Force;" ^
    "Copy-Item -LiteralPath (Join-Path $skiaDir 'icudtl.dat') -Destination (Join-Path $targetDir 'icudtl.dat') -Force"
if errorlevel 1 (
    echo.
    echo Failed to copy Updater.exe or the subtitle renderers.
    if not defined IS_CI pause
    exit /b 1
)

echo Copying native Skia preview module...
%PYTHON_BIN% -m scripts.skia_build.deployment "%SKIA_NATIVE_DIR%" "%APP_DIST%\_internal\krok_helper"
if errorlevel 1 (
    echo Skia preview module deployment failed.
    if not defined IS_CI pause
    exit /b 1
)

REM 两个 sidecar 位于安装根目录。Windows 先在程序所在目录找 DLL、再找 System32，
REM 根目录没有运行时就会用到用户系统里可能更旧的 VC++ 运行时（低于编译工具集时
REM 可能崩溃，例如 14.40 起的 std::mutex）。这里从构建机 System32 复制同组运行时
REM 到根目录（app-local 部署），版本不得低于 sidecar 的编译工具集下限 14.50。
echo Copying VC++ runtime beside the subtitle renderers...
powershell -NoProfile -ExecutionPolicy Bypass -Command ^
    "$targetDir = Resolve-Path '%APP_DIST%';" ^
    "$minVersion = [version]'14.50.0.0';" ^
    "foreach ($name in @(%VC_RUNTIME%)) {" ^
    "  $src = Join-Path $env:SystemRoot ('System32\' + $name);" ^
    "  if (-not (Test-Path -LiteralPath $src -PathType Leaf)) { Write-Host ('System VC++ runtime missing: ' + $src); exit 1 };" ^
    "  $version = [version][regex]::Match((Get-Item -LiteralPath $src).VersionInfo.FileVersion, '^\d+(\.\d+)+').Value;" ^
    "  if ($version -lt $minVersion) { Write-Host ('VC++ runtime ' + $name + ' ' + $version + ' is older than ' + $minVersion); exit 1 };" ^
    "  Copy-Item -LiteralPath $src -Destination (Join-Path $targetDir $name) -Force;" ^
    "  Write-Host ('  ' + $name + ': ' + $version)" ^
    "}"
if errorlevel 1 (
    echo.
    echo Failed to copy the VC++ runtime beside the subtitle renderers.
    if not defined IS_CI pause
    exit /b 1
)

REM 嵌入的 AI 打轴 worker 以外部解释器（托管 PyMSS runtime）子进程运行，
REM runpy 引导要求 _internal\strange_uta_game 下有真实 .py 源码；KS 的
REM PyInstaller 用 --collect-submodules 把 SUG 编进 PYZ（仅 frozen 应用
REM 自身可用），数据 add-data 只落了 config/resource/bass。打包末尾把
REM submodule 源码树补复制到同相对路径（剔除 __pycache__/.pyc），不改
REM 依赖分析、不改 worker 代码（frozen 应用自身 import 仍走 PYZ，
REM FrozenImporter 优先于路径查找，不受该目录影响）。
echo Copying SUG source tree for the AI timing worker...
powershell -NoProfile -ExecutionPolicy Bypass -Command ^
    "$targetDir = Resolve-Path '%APP_DIST%';" ^
    "$src = (Resolve-Path '%SUG_PACKAGE%').Path;" ^
    "$dst = Join-Path $targetDir '_internal\strange_uta_game';" ^
    "New-Item -ItemType Directory -Path $dst -Force | Out-Null;" ^
    "Get-ChildItem -LiteralPath $src -Recurse -File |" ^
    "  Where-Object { $_.FullName -notmatch '\\__pycache__\\' -and $_.Extension -ne '.pyc' } |" ^
    "  ForEach-Object {" ^
    "    $rel = $_.FullName.Substring($src.Length).TrimStart('\');" ^
    "    $dest = Join-Path $dst $rel;" ^
    "    $destDir = Split-Path -Parent $dest;" ^
    "    if (-not (Test-Path -LiteralPath $destDir)) { New-Item -ItemType Directory -Path $destDir -Force | Out-Null };" ^
    "    Copy-Item -LiteralPath $_.FullName -Destination $dest -Force" ^
    "  };" ^
    "$probe = Join-Path $dst 'backend\application\ai_timing\worker\client.py';" ^
    "if (-not (Test-Path -LiteralPath $probe -PathType Leaf)) { throw 'SUG worker source missing after copy.' };" ^
    "Write-Host '  SUG source tree copied (worker bootstrap ready).'"
if errorlevel 1 (
    echo.
    echo Failed to copy the SUG source tree.
    if not defined IS_CI pause
    exit /b 1
)

REM SUG only carries x64/x86 BASS and always loads bass\x64 on 64-bit Windows. An ARM64
REM process cannot load those and would fall back to sounddevice, so the ARM64 package gets
REM the official ARM64 build under the same folder name; the submodule stays untouched.
REM sounddevice bundles PortAudio for every CPU; only the ARM64 files are usable here.
if not "%TARGET_ARCH%"=="arm64" goto after_arm64_bass
echo Keeping only ARM64 audio libraries...
powershell -NoProfile -ExecutionPolicy Bypass -Command ^
    "$ErrorActionPreference = 'Stop';" ^
    "$bass = Join-Path (Resolve-Path '%APP_DIST%') '_internal\strange_uta_game\bass';" ^
    "if (Test-Path -LiteralPath $bass) { Remove-Item -LiteralPath $bass -Recurse -Force };" ^
    "$target = New-Item -ItemType Directory -Path (Join-Path $bass 'x64') -Force;" ^
    "Copy-Item -Path 'native\bass\windows-arm64\*.dll' -Destination $target.FullName -Force;" ^
    "Get-ChildItem -Path (Join-Path (Resolve-Path '%APP_DIST%') '_internal\_sounddevice_data\portaudio-binaries') -Filter '*.dll' | Where-Object { $_.Name -notlike '*arm64*' } | Remove-Item -Force"
if errorlevel 1 (
    echo.
    echo Failed to install the ARM64 audio libraries.
    if not defined IS_CI pause
    exit /b 1
)
:after_arm64_bass

echo Validating Windows package contents...
powershell -NoProfile -ExecutionPolicy Bypass -Command ^
    "$targetDir = Resolve-Path '%APP_DIST%';" ^
    "$internal = Join-Path $targetDir '_internal';" ^
    "$legacyFiles = @();" ^
    "if ('%LEGACY_APP_REQUIRED%' -eq '1') { $legacyFiles = @('%LEGACY_APP_NAME%.exe') };" ^
    "$required = @(" ^
    "  'krok_helper\assets\logo\logo.jpg'," ^
    "  'krok_helper\assets\logo\logo.ico'," ^
    "  'krok_helper\assets\logo\start.jpg'," ^
    "  'krok_helper\assets\platforms\youtube.svg'," ^
    "  'krok_helper\assets\i18n\workbench.en_US.qm'," ^
    "  'krok_helper\assets\i18n\embedded_sug.en_US.qm'," ^
    "  'krok_helper\assets\i18n\workbench.ja_JP.qm'," ^
    "  'strange_uta_game\frontend\localization\translations\app.en_US.qm'," ^
    "  'strange_uta_game\frontend\localization\translations\app.ja_JP.qm'," ^
    "  'strange_uta_game\frontend\localization\translations\app.en_US.ts'," ^
    "  'strange_uta_game\frontend\localization\translations\app.ja_JP.ts'," ^
    "  'strange_uta_game\config\config.json'," ^
    "  'strange_uta_game\config\dictionary.json'," ^
    "  'strange_uta_game\config\cmudict-0.7b'," ^
    "  'strange_uta_game\config\e2k.txt'," ^
    "  'strange_uta_game\config\g2p_en_checkpoint20.npz'," ^
    "  'strange_uta_game\config\kanji_readings.json'," ^
    "  'strange_uta_game\config\hanja_korean.json'," ^
    "  'strange_uta_game\backend\application\ai_timing\worker\client.py'," ^
    "  'pyphen\dictionaries\hyph_en_US.dic'," ^
    "  'jieba\dict.txt'," ^
    "  'strange_uta_game\resource\icon.ico'," ^
    "  'strange_uta_game\resource\sounds\press.wav'," ^
    "  'strange_uta_game\bass\x64\bass.dll'," ^
    "  'strange_uta_game\bass\x64\bass_fx.dll'," ^
    "  'Updater.exe'," ^
    "  'krok_subtitle_renderer.exe'," ^
    "  'krok_skia_subtitle_renderer.exe'," ^
    "  'icudtl.dat'," ^
    "  %VC_RUNTIME%," ^
    "  '%APP_NAME%.exe'" ^
    ") + $legacyFiles;" ^
    "$rootLevel = @('Updater.exe','krok_subtitle_renderer.exe','krok_skia_subtitle_renderer.exe','icudtl.dat',%VC_RUNTIME%,'%APP_NAME%.exe') + $legacyFiles;" ^
    "$missing = @();" ^
    "foreach ($rel in $required) { $base = if ($rel -in $rootLevel) { $targetDir } else { $internal }; $path = Join-Path $base $rel; if (-not (Test-Path $path -PathType Leaf)) { $missing += $path } };" ^
    "$multimediaRequired = @('QtMultimedia.pyd','QtMultimediaWidgets.pyd','Qt6Multimedia.dll','Qt6MultimediaWidgets.dll','ffmpegmediaplugin.dll');" ^
    "foreach ($name in $multimediaRequired) { if (-not (Get-ChildItem -LiteralPath $internal -Recurse -File -Filter $name -ErrorAction SilentlyContinue | Select-Object -First 1)) { $missing += ('Qt Multimedia component: ' + $name) } };" ^
    "$forbiddenRuntimeDirs = @('torch','functorch','torchgen','pymss','pymss_core','pip');" ^
    "foreach ($name in $forbiddenRuntimeDirs) { if (Get-ChildItem -LiteralPath $internal -Recurse -Directory -Filter $name -ErrorAction SilentlyContinue | Select-Object -First 1) { $missing += ($name + ' must not be bundled in the app') } };" ^
    "$forbiddenMetadataPrefixes = @('torch-','pymss-','pymss_core-','pip-');" ^
    "foreach ($dir in Get-ChildItem -LiteralPath $internal -Recurse -Directory -ErrorAction SilentlyContinue) { $lower = $dir.Name.ToLowerInvariant(); foreach ($prefix in $forbiddenMetadataPrefixes) { if ($lower.StartsWith($prefix)) { $missing += ($dir.FullName + ' must not be bundled in the app'); break } } };" ^
    "if ($missing.Count) { Write-Host 'Missing package files:'; $missing | ForEach-Object { Write-Host ('  ' + $_) }; exit 1 };" ^
    "$warnRoot = Join-Path '%WORK_PATH%' '%BUILD_NAME%';" ^
    "$warn = if (Test-Path $warnRoot) { Get-ChildItem -LiteralPath $warnRoot -Recurse -Filter 'warn-*.txt' -File -ErrorAction SilentlyContinue | Select-Object -First 1 } else { $null };" ^
    "if ($warn) { Write-Host ('PyInstaller warnings were written to: ' + $warn.FullName) };" ^
    "Write-Host 'Package content validation passed.'"
if errorlevel 1 (
    echo.
    echo Package validation failed.
    if not defined IS_CI pause
    exit /b 1
)

if not "%TARGET_ARCH%"=="arm64" goto after_arch_check
echo Validating package architecture...
%PYTHON_BIN% scripts\check_package_arch.py "%APP_DIST%"
if errorlevel 1 (
    echo.
    echo Package architecture validation failed.
    if not defined IS_CI pause
    exit /b 1
)
:after_arch_check

echo Validating packaged multiprocessing spawn...
powershell -NoProfile -ExecutionPolicy Bypass -Command ^
    "$exe = Resolve-Path '%APP_DIST%\%APP_NAME%.exe';" ^
    "$process = Start-Process -FilePath $exe -ArgumentList '--package-spawn-smoke' -WindowStyle Hidden -Wait -PassThru;" ^
    "if ($process.ExitCode -ne 0) { Write-Host ('Packaged spawn smoke failed with exit code ' + $process.ExitCode); exit 1 };" ^
    "Write-Host 'Packaged multiprocessing spawn passed.'"
if errorlevel 1 (
    echo.
    echo Packaged multiprocessing validation failed.
    if not defined IS_CI pause
    exit /b 1
)

echo Validating packaged Skia subtitle renderer...
powershell -NoProfile -ExecutionPolicy Bypass -Command ^
    "$exe = Resolve-Path '%APP_DIST%\%APP_NAME%.exe';" ^
    "$process = Start-Process -FilePath $exe -ArgumentList '--package-skia-smoke' -WindowStyle Hidden -Wait -PassThru;" ^
    "if ($process.ExitCode -ne 0) { Write-Host ('Packaged Skia subtitle smoke failed with exit code ' + $process.ExitCode); exit 1 };" ^
    "Write-Host 'Packaged Skia subtitle renderer passed.'"
if errorlevel 1 (
    echo.
    echo Packaged Skia subtitle renderer validation failed.
    if not defined IS_CI pause
    exit /b 1
)

echo Creating canonical all-in-one package (full zip only)...
%PYTHON_BIN% scripts\build_parts.py --platform windows-%TARGET_ARCH%
if errorlevel 1 (
    echo.
    echo Failed to create update archives.
    if not defined IS_CI pause
    exit /b 1
)

echo.
echo Build complete:
echo %CD%\%APP_DIST%
echo %CD%\%DIST_PATH%\%ASSET_BASE%.zip
if not defined IS_CI pause
exit /b 0

:build_updater_bg
%PYTHON_BIN% krok_helper\updater_app\build_updater.py >"%UPDATER_LOG%" 2>&1
>"%UPDATER_RC%.tmp" echo %errorlevel%
move /y "%UPDATER_RC%.tmp" "%UPDATER_RC%" >nul
exit /b 0
