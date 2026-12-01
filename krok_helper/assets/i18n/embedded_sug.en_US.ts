<?xml version="1.0" encoding="utf-8"?>
<!DOCTYPE TS>
<TS version="2.1" language="en_US" sourcelanguage="zh_CN">
  <context>
    <name>AboutSubInterface</name>
    <message>
      <source>可执行文件 (ffmpeg.exe ffmpeg);;所有文件 (*.*)</source>
      <translation>Executables (ffmpeg.exe ffmpeg);;All files (*.*)</translation>
    </message>
    <message>
      <source>安装完成，可关闭此窗口。</source>
      <translation>Installation complete. You can close this window.</translation>
    </message>
    <message>
      <source>所有文件 (*)</source>
      <translation>All files (*)</translation>
    </message>
    <message>
      <source>自动 / Auto</source>
      <translation>Auto</translation>
    </message>
  </context>
  <context>
    <name>AiTimingDialog</name>
    <message>
      <source>&lt;a href="{url}"&gt;默认模型 {model}&lt;/a&gt;（CC-BY-NC-SA-4.0，仅限非商业使用，仅随默认微调模型）</source>
      <translation>&lt;a href="{url}"&gt;Default model: {model}&lt;/a&gt; (CC-BY-NC-SA-4.0, noncommercial use only; applies to the default fine-tuned model)</translation>
    </message>
    <message>
      <source>Meta MMS 多语言基础对齐模型（约 4.7 亿参数，torchaudio 内置分发）：语言覆盖广、无需手动下载大文件，但对日文卡拉 OK 场景的精度通常不如微调模型；作为兼容备选。</source>
      <translation>Meta MMS multilingual aligner (about 470M parameters, distributed through torchaudio). It supports many languages without a separate manual download. This alternative is generally less accurate for Japanese karaoke than the fine-tuned model.</translation>
    </message>
    <message>
      <source>NextFire 日语卡拉 OK 微调模型（约 3 亿参数，MMS 架构）：针对日文歌词的罗马字对齐专门微调，日文歌曲首选；首次使用需下载约 1.2GB 权重。中英韩文歌曲也可使用，走拼音/读音/谚文转写。</source>
      <translation>NextFire’s Japanese karaoke model (about 300M parameters, MMS architecture) is fine-tuned for aligning romanized Japanese lyrics. Recommended for Japanese songs. The first download is about 1.2 GB. Chinese, English and Korean songs can also use it via transcription.</translation>
    </message>
    <message>
      <source>{detail} 等 {pending_units} 处</source>
      <translation>{detail} ({pending_units} total)</translation>
    </message>
    <message>
      <source>{detail}预计占用取决于模型仓库大小{free}，是否继续？</source>
      <translation>{detail}Disk space depends on the model repository{free}. Continue?</translation>
    </message>
    <message>
      <source>{pending_units} 个节奏点缺少读音</source>
      <translation>{pending_units} checkpoints have no reading</translation>
    </message>
    <message>
      <source>下载自定义对齐模型（体积取决于仓库，可能超过 1GB；请自行确认该模型的许可证与使用条款）。</source>
      <translation>Download a custom alignment model. It may exceed 1 GB depending on the repository. Check the model’s license and terms of use.</translation>
    </message>
    <message>
      <source>仓库 ID / 本地目录:</source>
      <translation>Repository ID or local folder:</translation>
    </message>
    <message>
      <source>例如 your-name/your-wav2vec2-ctc-model，或模型文件夹路径</source>
      <translation>For example, your-name/your-wav2vec2-ctc-model or a model folder path</translation>
    </message>
    <message>
      <source>发现 {n} 个可选的本地模型。</source>
      <translation>Found {n} local model(s).</translation>
    </message>
    <message>
      <source>对齐思路参考开源项目 FA-Kara 与 yohane（本项目不内嵌其代码）</source>
      <translation>Alignment draws on ideas from the open-source FA-Kara and yohane projects. Their code is not bundled.</translation>
    </message>
    <message>
      <source>对齐范围:</source>
      <translation>Alignment range:</translation>
    </message>
    <message>
      <source>已扫描模型目录</source>
      <translation>Model folder scanned</translation>
    </message>
    <message>
      <source>应用结果失败：{error}</source>
      <translation>Could not apply the results: {error}</translation>
    </message>
    <message>
      <source>当前歌词没有行时间戳，无法按行分窗；导入带时间的歌词后可用</source>
      <translation>Line-based alignment requires timestamps. Import timed lyrics to use it.</translation>
    </message>
    <message>
      <source>当前选择的是本地模型目录，无需下载。</source>
      <translation>You selected a local model folder. No download is needed.</translation>
    </message>
    <message>
      <source>按歌词行分窗（前奏/间奏更稳）</source>
      <translation>By lyric line (better for intros and breaks)</translation>
    </message>
    <message>
      <source>整曲（默认）</source>
      <translation>Full song (default)</translation>
    </message>
    <message>
      <source>未选择自定义模型：请填写仓库 ID 或从本地模型列表选择</source>
      <translation>Enter a repository ID or select a local model.</translation>
    </message>
    <message>
      <source>本地模型</source>
      <translation>Local models</translation>
    </message>
    <message>
      <source>本地模型不可用</source>
      <translation>Local model unavailable</translation>
    </message>
    <message>
      <source>本地模型：{path}</source>
      <translation>Local model: {path}</translation>
    </message>
    <message>
      <source>模型已下载，但无法使用</source>
      <translation>Model downloaded but unavailable</translation>
    </message>
    <message>
      <source>模型目录中已放入:</source>
      <translation>In the model folder:</translation>
    </message>
    <message>
      <source>正在检查执行条件</source>
      <translation>Checking requirements</translation>
    </message>
    <message>
      <source>浏览…</source>
      <translation>Browse…</translation>
    </message>
    <message>
      <source>状态检查尚未完成，请稍后再试。</source>
      <translation>Still checking requirements. Try again shortly.</translation>
    </message>
    <message>
      <source>自定义模型仅支持 Wav2Vec2 家族（Wav2Vec2ForCTC 架构 + 拉丁字母/罗马字词表）；Whisper、NeMo 等其它架构，或假名/汉字词表无法用于本对齐流程。可直接把模型文件夹放进下方「模型目录」，再从上拉列表选择。</source>
      <translation>Custom models must use Wav2Vec2ForCTC with a Latin or romanized vocabulary. Whisper, NeMo and kana or kanji vocabularies are incompatible with this aligner. Put a model folder in the model directory below, then select it from the list.</translation>
    </message>
    <message>
      <source>自定义模型未选择：请填写仓库 ID 或从本地模型列表选择</source>
      <translation>No custom model selected. Enter a repository ID or select a local model.</translation>
    </message>
    <message>
      <source>自定义模型（HF 仓库 / 本地目录）</source>
      <translation>Custom model (HF repository or local folder)</translation>
    </message>
    <message>
      <source>自定义模型：填写 Hugging Face 仓库 ID，或把已经下载好的模型文件夹直接放进「模型目录」后从列表选择。仅支持 Wav2Vec2 家族（Wav2Vec2ForCTC + 拉丁字母/罗马字词表）；Whisper、NeMo 等其它架构或假名/汉字词表无法使用。</source>
      <translation>Enter a Hugging Face repository ID, or put a downloaded model in the model directory and select it from the list. Use Wav2Vec2ForCTC with a Latin or romanized vocabulary. Whisper, NeMo and kana or kanji vocabularies are incompatible.</translation>
    </message>
    <message>
      <source>选择模型目录（含 config.json 的文件夹）</source>
      <translation>Select the model folder containing config.json</translation>
    </message>
    <message>
      <source>（从模型目录选择…）</source>
      <translation>(Select from model folder…)</translation>
    </message>
    <message>
      <source>（模型目录里还没有模型）</source>
      <translation>(No models in this folder)</translation>
    </message>
    <message>
      <source>（网络目录：点「刷新」扫描）</source>
      <translation>(Network folder: click Refresh to scan)</translation>
    </message>
    <message>
      <source>，时长 {minutes}:{seconds:02d}</source>
      <translation>, duration {minutes}:{seconds:02d}</translation>
    </message>
  </context>
  <context>
    <name>AutoGenerateInterludeGuideDialog</name>
    <message>
      <source>未找到符合条件的间奏间隙</source>
      <translation>No interludes meet the criteria</translation>
    </message>
    <message>
      <source>项目中没有歌词行</source>
      <translation>This project has no lyric lines</translation>
    </message>
  </context>
  <context>
    <name>AutoGuideCandidateWidget</name>
    <message>
      <source>BPM 必须为 10～600</source>
      <translation>BPM must be between 10 and 600</translation>
    </message>
    <message>
      <source>与前面的歌词重叠 {n}ms，仍可插入</source>
      <translation>Overlaps the preceding lyrics by {n} ms. Insertion is still possible.</translation>
    </message>
    <message>
      <source>反向尾标记：{time}</source>
      <translation>Reverse end marker: {time}</translation>
    </message>
    <message>
      <source>导唱时间早于 0 秒，将跳过此处；请减少数量或提高 BPM</source>
      <translation>This guide starts before zero and will be skipped. Use fewer symbols or increase the BPM.</translation>
    </message>
    <message>
      <source>按 BPM</source>
      <translation>Use BPM</translation>
    </message>
    <message>
      <source>按 BPM 与补足间隔不能同时使用</source>
      <translation>Choose either BPM or gap filling.</translation>
    </message>
    <message>
      <source>每拍 {beat:.3f}ms，{n} 拍共 {total:.3f}ms；时间戳：{times}</source>
      <translation>{beat:.3f} ms per beat, {n} beats over {total:.3f} ms. Timestamps: {times}</translation>
    </message>
  </context>
  <context>
    <name>AutoGuideDialog</name>
    <message>
      <source>将首个选中项设置应用到所选项</source>
      <translation>Apply first selection’s settings</translation>
    </message>
    <message>
      <source>按列表顺序，将第一项勾选候选的设置应用到全部勾选候选；未勾选项不变</source>
      <translation>Apply the first checked candidate’s settings to all checked candidates in list order.</translation>
    </message>
    <message>
      <source>按此 BPM 设置所选候选（每个导唱符一拍）</source>
      <translation>Apply this BPM to the selection (one beat per guide symbol)</translation>
    </message>
    <message>
      <source>没有选中可执行项；{n} 处候选导唱早于 0 秒，已跳过。请检查勾选状态、数量和 BPM。</source>
      <translation>No eligible selection. Skipped {n} guides starting before zero. Check the selection, symbol count and BPM.</translation>
    </message>
  </context>
  <context>
    <name>AxisGroupDialog</name>
    <message>
      <source>轴{n}</source>
      <translation>Track {n}</translation>
    </message>
  </context>
  <context>
    <name>BackendMessages</name>
    <message>
      <source> 等 {pending_units} 处</source>
      <translation> and {pending_units} more</translation>
    </message>
    <message>
      <source> 等{total}行</source>
      <translation> and {total} lines in total</translation>
    </message>
    <message>
      <source>...还有 {remaining} 个</source>
      <translation>…{remaining} more</translation>
    </message>
    <message>
      <source>...还有 {remaining} 个不匹配</source>
      <translation>…{remaining} more mismatches</translation>
    </message>
    <message>
      <source>AI 打轴人声缓存</source>
      <translation>Cached vocals for AI timing</translation>
    </message>
    <message>
      <source>AI 打轴完成</source>
      <translation>AI timing complete</translation>
    </message>
    <message>
      <source>AI 打轴执行失败：{error}</source>
      <translation>AI timing failed: {error}</translation>
    </message>
    <message>
      <source>AMLL TTML 逐词歌词（交换格式，Beta）</source>
      <translation>AMLL TTML word-timed lyrics (interchange format, beta)</translation>
    </message>
    <message>
      <source>AMLL 元数据 {key_name}</source>
      <translation>AMLL metadata: {key_name}</translation>
    </message>
    <message>
      <source>ASS 字幕文件 (*.ass)</source>
      <translation>ASS subtitles (*.ass)</translation>
    </message>
    <message>
      <source>ASS 字幕格式（Advanced SubStation Alpha）</source>
      <translation>Advanced SubStation Alpha subtitles</translation>
    </message>
    <message>
      <source>Apple Music 头部元数据（songwriters / 翻译 / 音译 sidecar 等）</source>
      <translation>Apple Music header metadata (songwriters, translation and transliteration sidecars, etc.)</translation>
    </message>
    <message>
      <source>Apple Music 头部翻译 / 音译 sidecar</source>
      <translation>Apple Music translation and transliteration sidecars in the header</translation>
    </message>
    <message>
      <source>BASS 初始化失败 (error {err})</source>
      <translation>BASS initialization failed (error {err})</translation>
    </message>
    <message>
      <source>BASS 播放失败 (error {err})</source>
      <translation>BASS playback failed (error {err})</translation>
    </message>
    <message>
      <source>BASS 无法打开播放流: {playback_path}</source>
      <translation>BASS could not open the playback stream: {playback_path}</translation>
    </message>
    <message>
      <source>BASS 无法打开文件 (error {err}): {playback_path}</source>
      <translation>BASS could not open the file (error {err}): {playback_path}</translation>
    </message>
    <message>
      <source>BASS 无法打开文件，且转换失败: {exc}</source>
      <translation>BASS could not open the file, and conversion failed: {exc}</translation>
    </message>
    <message>
      <source>BASS 读取音频元数据失败，且 soundfile 解码失败: {exc}</source>
      <translation>BASS could not read the audio metadata, and soundfile decoding failed: {exc}</translation>
    </message>
    <message>
      <source>BASS_ChannelGetInfo 失败: {path}</source>
      <translation>BASS_ChannelGetInfo failed: {path}</translation>
    </message>
    <message>
      <source>BASS_ChannelGetLength 失败: {path}</source>
      <translation>BASS_ChannelGetLength failed: {path}</translation>
    </message>
    <message>
      <source>BASS_FX_TempoCreate 失败 (error {err})</source>
      <translation>BASS_FX_TempoCreate failed (error {err})</translation>
    </message>
    <message>
      <source>CUDA 版运行环境安装期间（含下载缓存）约需{cuda_runtime_disk_gb}GB 磁盘，当前剩余 {free_gb:.1f}GB（完成后实际占用约 5GB）。请清理磁盘后重试</source>
      <translation>Installing the CUDA runtime takes about {cuda_runtime_disk_gb} GB including the download cache. Only {free_gb:.1f} GB is free. Free up space and try again. The installed runtime uses about 5 GB.</translation>
    </message>
    <message>
      <source>CUDA 版运行环境安装期间（含底座与 torch wheel 下载缓存）峰值约 {runtime_release_cuda_peak_gb}GB，当前剩余 {free_gb:.1f}GB（完成后实际占用约 6GB，缓存会自动清理）。请清理磁盘后重试</source>
      <translation>Installing the CUDA runtime needs about {runtime_release_cuda_peak_gb} GB at peak, including downloads for the base runtime and torch wheels. Only {free_gb:.1f} GB is free. Free up space and try again. After the cache is cleared automatically, the installation uses about 6 GB.</translation>
    </message>
    <message>
      <source>FFmpeg 提取失败:
{detail}</source>
      <translation>FFmpeg extraction failed:
{detail}</translation>
    </message>
    <message>
      <source>FFmpeg 提取超时（超过 10 分钟）</source>
      <translation>FFmpeg extraction timed out after 10 minutes</translation>
    </message>
    <message>
      <source>FFmpeg 未生成输出文件，请确认视频文件包含音频流。</source>
      <translation>FFmpeg produced no output. Check that the video contains an audio stream.</translation>
    </message>
    <message>
      <source>GitHub Proxy（gh-proxy 多节点）</source>
      <translation>GitHub Proxy (gh-proxy mirrors)</translation>
    </message>
    <message>
      <source>GitHub Release（官方）</source>
      <translation>GitHub Releases (official)</translation>
    </message>
    <message>
      <source>GitHub 访问频率超限：代理出口 IP 的未认证 API 配额（60 次/小时）已用尽。这通常是机场共享节点导致，请稍后重试或更换代理节点后再试。</source>
      <translation>GitHub’s API limit of 60 unauthenticated requests per hour has been reached for your proxy IP. This can happen on shared proxies. Try again later or switch proxies.</translation>
    </message>
    <message>
      <source>JSON 解析失败: {error}</source>
      <translation>Could not parse JSON: {error}</translation>
    </message>
    <message>
      <source>JSON 解析错误: {error}</source>
      <translation>JSON parse error: {error}</translation>
    </message>
    <message>
      <source>KRA 卡拉 OK 文件 (*.kra)</source>
      <translation>KRA karaoke files (*.kra)</translation>
    </message>
    <message>
      <source>Kirakara 注音文件 (*.krl)</source>
      <translation>Kirakara ruby files (*.krl)</translation>
    </message>
    <message>
      <source>Kirakara 注音格式（可选罗马音及演唱者标签）</source>
      <translation>Kirakara ruby format (optional romanization and singer tags)</translation>
    </message>
    <message>
      <source>LLM 请求超过总时限 {timeout} 秒</source>
      <translation>The LLM request exceeded the {timeout}-second time limit</translation>
    </message>
    <message>
      <source>LLM 返回完成：约 {estimated_tokens:.0f} tokens，平均 {rate:.1f} tokens/s</source>
      <translation>LLM response complete: about {estimated_tokens:.0f} tokens at {rate:.1f} tokens/s on average</translation>
    </message>
    <message>
      <source>LRC 歌词文件 (*.lrc)</source>
      <translation>LRC lyrics (*.lrc)</translation>
    </message>
    <message>
      <source>LRC 逐字格式，每个字符一个时间标签</source>
      <translation>Character-timed LRC, one timestamp per character</translation>
    </message>
    <message>
      <source>LRC 逐行格式，每行一个时间标签</source>
      <translation>Line-timed LRC, one timestamp per line</translation>
    </message>
    <message>
      <source>MMS_FA 模型加载失败：{error}</source>
      <translation>Could not load the MMS_FA model: {error}</translation>
    </message>
    <message>
      <source>MMS_FA 模型就绪</source>
      <translation>MMS_FA model ready</translation>
    </message>
    <message>
      <source>Nicokara LRC 文件 (*.lrc)</source>
      <translation>Nicokara LRC files (*.lrc)</translation>
    </message>
    <message>
      <source>Nicokara 逐字 LRC 格式（ニコカラメーカー用）</source>
      <translation>Character-timed LRC for NicoKaraMaker</translation>
    </message>
    <message>
      <source>Nicokara 逐字 LRC 格式（含 @Ruby 注音标签）</source>
      <translation>Character-timed Nicokara LRC with @Ruby tags</translation>
    </message>
    <message>
      <source>PyTorch {torch_version} 没有可配对的 torchaudio（官方最高 {fallback_version}），改为对齐安装 torch/torchaudio {fallback_version}（会替换工作台的共享 torch）…</source>
      <translation>No matching torchaudio release exists for PyTorch {torch_version} (latest supported: {fallback_version}). Installing torch and torchaudio {fallback_version}, replacing the shared workbench torch installation…</translation>
    </message>
    <message>
      <source>PyTorch {torch_version} 没有同版本 torchaudio，改用最新版 torchaudio {fallback_version}（保留现有 torch，不重下大文件）…</source>
      <translation>No matching torchaudio release exists for PyTorch {torch_version}. Installing torchaudio {fallback_version} and keeping the existing torch installation to avoid another large download…</translation>
    </message>
    <message>
      <source>PyTorch 安装失败（pip 返回码 {returncode}）</source>
      <translation>PyTorch installation failed (pip exit code {returncode})</translation>
    </message>
    <message>
      <source>Python 路径不存在：{exe}</source>
      <translation>Python executable not found: {exe}</translation>
    </message>
    <message>
      <source>RL 编辑模式文本 (*.txt)</source>
      <translation>RL edit mode text (*.txt)</translation>
    </message>
    <message>
      <source>RL 编辑模式格式（可复制进 RhythmicaLyrics）</source>
      <translation>RL edit mode format (paste into RhythmicaLyrics)</translation>
    </message>
    <message>
      <source>Ruby 分段不能为空</source>
      <translation>Ruby segments cannot be empty</translation>
    </message>
    <message>
      <source>Ruby.parts 元素必须是 RubyPart</source>
      <translation>Each Ruby.parts entry must be a RubyPart</translation>
    </message>
    <message>
      <source>SRT 字幕文件 (*.srt)</source>
      <translation>SRT subtitles (*.srt)</translation>
    </message>
    <message>
      <source>TTML XML 解析失败: {exc}</source>
      <translation>Could not parse TTML XML: {exc}</translation>
    </message>
    <message>
      <source>TTML 不允许 DOCTYPE / ENTITY 声明</source>
      <translation>DOCTYPE and ENTITY declarations are not allowed in TTML</translation>
    </message>
    <message>
      <source>TTML 外部资源（图片 / 音频 / 字体）</source>
      <translation>External TTML resources (images, audio and fonts)</translation>
    </message>
    <message>
      <source>TTML 嵌套层级过深，无法安全解析</source>
      <translation>The TTML nesting is too deep to parse safely</translation>
    </message>
    <message>
      <source>TTML 布局 / 区域（layout / region）</source>
      <translation>TTML layout and regions (layout / region)</translation>
    </message>
    <message>
      <source>TTML 样式表（styling / style）</source>
      <translation>TTML stylesheets (styling / style)</translation>
    </message>
    <message>
      <source>TTML 歌词文件（Beta） (*.ttml)</source>
      <translation>TTML lyrics (beta) (*.ttml)</translation>
    </message>
    <message>
      <source>TXT 文本文件 (*.txt)</source>
      <translation>Text files (*.txt)</translation>
    </message>
    <message>
      <source>WinRT 日语注音需要 Windows 的日语功能（含日语 IME）。当前系统未安装。

方式一（命令行，需管理员）：以管理员身份运行 PowerShell，执行
    Add-WindowsCapability -Online -Name {capability}
需联网，约几十 MB，从 Windows Update 下载（非完整语言包）。

方式二（图形界面）：设置 → 时间和语言 → 语言和区域 → 添加语言 →
搜索「日本語」→ 安装（勾选「基本键入/Basic typing」即可）。

安装后无需把日语设为显示语言，也无需加入语言列表，重启应用即可生效。</source>
      <translation>WinRT Japanese readings require the Japanese language features in Windows, including the IME. These features are missing.

In an administrator PowerShell window, run:
    Add-WindowsCapability -Online -Name {capability}
This downloads a few dozen MB from Windows Update.

Or go to Settings → Time &amp; language → Language &amp; region → Add a language. Search for Japanese and install Basic typing.

Restart the app afterward. You can keep your current display language and language list.</translation>
    </message>
    <message>
      <source>config.json 无法解析（不是有效的模型目录）</source>
      <translation>Cannot parse config.json. This is not a valid model directory.</translation>
    </message>
    <message>
      <source>config.json 既没有 architectures 也没有 model_type，无法确认是 Wav2Vec2 家族的 CTC 模型。</source>
      <translation>config.json contains neither architectures nor model_type. Cannot verify that this is a Wav2Vec2 CTC model.</translation>
    </message>
    <message>
      <source>macOS 打包版暂不支持自动安装运行环境；源码运行的 macOS 可直接使用（安装/修复走 venv 路径）</source>
      <translation>The packaged macOS app does not yet support automatic runtime installation. When running from source on macOS, installation and repair use a virtual environment.</translation>
    </message>
    <message>
      <source>reorder_singers: ID 列表存在重复</source>
      <translation>reorder_singers: duplicate IDs</translation>
    </message>
    <message>
      <source>reorder_singers: ID 集合不一致 (missing={missing}, extra={extra})</source>
      <translation>reorder_singers: IDs do not match (missing={missing}, extra={extra})</translation>
    </message>
    <message>
      <source>reorder_singers: 数量不匹配（期望 {expected}, 实际 {actual}）</source>
      <translation>reorder_singers: count mismatch (expected {expected}, got {actual})</translation>
    </message>
    <message>
      <source>singer_id 不能为空</source>
      <translation>singer_id cannot be empty</translation>
    </message>
    <message>
      <source>token {index} 出现负时间戳</source>
      <translation>Token {index} has a negative timestamp</translation>
    </message>
    <message>
      <source>token {index} 的区间起点晚于终点</source>
      <translation>Token {index} starts after it ends</translation>
    </message>
    <message>
      <source>token {index} 的对齐区间重复</source>
      <translation>Token {index} has more than one aligned interval</translation>
    </message>
    <message>
      <source>token {index} 的起始时间早于前一 token，时间轴不单调</source>
      <translation>Token {index} starts before the previous token</translation>
    </message>
    <message>
      <source>token 分区不连续：窗口 {w} token_lo={token_lo}，期望 {expected_lo}</source>
      <translation>Noncontiguous token ranges: window {w} has token_lo={token_lo}, expected {expected_lo}</translation>
    </message>
    <message>
      <source>token 分区未覆盖全部 token：结束于 {expected_lo}，期望 {n}</source>
      <translation>The token ranges end at {expected_lo}, expected {n}</translation>
    </message>
    <message>
      <source>token 索引 {index} 超出范围</source>
      <translation>Token index {index} is out of range</translation>
    </message>
    <message>
      <source>token_hi {token_hi} 越界（共 {n}）</source>
      <translation>token_hi {token_hi} is out of range ({n} tokens)</translation>
    </message>
    <message>
      <source>txt2ass 文件 (*.txt)</source>
      <translation>txt2ass files (*.txt)</translation>
    </message>
    <message>
      <source>worker 期望首条消息为 align</source>
      <translation>The worker expected an align command as its first message</translation>
    </message>
    <message>
      <source>worker 未收到任务指令</source>
      <translation>The worker received no task command</translation>
    </message>
    <message>
      <source>{cand_url}: 下载校验失败</source>
      <translation>{cand_url}: download verification failed</translation>
    </message>
    <message>
      <source>{label} 拆分=[{parts}]</source>
      <translation>{label} segments=[{parts}]</translation>
    </message>
    <message>
      <source>{label}{done_mb}MB/{size_mb}MB（{rate:.1f}MB/s，预计剩余 {m}:{s:02d}）</source>
      <translation>{label}{done_mb}/{size_mb} MB ({rate:.1f} MB/s, {m}:{s:02d} remaining)</translation>
    </message>
    <message>
      <source>{label}下载源失败，切换备用源重试（{number}/{sources}）</source>
      <translation>{label}Download source failed. Trying a mirror ({number}/{sources})</translation>
    </message>
    <message>
      <source>{label}已存在且校验通过，复用</source>
      <translation>{label}Reusing the existing verified file</translation>
    </message>
    <message>
      <source>{name}: https 拉取失败，已降级为 http 拉取</source>
      <translation>{name}: HTTPS failed. Retrying over HTTP</translation>
    </message>
    <message>
      <source>{name}: 证书验证失败，已降级为无验证拉取（请检查系统证书链）</source>
      <translation>{name}: Certificate verification failed. Retrying without verification. Check the system certificate chain.</translation>
    </message>
    <message>
      <source>{name}（{size} 字节）</source>
      <translation>{name} ({size} bytes)</translation>
    </message>
    <message>
      <source>{pending_units} 个节奏点缺少读音，无法对齐{detail}</source>
      <translation>{pending_units} timing points have no reading and cannot be aligned{detail}</translation>
    </message>
    <message>
      <source>{rate:.1f}s/块</source>
      <translation>{rate:.1f} s/chunk</translation>
    </message>
    <message>
      <source>{variant_reason}，下载 CPU 版托管运行环境</source>
      <translation>{variant_reason}. Downloading the managed CPU runtime</translation>
    </message>
    <message>
      <source>下载 {filename} 不完整（{done_bytes}/{total} 字节），已保留断点</source>
      <translation>Download of {filename} is incomplete ({done_bytes}/{total} bytes). Progress was saved for resuming.</translation>
    </message>
    <message>
      <source>下载 {filename} 大小不符（{actual}/{size} 字节）</source>
      <translation>Size mismatch for {filename} ({actual}/{size} bytes)</translation>
    </message>
    <message>
      <source>下载 {filename} 失败：{error}</source>
      <translation>Could not download {filename}: {error}</translation>
    </message>
    <message>
      <source>下载 {filename} 完整性校验失败（与远端 sha256 不符，文件可能损坏或被篡改），请重试下载</source>
      <translation>Integrity check failed for {filename}. The SHA-256 differs from the remote file. The download may be damaged or altered. Try downloading it again.</translation>
    </message>
    <message>
      <source>下载 {filename}({done_mb}MB / {total_mb}MB，{rate:.1f}MB/s，预计剩余 {minutes}:{seconds:02d}）</source>
      <translation>Downloading {filename} ({done_mb}/{total_mb} MB, {rate:.1f} MB/s, {minutes}:{seconds:02d} remaining)</translation>
    </message>
    <message>
      <source>下载 {filename}（{number}/{total}）</source>
      <translation>Downloading {filename} ({number}/{total})</translation>
    </message>
    <message>
      <source>下载/加载分离模型</source>
      <translation>Download/load separation model</translation>
    </message>
    <message>
      <source>下载内容为空</source>
      <translation>The download is empty</translation>
    </message>
    <message>
      <source>下载分离模型 {cur_disp}/{tot_disp}</source>
      <translation>Downloading separation model {cur_disp}/{tot_disp}</translation>
    </message>
    <message>
      <source>下载后文件不存在：{filename}</source>
      <translation>Downloaded file not found: {filename}</translation>
    </message>
    <message>
      <source>下载失败（{source}），已尝试 {sources} 个下载源：</source>
      <translation>Download failed ({source}) after trying {sources} sources:</translation>
    </message>
    <message>
      <source>下载未完成（缺少 manifest）</source>
      <translation>Download incomplete (missing manifest)</translation>
    </message>
    <message>
      <source>不支持的扩展名: {ext}</source>
      <translation>Unsupported extension: {ext}</translation>
    </message>
    <message>
      <source>不支持的文件格式: {ext}</source>
      <translation>Unsupported file format: {ext}</translation>
    </message>
    <message>
      <source>不是 TTML 文件：根元素不是 &lt;tt&gt;</source>
      <translation>Invalid TTML file: the root element is not &lt;tt&gt;</translation>
    </message>
    <message>
      <source>不是模型目录（缺少 config.json）</source>
      <translation>Not a model directory (missing config.json)</translation>
    </message>
    <message>
      <source>不能删除默认演唱者，请先将其他演唱者设为默认</source>
      <translation>Choose another default singer before deleting this singer</translation>
    </message>
    <message>
      <source>中文拼音分析器不可用（{error}），无法为汉字缺口补注音</source>
      <translation>The Chinese pinyin analyzer is unavailable ({error}). Missing readings for Chinese characters cannot be filled in.</translation>
    </message>
    <message>
      <source>人声文件不可用</source>
      <translation>Vocal track unavailable</translation>
    </message>
    <message>
      <source>人声文件不存在：{vocal_path}</source>
      <translation>Vocal file not found: {vocal_path}</translation>
    </message>
    <message>
      <source>位置 {new_position} 超出范围</source>
      <translation>Position {new_position} is out of range</translation>
    </message>
    <message>
      <source>依赖安装失败（pip 返回码 {returncode}）</source>
      <translation>Dependency installation failed (pip exit code {returncode})</translation>
    </message>
    <message>
      <source>保存文件...</source>
      <translation>Saving file…</translation>
    </message>
    <message>
      <source>保存项目失败: {error}</source>
      <translation>Could not save the project: {error}</translation>
    </message>
    <message>
      <source>保存项目失败: {e}</source>
      <translation>Could not save the project: {e}</translation>
    </message>
    <message>
      <source>共 {total_packages} 个包{size_text}，开始安装</source>
      <translation>Installing {total_packages} packages{size_text}</translation>
    </message>
    <message>
      <source>其他 ttm 元数据（版权 / 描述等）</source>
      <translation>Other ttm metadata (copyright, description, etc.)</translation>
    </message>
    <message>
      <source>写入 TTML 文件失败: {exc}</source>
      <translation>Could not write the TTML file: {exc}</translation>
    </message>
    <message>
      <source>写入文件失败: {e}</source>
      <translation>Could not write the file: {e}</translation>
    </message>
    <message>
      <source>写入模型清单</source>
      <translation>Writing model manifest</translation>
    </message>
    <message>
      <source>写文件失败: {error}</source>
      <translation>Could not write the file: {error}</translation>
    </message>
    <message>
      <source>准备变速缓存...</source>
      <translation>Preparing the playback speed cache…</translation>
    </message>
    <message>
      <source>准备应用结果</source>
      <translation>Preparing to apply results</translation>
    </message>
    <message>
      <source>分析歌词标注</source>
      <translation>Analyzing lyric annotations</translation>
    </message>
    <message>
      <source>分离处理 {done}/{total} 块</source>
      <translation>Separating audio, chunk {done}/{total}</translation>
    </message>
    <message>
      <source>分离处理中</source>
      <translation>Separate audio</translation>
    </message>
    <message>
      <source>分窗 token 区间不连续：第 {i} 项 token_lo={token_lo}，期望 {prev_token_hi}</source>
      <translation>Noncontiguous window token ranges at entry {i}: token_lo={token_lo}, expected {prev_token_hi}</translation>
    </message>
    <message>
      <source>分窗 token 区间未覆盖全部 token：结束于 {prev_token_hi}，期望 {n_tokens}</source>
      <translation>Window token ranges end at {prev_token_hi}, expected {n_tokens}</translation>
    </message>
    <message>
      <source>分窗未按 start_ms 升序：第 {i} 项 {start} &lt; 前项 {prev_start}</source>
      <translation>Windows are out of order by start_ms: entry {i} starts at {start}, before {prev_start}</translation>
    </message>
    <message>
      <source>分窗第 {i} 项 end_ms {end} 超出音频时长 {duration_ms}</source>
      <translation>Window {i} ends at {end}, beyond the audio duration of {duration_ms} ms</translation>
    </message>
    <message>
      <source>分窗第 {i} 项 start_ms 为负：{start}</source>
      <translation>Window {i} has a negative start_ms: {start}</translation>
    </message>
    <message>
      <source>分窗第 {i} 项 token 区间非法：[{token_lo}, {token_hi})</source>
      <translation>Window {i} has an invalid token range: [{token_lo}, {token_hi})</translation>
    </message>
    <message>
      <source>分窗第 {i} 项区间非法：[{start}, {end})</source>
      <translation>Window {i} has an invalid time range: [{start}, {end})</translation>
    </message>
    <message>
      <source>分窗第 {i} 项字段无效：{error}</source>
      <translation>Invalid fields in window {i}: {error}</translation>
    </message>
    <message>
      <source>分窗解码需要有效音频时长与 emission 帧</source>
      <translation>Windowed decoding requires a valid audio duration and emission frames</translation>
    </message>
    <message>
      <source>分词器把 CTC blank token 编进了歌词文本（分词器与模型不匹配），请更换为 Wav2Vec2 CTC 模型</source>
      <translation>The tokenizer inserted the CTC blank token into the lyrics. The tokenizer and model do not match. Select a Wav2Vec2 CTC model.</translation>
    </message>
    <message>
      <source>分词器文件无法解析（{name}），模型文件可能不完整</source>
      <translation>Cannot parse the tokenizer file ({name}). The model files may be incomplete.</translation>
    </message>
    <message>
      <source>分词器词表为空，模型文件可能不完整</source>
      <translation>The tokenizer vocabulary is empty. The model files may be incomplete.</translation>
    </message>
    <message>
      <source>创建 BASS 流...</source>
      <translation>Creating BASS stream…</translation>
    </message>
    <message>
      <source>创建虚拟环境失败：{error}</source>
      <translation>Could not create the virtual environment: {error}</translation>
    </message>
    <message>
      <source>创建虚拟环境：{target_dir}</source>
      <translation>Creating virtual environment: {target_dir}</translation>
    </message>
    <message>
      <source>初始化分离引擎</source>
      <translation>Initializing separation engine</translation>
    </message>
    <message>
      <source>初始化对齐环境</source>
      <translation>Initializing alignment runtime</translation>
    </message>
    <message>
      <source>删除时间标签 [{ts}ms]</source>
      <translation>Delete timestamp [{ts} ms]</translation>
    </message>
    <message>
      <source>删除歌词行</source>
      <translation>Delete lyric line</translation>
    </message>
    <message>
      <source>删除演唱者</source>
      <translation>Delete singer</translation>
    </message>
    <message>
      <source>加载 MMS_FA 对齐模型</source>
      <translation>Loading MMS_FA alignment model</translation>
    </message>
    <message>
      <source>加载 PyTorch…（首次可能需要 1-3 分钟）</source>
      <translation>Loading PyTorch… This can take 1–3 minutes the first time.</translation>
    </message>
    <message>
      <source>加载 Transformers…（首次可能需要 1-3 分钟）</source>
      <translation>Loading Transformers… This can take 1–3 minutes the first time.</translation>
    </message>
    <message>
      <source>加载对齐模型 {model}</source>
      <translation>Loading alignment model {model}</translation>
    </message>
    <message>
      <source>加载测试模型</source>
      <translation>Loading test model</translation>
    </message>
    <message>
      <source>加载音频失败: {e}</source>
      <translation>Could not load audio: {e}</translation>
    </message>
    <message>
      <source>加载音频失败: 文件不存在: {file_path}</source>
      <translation>Could not load audio. File not found: {file_path}</translation>
    </message>
    <message>
      <source>协议消息不是合法 JSON：{error}</source>
      <translation>Invalid JSON in protocol message: {error}</translation>
    </message>
    <message>
      <source>协议消息缺少 type 字段</source>
      <translation>Protocol message is missing the type field</translation>
    </message>
    <message>
      <source>卡拉 OK 专用格式（同 LRC）</source>
      <translation>Karaoke format (same as LRC)</translation>
    </message>
    <message>
      <source>原音频同目录存在多个人声文件，请在弹窗中选择要使用的一个</source>
      <translation>Several vocal files were found next to the original audio. Select one in the dialog.</translation>
    </message>
    <message>
      <source>原音频同目录的人声文件</source>
      <translation>Vocal file next to the original audio</translation>
    </message>
    <message>
      <source>参考句子 {after_sentence_id} 不存在</source>
      <translation>Reference line {after_sentence_id} does not exist</translation>
    </message>
    <message>
      <source>句子 {sentence_id} 不存在</source>
      <translation>Line {sentence_id} does not exist</translation>
    </message>
    <message>
      <source>句子 {sentence} 不存在</source>
      <translation>Line {sentence} does not exist</translation>
    </message>
    <message>
      <source>句子 {sentence} 的 singer_id {singer} 无效</source>
      <translation>Line {sentence} has an invalid singer_id: {singer}</translation>
    </message>
    <message>
      <source>句子ID不能为空</source>
      <translation>Line ID cannot be empty</translation>
    </message>
    <message>
      <source>只有 {completed_lines}/{total_lines} 行完成打轴</source>
      <translation>Only {completed_lines}/{total_lines} lines have been timed</translation>
    </message>
    <message>
      <source>只能有一个默认演唱者</source>
      <translation>Only one singer can be the default</translation>
    </message>
    <message>
      <source>同目录存在多个人声文件，请先选择</source>
      <translation>Several vocal files were found in this folder. Select one first.</translation>
    </message>
    <message>
      <source>启动对齐进程</source>
      <translation>Starting alignment process</translation>
    </message>
    <message>
      <source>命中对齐缓存</source>
      <translation>Using cached alignment</translation>
    </message>
    <message>
      <source>命中预发布版本，已跳过</source>
      <translation>Skipped prerelease</translation>
    </message>
    <message>
      <source>响应结构异常：{e}</source>
      <translation>Unexpected response structure: {e}</translation>
    </message>
    <message>
      <source>响应非 JSON：{e}</source>
      <translation>Response is not JSON: {e}</translation>
    </message>
    <message>
      <source>增强型 LRC 格式，逐字时间标签使用尖括号</source>
      <translation>Enhanced LRC with character timestamps in angle brackets</translation>
    </message>
    <message>
      <source>复用工作台运行环境（PyTorch {torch_version}+{torch_tag}），仅安装 AI 增量依赖（不重复下载 torch，预计新增约 0.5GB）</source>
      <translation>Using the workbench runtime (PyTorch {torch_version}+{torch_tag}). Only AI dependencies will be installed (about 0.5 GB). Torch will not be downloaded again.</translation>
    </message>
    <message>
      <source>复用已下载文件 {filename}</source>
      <translation>Reusing downloaded file {filename}</translation>
    </message>
    <message>
      <source>多个严格匹配的人声文件</source>
      <translation>Multiple exact matches for the vocal track</translation>
    </message>
    <message>
      <source>字体、颜色、位置、图片等 tts 样式</source>
      <translation>tts styles including font, color, position and images</translation>
    </message>
    <message>
      <source>字符 {char_idx} 已有注音</source>
      <translation>Character {char_idx} already has a reading</translation>
    </message>
    <message>
      <source>字符不能为空</source>
      <translation>Character cannot be empty</translation>
    </message>
    <message>
      <source>字符索引 {char_idx} 超出范围</source>
      <translation>Character index {char_idx} is out of range</translation>
    </message>
    <message>
      <source>字符索引 {char_idx} 超出范围 [0, {length})</source>
      <translation>Character index {char_idx} is outside [0, {length})</translation>
    </message>
    <message>
      <source>字符索引 {idx} 超出范围 [0, {length})</source>
      <translation>Character index {idx} is outside [0, {length})</translation>
    </message>
    <message>
      <source>字符索引 {idx} 超出范围 [0, {length}]</source>
      <translation>Character index {idx} is outside [0, {length}]</translation>
    </message>
    <message>
      <source>字符索引 {index} 超出范围</source>
      <translation>Character index {index} is out of range</translation>
    </message>
    <message>
      <source>安装 PyTorch…</source>
      <translation>Installing PyTorch…</translation>
    </message>
    <message>
      <source>安装 PyTorch（体积较大）…</source>
      <translation>Installing PyTorch (large download)…</translation>
    </message>
    <message>
      <source>安装对齐依赖（体积较大，可能需要数分钟）</source>
      <translation>Installing alignment dependencies. This can take several minutes.</translation>
    </message>
    <message>
      <source>完成 {filename}</source>
      <translation>Finished {filename}</translation>
    </message>
    <message>
      <source>对齐失败</source>
      <translation>Alignment failed</translation>
    </message>
    <message>
      <source>对齐完成</source>
      <translation>Alignment complete</translation>
    </message>
    <message>
      <source>对齐无进展超时（{minutes} 分钟无进度更新），进程已终止</source>
      <translation>Alignment made no progress for {minutes} minutes. The process was stopped.</translation>
    </message>
    <message>
      <source>对齐模型不是 Wav2Vec2 CTC 模型（架构：{names}），仅支持 Wav2Vec2 家族的 Wav2Vec2ForCTC</source>
      <translation>Unsupported alignment model architecture: {names}. Select a Wav2Vec2-family Wav2Vec2ForCTC model.</translation>
    </message>
    <message>
      <source>对齐模型加载失败（仅支持 Wav2Vec2 家族的 CTC 模型）：{error}</source>
      <translation>Could not load the alignment model. Only Wav2Vec2-family CTC models are supported: {error}</translation>
    </message>
    <message>
      <source>对齐模型加载失败：{error}</source>
      <translation>Could not load the alignment model: {error}</translation>
    </message>
    <message>
      <source>对齐模型尚未加载</source>
      <translation>Alignment model has not been loaded</translation>
    </message>
    <message>
      <source>对齐模型就绪</source>
      <translation>Alignment model ready</translation>
    </message>
    <message>
      <source>对齐模型未就绪</source>
      <translation>Alignment model is not ready</translation>
    </message>
    <message>
      <source>对齐模型未就绪：{reason}。请在弹窗「高级选项 → 对齐模型」中检查</source>
      <translation>Alignment model is not ready: {reason}. Check Advanced options → Alignment model in the dialog.</translation>
    </message>
    <message>
      <source>对齐结果与请求的工程标注摘要不一致</source>
      <translation>The alignment result does not match the project annotations in the request</translation>
    </message>
    <message>
      <source>对齐结果协议版本不匹配（请求 {request_version}，结果 {result_version}）</source>
      <translation>Alignment protocol version mismatch (request {request_version}, result {result_version})</translation>
    </message>
    <message>
      <source>对齐结果数据无效：{error}</source>
      <translation>Invalid alignment result: {error}</translation>
    </message>
    <message>
      <source>对齐结果未通过校验：{error}</source>
      <translation>Alignment result failed validation: {error}</translation>
    </message>
    <message>
      <source>对齐结果覆盖不完整：期望 {expected} 个 token 的区间，实际 {actual} 个</source>
      <translation>Incomplete alignment: expected intervals for {expected} tokens, got {actual}</translation>
    </message>
    <message>
      <source>对齐缓存数据无效，请重新执行：{error}</source>
      <translation>Invalid alignment cache. Run alignment again: {error}</translation>
    </message>
    <message>
      <source>对齐请求数据无效：{error}</source>
      <translation>Invalid alignment request: {error}</translation>
    </message>
    <message>
      <source>对齐运行环境不可用</source>
      <translation>Alignment runtime unavailable</translation>
    </message>
    <message>
      <source>对齐运行环境未安装 Transformers，请先下载对齐运行环境</source>
      <translation>Transformers is missing. Download the alignment runtime first.</translation>
    </message>
    <message>
      <source>对齐运行环境未安装（缺少 PyTorch）。请先在 AI 打轴弹窗中下载对齐运行环境</source>
      <translation>PyTorch is missing. Download the alignment runtime in the AI timing dialog first.</translation>
    </message>
    <message>
      <source>对齐运行环境校验失败</source>
      <translation>Alignment runtime validation failed</translation>
    </message>
    <message>
      <source>对齐运行环境缺少 soundfile，无法读取音频</source>
      <translation>The alignment runtime cannot read audio because soundfile is missing</translation>
    </message>
    <message>
      <source>对齐运行环境解释器不存在：{runtime_python}。请重新安装对齐环境</source>
      <translation>Alignment runtime interpreter not found: {runtime_python}. Reinstall the runtime.</translation>
    </message>
    <message>
      <source>对齐进度</source>
      <translation>Alignment progress</translation>
    </message>
    <message>
      <source>对齐进度 {done}/{total}</source>
      <translation>Alignment progress: {done}/{total}</translation>
    </message>
    <message>
      <source>对齐进度 {number}/{total}</source>
      <translation>Alignment progress: {number}/{total}</translation>
    </message>
    <message>
      <source>对齐进程内部错误：{error}</source>
      <translation>Internal alignment process error: {error}</translation>
    </message>
    <message>
      <source>对齐进程异常退出（返回码 {returncode}），未返回结果{detail}</source>
      <translation>The alignment process exited with code {returncode} and returned no result{detail}</translation>
    </message>
    <message>
      <source>对齐进程未启动</source>
      <translation>Alignment process has not started</translation>
    </message>
    <message>
      <source>导入歌词失败: {e}</source>
      <translation>Could not import lyrics: {e}</translation>
    </message>
    <message>
      <source>导出 Kirakara 格式失败: {exc}</source>
      <translation>Could not export to Kirakara format: {exc}</translation>
    </message>
    <message>
      <source>导出 RL 编辑模式格式失败: {e}</source>
      <translation>Could not export to RL edit mode format: {e}</translation>
    </message>
    <message>
      <source>导出失败: {e}</source>
      <translation>Export failed: {e}</translation>
    </message>
    <message>
      <source>导出完成</source>
      <translation>Export complete</translation>
    </message>
    <message>
      <source>导出春日向注音格式失败: {e}</source>
      <translation>Could not export Kasugamuki ruby format: {e}</translation>
    </message>
    <message>
      <source>导出范围内没有歌词行</source>
      <translation>No lyric lines in the export range</translation>
    </message>
    <message>
      <source>将 check_count 减至 0 会使字符 '{char}' 的注音从有 mora 退化为Nicokara 无 mora 格式（ruby 文本保留），需用户确认后传入 force=True</source>
      <translation>Reducing check_count to 0 changes the reading for '{char}' to Nicokara format without mora timing. The ruby text is kept. Confirm with the user before passing force=True.</translation>
    </message>
    <message>
      <source>尚未安装对齐运行环境，请点击「安装 / 修复」</source>
      <translation>The alignment runtime is not installed. Select Install / Repair.</translation>
    </message>
    <message>
      <source>嵌套在辅助轨内的其他辅助 role（导入后会提升为主行同级 span）</source>
      <translation>Other auxiliary roles nested in an auxiliary track (imported as spans at the same level as the main line)</translation>
    </message>
    <message>
      <source>工作台本次会话已分离的人声</source>
      <translation>Vocals separated in this workbench session</translation>
    </message>
    <message>
      <source>工程中没有歌词正文</source>
      <translation>The project has no lyric text</translation>
    </message>
    <message>
      <source>工程标注在 AI 打轴执行后发生了变化，结果已失效</source>
      <translation>Project annotations changed after AI timing. The results are out of date.</translation>
    </message>
    <message>
      <source>工程标注在执行期间发生了变化，请重新执行 AI 打轴</source>
      <translation>Project annotations changed during alignment. Run AI timing again.</translation>
    </message>
    <message>
      <source>工程标注在生成执行快照后发生了变化，请重新执行 AI 打轴</source>
      <translation>Project annotations changed after the snapshot was created. Run AI timing again.</translation>
    </message>
    <message>
      <source>已取消 AI 打轴</source>
      <translation>AI timing canceled</translation>
    </message>
    <message>
      <source>已跳过前一节奏点（尚无时间戳），拒绝本次 {current} 写入</source>
      <translation>The preceding timing point has no timestamp. Cannot write {current}.</translation>
    </message>
    <message>
      <source>已返回，正在解析…</source>
      <translation>Response received. Parsing…</translation>
    </message>
    <message>
      <source>应用用户词典</source>
      <translation>Apply user dictionary</translation>
    </message>
    <message>
      <source>底座分卷 {number}/{total} </source>
      <translation>Base runtime part {number}/{total} </translation>
    </message>
    <message>
      <source>开始导出为 {name} 格式...</source>
      <translation>Exporting to {name}…</translation>
    </message>
    <message>
      <source>当前为 CPU 版运行环境；检测到 NVIDIA 显卡（{gpu}），点「安装 / 修复」可升级 CUDA 版</source>
      <translation>The CPU runtime is installed. An NVIDIA GPU was detected ({gpu}). Select Install / Repair to upgrade to CUDA.</translation>
    </message>
    <message>
      <source>当前为中文歌词模式，未加载日文注音分析器，无法执行该分析</source>
      <translation>Japanese reading analysis is unavailable in Chinese lyrics mode</translation>
    </message>
    <message>
      <source>当前字符未标记为停顿点</source>
      <translation>The current character is not marked as a pause</translation>
    </message>
    <message>
      <source>当前工程没有可对齐的歌词正文</source>
      <translation>The current project has no lyrics to align</translation>
    </message>
    <message>
      <source>当前没有可对齐的工程</source>
      <translation>No project available for alignment</translation>
    </message>
    <message>
      <source>当前环境未检测到 FFmpeg。嵌入式运行的 FFmpeg 由工作台统一管理，请检查工作台设置中的 FFmpeg 配置。</source>
      <translation>FFmpeg was not found. In embedded mode, check the FFmpeg configuration in workbench settings.</translation>
    </message>
    <message>
      <source>当前环境未检测到 FFmpeg，请在「设置 → 关于/语言」中配置 FFmpeg 可执行文件路径。</source>
      <translation>FFmpeg was not found. Set its executable path in Settings → About / Language.</translation>
    </message>
    <message>
      <source>必须是单个字符: {char}</source>
      <translation>Expected a single character: {char}</translation>
    </message>
    <message>
      <source>必须有一个默认演唱者</source>
      <translation>A default singer is required</translation>
    </message>
    <message>
      <source>必须至少有一个演唱者</source>
      <translation>At least one singer is required</translation>
    </message>
    <message>
      <source>打开项目失败: {e}</source>
      <translation>Could not open project: {e}</translation>
    </message>
    <message>
      <source>托管运行环境缺少 PyTorch：请先在工作台「音频分离」页完成环境安装，再使用 AI 打轴</source>
      <translation>The managed runtime is missing PyTorch. Install the runtime on the workbench’s Separation page before using AI timing.</translation>
    </message>
    <message>
      <source>托管运行环境解释器不存在：{python_exe}</source>
      <translation>Managed runtime interpreter not found: {python_exe}</translation>
    </message>
    <message>
      <source>执行人声分离</source>
      <translation>Separating vocals</translation>
    </message>
    <message>
      <source>找不到 FFmpeg 可执行文件: {ffmpeg}。嵌入式运行的 FFmpeg 由工作台统一管理，请检查工作台设置中的 FFmpeg 配置。</source>
      <translation>FFmpeg executable not found: {ffmpeg}. In embedded mode, check the FFmpeg configuration in workbench settings.</translation>
    </message>
    <message>
      <source>找不到 FFmpeg 可执行文件: {ffmpeg}，请在「设置 → 关于/语言」中重新配置路径。</source>
      <translation>FFmpeg executable not found: {ffmpeg}. Update its path in Settings → About / Language.</translation>
    </message>
    <message>
      <source>探测超时，请重试</source>
      <translation>Detection timed out. Try again.</translation>
    </message>
    <message>
      <source>探测输出无法解析</source>
      <translation>Could not parse the detection output</translation>
    </message>
    <message>
      <source>提取音频写入缓存失败: {exc}</source>
      <translation>Could not cache the extracted audio: {exc}</translation>
    </message>
    <message>
      <source>文件不存在: {file_path}</source>
      <translation>File not found: {file_path}</translation>
    </message>
    <message>
      <source>文件不存在: {video_path}</source>
      <translation>File not found: {video_path}</translation>
    </message>
    <message>
      <source>文件大小不符：{filename}</source>
      <translation>File size mismatch: {filename}</translation>
    </message>
    <message>
      <source>文件校验失败：{filename}</source>
      <translation>File verification failed: {filename}</translation>
    </message>
    <message>
      <source>文件缺失：{filename}</source>
      <translation>Missing file: {filename}</translation>
    </message>
    <message>
      <source>无可复用人声，需要执行分离</source>
      <translation>No reusable vocal track. Separation is required.</translation>
    </message>
    <message>
      <source>无效的 KRL 注音块: {{{block}}}</source>
      <translation>Invalid KRL ruby block: {{{block}}}</translation>
    </message>
    <message>
      <source>无效的 N 标记: {n_str!r}</source>
      <translation>Invalid N marker: {n_str!r}</translation>
    </message>
    <message>
      <source>无法从跳转地址解析 tag: {location}</source>
      <translation>Could not read the tag from the redirect URL: {location}</translation>
    </message>
    <message>
      <source>无法启动 Python：{error}</source>
      <translation>Could not start Python: {error}</translation>
    </message>
    <message>
      <source>无法启动对齐进程：{error}</source>
      <translation>Could not start the alignment process: {error}</translation>
    </message>
    <message>
      <source>无法解码文件: {e}</source>
      <translation>Could not decode the file: {e}</translation>
    </message>
    <message>
      <source>无法解码歌词文件: {e}</source>
      <translation>Could not decode the lyrics file: {e}</translation>
    </message>
    <message>
      <source>无法访问任何更新源（请检查网络/代理）</source>
      <translation>No update source could be reached. Check your connection or proxy settings.</translation>
    </message>
    <message>
      <source>无法读取模型权重（{error}）</source>
      <translation>Could not read model weights ({error})</translation>
    </message>
    <message>
      <source>无法读取歌词文件: {e}</source>
      <translation>Could not read the lyrics file: {e}</translation>
    </message>
    <message>
      <source>时间戳 {current} 早于前一节奏点 {previous}</source>
      <translation>Timestamp {current} is earlier than the preceding timing point at {previous}</translation>
    </message>
    <message>
      <source>时间戳不能为负数: {timestamp_ms}</source>
      <translation>Timestamp cannot be negative: {timestamp_ms}</translation>
    </message>
    <message>
      <source>时间戳不能为负数: {ts}</source>
      <translation>Timestamp cannot be negative: {ts}</translation>
    </message>
    <message>
      <source>时间戳格式无效: {s!r} (应为 MM:SS:cc)</source>
      <translation>Invalid timestamp: {s!r} (expected MM:SS:cc)</translation>
    </message>
    <message>
      <source>春日向单注音格式（假名读音）</source>
      <translation>Kasugamuki single-reading format (kana)</translation>
    </message>
    <message>
      <source>春日向注音文本 (*.txt)</source>
      <translation>Kasugamuki ruby text (*.txt)</translation>
    </message>
    <message>
      <source>普通节奏点索引超出范围</source>
      <translation>Timing point index is out of range</translation>
    </message>
    <message>
      <source>更新功能已禁用</source>
      <translation>Updates are disabled.</translation>
    </message>
    <message>
      <source>更新字符属性 (char_idx={index}, {attrs})</source>
      <translation>Update character properties (char_idx={index}, {attrs})</translation>
    </message>
    <message>
      <source>替换运行环境目录失败：{last}</source>
      <translation>Could not replace the runtime directory: {last}</translation>
    </message>
    <message>
      <source>服务端 {status}，重试中（{attempt}/{total}）…</source>
      <translation>Server returned {status}. Retrying ({attempt}/{total})…</translation>
    </message>
    <message>
      <source>未打轴行: </source>
      <translation>Untimed lines: </translation>
    </message>
    <message>
      <source>未找到人声输出轨: {tracks}</source>
      <translation>Vocal track not found in output: {tracks}</translation>
    </message>
    <message>
      <source>未指定对齐模型</source>
      <translation>No alignment model specified</translation>
    </message>
    <message>
      <source>未提供音频文件路径</source>
      <translation>No audio file path provided</translation>
    </message>
    <message>
      <source>未检测到 NVIDIA GPU，安装 CPU 版运行环境</source>
      <translation>No NVIDIA GPU detected. Installing the CPU runtime</translation>
    </message>
    <message>
      <source>未检测到 NVIDIA 显卡{detail}</source>
      <translation>No NVIDIA GPU detected{detail}</translation>
    </message>
    <message>
      <source>未检测到可用的 {device}，回退 CPU 推理</source>
      <translation>No usable {device} detected. Switching to CPU inference</translation>
    </message>
    <message>
      <source>未知版本</source>
      <translation>Unknown version</translation>
    </message>
    <message>
      <source>未知的对齐 provider：{provider_id}（可用：{providers}）</source>
      <translation>Unknown alignment provider: {provider_id} (available: {providers})</translation>
    </message>
    <message>
      <source>未知的导出器: {name}</source>
      <translation>Unknown exporter: {name}</translation>
    </message>
    <message>
      <source>未知的韩文注音风格: {style}</source>
      <translation>Unknown Korean reading style: {style}</translation>
    </message>
    <message>
      <source>未知错误: {e}</source>
      <translation>Unknown error: {e}</translation>
    </message>
    <message>
      <source>未配置对齐运行环境：请先在弹窗中「安装 / 修复」后再执行</source>
      <translation>No alignment runtime configured. Choose Install / Repair in the dialog before starting.</translation>
    </message>
    <message>
      <source>未闭合的 KRL 注音块</source>
      <translation>Unclosed KRL ruby block</translation>
    </message>
    <message>
      <source>本地模型目录不可用（不存在或缺少 config.json）：{wav2vec2_model_id}</source>
      <translation>Local model directory unavailable (missing directory or config.json): {wav2vec2_model_id}</translation>
    </message>
    <message>
      <source>权重文件只有 {shown}，像是 Git LFS 指针或未下载完成的内容。请把模型的实际权重文件复制进来（用 git clone 时需安装 Git LFS）</source>
      <translation>The weights file is only {shown}. It may be a Git LFS pointer or an incomplete download. Copy the actual model weights here. If you clone with Git, install Git LFS first.</translation>
    </message>
    <message>
      <source>构建对齐请求</source>
      <translation>Preparing alignment request</translation>
    </message>
    <message>
      <source>查找可复用人声</source>
      <translation>Looking for a reusable vocal track</translation>
    </message>
    <message>
      <source>校验对齐结果</source>
      <translation>Validating alignment results</translation>
    </message>
    <message>
      <source>校验运行环境</source>
      <translation>Verifying runtime</translation>
    </message>
    <message>
      <source>校验音频内容</source>
      <translation>Verifying audio content</translation>
    </message>
    <message>
      <source>检查对齐缓存</source>
      <translation>Checking alignment cache</translation>
    </message>
    <message>
      <source>检查异常: {error}</source>
      <translation>Update check failed: {error}</translation>
    </message>
    <message>
      <source>检测到 NVIDIA GPU（{gpu_name}），但驱动低于 {minimum}，安装 CPU 版运行环境</source>
      <translation>NVIDIA GPU detected ({gpu_name}), but the driver is older than {minimum}. Installing the CPU runtime</translation>
    </message>
    <message>
      <source>检测到 NVIDIA GPU（{gpu_name}），安装 CUDA 版运行环境</source>
      <translation>NVIDIA GPU detected ({gpu_name}). Installing the CUDA runtime</translation>
    </message>
    <message>
      <source>检测到 NVIDIA GPU（{gpu}），下载 CUDA 版托管运行环境</source>
      <translation>NVIDIA GPU detected ({gpu}). Downloading the managed CUDA runtime</translation>
    </message>
    <message>
      <source>检测到 NVIDIA 显卡（{gpu}），但驱动 {shown} 低于 {minimum}（CUDA 12.8 最低要求），已安装 CPU 版；更新 NVIDIA 驱动到 {minimum} 以上后，点「安装 / 修复」即可升级 CUDA 版</source>
      <translation>NVIDIA GPU detected ({gpu}), but driver {shown} is older than {minimum}, the minimum for CUDA 12.8. The CPU runtime is installed. Update the NVIDIA driver to {minimum} or later and select Install / Repair to upgrade to CUDA.</translation>
    </message>
    <message>
      <source>检测到 NVIDIA 显卡（{gpu}），驱动 {driver}满足 CUDA 版要求</source>
      <translation>NVIDIA GPU detected ({gpu}). Driver {driver} meets the CUDA requirements</translation>
    </message>
    <message>
      <source>检测到已安装的运行环境，跳过下载</source>
      <translation>Found an installed runtime. Skipping download</translation>
    </message>
    <message>
      <source>检测到断点（{saved_mb}MB），续传 {filename}（{number}/{total}）</source>
      <translation>Resuming {filename} from {saved_mb} MB ({number}/{total})</translation>
    </message>
    <message>
      <source>模型 ID 不能填网页地址：请填 Hugging Face 仓库 ID（作者/仓库名），或选择本地模型目录</source>
      <translation>Enter a Hugging Face repository ID (owner/repository) instead of a web address, or select a local model directory</translation>
    </message>
    <message>
      <source>模型仓库中没有可下载的文件：{model_id}</source>
      <translation>No downloadable files in model repository: {model_id}</translation>
    </message>
    <message>
      <source>模型分段推理中（{number}/{count}）</source>
      <translation>Running model on segment {number}/{count}</translation>
    </message>
    <message>
      <source>模型已安装</source>
      <translation>Model installed</translation>
    </message>
    <message>
      <source>模型推理中</source>
      <translation>Running model inference</translation>
    </message>
    <message>
      <source>模型推理中（编码器层 {done}/{n}）</source>
      <translation>Running model inference (encoder layer {done}/{n})</translation>
    </message>
    <message>
      <source>模型未声明 CTC blank（config.pad_token_id 与分词器 pad 均为空），无法进行强制对齐；请更换为训练好的 Wav2Vec2 CTC 模型</source>
      <translation>The model defines no CTC blank token (both config.pad_token_id and the tokenizer pad token are empty). Select a trained Wav2Vec2 CTC model for forced alignment.</translation>
    </message>
    <message>
      <source>模型架构为 {architectures}，不在支持范围内。</source>
      <translation>Unsupported model architecture: {architectures}.</translation>
    </message>
    <message>
      <source>模型正在推理…</source>
      <translation>Running model inference…</translation>
    </message>
    <message>
      <source>模型正在生成注音…约 {rate:.1f} tokens/s</source>
      <translation>Generating readings at about {rate:.1f} tokens/s…</translation>
    </message>
    <message>
      <source>模型的 CTC blank（{blank}）超出词表范围（vocab_size={vocab_size}），分词器与模型不匹配</source>
      <translation>The model’s CTC blank token ({blank}) is outside its vocabulary (vocab_size={vocab_size}). The tokenizer and model do not match.</translation>
    </message>
    <message>
      <source>模型目录不存在：{directory}</source>
      <translation>Model directory not found: {directory}</translation>
    </message>
    <message>
      <source>模型类型为 {model_type}，不在支持范围内。</source>
      <translation>Unsupported model type: {model_type}.</translation>
    </message>
    <message>
      <source>模型缺少 CTC 分类头权重（lm_head.*），不是训练好的 Wav2Vec2ForCTC 模型，无法用于强制对齐</source>
      <translation>The model lacks trained CTC head weights (lm_head.*). Forced alignment requires a trained Wav2Vec2ForCTC model.</translation>
    </message>
    <message>
      <source>模型词表只覆盖 {coverage} 个拉丁字母，不是罗马字/拉丁字母词表。</source>
      <translation>The vocabulary covers only {coverage} Latin letters. Select a model with a Latin or romanized vocabulary.</translation>
    </message>
    <message>
      <source>模型输出的分类维度（{num_classes}）与 CTC blank（{blank}）不一致，分词器与模型不匹配</source>
      <translation>The model output dimension ({num_classes}) is incompatible with the CTC blank token ({blank}). The tokenizer and model do not match.</translation>
    </message>
    <message>
      <source>歌词解析失败: {e}</source>
      <translation>Could not parse lyrics: {e}</translation>
    </message>
    <message>
      <source>正在写入文件...</source>
      <translation>Writing file…</translation>
    </message>
    <message>
      <source>正在请求 LLM 注音（{count} 行）…</source>
      <translation>Requesting LLM readings for {count} lines…</translation>
    </message>
    <message>
      <source>没有加载音频文件</source>
      <translation>No audio file loaded</translation>
    </message>
    <message>
      <source>没有可复用的人声。请先在人声分离页完成分离，或配置分离能力后重试</source>
      <translation>No reusable vocals found. Separate the audio on the Separation page, or configure separation and try again.</translation>
    </message>
    <message>
      <source>没有可复用的人声，且分离组件未就绪：请点击「对齐环境 → 安装 / 修复」自动补装（已装过环境只会补缺失组件），之后即可一键自动分离并对齐</source>
      <translation>No reusable vocals found and separation is not ready. Select Alignment runtime → Install / Repair to add the missing components. You can then separate and align in one step.</translation>
    </message>
    <message>
      <source>没有可对齐的 token</source>
      <translation>No tokens to align</translation>
    </message>
    <message>
      <source>没有当前项目</source>
      <translation>No current project</translation>
    </message>
    <message>
      <source>没有当前项目可保存</source>
      <translation>No current project to save</translation>
    </message>
    <message>
      <source>没有时间标签，导出的歌词将没有时间信息</source>
      <translation>No timestamps found. Exported lyrics will have no timing information.</translation>
    </message>
    <message>
      <source>没有默认演唱者</source>
      <translation>No default singer</translation>
    </message>
    <message>
      <source>流式响应中断，重试中（{attempt}/{total}）…</source>
      <translation>Response stream interrupted. Retrying ({attempt}/{total})…</translation>
    </message>
    <message>
      <source>测试崩溃：模拟模型加载失败</source>
      <translation>Test crash: simulated model loading failure</translation>
    </message>
    <message>
      <source>测试模型就绪</source>
      <translation>Test model ready</translation>
    </message>
    <message>
      <source>添加时间标签 [{timestamp}ms]</source>
      <translation>Add timestamp [{timestamp} ms]</translation>
    </message>
    <message>
      <source>添加歌词行 [{text}...]</source>
      <translation>Add lyric line [{text}…]</translation>
    </message>
    <message>
      <source>添加注音 [{ruby}]</source>
      <translation>Add reading [{ruby}]</translation>
    </message>
    <message>
      <source>添加演唱者 [{name}]</source>
      <translation>Add singer [{name}]</translation>
    </message>
    <message>
      <source>清理旧缓存...</source>
      <translation>Clearing old cache…</translation>
    </message>
    <message>
      <source>清空行时间标签</source>
      <translation>Clear line timestamps</translation>
    </message>
    <message>
      <source>演唱者 {singer_id} 不存在</source>
      <translation>Singer {singer_id} does not exist</translation>
    </message>
    <message>
      <source>演唱者 {singer} 不存在，无法添加句子</source>
      <translation>Cannot add the line. Singer {singer} does not exist</translation>
    </message>
    <message>
      <source>演唱者ID不能为空</source>
      <translation>Singer ID cannot be empty</translation>
    </message>
    <message>
      <source>演唱者名称「{name}」已存在，项目内不允许重名</source>
      <translation>A singer named “{name}” already exists. Each singer in a project must have a unique name.</translation>
    </message>
    <message>
      <source>演唱者名称「{new_name}」已存在，项目内不允许重名</source>
      <translation>A singer named “{new_name}” already exists. Each singer in a project must have a unique name.</translation>
    </message>
    <message>
      <source>演唱者名称不能为空</source>
      <translation>Singer name cannot be empty</translation>
    </message>
    <message>
      <source>现有运行环境为 CPU 版（torch {torch_ver}），本机已具备 CUDA 条件，重新下载 CUDA 版运行环境（无需手动删除旧环境）</source>
      <translation>The installed runtime uses CPU (torch {torch_ver}). This machine now supports CUDA. Downloading the CUDA runtime; the old installation will be replaced automatically.</translation>
    </message>
    <message>
      <source>用于生成 ASS 字幕的格式</source>
      <translation>Format for generating ASS subtitles</translation>
    </message>
    <message>
      <source>用户取消</source>
      <translation>Canceled by user</translation>
    </message>
    <message>
      <source>用户选择的人声文件</source>
      <translation>Vocal file selected by user</translation>
    </message>
    <message>
      <source>目标演唱者 {transfer_to} 不存在</source>
      <translation>Target singer {transfer_to} does not exist</translation>
    </message>
    <message>
      <source>磁盘剩余空间不足（可用 {free_gb}GB，至少需要 3GB 用于模型/人声与缓存）</source>
      <translation>Insufficient disk space ({free_gb} GB free). At least 3 GB is required for the model, vocals and cache.</translation>
    </message>
    <message>
      <source>移除注音 [{text}]</source>
      <translation>Remove reading [{text}]</translation>
    </message>
    <message>
      <source>稀疏打轴被拒绝：cp {checkpoint_idx} 之前的节奏点尚未打轴，无时间戳可回填空位</source>
      <translation>Cannot skip timing points. The point before checkpoint {checkpoint_idx} has no timestamp to fill the gap.</translation>
    </message>
    <message>
      <source>第 {attempt} 轮：为 {count} 行缺失注音重试…</source>
      <translation>Attempt {attempt}: retrying {count} lines with missing readings…</translation>
    </message>
    <message>
      <source>第 {line} 行「{character}」仍缺少读音，不能应用 AI 打轴结果</source>
      <translation>Cannot apply AI timing. “{character}” on line {line} still has no reading.</translation>
    </message>
    <message>
      <source>第 {line} 行第 {column} 个字符「{character}」缺少读音，无法对齐</source>
      <translation>Cannot align character {column} (“{character}”) on line {line}: its reading is missing.</translation>
    </message>
    <message>
      <source>第 {line} 行第 {column} 个字符「{character}」缺少读音，无法生成对齐 token</source>
      <translation>Cannot generate an alignment token for character {column} (“{character}”) on line {line}: its reading is missing.</translation>
    </message>
    <message>
      <source>第 {line} 行第 {column} 字「{character}」</source>
      <translation>Line {line}, character {column}: “{character}”</translation>
    </message>
    <message>
      <source>第 {line} 行自动注音失败：{error}</source>
      <translation>Could not generate readings for line {line}: {error}</translation>
    </message>
    <message>
      <source>第{line}行「{text}」</source>
      <translation>Line {line}: “{text}”</translation>
    </message>
    <message>
      <source>纯文本时间标签格式</source>
      <translation>Plain text with timestamps</translation>
    </message>
    <message>
      <source>编码 MP3...</source>
      <translation>Encoding MP3…</translation>
    </message>
    <message>
      <source>缺少 lines 数组</source>
      <translation>Missing lines array</translation>
    </message>
    <message>
      <source>缺少 tag_name</source>
      <translation>Missing tag_name</translation>
    </message>
    <message>
      <source>缺少分词器文件（vocab.json / tokenizer.json / vocab.txt 任一）</source>
      <translation>Missing tokenizer file (expected vocab.json, tokenizer.json or vocab.txt)</translation>
    </message>
    <message>
      <source>缺少对齐依赖（{missing}），请下载对齐运行环境</source>
      <translation>Missing alignment dependencies ({missing}). Download the alignment runtime.</translation>
    </message>
    <message>
      <source>缺少模型权重（model.safetensors 或 pytorch_model.bin）</source>
      <translation>Missing model weights (model.safetensors or pytorch_model.bin)</translation>
    </message>
    <message>
      <source>网络异常，重试中（{attempt}/{total}）…</source>
      <translation>Network error. Retrying ({attempt}/{total})…</translation>
    </message>
    <message>
      <source>网络词典响应非 [success] 开头：{sample!r}</source>
      <translation>Online dictionary response does not start with [success]: {sample!r}</translation>
    </message>
    <message>
      <source>网络请求失败：{e}</source>
      <translation>Network request failed: {e}</translation>
    </message>
    <message>
      <source>网络错误: {error}</source>
      <translation>Network error: {error}</translation>
    </message>
    <message>
      <source>罗马音转换</source>
      <translation>Convert to romaji</translation>
    </message>
    <message>
      <source>自定义模型不兼容：{reason}</source>
      <translation>Incompatible custom model: {reason}</translation>
    </message>
    <message>
      <source>自定义模型仅支持 Wav2Vec2 家族（Wav2Vec2ForCTC 架构 + 拉丁字母/罗马字词表）；Whisper、NeMo 等其它架构，或假名/汉字词表无法用于本对齐流程</source>
      <translation>Custom models must use the Wav2Vec2ForCTC architecture and a Latin or romanized vocabulary. Whisper, NeMo and models with kana or kanji vocabularies are incompatible with this alignment process.</translation>
    </message>
    <message>
      <source>节奏点数量不能为负数: {count}</source>
      <translation>The number of timing points cannot be negative: {count}</translation>
    </message>
    <message>
      <source>节奏点数量不能为负数: {new_count}</source>
      <translation>The number of timing points cannot be negative: {new_count}</translation>
    </message>
    <message>
      <source>获取依赖 {done}/{total_packages}（{rate:.1f} 包/分）：{text}</source>
      <translation>Fetching dependencies {done}/{total_packages} ({rate:.1f} packages/min): {text}</translation>
    </message>
    <message>
      <source>获取模型文件列表</source>
      <translation>Fetching model file list</translation>
    </message>
    <message>
      <source>获取模型文件列表失败：{error}</source>
      <translation>Could not fetch model file list: {error}</translation>
    </message>
    <message>
      <source>获取运行环境清单失败（已尝试 {sources} 个下载源）：</source>
      <translation>Could not fetch the runtime manifest after trying {sources} sources:</translation>
    </message>
    <message>
      <source>虚拟环境创建后未找到 python.exe</source>
      <translation>python.exe was not found after creating the virtual environment</translation>
    </message>
    <message>
      <source>行 {line} 字符 '{char}': check_count={cc}</source>
      <translation>Line {line}, character '{char}': check_count={cc}</translation>
    </message>
    <message>
      <source>行 {line} 字符 '{char}': check_count={check_count} ruby_parts={count} 注音='{ruby}' 拆分=[{parts_str}]</source>
      <translation>Line {line}, character '{char}': check_count={check_count} ruby_parts={count} reading='{ruby}' segments=[{parts_str}]</translation>
    </message>
    <message>
      <source>行索引 {after_line_idx} 超出范围</source>
      <translation>Line index {after_line_idx} is out of range</translation>
    </message>
    <message>
      <source>行索引 {line_idx} 超出范围</source>
      <translation>Line index {line_idx} is out of range</translation>
    </message>
    <message>
      <source>行索引必须严格递增：{line_idx} 不晚于前一行 {prev_idx}</source>
      <translation>Line indices must increase. Index {line_idx} does not come after {prev_idx}.</translation>
    </message>
    <message>
      <source>解压运行环境失败：{error}</source>
      <translation>Could not extract the runtime: {error}</translation>
    </message>
    <message>
      <source>解压运行环境底座…</source>
      <translation>Extracting the base runtime…</translation>
    </message>
    <message>
      <source>解析依赖：{text}</source>
      <translation>Resolving dependencies: {text}</translation>
    </message>
    <message>
      <source>解析失败: {error}</source>
      <translation>Could not parse: {error}</translation>
    </message>
    <message>
      <source>计算对齐区间</source>
      <translation>Calculating alignment intervals</translation>
    </message>
    <message>
      <source>该模型的分词器是 SentencePiece 二进制词表（tokenizer.model），本对齐流程需要 vocab.json 形式的 Wav2Vec2 CTC 分词器</source>
      <translation>This model uses a binary SentencePiece vocabulary (tokenizer.model). This alignment process requires a Wav2Vec2 CTC tokenizer with vocab.json.</translation>
    </message>
    <message>
      <source>该解释器是嵌入式发行版，不支持创建虚拟环境；请使用共享运行环境安装（install_shared）</source>
      <translation>This embedded Python distribution cannot create virtual environments. Use the shared runtime installation (install_shared).</translation>
    </message>
    <message>
      <source>请求成功，但返回内容未能解析为该行的有效注音（surface 与原文不匹配或行缺失）</source>
      <translation>The request succeeded, but the response has no valid reading for this line. The text may differ from the original, or the line may be missing.</translation>
    </message>
    <message>
      <source>读取文件失败: {e}</source>
      <translation>Could not read the file: {e}</translation>
    </message>
    <message>
      <source>读取音频</source>
      <translation>Reading audio</translation>
    </message>
    <message>
      <source>读取音频...</source>
      <translation>Reading audio…</translation>
    </message>
    <message>
      <source>读取音频失败：{error}</source>
      <translation>Could not read audio: {error}</translation>
    </message>
    <message>
      <source>读取音频文件...</source>
      <translation>Reading audio file…</translation>
    </message>
    <message>
      <source>转换为 MP3...</source>
      <translation>Converting to MP3…</translation>
    </message>
    <message>
      <source>转移目标不能是被删除的演唱者自身</source>
      <translation>Select another singer to receive the lines before deleting this singer</translation>
    </message>
    <message>
      <source>运行环境就绪</source>
      <translation>Runtime ready</translation>
    </message>
    <message>
      <source>运行环境底座包含非法路径条目：{filename}</source>
      <translation>Invalid path in base runtime: {filename}</translation>
    </message>
    <message>
      <source>运行环境底座文件大小不符：{rel}</source>
      <translation>File size mismatch in base runtime: {rel}</translation>
    </message>
    <message>
      <source>运行环境底座缺少 python.exe（清单与实际不符）</source>
      <translation>The base runtime lacks python.exe despite its manifest</translation>
    </message>
    <message>
      <source>运行环境底座缺少文件：{rel}</source>
      <translation>File missing from base runtime: {rel}</translation>
    </message>
    <message>
      <source>运行环境校验未通过</source>
      <translation>Runtime verification failed</translation>
    </message>
    <message>
      <source>运行环境清单格式不受支持</source>
      <translation>Unsupported runtime manifest format</translation>
    </message>
    <message>
      <source>运行环境清单缺少下载分片</source>
      <translation>Runtime manifest contains no download parts</translation>
    </message>
    <message>
      <source>返回内容解析失败：{e}；原始返回：{snippet}</source>
      <translation>Could not parse the response: {e}. Original response: {snippet}</translation>
    </message>
    <message>
      <source>进程协议版本不匹配（宿主 {host}，worker {protocol_version}）</source>
      <translation>Process protocol mismatch (host {host}, worker {protocol_version})</translation>
    </message>
    <message>
      <source>连接下载源失败：{error}</source>
      <translation>Could not connect to the download source: {error}</translation>
    </message>
    <message>
      <source>连接信息不完整：请填写 Base URL、API Key 与模型</source>
      <translation>Connection settings incomplete. Enter a base URL, API key and model.</translation>
    </message>
    <message>
      <source>连接成功（{elapsed:.1f}s，模型 {model}）：{sample} → {readings}</source>
      <translation>Connected ({elapsed:.1f} s, model {model}): {sample} → {readings}</translation>
    </message>
    <message>
      <source>通用字幕格式（SubRip）</source>
      <translation>SubRip subtitle format</translation>
    </message>
    <message>
      <source>速度 {speed} 超出范围 [0.2, 2.0]</source>
      <translation>Speed {speed} is outside the range [0.2, 2.0]</translation>
    </message>
    <message>
      <source>重定向缺少 Location 头</source>
      <translation>Redirect has no Location header</translation>
    </message>
    <message>
      <source>降采样中...</source>
      <translation>Downsampling…</translation>
    </message>
    <message>
      <source>随对齐环境自动获取</source>
      <translation>Included with the alignment runtime</translation>
    </message>
    <message>
      <source>韩文汉字分析器不可用（{error}），无法为汉字缺口补注音</source>
      <translation>The Korean Hanja analyzer is unavailable ({error}). Missing readings for Hanja cannot be filled in.</translation>
    </message>
    <message>
      <source>音频提取完成</source>
      <translation>Audio extraction complete</translation>
    </message>
    <message>
      <source>音频文件不可用，请先加载音频</source>
      <translation>Audio file unavailable. Load audio first.</translation>
    </message>
    <message>
      <source>音频文件不存在：{audio_path}</source>
      <translation>Audio file not found: {audio_path}</translation>
    </message>
    <message>
      <source>项目ID不能为空</source>
      <translation>Project ID cannot be empty</translation>
    </message>
    <message>
      <source>项目为空</source>
      <translation>Project is empty</translation>
    </message>
    <message>
      <source>项目数据解析失败: {error}</source>
      <translation>Could not parse project data: {error}</translation>
    </message>
    <message>
      <source>项目没有歌词行</source>
      <translation>Project contains no lyric lines</translation>
    </message>
    <message>
      <source>预计剩余 {minutes}:{seconds:02d}</source>
      <translation>{minutes}:{seconds:02d} remaining</translation>
    </message>
    <message>
      <source>颜色格式无效: {color} (应为 #RRGGBB)</source>
      <translation>Invalid color: {color} (expected #RRGGBB)</translation>
    </message>
    <message>
      <source>颜色格式无效: {new_color}</source>
      <translation>Invalid color: {new_color}</translation>
    </message>
    <message>
      <source>颜色模式无效: {color_mode}</source>
      <translation>Invalid color mode: {color_mode}</translation>
    </message>
    <message>
      <source>（本机适配器：{adapters}）</source>
      <translation> (local adapters: {adapters})</translation>
    </message>
    <message>
      <source>（模型目录根）</source>
      <translation> (model root directory)</translation>
    </message>
    <message>
      <source>（版本未知，已达标准入）</source>
      <translation> (version unknown; accepted)</translation>
    </message>
    <message>
      <source>，总下载量约 {total_mb:.0f}MB</source>
      <translation>, about {total_mb:.0f} MB to download</translation>
    </message>
    <message>
      <source>；详情：</source>
      <translation>. Details: </translation>
    </message>
    <message>
      <source>TTML 内容为空</source>
      <translation>TTML content is empty</translation>
    </message>
    <message>
      <source>{name}: {count} 条</source>
      <translation>{name}: {count} entries</translation>
    </message>
    <message>
      <source>删除注音</source>
      <translation>Remove readings</translation>
    </message>
    <message>
      <source>本地模型</source>
      <translation>Local models</translation>
    </message>
    <message>
      <source>正在序列化项目数据...</source>
      <translation>Serializing project data…</translation>
    </message>
    <message>
      <source>读取文件失败: {error}</source>
      <translation>Could not read file: {error}</translation>
    </message>
  </context>
  <context>
    <name>CheckpointMarkerDialog</name>
    <message>
      <source>停顿点标记</source>
      <translation>Pause marker</translation>
    </message>
    <message>
      <source>后续节奏点</source>
      <translation>Following checkpoints</translation>
    </message>
    <message>
      <source>首节奏点</source>
      <translation>First checkpoint</translation>
    </message>
  </context>
  <context>
    <name>CrashGuard</name>
    <message>
      <source>{error}

详细堆栈已记录到：{path}
程序已自动继续运行；若反复出现请携带该日志反馈。</source>
      <translation>{error}

The stack trace was saved to {path}.
The application is still running. If the error recurs, include this log in your report.</translation>
    </message>
    <message>
      <source>未知异常</source>
      <translation>Unknown exception</translation>
    </message>
    <message>
      <source>程序遇到未处理的错误</source>
      <translation>The application encountered an unhandled error</translation>
    </message>
    <message>
      <source>继续运行</source>
      <translation>Continue</translation>
    </message>
  </context>
  <context>
    <name>DeleteCheckpointByTypeDialog</name>
    <message>
      <source>ハングル（韩文谚文）</source>
      <translation>Hangul (Korean)</translation>
      <extra-replaces-translation>ハングル（韓国語）</extra-replaces-translation>
    </message>
  </context>
  <context>
    <name>DeleteRubyByTypeDialog</name>
    <message>
      <source>ハングル（韩文谚文）</source>
      <translation>Hangul (Korean)</translation>
      <extra-replaces-translation>ハングル（韓国語）</extra-replaces-translation>
    </message>
  </context>
  <context>
    <name>EditInterface</name>
    <message>
      <source>数据刷新异常</source>
      <translation>Could not refresh data</translation>
    </message>
  </context>
  <context>
    <name>EditorInterface</name>
    <message>
      <source>
...（还有 {count} 项未显示）</source>
      <translation>
… ({count} more)</translation>
    </message>
    <message>
      <source>  第 {line} 句 第 {pos} 字「{ch}」：{reason}</source>
      <translation>  Line {line}, character {pos} “{ch}”: {reason}</translation>
    </message>
    <message>
      <source>BPM 自动识别</source>
      <translation>Detect BPM</translation>
    </message>
    <message>
      <source>{n} 个导唱待办因缺少时间戳、间隔无效或早于 0 秒而跳过（其中 {zero} 处早于 0 秒）。</source>
      <translation>Skipped {n} pending guides due to missing timestamps, invalid gaps or negative start times ({zero} start before zero).</translation>
    </message>
    <message>
      <source>{n} 处因缺时间戳、间隔无效或早于 0 秒而跳过。</source>
      <translation>Skipped {n} positions due to missing timestamps, invalid gaps or negative start times.</translation>
    </message>
    <message>
      <source>修改字符（第 {line} 句 第 {start}-{end} 字）</source>
      <translation>Change characters (line {line}, characters {start}–{end})</translation>
    </message>
    <message>
      <source>修改选中行（第 {line} 句）</source>
      <translation>Edit selected line (line {line})</translation>
    </message>
    <message>
      <source>候选中另有 {n} 处导唱时间早于 0 秒，未执行且保留待办。</source>
      <translation>Another {n} guides start before zero. They remain pending.</translation>
    </message>
    <message>
      <source>偏移已对齐首音</source>
      <translation>Offset aligned to first sound</translation>
    </message>
    <message>
      <source>全部转为罗马字注音</source>
      <translation>Convert all readings to romaji</translation>
    </message>
    <message>
      <source>其中 {n} 处导唱时间早于 0 秒。</source>
      <translation>Of these, {n} guides start before zero.</translation>
    </message>
    <message>
      <source>划选设置演唱者</source>
      <translation>Assign singer to selection</translation>
    </message>
    <message>
      <source>删除所选字符注音（{label}）</source>
      <translation>Remove readings from selected characters ({label})</translation>
    </message>
    <message>
      <source>删除时间戳</source>
      <translation>Delete timestamps</translation>
    </message>
    <message>
      <source>删除选中行注音（第 {line} 句）</source>
      <translation>Remove readings from selected line (line {line})</translation>
    </message>
    <message>
      <source>在前插入空格</source>
      <translation>Insert space before</translation>
    </message>
    <message>
      <source>在前插入空行</source>
      <translation>Insert blank line before</translation>
    </message>
    <message>
      <source>填充所有导唱待办（{count} 处）</source>
      <translation>Fill all pending guides ({count})</translation>
    </message>
    <message>
      <source>复制纯文本</source>
      <translation>Copy plain text</translation>
    </message>
    <message>
      <source>已删除 {n} 个注音</source>
      <translation>Removed {n} readings</translation>
    </message>
    <message>
      <source>已复制纯文本 {n} 个字符</source>
      <translation>Copied {n} characters as plain text</translation>
    </message>
    <message>
      <source>当前项目已有歌词，不能把 TTML/XML 当普通文本插入。请先新建项目，或使用「加载歌词」替换。</source>
      <translation>This project already has lyrics. To import TTML/XML, create a project or replace the lyrics using Load Lyrics.</translation>
    </message>
    <message>
      <source>所选范围内没有需要删除的注音</source>
      <translation>The selection has no readings to remove</translation>
    </message>
    <message>
      <source>所选行是翻译/音译/和声副轴，不参与主歌词注音分析</source>
      <translation>The selected line is on a translation, transliteration or backing-vocal track and is excluded from main lyric analysis.</translation>
    </message>
    <message>
      <source>拼音注音</source>
      <translation>Pinyin readings</translation>
    </message>
    <message>
      <source>提醒：{n} 处与前面的歌词重叠，已按设置插入。</source>
      <translation>Inserted as configured. {n} guides overlap earlier lyrics.</translation>
    </message>
    <message>
      <source>插入导唱符（第 {line} 句 第 {pos} 字前）</source>
      <translation>Insert guide symbol (line {line}, before character {pos})</translation>
    </message>
    <message>
      <source>数据刷新异常</source>
      <translation>Could not refresh data</translation>
    </message>
    <message>
      <source>无需分析</source>
      <translation>No analysis needed</translation>
    </message>
    <message>
      <source>校验时间戳（截断超长 timestamps）</source>
      <translation>Validate timestamps (trim excess entries)</translation>
    </message>
    <message>
      <source>检测到 TTML 歌词</source>
      <translation>TTML lyrics detected</translation>
    </message>
    <message>
      <source>检测到界面卡顿超过 500ms，打轴时间可能存在偏差</source>
      <translation>The interface stalled for over 500 ms. Timing may be inaccurate.</translation>
    </message>
    <message>
      <source>正在片假名注音</source>
      <translation>Generating katakana readings</translation>
    </message>
    <message>
      <source>片假名注音</source>
      <translation>Katakana readings</translation>
    </message>
    <message>
      <source>片假名注音失败</source>
      <translation>Could not generate katakana readings</translation>
    </message>
    <message>
      <source>界面卡顿</source>
      <translation>Interface stall</translation>
    </message>
    <message>
      <source>粘贴内联格式</source>
      <translation>Paste inline markup</translation>
    </message>
    <message>
      <source>粘贴字符注音分析</source>
      <translation>Paste character reading analysis</translation>
    </message>
    <message>
      <source>编辑字符（第 {line} 句 第 {pos} 字）</source>
      <translation>Edit character (line {line}, character {pos})</translation>
    </message>
    <message>
      <source>编辑注音（第 {line} 句 第 {pos} 字）</source>
      <translation>Edit reading (line {line}, character {pos})</translation>
    </message>
    <message>
      <source>编辑连词（第 {line} 句 第 {start}-{end} 字）</source>
      <translation>Edit linked word (line {line}, characters {start}–{end})</translation>
    </message>
    <message>
      <source>请先在歌词中选择要删除注音的行</source>
      <translation>Select the lyric lines whose readings you want to remove.</translation>
    </message>
    <message>
      <source>请先选择要删除注音的字符</source>
      <translation>Select the characters whose readings you want to remove.</translation>
    </message>
    <message>
      <source>调整节奏点</source>
      <translation>Adjust checkpoints</translation>
    </message>
    <message>
      <source>跨字符选区操作</source>
      <translation>Actions for selected characters</translation>
    </message>
  </context>
  <context>
    <name>EditorToolBar</name>
    <message>
      <source>删除所选字符注音</source>
      <translation>Remove selected character readings</translation>
    </message>
    <message>
      <source>删除选中行注音</source>
      <translation>Remove selected line readings</translation>
    </message>
  </context>
  <context>
    <name>EmojiTagDialog</name>
    <message>
      <source>未指定</source>
      <translation>Unspecified</translation>
    </message>
  </context>
  <context>
    <name>ExportInterface</name>
    <message>
      <source>主·</source>
      <translation>Main ·</translation>
    </message>
    <message>
      <source>取消导出</source>
      <translation>Cancel export</translation>
    </message>
    <message>
      <source>多个分组的导出文件名相同：{filename}
请修改轴分组名称后重试</source>
      <translation>Multiple groups use the filename {filename}.
Rename the track groups and try again.</translation>
    </message>
    <message>
      <source>导出失败（成功 {n} / 失败 {m}）</source>
      <translation>Export failed ({n} succeeded, {m} failed)</translation>
    </message>
    <message>
      <source>导出已取消，未写入任何文件</source>
      <translation>Export canceled. No files were written.</translation>
    </message>
    <message>
      <source>导出文件名冲突</source>
      <translation>Duplicate output filename</translation>
    </message>
    <message>
      <source>数据刷新异常</source>
      <translation>Could not refresh data</translation>
    </message>
    <message>
      <source>正在导出</source>
      <translation>Exporting</translation>
    </message>
    <message>
      <source>注音按{mode}均分</source>
      <translation>Divide readings evenly by {mode}</translation>
    </message>
    <message>
      <source>轴{n}</source>
      <translation>Track {n}</translation>
    </message>
  </context>
  <context>
    <name>ExportTaskWorker</name>
    <message>
      <source>导出中</source>
      <translation>Exporting</translation>
    </message>
  </context>
  <context>
    <name>FileLoader</name>
    <message>
      <source>TTML 导入提示（Beta）</source>
      <translation>TTML import notes (Beta)</translation>
    </message>
    <message>
      <source>TTML 文件无效</source>
      <translation>Invalid TTML file</translation>
    </message>
    <message>
      <source>TTML 文件没有歌词</source>
      <translation>No lyrics in this TTML file</translation>
    </message>
    <message>
      <source>已有歌词解析正在进行</source>
      <translation>Lyrics are already being parsed</translation>
    </message>
    <message>
      <source>歌词内容为空</source>
      <translation>Lyrics are empty</translation>
    </message>
    <message>
      <source>歌词文件 (*.lrc *.txt *.kra *.krl *.srt *.ass *.ttml);;TTML（Beta） (*.ttml);;所有文件 (*.*)</source>
      <translation>Lyrics (*.lrc *.txt *.kra *.krl *.srt *.ass *.ttml);;TTML (Beta) (*.ttml);;All files (*.*)</translation>
    </message>
    <message>
      <source>没有解析到可导入的歌词行，当前项目保持不变。</source>
      <translation>No importable lyric lines were found. The current project was preserved.</translation>
    </message>
    <message>
      <source>项目已切换，本次歌词导入已取消</source>
      <translation>Import canceled because the active project changed.</translation>
    </message>
  </context>
  <context>
    <name>GuideBpmControl</name>
    <message>
      <source>BPM 检测失败，请手动输入或重新检测</source>
      <translation>BPM detection failed. Enter a tempo or try again.</translation>
    </message>
    <message>
      <source>倍速候选</source>
      <translation>Double speed</translation>
    </message>
    <message>
      <source>半速候选</source>
      <translation>Half speed</translation>
    </message>
    <message>
      <source>取消检测</source>
      <translation>Cancel detection</translation>
    </message>
    <message>
      <source>已填入检测值；可选择半速或倍速，也可手动修改 BPM</source>
      <translation>Detected BPM applied. Choose half or double speed, or enter a tempo.</translation>
    </message>
    <message>
      <source>未能可靠识别 BPM，请手动输入或重新检测</source>
      <translation>No reliable BPM found. Enter a tempo or try again.</translation>
    </message>
    <message>
      <source>检测值</source>
      <translation>Detected tempo</translation>
    </message>
    <message>
      <source>检测后自动填入 BPM，也可手动输入</source>
      <translation>Detection fills in the BPM. You can also enter it manually.</translation>
    </message>
    <message>
      <source>检测后自动填入 BPM，也可选择半速或倍速</source>
      <translation>Detect the tempo, then choose normal, half or double speed.</translation>
    </message>
    <message>
      <source>检测已取消，可手动输入 BPM 或重新检测</source>
      <translation>Detection canceled. Enter a tempo or try again.</translation>
    </message>
    <message>
      <source>正在检测 BPM…完成后自动填入检测值</source>
      <translation>Detecting tempo… The BPM will be filled in automatically.</translation>
    </message>
    <message>
      <source>每个导唱符占一个四分音符</source>
      <translation>Each guide symbol lasts one quarter note</translation>
    </message>
    <message>
      <source>请先加载音频，或手动输入 BPM</source>
      <translation>Load audio or enter the BPM manually</translation>
    </message>
    <message>
      <source>重新检测</source>
      <translation>Detect again</translation>
    </message>
    <message>
      <source>音频已变化，请重新检测 BPM</source>
      <translation>Audio changed. Detect the BPM again.</translation>
    </message>
  </context>
  <context>
    <name>HomeInterface</name>
    <message>
      <source>TTML 导入提示（Beta）</source>
      <translation>TTML import notes (Beta)</translation>
    </message>
    <message>
      <source>TTML 没有歌词</source>
      <translation>No lyrics in this TTML file</translation>
    </message>
    <message>
      <source>在此粘贴歌词文本...
支持格式：
- 普通文本（每行一句）
- LRC 格式（逐行/逐字/增强型）
- ASS 字幕格式
- SRT 字幕格式
- KRA 格式
- TTML / AMLL 格式（Beta）

导入文件将自动填充此区域，创建项目时解析</source>
      <translation>Paste lyrics here…
Supported formats:
- Plain text (one line per lyric line)
- LRC (line, word or enhanced timing)
- ASS subtitles
- SRT subtitles
- KRA
- TTML / AMLL (Beta)

Importing a file fills this field. Lyrics are parsed when the project is created.</translation>
    </message>
    <message>
      <source>支持 LRC/ASS/SRT/TXT/KRA/TTML（Beta）</source>
      <translation>Supports LRC, ASS, SRT, TXT, KRA and TTML (Beta)</translation>
    </message>
    <message>
      <source>数据刷新异常</source>
      <translation>Could not refresh data</translation>
    </message>
    <message>
      <source>无法解码文件: {error}</source>
      <translation>Could not decode file: {error}</translation>
    </message>
    <message>
      <source>歌词文件 (*.lrc *.txt *.kra *.krl *.ass *.srt *.ttml);;TTML（Beta） (*.ttml);;所有文件 (*.*)</source>
      <translation>Lyrics (*.lrc *.txt *.kra *.krl *.ass *.srt *.ttml);;TTML (Beta) (*.ttml);;All files (*.*)</translation>
    </message>
    <message>
      <source>歌词文本（支持粘贴或导入 LRC/ASS/SRT/TXT/TTML Beta）</source>
      <translation>Lyric text (paste or import LRC/ASS/SRT/TXT/TTML Beta)</translation>
    </message>
    <message>
      <source>没有解析到可导入的歌词行，未创建项目。</source>
      <translation>No importable lyric lines were found, so no project was created.</translation>
    </message>
    <message>
      <source>读取文件失败: {error}</source>
      <translation>Could not read file: {error}</translation>
    </message>
  </context>
  <context>
    <name>InsertGuideSymbolDialog</name>
    <message>
      <source>
⚠ 与前面的歌词重叠 {n}ms，仍可插入</source>
      <translation>
⚠ Overlaps the preceding lyrics by {n} ms. Insertion is still possible.</translation>
    </message>
    <message>
      <source>
⚠ 时间早于 0 秒，无法插入；批量填充时将跳过此处</source>
      <translation>
⚠ Starts before zero. Cannot insert here; batch fill will skip this position.</translation>
    </message>
    <message>
      <source>
反向尾标记：{t:.3f}s</source>
      <translation>
Reverse end marker: {t:.3f} s</translation>
    </message>
    <message>
      <source>BPM 或时间分配方式无效，请检查设置。</source>
      <translation>Check the BPM and timing distribution settings.</translation>
    </message>
    <message>
      <source>导唱时间早于 0 秒，请减少数量或提高 BPM。</source>
      <translation>The guide starts before zero. Use fewer symbols or increase the BPM.</translation>
    </message>
    <message>
      <source>当前字符没有时间戳，无法计算</source>
      <translation>The current character has no timestamp.</translation>
    </message>
    <message>
      <source>按 BPM（每个导唱符一拍）</source>
      <translation>Use BPM (one beat per guide symbol)</translation>
    </message>
    <message>
      <source>按当前持续时间或空档分配导唱符</source>
      <translation>Spread guide symbols across the current duration or gap</translation>
    </message>
    <message>
      <source>无法插入导唱符</source>
      <translation>Cannot insert guide symbols</translation>
    </message>
    <message>
      <source>时间预览:</source>
      <translation>Timing preview:</translation>
    </message>
    <message>
      <source>每拍 {beat:.3f}ms，{n} 拍共 {total:.3f}ms
{times}</source>
      <translation>{beat:.3f} ms per beat, {n} beats over {total:.3f} ms
{times}</translation>
    </message>
    <message>
      <source>请输入 1～999 个导唱符</source>
      <translation>Enter 1 to 999 guide symbols</translation>
    </message>
  </context>
  <context>
    <name>Installer</name>
    <message>
      <source>启动 Updater 失败: {error}</source>
      <translation>Could not start the updater: {error}</translation>
    </message>
    <message>
      <source>无法复制 Updater.exe 到临时目录: {error}</source>
      <translation>Could not copy Updater.exe to the temporary folder: {error}</translation>
    </message>
    <message>
      <source>未找到 Updater.exe。请重新下载完整安装包，或确保 Updater.exe 与主程序位于同一目录。</source>
      <translation>Updater.exe was not found. Download the full installer again or place Updater.exe in the application folder.</translation>
    </message>
    <message>
      <source>网络错误: {error}</source>
      <translation>Network error: {error}</translation>
    </message>
  </context>
  <context>
    <name>LineDetailDialog</name>
    <message>
      <source>+停顿点1</source>
      <translation> + 1 pause</translation>
    </message>
    <message>
      <source>TTML 导出时写入 div 的 itunes:song-part；这是歌曲段落（Verse / Chorus 等），不是演唱者分配；留空表示不标段落</source>
      <translation>Written to itunes:song-part on the TTML div at export. Enter a section such as Verse or Chorus, or leave blank for none. Singer assignments are separate.</translation>
    </message>
    <message>
      <source>以下演唱者名称包含分隔符「,」，会破坏演唱者列的逗号分隔，请先在演唱者界面改名：
{names}</source>
      <translation>Rename these singers in the singer editor. Their names contain commas, which are reserved for separating entries:
{names}</translation>
    </message>
    <message>
      <source>字符级标志已丢弃</source>
      <translation>Character flags discarded</translation>
    </message>
    <message>
      <source>无法保存：演唱者名含逗号</source>
      <translation>Cannot save: singer names contain commas</translation>
    </message>
    <message>
      <source>本次保存增删了字符，原有字符上的强制演唱者标签/导唱标记无法按位对齐，已被丢弃</source>
      <translation>Adding or deleting characters changed their positions. The original forced singer tags and guide markers could no longer be matched and were discarded.</translation>
    </message>
    <message>
      <source>段落：</source>
      <translation>Section:</translation>
    </message>
    <message>
      <source>行 {row}: 字符不能为空</source>
      <translation>Row {row}: character cannot be empty</translation>
    </message>
    <message>
      <source>行 {row}: 无法解析时间 '{value}'</source>
      <translation>Row {row}: cannot read time '{value}'</translation>
    </message>
    <message>
      <source>行 {row}: 时间戳个数 {count} 超过上限 {limit}（节奏点 {total}{pause}）</source>
      <translation>Row {row}: {count} timestamps exceed the limit of {limit} ({total} checkpoints{pause})</translation>
    </message>
    <message>
      <source>行 {row}: 注音段数 {count} 少于节奏点总数 {total}</source>
      <translation>Row {row}: {count} reading segments for {total} checkpoints; more segments are required</translation>
    </message>
    <message>
      <source>行 {row}: 注音段数 {count} 超过预期 {expected}（节奏点 {total} + cc=0 字符 {zero}）</source>
      <translation>Row {row}: {count} reading segments exceed the expected {expected} ({total} checkpoints + {zero} characters with cc=0)</translation>
    </message>
    <message>
      <source>行 {row}: 节奏点 '{token}' 不是整数</source>
      <translation>Row {row}: checkpoint '{token}' is not an integer</translation>
    </message>
    <message>
      <source>行 {row}: 节奏点列需 {n} 项（与字符数一致），当前 {actual} 项</source>
      <translation>Row {row}: expected {n} checkpoint entries (one per character), found {actual}</translation>
    </message>
  </context>
  <context>
    <name>LyricLoader</name>
    <message>
      <source>正在解析 TTML 格式...</source>
      <translation>Parsing TTML…</translation>
    </message>
  </context>
  <context>
    <name>MainWindow</name>
    <message>
      <source>TTML 中没有可导入的歌词行</source>
      <translation>TTML contains no importable lyric lines</translation>
    </message>
    <message>
      <source>TTML 内容为空</source>
      <translation>TTML content is empty</translation>
    </message>
    <message>
      <source>主题切换异常</source>
      <translation>Could not switch themes</translation>
    </message>
    <message>
      <source>仅支持 .sug 项目、歌词（LRC/TXT/KRA/KRL/SRT/ASS/TTML）及音频/视频文件</source>
      <translation>Supported files: .sug projects, lyrics (LRC/TXT/KRA/KRL/SRT/ASS/TTML), audio and video</translation>
    </message>
    <message>
      <source>命令状态异常</source>
      <translation>Command state error</translation>
    </message>
    <message>
      <source>当前项目有未保存歌词。请先保存，或传 force=True 强制替换。</source>
      <translation>This project has unsaved lyrics. Save it first or pass force=True to replace it.</translation>
    </message>
    <message>
      <source>数据刷新异常</source>
      <translation>Could not refresh data</translation>
    </message>
    <message>
      <source>无法导入 TTML（Beta）</source>
      <translation>Cannot import TTML (Beta)</translation>
    </message>
    <message>
      <source>正在解析另一份歌词，请稍后再试</source>
      <translation>Another lyrics file is being parsed. Try again shortly.</translation>
    </message>
  </context>
  <context>
    <name>OnlineQueryInterface</name>
    <message>
      <source>在线查询 - 暂未开发</source>
      <translation>Online search is not available yet</translation>
    </message>
  </context>
  <context>
    <name>PriorityOrderDialog</name>
    <message>
      <source>📒 本地词典</source>
      <translation>📒 Local dictionary</translation>
    </message>
  </context>
  <context>
    <name>ProjectStore</name>
    <message>
      <source>正在序列化项目数据...</source>
      <translation>Serializing project data…</translation>
    </message>
  </context>
  <context>
    <name>RubyInterface</name>
    <message>
      <source>{action}已完成，但你在编辑框中的修改尚未「应用更改」。

「覆盖修改」：写入{action}结果，未应用的修改将被丢弃；
「保留修改」：放弃{action}结果，编辑框内容保持不变。</source>
      <translation>{action} finished. Your edits have not been applied.

Choose “Overwrite edits” to use the result of {action} and discard your edits, or “Keep edits” to discard the result of {action} and keep the text in the editor.</translation>
    </message>
    <message>
      <source>保留修改</source>
      <translation>Keep edits</translation>
    </message>
    <message>
      <source>删除注音</source>
      <translation>Remove readings</translation>
    </message>
    <message>
      <source>已保留修改</source>
      <translation>Edits kept</translation>
    </message>
    <message>
      <source>已放弃{action}结果，编辑框内容未变</source>
      <translation>Discarded the result of {action} and kept the text in the editor.</translation>
    </message>
    <message>
      <source>应用全文本更改</source>
      <translation>Apply edits to full text</translation>
    </message>
    <message>
      <source>数据刷新异常</source>
      <translation>Could not refresh data</translation>
    </message>
    <message>
      <source>有未应用的修改</source>
      <translation>Unapplied edits</translation>
    </message>
    <message>
      <source>自动分析注音</source>
      <translation>Analyze readings</translation>
    </message>
    <message>
      <source>覆盖修改</source>
      <translation>Overwrite edits</translation>
    </message>
  </context>
  <context>
    <name>ShortcutSubInterface</name>
    <message>
      <source>为中文歌词自动添加片假名近似音注音</source>
      <translation>Add approximate katakana readings to Chinese lyrics</translation>
    </message>
    <message>
      <source>减少当前字符的节奏点数量（默认 3）</source>
      <translation>Decrease checkpoints for this character (default: 3)</translation>
    </message>
    <message>
      <source>切换当前字符的停顿点标记（默认 2）</source>
      <translation>Toggle the pause marker for this character (default: 2)</translation>
    </message>
    <message>
      <source>切换当前字符的停顿点标记（默认句号）</source>
      <translation>Toggle the pause marker for this character (default: period)</translation>
    </message>
    <message>
      <source>在当前播放位置锁定区间终点；再次触发则取消，可撤销</source>
      <translation>Lock the range end at the current playback position. Press again to release. Can be undone.</translation>
    </message>
    <message>
      <source>在当前播放位置锁定区间起点；再次触发则取消，可撤销</source>
      <translation>Lock the range start at the current playback position. Press again to release. Can be undone.</translation>
    </message>
    <message>
      <source>增加当前字符的节奏点数量（默认 1）</source>
      <translation>Increase checkpoints for this character (default: 1)</translation>
    </message>
    <message>
      <source>复制纯文本</source>
      <translation>Copy plain text</translation>
    </message>
    <message>
      <source>复制选中字符的正文文本（不含注音、节奏点、时间码），可粘贴到任何位置</source>
      <translation>Copy the selected text without readings, checkpoints or timecodes for pasting anywhere.</translation>
    </message>
    <message>
      <source>锁定播放终点</source>
      <translation>Lock playback end</translation>
    </message>
    <message>
      <source>锁定播放起点</source>
      <translation>Lock playback start</translation>
    </message>
  </context>
  <context>
    <name>SingerEditDialog</name>
    <message>
      <source>名称中会破坏歌词标注/导出序列的字符已替换为全角：{name}</source>
      <translation>Characters incompatible with lyric markup or export were replaced with full-width forms: {name}</translation>
    </message>
    <message>
      <source>演唱者名称已自动修正</source>
      <translation>Singer name corrected</translation>
    </message>
    <message>
      <source>该演唱者已是默认演唱者</source>
      <translation>This is already the default singer</translation>
    </message>
    <message>
      <source>选择演唱者颜色</source>
      <translation>Choose singer color</translation>
    </message>
  </context>
  <context>
    <name>SingerManagerInterface</name>
    <message>
      <source>删除 {n} 位演唱者</source>
      <translation>Remove {n} singers</translation>
    </message>
    <message>
      <source>加载演唱者预设（{n} 位）</source>
      <translation>Load singer preset ({n} singers)</translation>
    </message>
    <message>
      <source>启用演唱者</source>
      <translation>Enable singer</translation>
    </message>
    <message>
      <source>工程中有会破坏歌词标注/导出序列的字符，已替换为全角：{names}</source>
      <translation>Characters incompatible with lyric markup or export were replaced with full-width forms: {names}</translation>
    </message>
    <message>
      <source>数据刷新异常</source>
      <translation>Could not refresh data</translation>
    </message>
    <message>
      <source>服务未就绪</source>
      <translation>Service not ready</translation>
    </message>
    <message>
      <source>添加演唱者 {name}</source>
      <translation>Add singer {name}</translation>
    </message>
    <message>
      <source>演唱者名称已自动修复</source>
      <translation>Singer names corrected</translation>
    </message>
    <message>
      <source>演唱者服务尚未初始化，请稍后重试</source>
      <translation>The singer service is starting. Try again shortly.</translation>
    </message>
    <message>
      <source>界面重建异常</source>
      <translation>Could not rebuild the interface</translation>
    </message>
    <message>
      <source>禁用演唱者</source>
      <translation>Disable singer</translation>
    </message>
    <message>
      <source>移动演唱者</source>
      <translation>Move singer</translation>
    </message>
    <message>
      <source>编辑演唱者 {name}</source>
      <translation>Edit singer {name}</translation>
    </message>
    <message>
      <source>设置演唱者分组</source>
      <translation>Set singer group</translation>
    </message>
    <message>
      <source>调整演唱者顺序</source>
      <translation>Reorder singers</translation>
    </message>
    <message>
      <source>；等 {count} 个</source>
      <translation> ({count} total)</translation>
    </message>
  </context>
  <context>
    <name>SugConcatDialog</name>
    <message>
      <source>拼接项目</source>
      <translation>Join projects</translation>
    </message>
  </context>
  <context>
    <name>SugConcatWorker</name>
    <message>
      <source>创建项目...</source>
      <translation>Creating project…</translation>
    </message>
    <message>
      <source>未能从任何 SUG 文件中读取到有效歌词数据。</source>
      <translation>No valid lyric data was found in any of the SUG files.</translation>
    </message>
    <message>
      <source>读取 {filename}</source>
      <translation>Reading {filename}</translation>
    </message>
  </context>
  <context>
    <name>TtmlDroppedFeaturesDialog</name>
    <message>
      <source>AMLL/TTML 文件的以下内容无法在 SUG 中修改，导出为 TTML 时将被丢弃：</source>
      <translation>These parts of the AMLL/TTML file cannot be edited in SUG and will be discarded on TTML export:</translation>
    </message>
    <message>
      <source>TTML 导入提示（Beta）</source>
      <translation>TTML import notes (Beta)</translation>
    </message>
    <message>
      <source>不再提示</source>
      <translation>Do not show again</translation>
    </message>
    <message>
      <source>知道了</source>
      <translation>Got it</translation>
    </message>
  </context>
  <context>
    <name>WaveformAdvancedDialog</name>
    <message>
      <source>Cividis（色弱友好）</source>
      <translation>Cividis (color-blind friendly)</translation>
    </message>
    <message>
      <source>Magma（暖色）</source>
      <translation>Magma (warm)</translation>
    </message>
    <message>
      <source>Turbo（彩虹）</source>
      <translation>Turbo (rainbow)</translation>
    </message>
    <message>
      <source>加载后自动检测</source>
      <translation>Auto-detect after loading</translation>
    </message>
    <message>
      <source>灰度</source>
      <translation>Grayscale</translation>
    </message>
    <message>
      <source>蓝黑</source>
      <translation>Blue and black</translation>
    </message>
    <message>
      <source>项目默认（Inferno）</source>
      <translation>Project default (Inferno)</translation>
    </message>
  </context>
  <context>
    <name>_CrashReporter</name>
    <message>
      <source>（本次连续捕获 {count} 个未处理错误，以下为最近一个）

{content}</source>
      <translation>{count} unhandled errors occurred in succession. The most recent is shown below.

{content}</translation>
    </message>
  </context>
  <context>
    <name>_FetchWorker</name>
    <message>
      <source>{name}: {count} 条</source>
      <translation>{name}: {count} entries</translation>
    </message>
  </context>
</TS>
