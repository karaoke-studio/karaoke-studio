# Native Subtitle Renderer

The subtitle renderer is the Skia sidecar `krok_skia_subtitle_renderer` plus the
Qt Quick Skia preview module. Windows and Linux render with Vulkan, macOS with Metal,
and every platform can fall back to Skia Raster on the CPU. Architecture and
migration history: `docs/字幕渲染-Skia跨平台后端架构与迁移实施计划.md`.

Source layout:

- `src/model`, `src/effects`, `src/scene`: platform-neutral value types, deterministic
  effects and the Qt/IR value projection (`src/effects` must not include Qt or platform headers);
- `src/skia`, `src/backends/skia`: the shared Skia core used by GPU and Raster;
- `src/commands/skia`: the sidecar's stdin/stdout JSON protocol;
- `src/runtime`: owner-thread session, cancellation and the shared-memory frame ring;
- `src/preview/qt_skia`: the Qt Quick direct-draw preview;
- `src/retired/direct2d_placeholder.cpp`: see below.

Build (Windows; Linux uses `--gpu-api vulkan`, macOS `--gpu-api metal`, or `--cpu-only`):

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File scripts\ensure_qt_sdk.ps1 -InstallQtIfMissing
C:\Python314\python.exe scripts\build_skia_renderer.py --platform windows --arch x64 --gpu-api vulkan --qt-root "$env:LOCALAPPDATA\krok-helper\qt\6.11.0\msvc2022_64"
```

The script pins Skia and its dependencies in `skia.lock.json`, builds into
`~/.cache/krok-helper/skia-deps/native/<platform>-<arch>-<api>`, and runs `ctest`.
The Qt SDK must be the same version as PyQt6 (AGENTS.md §8 item 8). The scene,
effects and owner-session tests also build without Qt or Skia; see
`.github/workflows/native-scene.yml`.

The process speaks one compact JSON object per line. Its first line is a `ready`
event carrying the single protocol version `skia_protocol`; Python
(`krok_helper/subtitle_render/native/skia_process.py`) and C++
(`scene::kSkiaProtocolVersion`) bump it together, only for breaking changes
(removed/renamed fields, changed meaning, frame/IPC/metrics layout). New enum
values and optional fields do not bump it: an outdated sidecar rejects an
unknown value with `error_code` `skia_unknown_value` and asks for a rebuild.

## Retired Direct2D sidecar placeholder

The Direct2D/Qt sidecar `krok_subtitle_renderer.exe` was retired in December 2026.
Updaters installed before the retirement refuse a full Windows package that lacks the
file, so on Windows the same build produces a small (about 100 KB) placeholder under that name. It
prints a notice and exits with code 1. It ships until a minimum supported version
drops it (`docs/auto_update.md` §8.2).
