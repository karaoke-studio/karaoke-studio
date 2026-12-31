<div align="center">

<img src="assets/mascot.png" width="104" alt="凛K" />

<h1>Lin-K Lyrics · 凛K</h1>

<p><b>逐字打轴、分角色配色，制作原唱和伴奏版卡拉 OK 视频</b><br/>
Karaoke timing, animated lyrics and audio visualization for Windows, macOS and Linux.</p>

<p>
  <a href="https://github.com/karaoke-studio/karaoke-studio/releases/latest"><b>下载最新版</b></a> ·
  <a href="https://cnb.cool/lin-k-lyrics/lin-k-releases/-/releases">腾讯 CNB 国内镜像</a> ·
  <a href="CHANGELOG.md">更新日志</a> ·
  <a href="#english">English</a> ·
  <a href="#日本語">日本語</a>
</p>

</div>

当前版本：`5.1.1.1`

**Lin-K Lyrics** 是一款开源字幕制作工具。你可以对照波形给每个字定时，把原词、注音和译文排进同一画面。字幕只需渲染一次，就能分别配上原唱、伴奏或带和声的伴奏。没有歌词时，也可以用音乐和封面制作频谱视频。

[下载与安装](#下载与安装) · [从哪一步开始](#从哪一步开始) · [图解工作流](#图解工作流) · [音频可视化](#音频可视化) · [导出与混流](#导出与混流) · [常见问题](#常见问题) · [开发与贡献](#开发与贡献)

[![Lin-K Lyrics 中的 LEVEL 工程。左侧选择歌词和演唱者，右侧预览两行错位布局，底部时间轴显示每个字的起止位置](assets/shot-workflow.png)](assets/shot-workflow.png)

## 下载与安装

按系统和处理器选择**完整包**，解压后直接运行。压缩包沿用项目旧名 `KaraokeStudio`，内含 Lin-K Lyrics、打轴模块和 Skia 字幕渲染器，无需另装 Python。

| 系统 | 最新完整包 | 启动方式 |
| --- | --- | --- |
| Windows 10 / 11 · x64 | [KaraokeStudio-windows.zip](https://github.com/karaoke-studio/karaoke-studio/releases/latest/download/KaraokeStudio-windows.zip) | 完整解压，双击 `Lin-K Lyrics.exe`，保留同目录的 `_internal` |
| Windows 11 · ARM64 | [KaraokeStudio-windows-arm64.zip](https://github.com/karaoke-studio/karaoke-studio/releases/latest/download/KaraokeStudio-windows-arm64.zip) | 适用于骁龙等 ARM64 电脑。从 x64 版切换时需手动下载一次 |
| macOS · Apple Silicon | [KaraokeStudio-macos.zip](https://github.com/karaoke-studio/karaoke-studio/releases/latest/download/KaraokeStudio-macos.zip) | 解压后打开 `Lin-K Lyrics.app` |
| Linux · x86_64（Ubuntu 22.04 及以上） | [KaraokeStudio-linux.tar.xz](https://github.com/karaoke-studio/karaoke-studio/releases/latest/download/KaraokeStudio-linux.tar.xz) | 解压并进入程序目录，运行 `"./Lin-K Lyrics"` |

Linux 手动安装推荐 `.tar.xz`，可保留可执行权限和符号链接。`.zip` 供应用内更新使用。首次安装只需要表中的对应压缩包，无需单独下载更新器、清单或差分包。

### 首次运行

1. 点击右上角齿轮，在 **全局设置 → 工具 → FFmpeg 工具包 → 安装 / 检测** 检查外部工具。完整包不含 FFmpeg。Windows 可通过 WinGet 安装，macOS 可用 Homebrew，Ubuntu 可运行 `sudo apt install ffmpeg` 后再检测。
2. 如果已安装 FFmpeg，直接在「FFmpeg 目录」选择包含 `ffmpeg`、`ffprobe`、`ffplay` 的 `bin` 目录，或使用系统 `PATH`。前两个工具负责转码和读取媒体信息，波形试听还会用到 `ffplay`。
3. 在「界面」选择简体中文、English 或日本語，在「工具 → 作品文件夹」指定新作品的位置。每次启动后，可在第 1 步「新建」或「打开」作品文件夹。各步输出默认归入该文件夹，单独指定过的输出目录优先。

<details>
<summary>查看工具、界面和工作流设置</summary>

| 外部工具、作品文件夹与旧数据导入 | 语言、配色与可选的第七步 |
| --- | --- |
| [![全局设置的工具页，包含 FFmpeg 安装与检测、作品文件夹和数据迁移](assets/shot-tools.png)](assets/shot-tools.png) | [![全局设置的界面页，显示 B 站投稿模块的开关默认关闭](assets/shot-settings.png)](assets/shot-settings.png) |

</details>

## 从哪一步开始

顶部步骤可以直接点击。默认显示六步，需要发布到 B 站时再[开启第七步](#投稿到-b-站)。

| 手头已有 | 从这里开始 |
| --- | --- |
| 视频链接或 BV 号 | 在 [第 1 步 · 视频下载](#准备视频和音频) 解析链接，选择清晰度和音轨 |
| MV 和另一份音频 | 在 [第 2 步 · 音视频处理](#准备视频和音频) 对齐两者的起点，试听后导出 |
| 歌名或音频，缺歌词 | 在 [第 3 步 · 歌词检索](#找到歌词并逐字打轴) 对照歌手和时长，选好歌词送去打轴 |
| 歌词文本、按行 LRC 或打轴中的 `.sug` | 在 [第 4 步 · 歌词打轴](#找到歌词并逐字打轴) 补逐字节奏点、注音和演唱者 |
| 已打好轴的 `.sug`、Nicokara 逐字 `.lrc` 或 `.kra` | 在 [第 5 步 · 字幕视频生成](#编排字幕和标题) 导入字幕源，添加背景、设置角色与布局 |
| `.yurika` 或 NicoKaraMaker3 的 `.n3proj` | 在 [第 5 步 → 文件管理](#编排字幕和标题) 中分别选「打开」或「导入 N3 项目」 |
| 只有音频，想做播放器视频 | 在 [第 5 步 → 背景/音频](#音频可视化) 选纯色或图片背景，添加独立音频，开启音频可视化 |
| 字幕视频和原唱或伴奏 | 在 [第 6 步 · Hi-Res 混流](#同一画面生成原唱和伴奏版) 分别导出，或合成一个可切换音轨的 MKV / MP4 |

## 图解工作流

下面用 **LEVEL** 演示一首双人曲的制作过程。先把 MV 对齐到原唱，再按两位歌手分色，最后只渲染一次画面，分别配上原唱和伴奏。所有截图均可点击放大。

> 截图取自 Windows 版中文界面。下载链接、视频详情和检索结果使用本地示例数据，投稿页展示未登录时的填写示例。曲目、封面与视频素材仅用于演示，未随软件提供。

### 准备视频和音频

在 **第 1 步「视频下载」** 粘贴 YouTube、Bilibili 链接或 BV 号，每行一条。点「解析」后检查时长、清晰度和音轨，再加入下载列表。已有本地文件可以跳过下载。

切到 **第 2 步「音视频处理」→ 波形对齐**，把 `LEVEL.mp4` 和 `LEVEL.flac` 拖进素材区。这里以原唱为准，选择「对齐字幕视频」，依次点「生成波形」和「自动对齐」。图中视频偏移为 `+0.738 s`。分别试听第一句和最后一段副歌，确认人声与画面同步，再导出 `LEVEL_aligned.mp4`。

导出完成后，可以直接把对齐后的视频送到第 5 步作背景，把原唱送到第 6 步待用。

| 选择视频版本与音轨 | 比较两条波形，确认偏移量 |
| --- | --- |
| [![视频下载页的 LEVEL 示例链接、封面、清晰度和待下载列表](assets/shot-download.png)](assets/shot-download.png) | [![LEVEL 视频与原唱的波形对齐结果，红色视频音轨向右偏移 0.738 秒](assets/shot-align.png)](assets/shot-align.png) |

<details>
<summary>还缺伴奏、需要拼接音频，或想换个调？</summary>

**音频分离**可以提取人声、伴奏，或分开主唱与和声。Windows 首次使用可按向导安装 PyMSS 和推荐模型，也能复用已有 PyMSS 或 MSST-WebUI 环境。macOS 和 Linux 使用外部环境，macOS 可连接已安装的 PyMSS Studio。分离完成后，可将伴奏直接送到第 6 步。

[![Windows 音频分离向导，可安装 PyMSS 和推荐模型，也可使用已有环境](assets/shot-separation-setup.png)](assets/shot-separation-setup.png)

**音频合成**按列表顺序拼接片段。先在波形上裁掉多余部分，再选择直拼、留出间隔或交叉淡化，试听接缝后导出 WAV 或 FLAC。

**升降调**在不改变时长的前提下，把音频升高或降低最多 6 个半音，每个调各导出一个 WAV 或 FLAC。导出后可直接送到第 6 步，按不同的调分别生成视频。所用的 FFmpeg 须带 `rubberband` 滤镜。

| 选择分离任务和输出格式 | 裁剪和拼接音频片段 |
| --- | --- |
| [![音频分离页中放入 LEVEL.flac，显示人声、伴奏、主唱与和声任务](assets/shot-separation.png)](assets/shot-separation.png) | [![音频合成页面，两段素材按列表顺序显示在同一条波形时间线上](assets/shot-merge.png)](assets/shot-merge.png) |

</details>

### 找到歌词并逐字打轴

**第 3 步「歌词检索」** 可以同时搜索 QQ 音乐、酷狗音乐、网易云音乐和 LRCLIB。日文注音可单独查 UtaTen。选中结果后切换「按行 LRC」和「按字 LRC」预览，点「导入到打轴」。只要歌词文本时选「无时间戳」，复制和导入都不带时间。如果来源只有行时间，按字时间可能是估算值，需要试听校正。

**第 4 步「歌词打轴」** 内嵌了 [StrangeUtaGame](https://github.com/karaoke-studio/StrangeUtaGame)（SUG）。加载同一版原唱，跟着波形打节奏点，放慢播放检查长音、停顿和抢拍，再给不同声部分配演唱者。也可用 AI 打轴生成初稿，再逐句校对。

| 核对歌手、时长和歌词版本 | 逐字校正，标出两位歌手的交接 |
| --- | --- |
| [![LEVEL 本地示例检索结果及带行时间的歌词预览](assets/shot-lyrics.png)](assets/shot-lyrics.png) | [![SUG 打轴编辑器显示波形、节奏点、假名注音和红蓝两位演唱者](assets/shot-timing.png)](assets/shot-timing.png) |

<details>
<summary>同一首歌怎样同时保留原文、译文和罗马音？</summary>

- 搜索结果带译文时，导入时选「原文和译文分轴」，让两种文字各自占一条歌词轴。
- 日文歌词已有注音时，点轴栏的 **＋ → 基于当前轴创建 → 从注音生成罗马音**。用轴名前的眼睛图标切换显示，边听边对照原文。
- 在打轴页的「导出」里勾选要输出的轴，点「按演唱者自动拆分」生成分组。只需歌词文件时，可在这里导出 LRC、KRA、SRT、ASS 等格式。

| 主轴与罗马音轴叠加预览 | 按歌词轴和演唱者分组导出 |
| --- | --- |
| [![由 LEVEL 的注音生成第二条罗马音轴，显示在日文原词下方](assets/shot-tracks.png)](assets/shot-tracks.png) | [![导出字幕分组中分别列出主轴和罗马音轴，以及按演唱者拆分的组](assets/shot-groups.png)](assets/shot-groups.png) |

</details>

保存为 `LEVEL.sug`，在打轴页的「导出」中点 **进入下一步**。若有未保存的修改，选择「保存并进入下一步」。第 5 步会读取所有歌词轴和分组，保留逐字时间、注音和演唱者，无需中转 LRC。

### 编排字幕和标题

进入 **第 5 步「字幕视频生成」**。已有逐字歌词文件时，也可以直接拖进左侧歌词区。如果还没从对齐页送入视频，点「添加背景素材」选择背景。使用 `LEVEL_aligned.mp4` 时，预览和导出都跟随视频内嵌音轨。若想直接用 `LEVEL.flac`，可选纯色、图片、GIF 或图片序列背景，再添加「独立音频」。

1. 在 **角色** 页为两位歌手分别设置走字前后的配色。在样字上检查正文、注音、描边和发光，确认合唱段也能分辨声部。
2. 在 **布局** 画布上排好两行歌词，用「最长歌词」检查是否越界，再切回真实歌词。拖动底部时间轴核对换页、开唱与退场时机。
3. 在 **特效** 页顶部，用循环播放的样句预览入场、开唱前、演唱和退场效果。只想突出副歌时，选中对应歌词，切到「选中的行」单独调整。
4. 在 **标题** 页直接拖动歌名和歌手，拖四角缩放，在时间条上调出现和消失的时刻。常用排版可以存为模板。需要片头片尾时，在「前黑/后黑」里配置画面、音频和转场。

| 角色配色与注音样字 | 放大编辑双行歌词布局 |
| --- | --- |
| [![角色页对照显示同一汉字及注音在走字前后的颜色、描边和发光](assets/shot-subtitle.png)](assets/shot-subtitle.png) | [![布局编辑器在 LEVEL 的城堡画面上预览两行歌词的左右对齐、边距和行距](assets/shot-layout.png)](assets/shot-layout.png) |

| 用样句预览特效 | 在画面和时间条上调整标题 |
| --- | --- |
| [![特效页顶部循环预览样句，下方按演唱阶段排列特效](assets/shot-effects.png)](assets/shot-effects.png) | [![标题页在画面左上放置曲名与歌手，时间条控制标题显示区间](assets/shot-title.png)](assets/shot-title.png) |

把排版结果保存为 **`LEVEL.yurika`**。它记录字幕源、背景、样式和导出参数。换电脑时连同 `LEVEL.sug`、音视频和图片一起复制，并确认目标电脑装有用到的字体。

### 音频可视化

**只有一首歌也能导出视频**。在第 5 步添加背景和音频，然后在 **背景/音频** 页开启 **音频可视化**。可视化跟随视频音轨或独立音频，歌词轨道可以留空。

- **自由摆放**适合做播放器。选一套内置场景，在「放大编辑」里分别拖动频谱、进度条、封面和歌名歌手。下图给 LEVEL 配了夜景和唱片封面。15 套场景都可继续修改，场景和频谱样式可以保存复用。
- **整屏动画**适合让画面跟随节拍变化。从「霓虹环形频谱」「音浪隧道」「时空钟表」等 9 种预设中选一种，再调整形态、配色和位置。下方的导出示例使用了「霓虹环形频谱」。

| 自由摆放 · 封面、进度条与频谱 | 整屏动画 · 选择频谱预设 |
| --- | --- |
| [![音频可视化放大编辑窗口，在夜景前拖动 LEVEL 的唱片封面和波形频谱](assets/shot-visualizer.png)](assets/shot-visualizer.png) | [![整屏动画的九种预设，当前选中霓虹环形频谱](assets/shot-spectrum.png)](assets/shot-spectrum.png) |

## 导出与混流

### 先试一段再导出整首

在第 5 步切到 **导出 → 导出片段…**，选一段包含对唱、长音和换页的副歌。用「预览 MP4 成片帧」检查画面，再导出几秒试听。确认走字和声音同步后，回到导出页生成完整视频。

[![LEVEL 的 1080p、60 fps MP4 导出监视器，霓虹环形频谱与两位歌手的歌词同时显示](assets/shot-export.png)](assets/shot-export.png)

| 用途 | 选择的输出格式 | 得到的文件 |
| --- | --- | --- |
| 直接播放、投稿或送去混流 | MP4 视频 | 带声音的 H.264 或 H.265 视频。初次尝试可选 1080p、60 fps、H.264 |
| 在剪辑软件里叠字 | 透明视频 ProRes 4444 / QuickTime 动画 | 带透明通道和音频的 `.mov`。普通播放器可能把透明区域显示成黑色 |
| 逐帧合成或单独处理图层 | PNG 序列（透明字幕 / 含背景） | 独立文件夹中的连续编号图片，无音频。导入剪辑软件时指定相同帧率 |

帧率可以跟随原视频、选原视频 2×、60 / 120 fps 或自定义。选 2× 时，背景沿用原视频帧，字幕按目标帧率绘制。**只有完整 MP4 导出完成后才会询问是否进入下一步**。片段、透明 MOV 和 PNG 序列留在导出目录。

### 同一画面生成原唱和伴奏版

**第 6 步「Hi-Res 混流」** 直接复制已有视频流，省去重复渲染字幕的时间。默认「分别导出」会为每份音频生成一个带 FLAC 音轨的 MKV。可以只放原唱或只放伴奏，也可以添加多份伴奏。

本例把完整 MP4 命名为 `on_vocal.mp4`，放入「字幕视频」，再把原唱和伴奏拖到对应的音频卡。选择固定命名后会得到两个独立文件。

| 音频卡 | 与视频同步的音频 | 成片 |
| --- | --- | --- |
| 原唱音频 | `LEVEL.flac` | `on_vocal.mkv` |
| 伴奏音频 | `ins_aligned.wav` | `off_vocal.mkv` |

想在播放器里切换原唱和伴奏，放入至少两份音频，在「输出」里选择多音轨格式。

| 导出方式 | 本例成片 | 音频与用途 |
| --- | --- | --- |
| 多音轨 MKV | `on_vocal_multi.mkv` | 立体声 FLAC，保留高采样率。两种 MKV 导出都会逐轨校验至少 24 bit、48 kHz 的规格 |
| 多音轨 MP4 | `on_vocal_multi.mp4` | 适合本地播放。AAC-LC 立体声，48 kHz，每轨目标 320 kbps。属于有损音频，不支持 Hi-Res |

在「音轨设置」里可以改名、调整顺序和选择默认音轨。部分播放器会按自己的偏好选轨。工作台会记住导出方式和默认音轨偏好。两种多音轨格式共用「命名设置」里的多音轨模板，按画面时长补静音或裁尾，导出前请先对齐各份音频。MP4 只复制主画面，已压入画面的歌词会保留，独立字幕轨和附件会略过。

如果视频有额外的片头或片尾，在「视频内前黑时长」和「视频内后黑时长」填入相应秒数。多份伴奏可在「命名设置」里用 `{audio_name}` 区分。混流无法补回有损音源已丢失的细节，建议保留原始音频。

### 投稿到 B 站

打开 **全局设置 → 界面 → 工作流模块 → 显示 B 站投稿模块**，顶部会出现第 7 步。第 6 步「分别导出」完成后，点击「去 B 站投稿」会按顺序添加分 P，并自动开启「Hi-Res 无损音质」。上例中 P1 是原唱，P2 是伴奏。

多音轨 MKV 和 MP4 导出完成后只提供「打开输出目录」。如需投稿，仍可在第 7 步手动添加本地视频。

**已登录时，加入分 P 的文件会按顺序自动上传。** 请先确认账号和文件。上传期间可以填写标题、分区、标签和简介，分别调整首页推荐（4∶3）与个人空间（16∶9）的封面。检查无误后再点「投稿」。

| 一步生成两份 MKV | 原唱和伴奏组成一个多 P 稿件 |
| --- | --- |
| [![混流页同时放入字幕视频、原唱 FLAC 和对齐后的伴奏 WAV，日志显示处理完成](assets/shot-hires.png)](assets/shot-hires.png) | [![未登录的 B 站投稿页，两个分 P、封面裁剪、标题、标签和简介均为示例](assets/shot-publish.png)](assets/shot-publish.png) |

## 常见问题

<details>
<summary>人声对上了开头，为什么到结尾又错了？</summary>

先对照 MV、原唱和伴奏的总时长。若开头和结尾始终差同样的时间，在「波形对齐」里微调偏移量即可。如果越唱偏差越大，或从某一段突然错开，检查是否混用了剪辑版、专辑版或不同速度的音源。先统一版本，再调整歌词时间。

</details>

<details>
<summary>第 5 步已有工程，再从打轴页送入歌词会覆盖什么？</summary>

遇到另一个主字幕源时，按希望保留的内容选择。

- **直接导入**会替换主字幕和它的分轴，保留当前样式。
- **新建字幕轨道**会把新歌词作为副字幕源加入，保留原有主字幕和媒体。
- **新建视频渲染项目**会先询问是否保存当前工程，再开始新项目。

打轴历史数据可在 **全局设置 → 工具 → 数据迁移** 导入。旧版 SUG 主配置会覆盖当前打轴配置，读音词典和演唱者预设会合并，建议先备份。

</details>

<details>
<summary>预览黑屏、导出异常或硬件编码器不可用，先查哪里？</summary>

- **字幕画面**由 Skia 绘制。Windows / Linux 使用 Vulkan，macOS 使用 Metal。到「导出」页分别关闭「使用 GPU 渲染字幕预览」或「使用 GPU 渲染字幕导出」，即可用 CPU 上的 Skia Raster 测试对应环节。遇到元素省略提示，请按提示检查具体效果。
- **视频编码**由 FFmpeg 完成。NVENC、QSV、AMF、骁龙 Media Foundation 和 Apple VideoToolbox 是否可用取决于平台、硬件、驱动和 FFmpeg。编码失败时先用「CPU 软编」导出相同片段，再比对日志。

</details>

<details>
<summary>如何更新、找日志或反馈问题？</summary>

- **全局设置 → 网络与更新** 可以设置代理和更新源。Windows / Linux 优先使用可用的差分包，失败时回退到完整包。macOS 使用 Sparkle。旧版更新失败时可直接下载[最新完整包](#下载与安装)。
- **全局设置 → 关于** 可以打开日志目录，或在「诊断信息」中生成诊断包。提交前请检查文件名、本机路径和账号信息，勿附带 Cookie 或登录凭据。

</details>

欢迎到 [工作台 Issues](https://github.com/karaoke-studio/karaoke-studio/issues) 或 [打轴模块 Issues](https://github.com/karaoke-studio/StrangeUtaGame/issues) 反馈。请附上应用版本、操作系统、复现步骤和预期结果。画面问题也请注明显卡与驱动版本。**Lin-K / SUG 反馈交流群 QQ 1108437280**。

## English

Lin-K Lyrics is a desktop editor for karaoke videos. Time lyrics against a waveform, give each singer a color, and render one video for both vocal and instrumental versions. You can also turn a single audio file into a music visualizer without adding lyrics.

**Install** · Pick a [full release package](#下载与安装) for Windows x64, Windows ARM64, Apple Silicon or Linux x86_64. Extract the entire archive and open **Lin-K Lyrics**. On Linux, use the `.tar.xz` package and run `"./Lin-K Lyrics"` from the extracted directory. The release includes the timing editor and Skia renderer.

1. Use the gear icon, then **全局设置 → 界面 → 界面语言** to select **English**. Under **Settings → Tools → FFmpeg tools → Set up / Check**, install or locate FFmpeg. Linux users should install it with their package manager first.
2. **Download / Media** · Start with a local video or a YouTube or Bilibili link. Align the video to your recording, then check the first and last verses. Vocal separation is optional and requires its own runtime and models.
3. **Lyrics / Timing** · Find lyrics or open an existing `.sug` project. Use separate tracks for the original, translation and romanization. Check syllable timing and singer assignments, save the project, then choose **Next step** on the timing editor’s export page.
4. **Subtitles** · Load a timed `.sug`, Nicokara `.lrc` or `.kra` file, or reopen a `.yurika` video project. Video backgrounds use their embedded audio. For separate audio, choose a solid color, image, GIF or image sequence. Under **Background/audio → Audio visualizer**, arrange a player or pick a full-screen animation.
5. **Export / Hi-Res** · Test a chorus with **Export clip…**. Export a full MP4 to continue to step 6, then add one or more synchronized audio files. Each produces a separate MKV by default. For switchable audio, choose **Multi-track MKV** for lossless FLAC or **Multi-track MP4** for AAC playback. For compositing, choose transparent MOV or a PNG sequence in step 5.

Step 7 is optional. Enable **Show the Bilibili upload module** under **Settings → Interface → Workflow modules**. When signed in, adding a video starts its upload. Review the form before submitting.

[Windows screenshots](#图解工作流) use the LEVEL project. Download and search data are local examples. The upload page shows a signed-out draft. For help, [open an issue](https://github.com/karaoke-studio/karaoke-studio/issues) with your app version, OS and steps to reproduce the problem. Diagnostic bundles are under **Settings → About**.

## 日本語

Lin-K Lyrics は、波形を見ながら歌詞にタイミングを付け、歌い手ごとに色分けできるカラオケ動画制作ツールです。歌詞がなくても、音源とジャケット画像だけでビジュアライザー動画を作れます。

1. [ダウンロード一覧](#下载与安装)からお使いの環境に合うファイルを選び、すべて展開して **Lin-K Lyrics** を起動します。右上の歯車から **全局设置 → 界面 → 界面语言** を開き、日本語を選びます。
2. **全体設定 → ツール → FFmpeg ツール → 導入・確認** で FFmpeg を設定します。Linux では先にパッケージマネージャーでインストールしてください。
3. **歌詞検索 → タイミング** で原文と訳文を別々のトラックに分け、ルビや歌い手を確認します。`.sug` で保存し、書き出し画面から次のステップへ進みます。
4. **字幕作成** で背景や歌詞の配置を調整し、動画プロジェクトを `.yurika` で保存します。映像に合わせるときは動画内の音声を使います。別の音源を使うときは、単色や画像を背景にします。
5. **区間を書き出す…** でサビを確認してから曲全体を MP4 に書き出します。**Hi-Res** で歌入りとカラオケの音源を指定すると、既定では 2 本の MKV ができます。音声を切り替えるには、ロスレス FLAC の **複数音声の MKV** または再生用 AAC の **複数音声の MP4** を選びます。

[LEVEL の操作画面](#图解工作流) · [不具合の報告](https://github.com/karaoke-studio/karaoke-studio/issues)

## 开发与贡献

工作台使用 Python 和 PyQt6，歌词打轴由 SUG 子模块提供，字幕预览和导出使用 C++ Skia 渲染器。开发者可以从 [应用入口](krok_helper/cli.py)、[工作流定义](krok_helper/workflow_bar.py) 和 [原生渲染器](native/subtitle_renderer/README.md) 读起。

<details>
<summary>从源码运行 · Windows x64 / PowerShell</summary>

以下示例使用与打包流程一致的 Python 3.12。另需 Git、Visual Studio 2022 或 Build Tools 的「使用 C++ 的桌面开发」组件（含 MSVC x64 和 Windows SDK），以及上文的 FFmpeg 工具。

```powershell
git clone --recurse-submodules https://github.com/karaoke-studio/karaoke-studio.git
Set-Location karaoke-studio
python -m venv .venv
$py = ".\.venv\Scripts\python.exe"
& $py -m pip install -r krok_helper/lyrics_timing/requirements.txt -r requirements-dev.txt
& $py -m pip install -r krok_helper/lyrics_timing/requirements-winrt.txt
```

已有仓库可运行 `git submodule update --init --recursive` 补齐 SUG。根目录的 `requirements-dev.txt` 也包含工作台运行依赖。最后一条安装 Windows 日语注音所用的 WinRT 组件。

在同一 PowerShell 窗口中，用系统 Python 准备原生工具和 Qt SDK，用虚拟环境启动应用。首次构建会下载 Skia 及其依赖，默认缓存目录为 `~/.cache/krok-helper/skia-deps`，Windows 上该路径须为 ASCII。

```powershell
python -m pip install --user cmake ninja
powershell -NoProfile -ExecutionPolicy Bypass -File scripts\ensure_qt_sdk.ps1 -QtVersion 6.11.0 -InstallQtIfMissing
$qt = "$env:LOCALAPPDATA\krok-helper\qt\6.11.0\msvc2022_64"
python scripts\build_skia_renderer.py --platform windows --arch x64 --gpu-api vulkan --qt-root $qt
& $py -m krok_helper
```

PyQt6、Qt 运行时与原生 SDK 必须保持相同版本。构建时传入 `--qt-root` 才会生成字幕渲染程序和 Qt Quick 预览模块。Linux 使用 Vulkan，macOS 使用 Metal。各平台完整打包流程见 [Windows](scripts/build_windows.bat)、[macOS](scripts/build_macos.command) 和 [Linux](scripts/build_linux.sh) 脚本。

</details>

- 修改打轴功能请先向 [StrangeUtaGame](https://github.com/karaoke-studio/StrangeUtaGame) 提交变更，合并后再更新本仓库的子模块指针。
- 工作台界面文案以简体中文为源文，同步维护[英文与日文译文](krok_helper/assets/i18n/)。提交前运行相关测试，例如 `python -m pytest tests/test_workbench_language.py -q`。
- [开发约定与测试](AGENTS.md) · [命令行、数据路径和环境变量](docs/README_DEV.md) · [自动更新](docs/auto_update.md) · [发版流程](docs/release-process.md)

## 致谢与许可

Lin-K Lyrics 曾用名 Karaoke Studio，由 karaoke-helper 和 StrangeUtaGame 合并而来。感谢 [项目作者与维护者](AUTHORS.md) 和每一位贡献者。打轴流程参考了 すわ 的 RhythmicaLyrics，字幕排版参考了 NicoKaraMaker3。

感谢 FFmpeg、yt-dlp、aria2、Skia、PyQt6、PyQt-Fluent-Widgets、PyMSS、MSST-WebUI、BASS 和各歌词来源。第三方组件及其许可见 [NOTICE](NOTICE)。打轴模块使用的 **BASS** 对非商业用途免费，商业使用需另向 un4seen 取得授权。

Released under the [GNU General Public License v3.0 or later](LICENSE). Third-party terms are listed in [NOTICE](NOTICE). Commercial use of BASS requires a separate license from un4seen.

```
Copyright (C) 2026 karaoke-studio and contributors

This program is free software: you can redistribute it and/or modify
it under the terms of the GNU General Public License as published by
the Free Software Foundation, either version 3 of the License, or
(at your option) any later version.

This program is distributed in the hope that it will be useful, but
WITHOUT ANY WARRANTY; without even the implied warranty of
MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the GNU
General Public License for more details.
```

<div align="center">

<a href="https://github.com/karaoke-studio/karaoke-studio"><img src="assets/click-star.gif" height="38" alt="喜欢这个项目？在 GitHub 上点亮 Star" /></a>

<sub>「创作，本该连在一起。」 · Creation belongs together.</sub>

</div>
