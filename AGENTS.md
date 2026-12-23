# AGENTS.md

给 Claude Code / Codex / 其他 coding agent 看的项目入口。读完应该能在不打扰用户的前提下定位代码、跑测试、走完发版流程。

---

## 0. 用户持久化偏好（最高优先级）

以下规则适用于本仓库的所有新会话，除非用户在当前请求中主动、明确地要求例外：

1. **禁止创建新分支**：始终在当前分支（通常为 `main`）工作、提交和推送。不得因 agent、skill、插件或通用 Git 工作流的默认建议自行创建功能分支；只有用户明确要求“创建分支”时才允许创建。
2. **禁止新建文档**：不得自行新增计划、说明、报告、设计稿、Markdown 或其他文档文件。只有用户明确要求“新建文档”时才允许创建；现有文档仅在任务确有必要时原地更新。
3. **不要怀疑开发者的操作**（2026-10 用户明令）：用户报的缺陷一律当作可复现事实对待。自动化复现失败时，先扩大复现的时长与覆盖面——很多缺陷是**渐进性楔死**（正常运行几秒后才卡死，例如缓存填满后死键无法逐出），短时段探针（<10s）天然漏掉；再检查用户实际运行路径与探针的差异（真实应用负载、已运行实例不会热加载新代码等）。绝不在回复中出现「是否操作有误/是否用了旧版本」式的质疑表述。
4. **构建/验证时允许关闭本应用**（2026-11-14 用户授权）：若运行中的 Lin-K 应用或本项目 sidecar 阻挡构建、替换或验证，可直接关闭，无需重复询问。优先正常退出；需要结束残留进程时核对项目路径，不关闭 VS Code 或无关应用。

5. **生产默认后端不得自行切换**（2026-11-16 用户明令）：除非用户后续主动、明确要求更改生产默认后端，否则永久保持现有生产默认；Skia 开发、迁移、测试、全部验收通过或计划中的切换任务均不构成授权。不得自行修改默认后端选择、GPU 默认偏好、发布打包默认或通过回退策略间接切换。相关计划的自动切换条款也必须等待用户明确指令。
   **2026-11-26 用户明确指令（4.5.0）**：Skia 随三平台安装包分发，打包版在 sidecar 存在时默认使用 Skia（导出页「使用 Skia 后端」默认勾选，用户选择持久化）；Skia 不支持或失败的工程自动回退旧渲染器（Windows→D2D GPU，Linux/macOS→CPU Painter），预览与导出同口径。
   **2026-11-27 用户明确指令**：源码运行在本地存在 Skia sidecar 时同样默认使用 Skia（不再需要手动设置 `KROK_SUBTITLE_RENDER_BACKEND=skia`，用户取消勾选状态同样持久化；pytest 经 `tests/conftest.py` 维持 `native` 隔离以避免旧用例依赖本机 sidecar）。此后再改默认后端或回退策略，仍须用户明确指令。
   **2026-12-05 用户明确指令（退役阶段 3，优先于上两段）**：字幕预览与导出一律使用 Skia，不再回退 D2D/CPU Painter，
   导出页「使用 Skia 后端」与「GPU 直画上屏」开关已移除（旧偏好随下次保存清除，关过 Skia 的用户只在首次导出日志提示一行）。
   Skia 不支持的元素按 `engine/render/skia_omission.py` 省略并提示，其余画面照常；GPU 设备故障改用 Skia Raster
   （预览只影响本次运行，不改写磁盘上的 GPU 预览选择），其他错误直接报给用户。「使用 GPU 渲染字幕预览/导出」三平台显示，
   关闭即 Skia Raster。pytest 经 `tests/conftest.py` 关闭省略以保留严格拒绝断言。
   **退役阶段 4 已完成（2026-12-05 用户下令）**：Python 侧 D2D/Painter 渲染、旧预览画布、同步 Painter 预览、
   G6 子窗口、`native/backend.py` 与 `KROK_SUBTITLE_RENDER_BACKEND` 均已删除；pytest 由 `tests/conftest.py`
   的空 Skia 渲染器隔离（`@pytest.mark.real_skia` 用真 sidecar），架构测试禁止重新引入。
   **退役阶段 5 已完成（2026-12-05 用户下令）**：C++ 的 `backends/direct2d`、`backends/qt`、旧命令/运行时/诊断、
   `src/main.cpp`、`KROK_BUILD_LEGACY_SIDECAR` 与 `run_native_renderer_smoke.ps1` 均已删除。Windows 包里的
   `krok_subtitle_renderer.exe` 现为占位程序（`src/retired/direct2d_placeholder.cpp`，随 Skia 构建产出，
   启动即以退出码 1 退出），供退役前的 Updater 通过全量包校验；停发版本待用户另定（`docs/auto_update.md` §8.2）。

6. **仅在用户明确指定时使用 Claude**（2026-11-20 用户要求）：默认由当前 agent 实施和验收。用户明确指定 Claude 时，沿用已有上下文并简述目标、边界和验收条件。等待 CLI 退出或结构化完成事件后检查最终 diff 和结果，避免反复读取日志和 CI 状态。

7. **Skia 实施连续推进**（2026-11-18 用户要求）：验收、提交和推送后直接接下一批，直到当前任务完成、额度耗尽或出现需要用户决定的阻塞。普通小改动跑本地相关用例，完整双架构 Mac CI 集中在阶段收口；涉及 Metal、Qt 预览或打包的改动及时验证相应路径。可以在 CI 后台运行时推进独立任务。

8. **Skia 是字幕画面的唯一标准**（2026-12-03 用户明令，优先于 §9 中所有按 D2D/Painter 对齐或对照的描述）：
   字幕渲染只维护 Skia 后端，出问题只在 Skia 修，不再修 D2D 与 CPU QPainter，也不再以“与 D2D 一致”作为验收条件。
   不固化 D2D 参考图，也不做 Skia 自身的画面快照基准：画面改了就改了，由现有功能测试保证功能正常；
   画面对照只保留 Skia CPU（Raster）与 Skia GPU 互对。回退已于 2026-12-05 关闭（第 5 条）；
   删除 D2D/Painter 代码与停发 sidecar 仍须用户另行明确下令。

9. **未经用户明确允许，禁止提升更新器行为版本**（2026-12-13 用户明令）。`krok_helper/updater_app/version.py` 中的
   `UPDATER_VERSION` 当前为 2。修复或优化更新器、修改更新逻辑、打包及发布 Lin-K 均不构成提版授权。
   默认随常规更新分发改动，不得单独调高签名清单中的 `updater.version` 来触发提前接管。

---

## 1. 这是什么

**Lin-K Lyrics（凛K）**——面向卡拉 OK / B 站投稿制作的 Windows 桌面工具，Python + PyQt6 + PyInstaller，仓库主体是 `karaoke-studio/karaoke-studio`，由 [Myosotis11037](https://github.com/Myosotis11037)（原 karaoke-helper 作者）与 [Xuan-cc](https://github.com/Xuan-cc)（原 StrangeUtaGame 作者）于 2026-06 合并而成，2026-08 由 Karaoke Studio 更名为 Lin-K Lyrics（仓库名、发布资产名与环境变量前缀均保持不变）。详情见 [AUTHORS.md](AUTHORS.md) / [NOTICE](NOTICE)。

UI 的核心是 [`WORKFLOW_STEPS`](krok_helper/workflow_bar.py) 定义的 **6 步工作流**：

| 步骤 | 模块 | 实现位置 |
|---|---|---|
| 1 | 视频下载 | [`krok_helper/video_download/`](krok_helper/video_download/)（yt-dlp 封装） |
| 2 | 音视频处理（波形对齐 / 音频分离 / 音频合成） | [`krok_helper/audio_processing/`](krok_helper/audio_processing/)（容器页 + `separation/` 音频分离 + `merge/` 音频合成）、[`krok_helper/alignment/`](krok_helper/alignment/)（波形对齐页）+ [`audio_alignment.py`](krok_helper/audio_alignment.py)（对齐算法） |
| 3 | 歌词检索 | [`krok_helper/lyrics_search/`](krok_helper/lyrics_search/)（页面）+ [`lyrics.py`](krok_helper/lyrics.py)（检索与转换逻辑） |
| 4 | 歌词打轴 | [`krok_helper/lyrics_timing/`](krok_helper/lyrics_timing/) — **SUG submodule**（见 §4） |
| 5 | 字幕视频生成 | [`krok_helper/subtitle_render/`](krok_helper/subtitle_render/)（见 §9） |
| 6 | Hi-Res 混流 | [`krok_helper/hires/`](krok_helper/hires/)（页面）+ [`pipeline.py`](krok_helper/pipeline.py)（混流流水线） |

---

## 2. 仓库结构

六个步骤各自的子包见 §1 表格，这里只列其余主干；未列出的顶层模块多为启动、日志等支撑代码。

```
karaoke-studio/
├── app.py                          # 入口 → krok_helper.cli.main
├── krok_helper/
│   ├── __init__.py                 # 把 lyrics_timing/src 加到 sys.path，并安装 SUG 目录探针
│   ├── cli.py / config.py          # argparse + 启动 GUI / APP_VERSION 等常量
│   ├── gui_qt.py                   # 主窗口外壳 KrokHelperQtApp；各步页面在 §1 表格列出的子包里
│   ├── workflow.py / workflow_bar.py / workflow_host.py    # 工作流模块 ID / 顶部步条 / 宿主契约
│   ├── ui_kit.py / theme_workbench.py / qfluent_compat.py  # 共用控件 / 主题门面 / qfluentwidgets 兼容修补
│   ├── lyrics_timing/              # ⚠️ Git submodule（StrangeUtaGame）— 不要直接改源码
│   ├── global_settings/            # 全局设置对话框（设置序列化在 settings.py）
│   ├── updater/                    # 自动更新客户端（worker / installer / sources / settings，macOS 走 Sparkle）
│   ├── updater_app/                # 独立 Updater.exe（PyInstaller 单独打包）
│   └── assets/                     # 图标、logo、平台 SVG
├── native/subtitle_renderer/       # 步骤 5 的 C++ Skia 渲染 sidecar 与 Qt Quick 预览模块（CMake + Ninja）
├── scripts/                        # build_windows.bat / build_macos.command / build_parts.py / release.py，另有基准与探针脚本
├── tests/                          # pytest，对应主程序各模块
├── docs/                           # release-process.md、auto_update.md、README_DEV.md（CLI / 路径 / 环境变量 / 打包参考）及各专题设计文档
├── .github/workflows/release.yml   # tag v* 触发 → 打包 → 发布 GitHub Release
├── CHANGELOG.md / README.md / AUTHORS.md / LICENSE / NOTICE
└── AGENTS.md                       # 本文件
```

---

## 3. 跑起来

```powershell
# 带 PyQt6 的 Python 解释器
C:\Python314\python.exe app.py
```

CLI 选项见 [`krok_helper/cli.py`](krok_helper/cli.py)（`--video` / `--on-audio` / `--off-audio` / `--output-dir` / `--ffmpeg-dir` 等）。无参数则直接进 GUI。参数表、数据路径与环境变量见 [`docs/README_DEV.md`](docs/README_DEV.md)。

测试优先并行跑（`pytest-xdist`，已列入 `requirements-dev.txt`）：

```powershell
# 全量（真 sidecar 用例默认跳过）
C:\Python314\python.exe -m pytest tests -q -n 8
# 让 Skia 用例使用本机构建的真 sidecar（Windows 需真实平台字体，不要用 offscreen）
$env:KROK_TEST_SKIA_SIDECAR="$env:USERPROFILE\.cache\krok-helper\skia-deps\native\windows-x64-vulkan\krok_skia_subtitle_renderer.exe"
$env:QT_QPA_PLATFORM='windows'
C:\Python314\python.exe -m pytest tests\test_subtitle_skia_protocol.py -q -n 8
# QML 直画预览用例另需预览模块所在的 native 根目录
$env:KROK_SKIA_NATIVE_TEST_ROOT="$env:USERPROFILE\.cache\krok-helper\skia-deps\native"
C:\Python314\python.exe -m pytest tests\test_subtitle_skia_preview.py tests\test_subtitle_skia_threaded_player.py tests\test_subtitle_skia_workbench_player.py -q -n 8
```

- **开发时不要每次都跑全量**：整套约 10,600 个用例（2026-12-05 收集，含参数化），`tests\test_subtitle_render_property_panel.py` 较慢。日常开发只跑与改动相关的测试文件/用例（如 `pytest tests\test_subtitle_render_property_panel.py` 或单个 `::test_name`），全量回归留给发版前或跨模块大改动合并前。
- **真 sidecar 用例**：请求 `binary` fixture 或标 `@pytest.mark.real_skia` 的用例使用真 Skia sidecar；未设 `KROK_TEST_SKIA_SIDECAR` 时 `binary` 用例自行跳过，其余用例由根 conftest 换成空 Skia 渲染器。改动 Skia 渲染、IR 或导出链路时要带真 sidecar 跑相关文件，否则这些用例只是被跳过（退役阶段 4 的回归就是这样漏掉的）。QML 直画预览、浮窗与工作台播放器用例还需要 `KROK_SKIA_NATIVE_TEST_ROOT`，未设置时整批跳过；改动预览链路时要一并设置。
- GUI 测试结束后的顶层窗口由根 conftest 的 `_reap_stray_toplevel_widgets` 按测试回收，不要再引入跨测试存活的无父窗口。

Qt 嵌入冒烟（无显示器环境；进程退出码不作回归信号，见 §8.12）：

```powershell
$env:QT_QPA_PLATFORM='offscreen'
C:\Python314\python.exe -c "from PyQt6.QtWidgets import QApplication; app=QApplication([]); from krok_helper.gui_qt import KrokHelperQtApp; w=KrokHelperQtApp(); print(type(w.lyrics_timing_page).__name__)"
```

---

## 4. Submodule（StrangeUtaGame）边界

`krok_helper/lyrics_timing/` 是独立仓库 [`karaoke-studio/StrangeUtaGame`](https://github.com/karaoke-studio/StrangeUtaGame) 的 submodule。

**规则**：

- **不要直接改 `krok_helper/lyrics_timing/src/strange_uta_game/` 里的代码**。要改先去 SUG 仓库提 PR，merge 后再 bump submodule。
- 同步 SUG 时，先 fetch 并核对上游 `origin/main` 最新提交。指针已一致时无需重复提交。同步和发版的边界见 §6。
- 嵌入主程序的入口是 [`krok_helper/gui_qt.py`](krok_helper/gui_qt.py) 里的 `self.lyrics_timing_page`（由 `LyricsTimingMainWindow.for_embedding(...)` 构造）。SUG 自己暴露 `MainWindow` class，宿主把它当一个 Qt widget 挂上去。
- 嵌入契约见 SUG 仓库的 `docs/EMBEDDING.md`（在 submodule 内）。
- [`krok_helper/__init__.py`](krok_helper/__init__.py) 会自动把 `lyrics_timing/src/` 加进 `sys.path`，所以 `import strange_uta_game` 在主程序里直接可用。

**新会话第一件事**：

```powershell
git submodule status
```

如果显示 `-<sha>`（前面有 `-`），说明 submodule 没初始化，跑 `git submodule update --init --recursive` 否则什么都跑不起来。

---

## 5. 自动更新机制

- [`krok_helper/updater/worker.py`](krok_helper/updater/worker.py)：在主程序里跑，查询 GitHub Releases API（全 403 时用 github.com 网页 302 跳转兜底），对比 `APP_VERSION`，跨版本聚合 changelog。
- [`krok_helper/updater_app/`](krok_helper/updater_app/)：独立 GUI `Updater.exe`（复用 SUG `updater_app` 的 PyQt6 界面与增量更新逻辑），主程序退出后由它显示进度、替换文件并重启，不弹控制台。由 [`build_updater.py`](krok_helper/updater_app/build_updater.py) 单独打包。
- **自动更新（v2 all-in-one）**：[`scripts/build_parts.py`](scripts/build_parts.py) 只物化一棵 canonical release tree 并打唯一完整 zip；[`scripts/build_delta.py`](scripts/build_delta.py) 生成签名 `-v2.json` 与相邻版本 HDiffPatch 差分包。不再发布 app/runtime part 或 schema-1 manifest；旧客户端拉不到旧 manifest 时走完整 zip，首个 v2 版本强制全量迁移，之后 app/runtime 统一按文件差分。失败自动回退完整 zip。完整机制、配置与失败矩阵见 [`docs/auto_update.md`](docs/auto_update.md)。Windows 另发一份 **schema 3** 的 v1→v2 引导清单 `KaraokeStudio-windows.json` 与只含 `Updater.exe` 的 `KaraokeStudio-windows-updater.zip`（只给 4.4.x–4.5.4.1 的 v1 宿主换更新器用；当前客户端已不再读取 schema-1/3 清单，也不会预下载 Updater），见 [docs/auto_update.md §8.3](docs/auto_update.md)。v2 Updater 通过签名清单的 `updater.version` 在安装前用差分链（失败则回退全量包）重建自己并接管更新（`UPDATER_VERSION` 仅在用户明确允许时才可提升，见 §0 第 9 条），见 [docs/auto_update.md §8.4](docs/auto_update.md)。
- 资产命名是硬编码的：`KaraokeStudio-windows.zip` / `KaraokeStudio-macos.zip`（见 `worker.current_asset_name()`）。**旧 manifest 名 `KaraokeStudio-windows.json` 由存量客户端从 zip 名派生，历史 release 不可改**；all-in-one 起不再发布 schema-1 manifest。应用 2026-08 已更名为 Lin-K Lyrics，但这套 `KaraokeStudio-*` 资产名刻意保持原样。
- **Linux 包（4.5.0 起）**：`KaraokeStudio-linux.tar.xz`（4.5.1 起随发，供手动下载，桌面归档管理器如 KDE Dolphin/Ark 可直接保留符号链接与权限）+ `KaraokeStudio-linux.zip`（应用内自动更新与 v2 all-in-one；x86_64，ubuntu-22.04 构建，`scripts/build_linux.sh`）。可执行文件无 `.exe` 后缀；zip 用 `krok_helper/updater/posix_zip.py` 记录 Unix 权限与包内相对符号链接，Updater 在 Linux 上以同一模块解压（`ZipFile.extractall` 会丢失两者）。首个 v2 版本强制完整包，之后与 Windows 一样走签名 v2 文件差分；旧版本没有 Linux 资产时更新检查不回落到其他平台的 zip。PortAudio 随包（`libportaudio.so.2`），系统已装 `libportaudio2` 时优先用系统库（`scripts/linux_portaudio_rthook.py`）。
- **macOS 走 Sparkle**：CI 额外产出 `KaraokeStudio-macos-appcast.xml` 与 `KaraokeStudio-macos-deltas.zip`，机制见 [`docs/auto_update.md`](docs/auto_update.md) §2.1。
- **旧名 EXE 已停发（自 4.4.0）**：包里主程序是 `Lin-K Lyrics.exe`；同内容的旧名副本 `Karaoke Studio.exe` 只随 4.3.x 及更早版本分发，自 4.4.0 起由版本闸 `build_parts.FIRST_LEGACY_FREE_VERSION = (4,4,0)` 自动停发（`SHIP_LEGACY_APP_EXE` 同时驱动 `APP_TARGETS`、`main()` 护栏与 `build_windows.bat` 的复制步骤）。以下配套**长期保留，不要当过期代码清理**：Updater 的 `_cleanup_legacy_main_exe`（新版本成功拉起后迁移旧名快捷方式、回收旧名副本）、`installer.find_app_exe_name()` 固定返回新名、`release.py` 自 4.4.0 起在 release body 头部自动加的老版本手动更新提示（`MANUAL_UPDATE_NOTICE`）、护栏 `tests/test_rename_release_invariants.py`。原理与失败矩阵见 [docs/auto_update.md §8.1](docs/auto_update.md)。

---

## 6. 发版

所有发版规则在 [`docs/release-process.md`](docs/release-process.md)，**必读**。要点：

- **更新 SUG 指针无需单独发版（2026-12-13 用户明确指令）**。只要求同步时，验证后提交、推送指针即可，不改 Lin-K 版本号、不打标签。工作台和 SUG 有改动时可以一起发布，无需拆版或回退指针。
- Lin-K 与 SUG 独立编号。发布 Lin-K 时按用户指定版本或实际改动选择三段 SemVer，不因同步 SUG 追加第 4 段。历史四段版本继续兼容。
- Tag 格式 `vX.Y.Z[.N]`，push tag 触发 [`.github/workflows/release.yml`](.github/workflows/release.yml) 自动打包+发 release。
- 发版准备统一运行 `python scripts/release.py prepare X.Y.Z[.N]`：它会同步 `APP_VERSION` 与 [`README.md`](README.md) 顶部「当前版本」，并在 `CHANGELOG.md` 插入当天的占位段。补全 CHANGELOG 后运行 `python scripts/release.py notes X.Y.Z[.N]` 生成中文 release body。
- **release body 由 CI 从 `CHANGELOG.md` 当前 tag 的版本段提取**，更新弹窗会原样展示，所以必须是中文；打 tag 前必须先跑上面的 notes 命令校验，避免更新弹窗展示错误内容。
- **写 CHANGELOG 时必须在版本段顶部添加反馈群提示**：`<span style="color:#d64545"><b>Lin-K/SUG 反馈交流群 QQ 1108437280</b></span>`（HTML span 写法原样保留，更新弹窗按富文本渲染）。
- **写 CHANGELOG 时必须核对实际提交作者**：用 `git log <上一个tag>..HEAD --format='%an %s'` 查看本版本各提交的作者，在对应条目后加上 `@作者名`，不要凭猜测署名。**署名映射：GitHub 用户 `Myosotis11037` 的所有提交统一标注 `@凛夜`；`Xuan-cc` 的提交标注 `@Xuan-cc`。** CHANGELOG 与 release body 均遵守此规则。
- **条目署名必须可点击跳转本人 GitHub 主页**：使用 Markdown 链接；凛夜统一写作 `[@凛夜](https://github.com/Myosotis11037)`，Xuan-cc 写作 `[@Xuan-cc](https://github.com/Xuan-cc)`，其他作者同样使用核实后的真实账号主页。CHANGELOG 与 release body 保持一致，主页链接不能代替版本末尾「本版贡献者」中的真实账号 `@mention`。
- **发版补改不得转移贡献归属**：agent 在发版检查中补改已有贡献时，不得仅凭自动继承的本机 Git 身份重新署名；须结合原始提交、`git blame`、实际改动范围和用户确认核实归属，用户明确纠正优先。独立的新修复也不能一律归给原代码作者。误署名案例（2026-10-12 · v4.3.7.5）记录在 `docs/release-process.md` §6。
- **保留 Release Contributors 账号关联**：版本段末尾（分隔线前）添加「本版贡献者」一行，按核实后的实际贡献归属去重列出真实 GitHub 账号；两位均有贡献时写 `本版贡献者：凛夜（@Myosotis11037）、@Xuan-cc`，仅一位有贡献时只列该位。条目中的 `@凛夜` 保持不变，真实账号提及用于让 GitHub 生成 Contributors 头像列表。CHANGELOG 与 release body 均须包含此行，发布后核对头像列表。详见 `docs/release-process.md` §6。

---

## 7. 代码约定

- **语言**：界面文案以简体中文为源文，随界面语言显示中文、英文或日文（见下节）。CHANGELOG 和 release body 使用中文；commit message / code comment / docstring 用英文或中文都可以，跟现有文件保持一致。
- **commit 风格**：现有历史混用 `fix:` / `feat:` / `chore:` 前缀（Conventional Commits）和 `Release X.Y.Z` 形式。新功能/修复用前缀；发版 commit 用 `Release X.Y.Z`。
- **测试**：tests 目录下；命名 `test_<module>.py`。改一个模块时优先扩对应测试。
- **GUI 改动**：`gui_qt.py` 是主窗口外壳，各步页面在对应子包（多为 `page.py`，见 §2）；定位时 grep `class XxxCard` / `class XxxPage` 比硬翻快得多。

### 7.1 界面多语言

- **新增或修改文案时同步提供译文。** 按所属模块选用现有翻译上下文，覆盖按钮、菜单、窗口标题、提示、无障碍名称和面向用户的错误消息。主程序在 `krok_helper/assets/i18n/` 对应的 JSON 词表中维护中文源文及英、日译文；独立更新器和 SUG 沿用各自的词表与加载入口。
- **让已打开的控件响应语言切换。** 创建控件时登记源文和更新方法，收到 Qt 的 `LanguageChange` 后刷新显示。例如字幕属性面板用 `bind(button.setText, "上移")` 绑定按钮文字，用 `icon_tip(button, "新建角色")` 同时绑定提示和无障碍名称；该面板的独立窗口可复用 `PropertyDialog`。其他页面沿用各自已有的绑定或重译入口。
- **程序用稳定键，用户输入保留原文。** 内置选项把显示文字和 `itemData` 分开，选择、排序、保存都使用业务键。动态提示翻译完整模板，再填入参数，例如 `bind(label.setText, "当前角色：{name}", name=role_name)`。若角色也叫「上移」，切到英文后按钮显示 `Move up`，角色仍显示「上移」。歌词、文件路径等用户数据同样按原值展示。
- **验证语言包和正在使用的界面。** 工作台词条变更后，用 `scripts/build_workbench_translations.py` 重新生成 `.qm`，运行 `tests/test_workbench_language.py` 中的词表一致性用例，核对译文和占位符。对有交互的改动，在打开的页面或对话框切换中、英、日文，检查长文案布局、当前选择、排序、未确认的编辑，以及单纯切换语言是否误触发工程修改。属性面板可参照 `tests/test_subtitle_property_localization.py`。

---

## 8. 已知坑（别再踩）

条目编号被其他文档和代码注释引用（如「坑 #5」「§8.9」「§8.11」），增删时不要重新编号。

1. **CI checkout 必须带 `submodules: recursive`**，否则 runner 上 `krok_helper/lyrics_timing/src/` 是空的，构建脚本会在「Checking bundled SUG source path」失败。
2. **构建脚本和 workflow 资产名要对齐**：`scripts\build_windows.bat` 产出 `KaraokeStudio-windows.zip` + `.sha256`，workflow 直接 upload；不要在 workflow 里再加一层 `Compress-Archive`，会覆盖出错误的 zip。
3. **macOS 构建**：build script 只输出 `.app`，workflow 用 `ditto -c -k --sequesterRsrc --keepParent` 打 zip。
4. **macOS 构建过程会临时改 `strange_uta_game/__version__.py` 的 `VARIANT` 为 `"mac"`**，脚本用 `trap restore_sug_version EXIT` 恢复（见 [`scripts/build_macos.command`](scripts/build_macos.command)）。如果中断了，手工还原 SUG。
5. **不得恢复 `generate_release_notes: true`**——release body 必须来自当前 tag 的 `CHANGELOG.md` 版本段（见 §6），否则更新弹窗会展示英文 compare 链接。
6. **不要 `--force` push 已经发布过 release 的 tag**——已经下载过的用户的客户端不会重拉。
7. **README 版本号容易漏改**——`APP_VERSION` 与 README 顶部「当前版本」必须同步；`release.py prepare` 会一并改，手改时别漏。
8. **Qt 相关版本全部固定 6.11.0，打包必须保留 MSVC 运行时刷新步骤**——PyQt6 binding、
   `PyQt6-Qt6` runtime 与 native SDK 必须同为 6.11.0（6.11.0 binding 配 6.11.1 runtime 虽符合
   wheel 依赖范围，但 `PyQt6.QtSvg` 会因程序入口不匹配而加载失败；sidecar 的 CMake 用
   `KROK_EXPECTED_QT_VERSION` 断言 native Qt 与 PyQt6 的 Qt 版本一致）。native smoke 脚本的
   `aqtinstall` 固定为 upstream commit `bbfb1f7c0590b9eb3fa91356e75bb64fb15d3643`（PyPI 上的
   3.3.0 读不了 Qt 6.11 仓库结构），不可改回无版本约束。`scripts/build_windows.bat` 的
   「Refreshing bundled MSVC runtime DLLs」步骤不能删：某些 PyQt6-Qt6 wheel 在 `Qt6\bin` 捆绑
   VS2019 时代的旧 `MSVCP140*.dll`/`VCRUNTIME140*.dll`，被同目录优先加载后，VS2022 编译的扩展
   （如 pedalboard_native）会在其中 0xc0000005 无声闪退（v4.1.0 事故）；该步骤用构建机
   System32 的运行时覆盖低于 14.38 的副本。排查此类闪退：
   `Get-WinEvent -FilterHashtable @{LogName='Application'; ProviderName='Application Error'}` 看故障模块。

9. **受限/沙箱环境下的配置目录写探测卡死：根因已消除，别改回去**——旧版 SUG 的
   `app_dirs.program_dir()` 取 `sys.argv[0]` 所在目录做可写探测；`python -m pytest` 下它落在
   site-packages（ProgramData），沙箱对该目录的探测会**无限阻塞并持续烧 CPU**（无报错、
   无超时；`py-spy dump` 栈顶为 `tempfile._mkstemp_inner ← app_dirs._is_dir_writable`）。
   现在有两层防护：SUG 的 `program_dir()` 已改为按 `__file__` 推导源码树根，不再读
   `sys.argv[0]`；工作台在 `krok_helper/__init__.py` 里用 `directory_probe.is_dir_writable`
   （`os.open` 单次探测，拒绝访问立即失败）替换了 SUG 的探针。所以不再需要「把
   `run_pytest.py` 放到可写目录再启动 pytest」的旧规避办法。受限环境下若 `tmp_path` 报
   `PermissionError: pytest-of-<user>`，加 `--basetemp=%TEMP%/xxx` 即可；正常终端 / CI
   不受影响。

10. **`tests/conftest.py` 顶部的预导入不能删**——它先导入
    `krok_helper.audio_processing.separation.ai_timing_host` 把 Qt/qfluentwidgets 导入链
    预热好（带 `# noqa: F401`，看起来像无用导入）。去掉后 pytest 收集期 `PyQt6.QtSvg` 会报
    「DLL load failed: 找不到指定的程序」——同一解释器直接 `python -c "import krok_helper..."`
    正常，仅 pytest 的导入环境触发。有它在，`python -m pytest` 与 xdist worker 都可直接用，
    不需要临时启动脚本。

11. （已失效）旧 Direct2D sidecar 在中文 MSVC 下头文件依赖解析失效、须 `--clean-first`；Skia 改用 clang-cl 构建。

12. **offscreen 冒烟的进程退出码不是回归信号**——`QT_QPA_PLATFORM=offscreen` 下
    「整应用构造→关闭→解释器退出」脚本约半数在进程收尾段错误（exit 139，
    faulthandler 无 Python 帧）；真实 Windows 平台同脚本干净退出、pytest 全绿，
    用户实际运行不受影响。页面控件构成、构造时机、SUG 补丁顺序、字体预热线程、
    `theme.changed` 连接等均已排除，指向 offscreen 插件在解释器终结阶段的环境性
    缺陷。**验证整应用生命周期请用真实平台跑脚本**（offscreen 下构造期断言仍
    可信）。若未来在真实平台复现，再按 §9 的销毁顺序思路深挖。

13. （已失效）旧 Direct2D 源文件禁止新增 Qt 头文件（`emit` / `slots` 宏展开冲突）；对应文件已删除。

14. （已失效）旧 Direct2D sidecar 混用 MSVC 工具链后复用坏 `.obj` 的崩溃；构建树已随退役阶段 5 删除。

---

## 9. 字幕渲染模块

第 5 步「字幕视频生成」，目标对标 NicoKaraMaker3，直接在 `main` 开发。代码在 `krok_helper/subtitle_render/`（`domain` / `engine` / `frontend` / `n3` / `native` / `project` / `serialization` / `settings` / `sources` 子包），C++ sidecar 在 `native/subtitle_renderer/`。字幕源支持 `.sug` / `.lrc` / `.n3proj`，工程文件为 `.yurika`。

### 接手前必读

1. [`docs/字幕渲染模块-需求设计.md`](docs/字幕渲染模块-需求设计.md)：产品决策。其中「当前进度」是 2026-07-13 的快照。
2. [`docs/N3项目导入兼容性与实施计划.md`](docs/N3项目导入兼容性与实施计划.md)：N3 字段矩阵、明确不做项、下一步 TDD 顺序。
3. [`docs/字幕布局-N3对齐改造计划.md`](docs/字幕布局-N3对齐改造计划.md)：布局 P1-P4 历史、字符排版参数现状与兼容边界。
4. [`docs/SUG与字幕渲染模块-Python走字差异.md`](docs/SUG与字幕渲染模块-Python走字差异.md)：SUG/LRC 数据保真边界。
5. [`docs/字幕渲染-Skia跨平台后端架构与迁移实施计划.md`](docs/字幕渲染-Skia跨平台后端架构与迁移实施计划.md)：
   涉及 Skia 时读。架构边界看 §3–§6，未完成的验收看 §8 与 §12.2，下文括号里的 §14.x 是对应的实施与验证记录。
6. [`docs/字幕渲染-GPU后端逆向与实施计划.md`](docs/字幕渲染-GPU后端逆向与实施计划.md)：
   只在需要 N3 10.74.80.0 行为逆向证据时查阅；其中的 Direct2D 实施记录已作废。

文档与现状冲突时，以本节规则和代码为准。文档或注释里“对齐 GPU/D2D”“源码 opt-in”“回退旧渲染器”
“仍拒绝某组合”等说法是 Skia 成为唯一渲染器之前的状态。

### Skia sidecar 与协议

- **构建**：`scripts/build_skia_renderer.py`（锁文件 `native/subtitle_renderer/skia.lock.json`），带 `--qt-root` 才产出
  sidecar 与预览模块。GPU 参数固定 Windows/Linux `--gpu-api vulkan`、macOS `--gpu-api metal`，与 `--cpu-only` 互斥。
  Windows 构建产物旁的 `icudtl.dat` 必须保留。
- **缓存目录**：三平台均为 `~/.cache/krok-helper/skia-deps`，路径必须为 ASCII，可做成指向其他磁盘的 junction
  （目标可能就在本仓库 `build/skia-deps`，清理 `build/` 前先核对）。**不要放回 `%LOCALAPPDATA%`**：MSIX 打包的工具
  （如 Claude 桌面版）解析不了其中指向其他磁盘的 junction（ERROR 649）。缓存根目录变化会改变依赖指纹，需 `--clean` 重编一次。
- **源码边界**：`src/effects` 禁止 Qt/平台头；不要重新引入 `model/render_types.h` 式的总括类型头。GPU 与 Raster 共用
  `src/skia/core`，Qt IR 投影、字体读取、GPU session、共享内存留在各自边界模块；session 由
  `runtime/OwnerBackendSession` 在单一 owner 线程执行与销毁。
- **环境变量**：`KROK_SUBTITLE_SKIA_TARGET=gpu|raster`、`KROK_SUBTITLE_SKIA_FALLBACK=none|raster`、
  `KROK_SUBTITLE_SKIA_REQUIRE_HARDWARE=1|0`、`KROK_SUBTITLE_SKIA_RENDERER`（指定 sidecar）、
  `KROK_SUBTITLE_SKIA_DIRECT_PREVIEW=0`（关闭浮窗直画）。
- **单一协议版本，不做能力协商**：sidecar 与 IR 构建器同源同版本发布，握手只核对 `skia_protocol`
  （Python `skia_process.SKIA_PROTOCOL`，C++ `scene::kSkiaProtocolVersion`）。**只有破坏性变更才同时递增这个数字**
  （2026-12-18 用户明令）：删除或改名字段、已有字段的含义或单位改变、帧/IPC/共享内存布局改变、
  度量请求或结果格式改变。新增枚举取值（入退场动画、画面滤镜、材质、扫字线形态等）和新增可选字段**不升版本**。
- **未知取值必须报错**：native 对不认识的取值经 `protocol::rejectUnknownValue` 报「Skia sidecar 不认识…，请重新构建
  sidecar」（`error_code` 为 `skia_unknown_value`，Python 端为 `SkiaSidecarOutdatedError`，不进入省略重试），不得静默换成
  默认效果或跳过。新增枚举时把取值加进 native 对应的已知集合即可。
- **不加组合门禁**：`required_features` 只表示 Python 为该场景**选定的绘制模式**，native 照此执行，**不得**再因能力组合、
  能力与数据是否一致或缺少 schema 而拒绝场景；`validateSkiaIrEnvelope` 只校验数据本身（版本、必需对象、数值范围、引用存在）。
  不要再加“声明 X 必须同时声明 Y”的交叉校验，也不要用 `(void)0 /* composition gate lifted */` 这类空判断。
- **画不了的输入**：在单处明确拒绝，不得在 Skia 内近似；产品层按 `engine/render/skia_omission.py` 省略并提示。
- **共享帧所有权**（§14.31）：Qt detach 在 Linux/macOS 不会自动 unlink。`commands/skia/posix_ring_owner` 持有独占创建的
  私有 key，客户端读完批次后确认释放，`native/skia_ipc.py` 统一处理确认与退出/abort 兜底。不能提前 unlink 尚未消费的批次，
  不能只清理正常退出，不能扫描删除其他进程的对象。ring 使用 POSIX native IPC key，不能退回 Mac 默认 System V 的大小限制。

### 字体与度量

- **字体身份**由内容摘要、face、实际 axes、字号与粗斜体/stretch 组成，不能用路径、大小或 mtime 代替；改变字形几何时
  递增 `font_instance.cpp` 里的身份前缀。显示、页面和计划缓存的身份须包含正文、注音、参考串及全部回退候选的字体内容。
- **字体准备在 GUI 线程**（§14.37、§14.40）：worker 只查 `prepared_font_instance`，不做系统字体发现，也不使用系统隐式回退；
  字体代际失效后由 GUI 线程重新准备，途中的旧帧作废。`SkiaFontResolver.snapshot()` 只缓存单次准备的摘要，下次须重读内容；
  准备中字体改变由 native SHA-256 校验拒绝，帧绘制不读字体。`native/skia_font_aliases` 只接受 name 表确证的本地化族名。
- **度量**：`measure_text` 是独立 CPU 批量协议，不初始化 GPU。`glyph_outline` 在 em 尺度读取精细轮廓，不要改回
  `SkFont::getPath` 的 64px 归一化或像素字号的 FT advance 回调，接近整数边界的单元宽度会被截断 1px。
- **行框与基线**：ascent/descent 在 USE_TYPO_METRICS 时取 OS/2 typo，否则取 OS/2 win，不用 hhea。字体基线度量始终查询主字字体
  （没有实际字形时也要查），不能用字形墨迹或首字字体代替；源行框取整源实际使用的字体槽（§14.26），所有单元共享同一最终基线。
- **单元字形**（§14.43）：普通单元按 nominal cmap/hmtx 排列；含补充平面字符，或多码点且含 Mn/Mc/Me/ZWJ 的单元才做 OpenType 塑形。
  单元框始终取源 nominal 字形的 advance 与首尾 bearing，不要恢复整词 ligature/kerning。
- **字体回退**（§14.32–33）：正文、角色与上下注音共用同一条显式候选链。单元内混排只在 ICU 字素与全部候选 HB cluster 的共同边界
  换 face，并保留整个单元的时钟；连接文字、IPA、ZWJ、emoji 不混排。彩色 emoji 由回退字体画成单色轮廓；
  带彩色图层的字形不能把单色基底当成完整结果。
- **浊音与附加符**（§14.34、§14.47）：U+3099/U+309A 保留基字与标记并使用字体 GPOS，字素不可拆分，不能为此切换字体、改写原文或改时钟。
  注音中的独立附加符按 `ruby/skia_standalone_marks.py` 的码位开放，不插入占位圆圈，native 按 Unicode 码点检查。

### 布局与分页

- **分工**：Python 在配置期算出最终字形坐标、时间区间和行位；native 校验字体摘要、塑形与 cluster 快照后直接消费，
  帧循环不重新排版、分配时间或求智能水平布局。
- **锚点**：legacy 按墨迹包络，`n3_1074` 按单元网格；N3 注音行的锚点是主字网格与全部注音单元盒的并集，不要按注音墨迹单独平移。
  智能水平布局、页面统计与最终摆放必须使用同一锚点。
- **分页与碰撞只用共享策略**：不要另写分页、show-time、碰撞或时间压缩。`TrackPagePlan` 是页成员的权威来源，不能按容量重新分组。
  碰撞只取最终正文墨迹，不含注音。页面位移按半开时间窗平移整行，路径与 wipe 裁剪一起移动。
- **智能水平布局**按整页计算，未上屏的同行也参与；首字符的角色主字槽字号与英数绘制字号不能混用。
  行位变化须清整页统计与碰撞几何缓存，不要只更新本行。
- **角色**：`style_for_role_in_layout` 覆盖视觉时必须保留当前布局的字间距、空格和 AllowBiting；度量快照键须含逐字角色标签。
  角色中未改动的字体槽不得发空 `*_axis` 清掉父样式资源。

### 走字与注音

- **时钟只分配一次**：分段时钟由 `ruby/skia_timing.py` 准备，按等主字单元份额、float32 中间值与 duration half-up 取整；
  时差只在 Qt 边界叠加一次，绘制统一走 `effects/wipe_clock.h`。零时长起点、内部重复点和首个相交组的归属不能改。
- **终点**（§14.39）：`skia_overlap.line_endpoints` 为正文与注音统一准备重叠终点，只调终点不改时钟；
  native 先校验原始曲线起止 0/1 再应用，不能用覆盖后的值掩盖非法数据。
- **注音组**：`ruby_groups` 是最终结果，native 不得重新推导目标、几何或时钟；`skia/core/wipe_group` 按整组锋面裁剪，
  不能换成逐字形裁剪。注音基线取读音各槽最大 box descent；注音 Latin 的 family/weight 继承与主字 Latin 不同，以 `ruby/style_semantics.py` 为准。
- **读音单元**：逐单元 NFC，不能按整段读音重组 checkpoint 或跨 part 合成。空读音不伪造字形，`^` 按单元绘制，
  二者不覆盖正文时钟，也不占用后续读音的时钟；空文本计时单元保留索引与时钟（§14.49）。
- **下方罗马音**：参考度量来自 `ruby/skia_reference.py` 的固定参考串，不依赖实际歌词；间距走共享 `resolve_ruby_spacing`，
  不能覆盖主字时间。竖排时下方注音和右至左排列自动关闭。
- **反向走字**（§14.36、§14.38）：只改时间顺序与裁剪方向，不移动字形，也不翻转 HarfBuzz 方向；反向行省略上下注音，但下方注音开关仍决定源行框。
- **右至左排列**（§14.42–46）：按整单元框移位，不镜像字形、不反转字符串；物理走字方向为 `right_to_left XOR wipe_reverse`。
  多码点单元只接受 Python 与 native 同表的已验证码位。
- **整字变色**（§14.35、§14.41）：以结束阈值切换，不重新分配时间，也不省略重叠终点或组裁剪。
- **重叠正文层序**（§14.45）：未唱倒序、已唱、正在唱在最上，只改层序。

### 预览与导出

- `quick_graphics_api.select_quick_graphics_api()` 必须在所有顶层 Widgets/Quick 窗口创建前调用；Linux 同时请求 swap interval 0，
  避免 Wayland FIFO 呈现等待。
- 隐藏预览时保留 Qt device，完整设备恢复要重建整个宿主；不要把强制 QRhi purge 原窗口当作恢复方式。
- `gpu/context_options.h` 禁用 Ganesh 内部 MSAA 与距离场路径近似，不能为性能放宽字幕边缘覆盖。
- 导出按精确帧时间交付；GPU 设备故障时清理半成品，改用 Raster 从第 0 帧整轮重导。

### 关键约束

- **引擎选型已定**：离屏栅格化 + ffmpeg rawvideo pipe，不改成 ASS/libass 主路径。
- **Skia 是唯一渲染口径**（2026-12-03 用户明令，§0 第 8 条）：改动以 Skia 表现为准，只维护 Skia。
  D2D 与 CPU QPainter 自 2026-12-05 起不再作为产品回退（§0 第 5 条），Python 侧代码与 C++ 后端已于
  阶段 4、5 删除（Windows 包只保留同名占位 exe），不再是判定正确性的 oracle。
- **布局按 `layout_semantics` 判对错，不以旧渲染器为准**：`n3_1074` 以 N3 10.74 逆向结论为准，
  `legacy` 以 Skia 现行画面为准；旧工程在 Skia 下与旧渲染器的换行、分页差异不算缺陷，也不要求
  旧渲染器与 Skia 布局一致。不要把 Skia 的现状直接当成 N3 语义的正确答案——行网格属于页级量，
  任何依赖行内容的实现都要先存疑。
- **背景缩放以预览为主口径、预览与导出必须严格一致**（2026-08-23 用户拍板）：视频背景固定
  contain（等比缩放完整放入 + 纯黑边，预览 `KeepAspectRatio` + 黑底矩形 = 导出
  `scale=decrease + pad=black`）；静态图/图片序列按 `BackgroundSource.image_fit` 选
  cover（铺满裁切，旧工程默认）或 contain，两侧同语义实现。背景选择/独立音频/画面尺寸入口
  在属性面板「背景/音频」页（`PropertyPanel._PAGE_SPECS` 第 6 页），与导出页宽高帧率双向联动。
- **独立音频只用于非视频背景**：静态图、图片序列和纯色背景可加载独立音频（预览、项目保存与
  导出均已接通）；视频背景只使用内嵌音轨，避免双时钟。
- **不要改 SUG submodule 源码**：优先直接消费 SUG `Project`/`.sug`；`.lrc` 仅为兼容入口。
- **视频成片只输出 MP4、只支持 60/120fps**；另支持附加导出：**PNG 序列**
  （透明字幕层 / 含背景合成，输出到以导出名命名的独立子文件夹，帧名
  `名称_000001.png`，重名非空目录前置拦截，无音频）与**两种透明字幕视频**
  （`.mov`，仅字幕层不带背景，携带与 MP4 同源的音频 pcm_s16le，2026-09 新增）：
  **ProRes 4444**（`prores_ks` + `yuva444p10le`，NLE alpha 兼容性最好，默认推荐）
  与 **QuickTime 动画**（`qtrle` + `rgba`，无损、体积小；多数播放器不合成其
  straight alpha 而显示黑底——这是播放器行为不是导出错误，导入 PR/AE 即正常，
  不要再因「播放黑底」误判为编码缺陷而下线）。仍不做 30fps 原样输出、AVI 或
  N3 ARGB 帧序列；PNG/mov 格式的完成弹窗不提供「进入下一步」（第 6 步混流
  只收 MP4）。输出格式偏好持久化在 app-local `output` 命名空间。
- **不支持假名独立字体族**；假名沿用日文字体，英数字体仍可独立。
- **N3 二重描边严格遵守 `UseEdge2`**，不能因保存了宽度就强制开启。
- 若再次出现 Qt pooled-thread teardown access violation，优先检查预览 worker、
  QMediaPlayer、QApplication 与顶层对话框的销毁顺序；新增的顶层 Fluent 对话框要显式销毁
  （2026-07 在测试清理阶段偶发复现过，补齐显式销毁后未再复现）。

---

## 10. 资源指针

- 主仓库：https://github.com/karaoke-studio/karaoke-studio
- SUG submodule：https://github.com/karaoke-studio/StrangeUtaGame
- Release 页：https://github.com/karaoke-studio/karaoke-studio/releases
- Actions：https://github.com/karaoke-studio/karaoke-studio/actions
- 自动更新日志（本地）：`$env:TEMP\KaraokeStudioUpdater\updater.log`
- License：GPL-3.0（合并自原 SUG，原 karaoke-helper 无 LICENSE）。BASS 音频库非商业免费，商用需购买授权——详见 [AUTHORS.md](AUTHORS.md)。
