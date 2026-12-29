# 开发与运维参考 / Developer & Ops Reference

面向开发者与需要排查问题的高级用户。面向普通用户的介绍在仓库根目录的 [`README.md`](../README.md)；
协作约定与代码规范在 [`AGENTS.md`](../AGENTS.md)；发布流程在 [`release-process.md`](release-process.md)。

---

## 1. 命令行用法

命令行**只覆盖 Hi-Res 混流**这一步，其余模块必须走图形界面。

触发条件（[`krok_helper/cli.py`](../krok_helper/cli.py)）：给了 `--video`，且 `--on-audio` / `--off-audio` 至少给了一个，且没带 `--gui`。不满足就一律启动 GUI。

### 参数表

| 参数 | 说明 |
|---|---|
| `project`（位置参数） | 启动 GUI 并直接打开该工程，支持 `.sug` 与 `.yurika` |
| `--video` | 字幕视频路径 |
| `--on-audio` | 原唱无损音频路径 |
| `--off-audio` | 伴奏音频路径，可重复指定 |
| `--multi-track` | 将至少两条音频封装为一个视频。命令行不传此项时始终分别导出 MKV |
| `--multi-format` | 配合 `--multi-track` 选择 `mkv`（默认，FLAC）或 `mp4`（兼容播放，AAC） |
| `--default-track` | 多音轨默认播放的音轨编号，从 1 开始。原唱在前，伴奏按参数顺序排列，默认第 1 轨 |
| `--multi-name-template` | 多音轨文件名模板，仅支持 `{video_name}`，默认 `{video_name}_multi` |
| `--output-dir` | 输出目录，默认用字幕视频所在目录 |
| `--ffmpeg-dir` | FFmpeg 所在目录（查找顺序见 §3） |
| `--output-name-mode` | `fixed` / `template` / `video_name` |
| `--on-name-template` | 原唱输出模板，不用写扩展名 |
| `--off-name-template` | 伴奏输出模板，不用写扩展名 |
| `--gui` | 带参数时强制启动图形界面 |

另有一个 `argparse.SUPPRESS` 的隐藏参数 `--package-spawn-smoke`，供打包脚本在打包后自检用，实现在
[`krok_helper/package_smoke.py`](../krok_helper/package_smoke.py)，日常不用管。

### 示例

最基本用法：

```powershell
python -m krok_helper `
  --video "D:\path\subtitle_video.mkv" `
  --on-audio "D:\path\song.flac" `
  --off-audio "D:\path\inst.flac"
```

FFmpeg 不在 `PATH` 里时额外指定目录：

```powershell
python -m krok_helper `
  --video "D:\path\subtitle_video.mkv" `
  --on-audio "D:\path\song.flac" `
  --off-audio "D:\path\inst.flac" `
  --ffmpeg-dir "D:\tools\ffmpeg\bin"
```

自定义命名：

```powershell
python -m krok_helper `
  --video "D:\path\subtitle_video.mkv" `
  --on-audio "D:\path\song.flac" `
  --off-audio "D:\path\inst.flac" `
  --output-name-mode template `
  --on-name-template "{video_name}_orig_master" `
  --off-name-template "{video_name}_inst_master"
```

在第一个示例的命令末尾追加 `--multi-track --default-track 2`，会得到一个默认播放伴奏的双音轨 MKV。再加上 `--multi-format mp4` 可导出双音轨 MP4。命令行不沿用界面的导出方式。没显式传命名参数或 FFmpeg 目录时，命令行会先读本地保存的设置，读不到再用内置默认值。

---

## 2. 输出命名规则

实现在 [`krok_helper/pipeline.py`](../krok_helper/pipeline.py)。下列命名模式适用于分别导出的 MKV。

| 模式 | 行为 |
|---|---|
| `fixed` | 固定输出 `on_vocal.mkv` / `off_vocal.mkv` |
| `template` | 按模板生成，默认 `{video_name}_on` / `{video_name}_off` |
| `video_name` | 等价于用默认模板的 `template` |

模板占位符只支持 `{video_name}` 与 `{audio_name}`，会自动剔除 Windows 非法文件名字符 `<>:"/\|?*`。

**分别导出多条伴奏**（[`resolve_off_output_paths`](../krok_helper/pipeline.py)）时，一条伴奏出一个视频。
只放一条、且模板里没用到 `{audio_name}` 时，命名与单伴奏时代**完全一致**，不会打乱老用户的习惯；
放了两条以上才会改用 `{video_name}_{伴奏文件名}` 来区分。

**多音轨导出**使用独立模板，按画面时长补静音或裁尾，片头片尾设置应用于每条音轨。分别导出时仍保留原有时长策略，视频与音频时长相差超过 2 秒会告警但继续处理。

两种 MKV 均保留视频、字幕和附件，丢弃原有音轨与数据流。音轨标题中的位深和采样率取自对齐后的 FLAC。替换目标文件前，FFprobe 会检查成片的音轨数量及每轨规格，要求立体声 FLAC、至少 24 bit 和 48 kHz。无法确认规格或校验失败时保留旧文件。

多音轨 MP4 与多音轨 MKV 共用模板，扩展名随格式自动切换。MP4 复制主视频，不带独立字幕和附件。对齐后的音频在封装时编码为 AAC-LC 立体声，每轨目标 320 kbps、48 kHz，不属于 Hi-Res。

---

## 3. FFmpeg / FFprobe / FFplay 查找顺序

实现在 [`krok_helper/ffmpeg.py`](../krok_helper/ffmpeg.py) 的 `find_tool()`：

1. **如果配置了 FFmpeg 目录**：先查 `<目录>/<工具名>`，再查 `<目录>/bin/<工具名>`（Windows 下自动补 `.exe`）
2. 都没命中才回退到 `shutil.which()`，也就是系统 `PATH`

也就是说 **你在界面或 `--ffmpeg-dir` 里指定的目录优先级高于 `PATH`**。设置里留空时才纯靠 `PATH`。

> ⚠️ 已知文案缺陷：`--ffmpeg-dir` 的 argparse 帮助文本与 `config.py` 里的输入框占位符目前都写成
> 「系统 PATH 优先」，与实际实现相反。行为以本节为准。

---

## 4. 数据与路径

### 改名后的目录迁移

应用从 `Karaoke Studio` 改名为 `Lin-K Lyrics` 后，用户数据目录也跟着换了位置。
[`krok_helper/app_paths.py`](../krok_helper/app_paths.py) 的 `migrate_app_data_dir()`
在启动早期用 `os.rename` 把整个旧目录搬到新名下 —— 同盘原子、不拷贝，几 GB 的 AI 模型
不用重下。幂等条件是「新目录已存在就跳过」，刻意不用标记位（标记位本身要存在被迁移的
`settings.json` 里，会形成先有鸡还是先有蛋的问题）。

> ⚠️ **调用时机**：必须在 `configure_application_logging()` **之前**。日志会在新目录下
> 建 `logs/`，一旦它先跑，「新目录不存在」的前提就被破坏，迁移会被永久跳过、用户数据
> 全留在旧目录。`app.py` 与 `krok_helper/__main__.py` 两个入口都已按这个顺序接好。

迁移失败（目录被占用、跨盘）不致命：`settings.json` 仍有 `LEGACY_APP_NAMES` 的读取兜底，
Cookie 与 `%LOCALAPPDATA%` 下的外部 PyMSS 环境各自也有回退路径。
`LEGACY_APP_NAMES` 的顺序是「越新越靠前」，不可颠倒。

规格见 [`tests/test_app_data_migration.py`](../tests/test_app_data_migration.py)。

### 设置文件

`get_settings_path()`（[`krok_helper/settings.py`](../krok_helper/settings.py)）按以下顺序解析：

1. `$KARAOKE_STUDIO_SETTINGS_DIR/settings.json`（环境变量覆盖，测试隔离用）
2. Windows 且有 `%APPDATA%`：`%APPDATA%\<应用名>\settings.json`，应用名取
   `$KARAOKE_STUDIO_SETTINGS_APP_NAME`，默认 `Lin-K Lyrics`
3. `$XDG_CONFIG_HOME/karaoke-studio/settings.json`
4. `~/.config/karaoke-studio/settings.json`

`LEGACY_APP_NAMES = ("Karaoke Studio", "Karaoke Helper")` 下的设置会被当作 legacy 路径读取兜底，顺序「越新越靠前」不可颠倒。

> ⚠️ **`$KARAOKE_STUDIO_SETTINGS_DIR` 被指定时，legacy 兜底整体关闭**（`get_legacy_settings_paths()` 返回空列表）。这个环境变量的语义是「就用这个目录」，不该在它还没有 settings.json 时偷偷回退到 `%APPDATA%` 下的历史目录。
> 漏掉这条会让测试隔离形同虚设 —— 隔离目录初始是空的，于是每个用例都读到开发机上的真实配置，并可能把测试值写回去。
`settings.json` 解析失败时会先备份成 `settings.json.corrupt-<时间戳>`，主窗口起来后弹窗告知用户，
不会静默丢配置。

除扁平字段外，设置里还有这些命名空间：`updater`、`lyrics_timing`、`lyrics_timing_dictionary`、
`lyrics_timing_singers`、`lyrics_timing_network_dictionary`、`subtitle_render`、`pymss`。

### 日志

`get_log_dir()`（[`krok_helper/logging_config.py`](../krok_helper/logging_config.py)）：

1. `$KARAOKE_STUDIO_LOG_DIR`
2. `$KARAOKE_STUDIO_SETTINGS_DIR/logs`
3. Windows：`%APPDATA%\<应用名>\logs`
4. `$XDG_STATE_HOME/karaoke-studio/logs`
5. `~/.local/state/karaoke-studio/logs`

日志文件名 `lin-k-lyrics.log`（常量 `logging_config.LOG_FILE_NAME`），另有一个独立的 native
崩溃日志。用户可从 **全局设置 → 关于 → 打开日志目录** 直达。

所有日志都有上限：主日志按 5 MiB 轮转、留 5 份；native 崩溃日志与其他纯追加日志（分离服务的
`server.log` / `msst.log` / `pymss-bridge.log`、Updater 的 `self-update.log`）在打开前用
[`log_retention.rotate_plain_log`](../krok_helper/log_retention.py) 轮转；卡死快照最多 20 份，
诊断包生成时只留最近几份旧包；改名前的 `karaoke-studio.log*` 启动时删除。新增追加写的日志时同样
先调用 `rotate_plain_log`。

### 其他路径

| 用途 | 位置 |
|---|---|
| 打轴模块缓存 | `<设置目录>/lyrics_timing_cache`，通过 `SUG_CACHE_DIR` 注入给 SUG |
| AI 打轴缓存 | 同上目录下，由宿主的 `KaraokeAiTimingHost` 注入 |
| B 站 Cookie | `%APPDATA%\Lin-K Lyrics\video_download\bilibili_cookies.txt` |
| 人声分离运行时 | 默认 `<便携基准>/ai_runtime`（打包版是 exe 所在目录，源码运行是当前工作目录）。目录在基准内时按**相对路径**保存，整个文件夹搬家不会失效 |
| 分离运行时清单 | `<安装目录>/manifests/runtime-manifest.json` |
| 更新器临时目录与日志 | `%TEMP%\KaraokeStudioUpdater\`，日志 `updater.log` |
| 旧版 SUG 数据迁移源 | `~/.strange_uta_game` |

---

## 5. 环境变量

| 变量 | 默认 | 作用 |
|---|---|---|
| `KARAOKE_STUDIO_SETTINGS_DIR` | — | 覆盖设置目录，测试隔离靠它 |
| `KARAOKE_STUDIO_SETTINGS_APP_NAME` | `Lin-K Lyrics` | 覆盖 `%APPDATA%` 下的应用目录名 |
| `KARAOKE_STUDIO_LOG_DIR` | — | 覆盖日志目录 |
| `SUG_CACHE_DIR` | `<设置目录>/lyrics_timing_cache` | 由宿主写入，供内嵌 SUG 使用 |
| `KROK_SUBTITLE_GPU_PREVIEW` | `1`（开） | 设为 `0` 时 Skia 预览改用 Raster（CPU） |
| `KROK_SUBTITLE_GPU_EXPORT` | `1`（开） | 未在导出任务里指定时，设为 `0` 让 Skia 导出改用 Raster |
| `KROK_SUBTITLE_NATIVE_EXPORT_THREADS` | —（自动） | 固定 Skia 导出的并行渲染工作线程数（1–16），优先于本机测速结果。没有测速结果时 GPU 从 2 个起步（自动调节上限 4），Raster 从 min(4, 逻辑核数/2) 起步（自动调节上限 min(逻辑核数−2, 12)）；导出中根据等待真实渲染帧的比例增减线程，不额外试渲染；每次调整写入导出日志 |
| `KROK_PYMSS_RUNTIME_VARIANT` / `KROK_PYMSS_RUNTIME_MANIFEST_URL` | — | 覆盖人声分离运行时的变体与清单地址 |

导出页的「渲染线程测速…」对当前打开的工程取同一段 10 秒歌词片段，在当前分辨率、帧率、编码器与「编码并行度」下完整导出线程数 1–16（sidecar 协议上限），复测最快的三个值，并把结果写入设置目录的 `skia_export_workers.json`。测速只在用户点击时运行；同一设备、驱动、sidecar 构建和导出设置的后续导出直接固定使用测得的线程数，GPU 可超过自动调节的 4 线程上限。结果不适用时沿用原来的自动调节。导出页的「编码并行度」在启动 FFmpeg 时确定，`0` 保留编码器自动设置；CPU 软编映射为 `-threads`，NVENC 为 `-surfaces`，QSV 为 `-async_depth`。其他编码器目前没有等价参数，忽略该数值。`KROK_SUBTITLE_NATIVE_EXPORT_THREADS` 仍只固定 Skia 线程数。

`krok_helper/subtitle_render/engine/` 下还有一批 `KROK_SUBTITLE_*` 的缓存与分层开关
（`LAYOUT_CACHE` / `GLOW_CACHE` / `RENDER_BANDS` / `GPU_EXPORT_DIAGNOSTICS` 等），
默认值直接看各自的 `os.environ.get` 调用点，仅供性能调试。

---

## 6. 打包

### Windows

```bat
scripts\build_windows.bat
```

脚本流程：按锁文件新建打包环境（`build_env.py`，见下）→ 校验内嵌 SUG 源码路径 → 准备 Skia 渲染器使用的 aqt Qt SDK（`ensure_qt_sdk.ps1`）
→ 构建 Skia 渲染侧车（同时产出已退役 Direct2D 侧车的占位 `krok_subtitle_renderer.exe`，见 `docs/auto_update.md` §8.2）→ 构建 `Updater.exe` → 拉取 aria2c（`fetch_aria2.py`，SHA-256 固定）
→ 把 SUG 的 `VARIANT` 打成 `noWinIME` → PyInstaller `--onedir --windowed` → 裁剪产物 → 刷新 MSVC 运行时
DLL → 改名为 `Lin-K Lyrics` → **复制一份旧名 `Karaoke Studio.exe` 兼容副本** →
复制更新器与 SUG 源码树（AI 打轴 worker 需要）→ 校验包内容 →
跑 `--package-spawn-smoke` → 调 `build_parts.py`。

成品在 `dist\windows\Lin-K Lyrics\`，主程序 `Lin-K Lyrics.exe`，同目录另有同内容的 `Karaoke Studio.exe` 兼容副本 —— 缺了它，存量客户端的更新会整包失败并且再也重启不起来。

**ARM64 包**：脚本按 `python` 的架构决定产物，ARM64 版 Python 产出独立的 `KaraokeStudio-windows-arm64.zip`（`dist\windows-arm64\`），x64 版 Python 产出不变。与 x64 包的差别：

- 需要 VS 的 ARM64 C++ 工具集、Rust 和 7-Zip：`hdiffpatch`、`sudachipy` 没有 ARM64 wheel，按锁文件从源码编译。
- `pedalboard` 在 PyPI 上没有 ARM64 版，`scripts/build_pedalboard_arm64.py` 从上游未合并的 PR 固定提交编译，核对版本与架构后装进打包环境，再实际变速、编解码一次；上游发布后删掉该脚本。
- Skia 工具链单独锁在 `native/subtitle_renderer/skia-windows-arm64.lock.json`：改动共用的 `skia.lock.json` 会让所有平台全量重编 Skia。
- BASS 用 SUG 自带的官方 ARM64 版（`bass/windows_arm64`），包里只留这一份。它不能直接读 OGG，SUG 会自动转成 WAV 播放。官方没有 ARM64 版的 AAC / ALAC / WMA / AC3 插件：这些格式由系统解码，系统没有 AC3 解码器时 SUG 用 FFmpeg 转换。
- `aria2c.exe` 与 `deno.exe` 仍是 x64，由系统模拟运行；`scripts/check_package_arch.py` 会拦下其他混入的 x64 文件。
- 人声分离的托管运行时是独立的 x64 Python，同样由系统模拟运行。

**打包环境与构建工具分开**（三平台一致）：`scripts/build_env.py` 每次都用机器上的 Python 重建 `build/pkg-venv`，再用 uv 按 `scripts/build-requirements.lock`（带哈希、三平台共用一份）精确同步；PyInstaller、Updater 打包、`build_parts.py` 与 CI 里的 `build_delta.py`、macOS appcast 脚本都用这个 venv。Skia 构建、下载脚本、cmake/ninja 留在机器 Python，aqtinstall 在独立 venv 里运行。PyInstaller 会收集可选导入能找到的任何模块：5.0.0.2 在 Qt 缓存未命中时装了 aqtinstall，其依赖 `backports.zstd` 因 urllib3 的可选导入被打进包，命中缓存的 5.0.1 又没有了。升级或新增打包依赖时改 `scripts/build-requirements.in`，再运行 `uv pip compile scripts/build-requirements.in --universal --generate-hashes --python-version 3.12 -o scripts/build-requirements.lock`，不要在构建脚本里直接 `pip install`。

仓库里**没有提交 `.spec` 文件**，PyInstaller 完全靠命令行参数驱动。`torch` / `pymss` / `pymss_core`
是显式 `--exclude-module` 的 —— 它们属于运行时按需下载的托管环境，不进安装包。

### 完整包与 v2 差分

`scripts/build_parts.py` 物化 canonical release tree，只打一个完整 zip
（`KaraokeStudio-windows.zip` + `.sha256`），并写出 `release-tree-files.json`。
不再产出 `-app.zip`、`-runtime.zip` 或 schema-1 增量清单。
`scripts/build_delta.py` 用 `--tree-dir` + `--files-index` 生成签名 v2 清单与
相邻版本 HDiffPatch 差分包；应用内更新器只走 v2 签名清单/差分，失败或旧客户端
回退完整 zip，v1 part 增量已从客户端退役。

发布端仍会额外生成 v1→v2 引导资产 `KaraokeStudio-windows-updater.zip` 与
`KaraokeStudio-windows.json`（schema 3，只含 `Updater.exe`），仅服务
4.4.x–4.5.4.1 的 v1 宿主；当前客户端不读取它们。机制见
[`auto_update.md`](./auto_update.md) §8.3。

### 独立更新器

`krok_helper/updater_app/build_updater.py` 单独打成 onefile windowed 的 `Updater.exe`，
由 `build_windows.bat` 调用并复制进产物目录。

### macOS

```bash
scripts/build_macos.command
```

会把 SUG 的 `VARIANT` 打成 `mac` 并在结束时还原。**该路径尚未在真实 macOS runner 上验证过**，
按实验性对待。

### 发布

统一走 `python scripts/release.py prepare X.Y.Z[.N]`（同步改 `APP_VERSION`、README 顶部
「当前版本」、插入 CHANGELOG 占位段），补完 CHANGELOG 后跑
`python scripts/release.py notes X.Y.Z[.N]` 生成中文 release body。完整流程见
[`release-process.md`](release-process.md)。

> ⚠️ `release.py` 用正则 `^当前版本：\`...\`$` 在 README.md 里定位版本行，匹配不到会直接退出。
> 改 README 时不要动那一行的格式（必须顶格、独立成行）。

---

## 7. 测试

```bash
pip install -r requirements-dev.txt
python -m pytest tests\
```

仓库根目录没有 `pytest.ini` / `pyproject.toml`，pytest 跑默认配置，测试环境全部由
[`tests/conftest.py`](../tests/conftest.py) 兜底：

- 导入期就设 `QT_QPA_PLATFORM=offscreen`
- session 级 autouse fixture 钉住一个**进程级 `QApplication`**。各测试文件惯用
  `QApplication.instance() or QApplication([])` 自建应用，模块跑完引用被 GC 时 PyQt6 会连带销毁
  qfluentwidgets 的全局 `qconfig` 单例，导致后续测试撞
  `RuntimeError: wrapped C/C++ object of type QConfig has been deleted`。钉住引用即可消除这种
  「单跑全过、合跑互相污染」。
- autouse fixture 给每个测试独立的 `KARAOKE_STUDIO_SETTINGS_DIR`（`test_settings_atomic_io` 除外）

子模块有自己的 `pytest.ini` 与测试套件，改 SUG 的话在子模块目录里单独跑。

---

## 8. 子模块工作规则

`krok_helper/lyrics_timing` 是 [StrangeUtaGame](https://github.com/karaoke-studio/StrangeUtaGame)
的 git 子模块。[`krok_helper/__init__.py`](../krok_helper/__init__.py) 在导入时会把
`lyrics_timing/src` 前置到 `sys.path`，所以 `import strange_uta_game` 直接可用。

- **不要直接改 `krok_helper/lyrics_timing/src/strange_uta_game/`**。先给 SUG 提 PR，合并后在本仓库
  更新子模块指针（gitlink）。
- 嵌入契约见子模块内的 `docs/EMBEDDING.md`：宿主调 `MainWindow.for_embedding(...)`，SUG 从顶层
  `MSFluentWindow` 降级为普通子控件，配置来自宿主注入的 `SettingsProvider` 而非自己的
  `config.json`，缓存目录来自 `SUG_CACHE_DIR`。
- 宿主还注入了 `KaraokeAiTimingHost`，让 SUG 的 AI 打轴复用工作台的人声分离后端。
- **版本号约定**：Lin-K 与 SUG 独立编号。只同步子模块时无需改版本号或发版。
  更新后的指针可随工作台一起发布，沿用 Lin-K 的三段 SemVer，详见[发版流程](release-process.md)。

---

## 9. 性能基线与诊断脚本

`scripts/` 下有一批性能与一致性脚本，改字幕渲染相关代码时用得上：

| 脚本 | 用途 |
|---|---|
| `bench_render.py` | 渲染性能门禁基线 |
| `bench_native_renderer.py` · `bench_parallel_paint.py` | native 侧车与并行绘制基准 |
| `benchmark_gpu_renderer.py` · `benchmark_gpu_export_pipeline.py` · `benchmark_gpu_preview_scheduler.py` | GPU 三条链路的基准 |
| `compare_export_backends.py` · `compare_preview_backends.py` | CPU / GPU 后端画面一致性比对 |
| `compare_gpu_n3_reference.py` · `compare_gpu_painter_corpus.py` | 对 N3 参考图与 painter 语料的回归比对 |
| `probe_gpu_renderer.py` · `probe_multiprocess_preview.py` · `probe_native_preview_stats.py` | 现场探针 |
| `profile_preview.py` · `stress_gpu_preview_gui.py` | 预览性能剖析与压测 |

具体的门禁口径写在各脚本的 docstring 里。
「值键缓存」原则——缓存 key 只用值元组、不含对象 id，漏掉任何一个参与计算的字段都会命中过期
缓存——见 [`krok_helper/subtitle_render/engine/ruby/layout.py`](../krok_helper/subtitle_render/engine/ruby/layout.py)
的 `_ruby_measure_key`。
