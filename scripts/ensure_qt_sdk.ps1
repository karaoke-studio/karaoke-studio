param(
    [string]$QtRoot = "",
    # The packaging build passes the pinned version: its base Python no longer
    # has PyQt6 (packaging uses build/pkg-venv, see scripts/build_env.py).
    [string]$QtVersion = "",
    # x64 or arm64: the architecture of the Python that is being packaged.
    [ValidateSet("x64", "arm64")]
    [string]$Arch = "x64",
    [switch]$InstallQtIfMissing
)

# Installs (or checks) the aqt Qt SDK that the native subtitle renderers link
# against and prints its root. Kept apart from the Direct2D smoke so the Skia
# build keeps its SDK once the Direct2D sidecar retires.
$ErrorActionPreference = "Stop"
# Load modules from the system folder only: the ARM64 runner rescans every module
# folder at each start, about 23 s (see PS_INIT in build_windows.bat).
$env:PSModulePath = "$PSHOME\Modules"

# Native and PyQt must use the same Qt minor version or glyph metrics and
# antialiasing can silently diverge.
$qtVersion = $QtVersion
if (-not $qtVersion) {
    $qtVersion = (python -c "from PyQt6.QtCore import qVersion; print(qVersion())").Trim()
}
if (-not $qtVersion) {
    throw "Could not read the PyQt6 Qt version."
}
$qtHost, $qtArch, $qtDir = if ($Arch -eq "arm64") {
    "windows_arm64", "win64_msvc2022_arm64", "msvc2022_arm64"
} else {
    "windows", "win64_msvc2022_64", "msvc2022_64"
}
if (-not $QtRoot) {
    $QtRoot = "$env:LOCALAPPDATA\krok-helper\qt\$qtVersion\$qtDir"
}
# The Skia preview module (P03) also needs Qt Quick/QML from qtdeclarative; an older
# qtbase-only install is completed in place.
$quickConfig = Join-Path $QtRoot "lib\cmake\Qt6Quick\Qt6QuickConfig.cmake"
if (-not (Test-Path $quickConfig)) {
    if (-not $InstallQtIfMissing) {
        throw "Qt with Qt Quick not found at '$QtRoot'. Re-run with -InstallQtIfMissing."
    }
    # aqtinstall 3.3.0 from PyPI cannot read the Qt 6.11 repository layout.
    # Pin the exact upstream commit that is verified with Qt 6.11.0 instead of
    # following a mutable development branch.
    $aqtCommit = "bbfb1f7c0590b9eb3fa91356e75bb64fb15d3643"
    $aqtRequirement = "aqtinstall @ git+https://github.com/miurahr/aqtinstall.git@$aqtCommit"
    # aqtinstall runs from its own venv. Installed into the build Python it
    # dragged py7zr -> backports.zstd/defusedxml along, which PyInstaller then
    # bundled through optional imports - but only when this Qt download ran.
    python -m pip install --user cmake ninja | Out-Host
    $aqtVenv = "$env:LOCALAPPDATA\krok-helper\aqt-venv"
    if (-not (Test-Path "$aqtVenv\Scripts\python.exe")) {
        python -m venv $aqtVenv | Out-Host
        if ($LASTEXITCODE -ne 0) { throw "Could not create the aqtinstall venv." }
    }
    & "$aqtVenv\Scripts\python.exe" -m pip install --disable-pip-version-check $aqtRequirement | Out-Host
    if ($LASTEXITCODE -ne 0) { throw "Could not install aqtinstall." }
    & "$aqtVenv\Scripts\python.exe" -m aqt install-qt $qtHost desktop $qtVersion $qtArch `
        --archives qtbase qtdeclarative --outputdir "$env:LOCALAPPDATA\krok-helper\qt" | Out-Host
    if ($LASTEXITCODE -ne 0) {
        throw "aqt failed to install Qt $qtVersion."
    }
    if (-not (Test-Path $quickConfig)) {
        throw "Qt with Qt Quick is still missing at '$QtRoot' after installing."
    }
}
Write-Output $QtRoot
