param(
    [string]$QtRoot = "",
    [switch]$InstallQtIfMissing
)

$ErrorActionPreference = "Stop"
$repoRoot = Resolve-Path (Join-Path $PSScriptRoot "..")
Set-Location $repoRoot

$qtVersion = (python -c "from PyQt6.QtCore import qVersion; print(qVersion())").Trim()
$QtRoot = & (Join-Path $PSScriptRoot "ensure_qt_sdk.ps1") -QtRoot $QtRoot -InstallQtIfMissing:$InstallQtIfMissing

$vswhere = Join-Path ${env:ProgramFiles(x86)} "Microsoft Visual Studio\Installer\vswhere.exe"
if (-not (Test-Path $vswhere)) {
    throw "vswhere.exe not found. Install Visual Studio Build Tools with MSVC x64 tools."
}
$vs = & $vswhere -latest -products * -requires Microsoft.VisualStudio.Component.VC.Tools.x86.x64 -property installationPath
if (-not $vs) {
    throw "MSVC x64 tools not found."
}

$cmake = Join-Path $env:APPDATA "Python\Python314\Scripts\cmake.exe"
if (-not (Test-Path $cmake)) {
    $cmakeCommand = Get-Command cmake.exe -ErrorAction SilentlyContinue
    if ($cmakeCommand) {
        $cmake = $cmakeCommand.Source
    } else {
        python -m pip install --user cmake ninja
    }
}

$configureAndBuild = "`"$vs\Common7\Tools\VsDevCmd.bat`" -arch=amd64 && " +
    "`"$cmake`" -S native\subtitle_renderer -B build\native-renderer -G Ninja " +
    "-DCMAKE_PREFIX_PATH=`"$QtRoot`" -DQt6_DIR=`"$QtRoot\lib\cmake\Qt6`" " +
    "-DQt6Core_DIR=`"$QtRoot\lib\cmake\Qt6Core`" " +
    "-DQt6Gui_DIR=`"$QtRoot\lib\cmake\Qt6Gui`" " +
    "-DQt6Widgets_DIR=`"$QtRoot\lib\cmake\Qt6Widgets`" " +
    "-DCMAKE_BUILD_TYPE=Release " +
    "-DKROK_EXPECTED_QT_VERSION=`"$qtVersion`" && " +
    "`"$cmake`" --build build\native-renderer --config Release"
cmd /c $configureAndBuild
if ($LASTEXITCODE -ne 0) {
    exit $LASTEXITCODE
}

# The Direct2D renderer still ships until the placeholder replaces it (retirement
# stage 5). Its Python client was removed with the legacy preview, so this script
# only builds the executable and checks that it exists.
$renderer = ".\build\native-renderer\krok_subtitle_renderer.exe"
if (-not (Test-Path $renderer)) {
    throw "Direct2D subtitle renderer was not built: $renderer"
}
Write-Output (Resolve-Path $renderer).Path
