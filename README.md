# 声迹

本地音视频转文字、听读与原声定位工具。

使用免费的 `faster-whisper` 在本机转写音频或视频，不调用任何付费 API。支持本地文件，也支持使用 `yt-dlp` 下载单个 YouTube 视频的音频后转写。

## 特点

- 完全本地转写，不需要 OpenAI API 或其他付费服务
- 支持 MP3、M4A、WAV、MP4、MOV、WebM 等常见格式
- 可以直接处理本地文件或单个 YouTube 地址
- 自动生成 TXT、SRT、VTT 和 JSON
- 可选的本地说话人分离，生成按人物发言合并的对话稿
- 自动检测语言，也可以手动指定中文、英文等语言

## 安装

在终端中运行：

```bash
cd /Users/lixingjuan/Documents/lxj/local-transcriber
python3 -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip
python -m pip install -r requirements.txt
```

首次转写某个模型时，会从 Hugging Face 免费下载模型文件。之后可以离线转写本地文件。

如果需要按说话人生成对话稿，还要使用免费 Hugging Face 账号完成一次登录：

```bash
hf auth login
```

登录前请先在
[`pyannote/speaker-diarization-community-1`](https://huggingface.co/pyannote/speaker-diarization-community-1)
页面同意模型的使用条件。Token 只用于免费下载模型，不会产生 API 费用。

## 使用本地文件

```bash
source .venv/bin/activate
python transcribe.py "/完整路径/视频.mp4"
```

音频文件（如 MP3、M4A、WAV）也可以使用同样的命令。

## 桌面客户端

安装依赖后，可以直接启动图形界面：

```bash
source .venv/bin/activate
python desktop_app.py
```

桌面客户端提供统一的音视频入口，支持拖放文件、粘贴视频网址、选择语言和
识别精度，以及可选的说话人区分。处理过程中会实时显示状态，完成后可以
在结果阅读页点击文本段落，直接跳转并播放对应的原声；播放时当前段落会
自动高亮。播放器支持调整倍速，并可将每个段落播放 1、2、3、5 遍或无限
循环；完成指定次数后会自动继续下一段。首页的“导入 JSON”可以重新打开
普通 JSON 或说话人对话 JSON；找不到原始媒体时，应用会提示重新
选择对应文件。也可以直接打开结果文件夹。所有识别仍然在本机完成。

完成转写或导入已有 JSON 后，应用会自动生成一条本地“转写记录”。首页和
结果阅读页都可以打开记录列表并快速切换；移除记录只会删除本地索引，不会
删除音视频或转写结果文件。

### 词汇与联想图谱

「词汇」页面以独立 SQLite 词库为单位管理数据。当前使用 ECDICT 基础版作为主要词库，
全局查词和单词详情只读取主要词库；内置《雅思词汇真经》保留 22 章及原书词序，作为可切换词库展示。

单词详情中的「联想图谱」读取本地欧路联想图谱，可查看相关词、词族和短语关系。
英语词根词缀记忆词典与词源词典作为详情扩充独立展示。应用不再使用 WordNet，
也不再提供搭配与例句、牛津搭配、个人搭配或词头查询功能。

查词和生词本共用词条详情中的「用法笔记」。可以输入或粘贴 Markdown，并用「归入词条」
把 `stands for` 这类词形关联到 `stand for` 的笔记。若从 Markdown 或 EPUB 正文点词，
笔记编辑器会带入识别到的原句，也可以手动输入或修改。

需要自动起草时，先安装并打开 [Ollama](https://ollama.com/download)，再运行
`ollama pull qwen2.5:3b` 下载模型。打开笔记编辑器并点击「生成双语例句」，
就可以让本地模型起草三条例句，每条英文下方附简体中文翻译。填写原句时，原句会排在第一条。
确认内容后点击「保存」。

### BBC Learning English

在 Mac 首页打开「BBC · 6 Minute English」或「BBC · Real Easy English」，选择节目并点击「加入听读」。
在列表中按住 ⌘ 点选多期，或按住 Shift 连选，即可按列表顺序批量导入。已导入的节目会跳过。
也可以从链接入口粘贴 BBC 的单集页面。声迹优先下载官方音频，在本机生成带时间轴的英文稿，
并在 iCloud Drive 已启用时保存手机听读副本。重复导入同一期会打开已有记录。

在 Mac 的 Finder 中打开「iCloud Drive/声迹/转写资料」，可以新建分类文件夹，并将整份节目资料拖入分类或子分类。
回到声迹后，「转写记录」会按实际目录层级显示。每层的节目按发布日期从新到旧排列，没有发布日期时用添加时间。

在 iPhone 或 iPad 上连接「iCloud Drive/声迹」，从「转写记录」逐级打开文件夹。
移动端与 Mac 使用同一套目录和排序规则。回到应用时会刷新，也可在记录菜单中手动刷新。
连接同一个「iCloud Drive/声迹」文件夹后，iPhone 和 iPad 会同步 iCloud 节目的播放位置与听完状态。
进度会在暂停、听完和返回 App 时同步，听读中也会定期更新。同步速度取决于 iCloud Drive。

在 iPhone 或 iPad 上长按原文或译文，调整选区后点「标记」。点书签图标查看列表，点一条标记从对应字幕开始播放，左滑可取消。
移动端每次只能选中一段原文或译文，也能查看和取消 Mac 创建的跨段标记。

打开同一份 iCloud 听力材料时，Mac、iPhone 和 iPad 会合并标记和取消记录。Mac 首次打开旧材料时会迁移已有标记并保留原始备份。
标记先保存在本机，打开材料、返回前台和听读期间会重试同步。仅保存在本机的材料不参与同步。

在听读页可以把每篇材料设为「未标记」「待复习」或「已掌握」。「转写记录」会显示学习状态，也可以筛出待复习的材料。
学习状态由你手动设置。iCloud 材料的学习状态在 Mac、iPhone 和 iPad 间同步，本机材料的学习状态保存在当前设备。

听读页的播放模式菜单可开启「顺序播放下一条」；当前音频结束后会按侧栏中的记录顺序自动播放下一条，到列表末尾停止。
在 iPhone 听读页点「打开 BBC 练习题」可直接预览 PDF。首次打开需要联网，下载后的练习题保存在手机上，可以离线再次查看。
「BBC 资料」中的原稿和视频链接在浏览器中打开。

### 生成可双击启动的 macOS 应用

```bash
./macos/build_app.sh
```

生成后，双击 `dist/声迹.app` 即可启动，不会显示终端窗口。
这个轻量应用会复用项目目录中的 `.venv`，因此移动项目目录后，需要重新运行
上面的构建命令。也可以把音视频文件拖到应用图标上打开。

想从 Spotlight 找到应用，可运行 `./macos/build_app.sh --install`，安装或更新到
`/Applications/Shengji.app`。简体中文系统会显示本地化名称「声迹」。

### Mac 笔记离线朗读

在 EPUB 或 Markdown 阅读区的语音菜单中选择「系统语音」或「自然朗读（离线）」。
声迹会记住选项。选用自然朗读后，打开笔记时会提前加载 Qwen，播放时会预生成后续段落。

自然朗读需要 Apple 芯片 Mac。首次配置时，在项目目录为 MLX 建立独立的 Python 环境。

```bash
.venv/bin/python -m venv .build/qwen-tts-venv
.build/qwen-tts-venv/bin/python -m pip install --upgrade pip
.build/qwen-tts-venv/bin/python -m pip install 'mlx-audio==0.6.13'
```

用 Hugging Face CLI 下载一次约 3.08 GB 的模型。

```bash
.venv/bin/hf download mlx-community/Qwen3-TTS-12Hz-1.7B-CustomVoice-8bit \
  --local-dir "$HOME/Downloads/Qwen3-TTS-12Hz-1.7B-CustomVoice-8bit"
```

模型也可以放在 `~/Library/Application Support/本地音视频转文字/Models/` 下面。
配置完成后，文本和音频都在本机处理。

## iOS 手机 App（本地自用）

iOS 项目位于 `iOSApp/Shengji.xcodeproj`。在 macOS 上安装 Xcode 后，可以从项目根目录构建面向 iPhone 的 Debug App：

```bash
xcodebuild \
  -project iOSApp/Shengji.xcodeproj \
  -scheme Shengji \
  -configuration Debug \
  -sdk iphoneos \
  -destination 'generic/platform=iOS' \
  -derivedDataPath .build/device \
  CODE_SIGNING_ALLOWED=NO \
  build
```

构建产物位于 `.build/device/Build/Products/Debug-iphoneos/Shengji.app`。该命令生成未签名的开发构建，不能直接安装到 iPhone；要安装到自己的设备，需要在 Xcode 中配置 Apple 开发者签名，然后选择连接的 iPhone 并构建/运行，或使用相应的签名方式导出安装包。

App 图标资源在 `iOSApp/Shengji/Assets.xcassets/AppIcon.appiconset`。修改图标或资源目录后，需在 Xcode 项目的 **Build Phases → Copy Bundle Resources** 中确认包含 `Assets.xcassets`。成功构建后，可检查 `.app` 包含 `Assets.car`，确认资源已被编入。

如果 Xcode 构建报 Swift 宏插件启动失败（例如 `sandbox_apply: Operation not permitted` 或 `SwiftUIMacros.StateMacro`），通常是构建环境阻止了 Xcode 的编译插件；在允许 Xcode 子进程正常运行的终端/开发环境重试，不要据此直接判断为 Swift 源码错误。

## 按说话人生成对话稿

```bash
python transcribe.py "视频.mp4" --dialogue
```

如果已知视频中有两个人，明确指定人数通常更稳定：

```bash
python transcribe.py "视频.mp4" --dialogue --speakers 2
```

连续属于同一个人的内容会合并为一个段落，最终使用“说话人 1”、
“说话人 2”等默认名称，不需要手动填写人物姓名。对话稿正文不显示时间戳。

## 使用 YouTube 地址

```bash
source .venv/bin/activate
python transcribe.py "https://www.youtube.com/watch?v=Ts85OjXMtpc"
```

这会把音频保存在 `downloads/`，再在本机进行转写。请只下载你有权下载和使用的内容，并遵守网站条款。

如果 YouTube 要求登录，可以先在浏览器中手动下载视频，再按“使用本地文件”的方式转写。

## 输出

默认会在 `output/` 下按音视频名称创建一个独立文件夹，并在其中生成四个文件。
例如转写 `访谈.mp3` 时，结果会保存到 `output/访谈/`：

- `.txt`：纯文字
- `.srt`：常见字幕格式
- `.vtt`：网页字幕格式
- `.json`：包含时间段和识别信息的结构化结果；顶层 `chapters` 字段为可选章节列表，未分章时为 `null`

使用 `--dialogue` 时，还会生成：

- `.dialogue.txt`：按说话人分段的纯文本对话稿
- `.dialogue.md`：按说话人分段的 Markdown 对话稿
- `.dialogue.json`：保留说话人和内部时间信息的结构化结果

## 常用选项

```bash
# 明确指定中文
python transcribe.py "视频.mp4" --language zh

# 更快但准确率略低
python transcribe.py "视频.mp4" --model base

# 更准确但更慢、占用更多磁盘和内存
python transcribe.py "视频.mp4" --model medium

# 自定义结果的上级目录（仍会按音视频名称创建子文件夹）
python transcribe.py "视频.mp4" --output-dir "/完整路径/转写结果"
```

默认使用 `small` 模型，是速度和准确率之间较稳妥的选择。整个识别过程使用 CPU，不会产生 API 费用。

## 测试

核心功能测试不需要下载模型：

```bash
python -m unittest discover -s tests -v
```

## 许可证

本项目使用 [MIT License](LICENSE)。
