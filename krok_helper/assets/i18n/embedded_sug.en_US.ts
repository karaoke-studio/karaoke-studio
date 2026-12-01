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
    <name>_FetchWorker</name>
    <message>
      <source>{name}: {count} 条</source>
      <translation>{name}: {count} entries</translation>
    </message>
  </context>
</TS>
