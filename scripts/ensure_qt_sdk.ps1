param(
    [string]$QtRoot = "",
    [switch]$InstallQtIfMissing
)

# Installs (or checks) the aqt Qt SDK that the native subtitle renderers link
# against and prints its root. Kept apart from the Direct2D smoke so the Skia
# build keeps its SDK once the Direct2D sidecar retires.
$ErrorActionPreference = "Stop"

# Native and PyQt must use the same Qt minor version or glyph metrics and
# antialiasing can silently diverge.
$qtVersion = (python -c "from PyQt6.QtCore import qVersion; print(qVersion())").Trim()
if (-not $qtVersion) {
    throw "Could not read the PyQt6 Qt version."
}
if (-not $QtRoot) {
    $QtRoot = "$env:LOCALAPPDATA\krok-helper\qt\$qtVersion\msvc2022_64"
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
    python -m pip install --user cmake ninja $aqtRequirement | Out-Host
    python -m aqt install-qt windows desktop $qtVersion win64_msvc2022_64 `
        --archives qtbase qtdeclarative --outputdir "$env:LOCALAPPDATA\krok-helper\qt" | Out-Host
    if ($LASTEXITCODE -ne 0) {
        throw "aqt failed to install Qt $qtVersion."
    }
    if (-not (Test-Path $quickConfig)) {
        throw "Qt with Qt Quick is still missing at '$QtRoot' after installing."
    }
}
Write-Output $QtRoot
