# GPTBot 1.8.0 Mac 验收记录

2026 年 12 月 24 日，Apple Silicon、macOS 27.2.1、本机 Codex 的 ChatGPT 登录。以下试验使用隔离目录和临时账号，没有访问私人录音、现有群记录或生产数据库。操作步骤见[会议助手手册](mac-1.8.md)。

## 可交付文件

- `dist/GPTBot.app` 版本 1.8.0，构建号 12。最低版本声明为 macOS 14。包含 Python 3.15.3、前端、SQLite、本地语音模型和七页 [PDF](GPTBot-Meetings.pdf)。使用本地签名，未作 Developer ID 公证。
- `dist/GPTBot-macOS-arm64.zip` 为 250,905,039 字节，与 `dist/SHA256SUMS` 同版。ZIP 的 SHA-256 为 `17c34f2d1aef720628134d5e4705d7b974d802e67c9ebac4aa69743e20047c01`。交付物在项目目录，未覆盖「应用程序」内的副本或发布到外部。
- `python -m macos.verify` 在带空格的目录重新解压、验签、检查模型、许可文件、私有文件排除、运行环境、下载文档、项目大文件与重启回滚。检查 141 个二进制文件、345 项动态链接，无需外部 Python 运行库。另比对服务、应用图标、说明文件、二进制及 ZIP 副本。独立启动测试创建了七个空群，初始屏幕操作权限全部关闭。
- 七页图解使用原生 WKWebView 测试截图。已逐页渲染检查，并核对中文可提取文本、目录和四处 Apple 官方帮助链接。应用内手册与项目 PDF 字节相同。

## 实机验收

| 场景 | 实际情况 |
| --- | --- |
| 本地语音 | 使用 [sherpa-onnx 发布的四人中文样本](https://k2-fsa.github.io/sherpa/onnx/speaker-diarization/models.html) 约 56.86 秒。WAV、48 kHz 双声道 AAC M4A、44.1 kHz 单声道 AAC 与 ALAC M4A、双声道 MP3 均成功转写，自动分出 4 组，首尾同一讲话人。打包版双声道 M4A 一次实测约 4.05 秒、10 段。 |
| 苹果编码与菜单 | 使用 Mac 自带的 Core Audio 将公开样本编码为单声道 44.1 kHz、64 kbps AAC 和 48 kHz 无损 ALAC，两种 M4A 都正确读出 4 组。AppKit 在单独进程中接收按键事件，验证 ⌘O 和 ⇧⌘O 分别触发普通选择和从「下载」选择的入口。通过应用标识找到本机的语音备忘录，未访问录音库。 |
| 短录音与英文 | 截取公开中文样本的前 7 秒，用应用内语音引擎分别自动估算和指定 1 人，都分成 1 组。另用上游[双人英文样本](https://github.com/k2-fsa/sherpa-onnx/releases/download/speaker-segmentation-models/2-two-speakers-en.wav) 34 秒，自动估算和指定 2 人均产出 15 段、2 组。时长校验另用 WAV 文件头验证半秒、6 小时的精确边界以及过短、过长拒绝逻辑。 |
| 从访达打开 | 用 macOS LaunchServices 指向临时签名副本。原生可执行程序使用发布版，临时网页仅额外加载测试登录和点击脚本。关闭时传入 M4A，登录后导入，运行中继续打开 MP3 并改选另一个群。同一应用进程的两个群各得到一份可校对记录，通过正常登录接口检查。 |
| 长录音 | 源码版用同一样本拼接 64 次得到 116,450,732 字节、3,639.084 秒 WAV。首段保存后暂停，重启服务，登录再续转。约 243.8 秒完成 656 段、4 组，64 次相同开场白都归到同一组。打包版另跑 682.328 秒样本，同样重启恢复，约 49.1 秒完成 122 段、4 组。两次均能回听末段，断点已清理，删除会议后源文件仍在。 |
| 一小时 M4A | 将同一公开样本拼接 64 次后用 AAC 编码为 44.1 kHz 单声道，32,798,792 字节，时长 3,639.084 秒。打包版在 9% 时暂停、重启服务并继续，247.6 秒完成，计时含上传和重启，不含制作样本。自动得到 653 段、4 组，64 次开场白都归到同一组。末段回放有效，删除会议后原件 SHA-256 未变。 |
| 跨段归属 | 首次压力测试出现多余的第 5 组，原因是两组声音同时与某一人较相似。改为同时比较整段各组声音，按整体相似度配对，允许出现新讲话人，疑似冲突的段落会提示复核。用相同的 13 个分块结果重放匹配，自动和指定 4 人均为 4 组，11 段提示「核对讲话人」。这个数字不代表全部误分。 |
| 单个发言人 | 源码版采用自动转写中一位发言人的 3 个片段。两名已登录 Codex 的实际成员独立回答，得到 147 和 149 个文本增量，引用仅来自片段 1、5、10，没有补造行动项。 |
| 多人协作 | 打包版将部分发言手动改成虚构交付事项，选两名发言人交给架构师和后端工程师。各自返回 195 和 173 个文本增量，均列出两条行动项，未选段落中的测试标记未出现在结果中。DOCX、XLSX、PPTX 可下载并通过 ZIP 完整性检查。 |
| 追问与切换范围 | 同一场会议生成双人纪要后，改用第 2 人发言单独提问，只引用片段 2。再单选第 1 人发言生成行动清单，只引用片段 1。两次分别得到 33 和 64 个文本增量。三份历史独立保留，删除会议后全部返回 404。文档另通过逐项 XML 解析。 |
| 原生界面 | 1180 × 778 完整走通导入、4 人分组、试听、校对模拟会议、勾选 3 人发言和 2 位整理成员、回听引用、三种实际下载、待办草稿与重开历史，确认未发出任务。680 × 540 验证至选择范围。下载时 WebKit 对测试目录打印过目标文件尚不存在的提示，三个文件均完整生成。 |
| 数据和异常 | 临时 SQLite 和 MySQL 覆盖未登录、跨用户、跨群、过期校对、单次取件、错误格式、片段范围、重启、恢复中断删除、暂停、取消、越界引用、导出和删除。原生交接用例检查来源被修改、符号链接及路径隔离。 |
| 从 1.7.0 升级 | 旧版内置服务创建临时 SQLite、两个账号和自定义群，写入一条历史测试消息。1.8.0 接手后成员数据、消息和账号均保留。新录音完成转写，另一账号不能访问。再次启动后可查看并删除会议，旧消息仍在。 |
| 校对与隔离回归 | 模拟长段插话、同一人被分成多组、缺少声音特征、录音列表延迟、退出后才完成的拖放和最终提交失败。现在按时间排序、提示重叠与不确定归属、只保留最后一次选件、保存时锁住校对栏。模拟落库失败后直接复用完成的文字，提交成功才删断点。单个或混合音频仍可显式当作普通附件。 |

样本可复现的是流程、格式支持和分块恢复。重复语音的结果不能当作真实会议准确率。数字、专名、抢话和相似音色需人工复核，单段只能标一个人。手册示例使用虚构姓名和人工替换的会议内容。未在用户的 iPhone 上执行隔空投送、iCloud 同步或实际拖出私人语音备忘录，也未验证全部 macOS 版本和最长 6 小时、1 GiB 的边界文件。

## 复测入口

本次 `SWARM_SPEECH_TESTS=1 SWARM_MYSQL_TESTS=1 python -m pytest -q` 通过 601 项，另有一条 Starlette 测试客户端弃用提醒。前端 37 项通过。生产构建、Ruff 及应用严格签名检查通过。开发环境准备见 [README](../README.md#从源码构建-macos-应用)。

```bash
npm --prefix frontend test
npm --prefix frontend run build
python -m pytest -q
python -m macos.verify
(cd dist && shasum -a 256 -c SHA256SUMS)
```

可选真实测试需先执行 `python macos/speech.py`、构建应用、安装测试用 FFmpeg，并把[公开中文样本](https://github.com/k2-fsa/sherpa-onnx/releases/download/speaker-segmentation-models/0-four-speakers-zh.wav)放在 `.runtime/meeting-qa/packages/0-four-speakers-zh.wav`，SHA-256 为 `bedf036caed208386c67b4ef4b11f83d74dd0d420b102163a1c33cd09cde7010`。对照当前 MySQL 测试配置，仅在可创建临时库的测试环境使用双库选项。真实整理和完整界面测试需要登录 Codex 并使用会员用量。模型回答、增量数量和时间会波动。

```bash
SWARM_SPEECH_TESTS=1 SWARM_MYSQL_TESTS=1 python -m pytest -q
python -m tests.meeting_finder
python -m tests.meeting_long --bundle --count 12
python -m tests.meeting_long --bundle --codec aac --count 64
python -m tests.meeting_live --bundle --followup
swiftc -parse-as-library -target arm64-apple-macos14.0 macos/MeetingImport.swift macos/tests/MeetingImportTests.swift -o .runtime/meeting-qa/MeetingImportTests
.runtime/meeting-qa/MeetingImportTests
swiftc -parse-as-library -target arm64-apple-macos14.0 macos/MeetingImport.swift macos/tests/MeetingMenuTests.swift -o .runtime/meeting-qa/MeetingMenuTests
.runtime/meeting-qa/MeetingMenuTests
swiftc -parse-as-library -target arm64-apple-macos14.0 macos/MeetingImport.swift macos/tests/MeetingUI.swift -o .runtime/meeting-qa/MeetingUI
python -m tests.meeting_ui --bundle --small --layout
python -m tests.meeting_ui --bundle
```

## 离线组件

语音引擎使用 [sherpa-onnx](https://github.com/k2-fsa/sherpa-onnx) 和 [ONNX Runtime](https://github.com/microsoft/onnxruntime)，通过 [SenseVoiceSmall](https://huggingface.co/FunAudioLLM/SenseVoiceSmall) 转写，使用 [pyannote segmentation](https://huggingface.co/pyannote/segmentation-3.0) 与 [3D-Speaker](https://github.com/modelscope/3D-Speaker) 区分声音。下载地址与固定哈希见 [macos/speech.py](../macos/speech.py)。许可和来源清单在应用包 `Contents/Resources/Service/speech/licenses/`。样本不会随应用分发。
