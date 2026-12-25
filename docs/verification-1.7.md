# GPTBot 1.7.0 Mac 窗口验收记录

2026-12-23 在 Apple 芯片 Mac 上验证。构建号 11，目标系统 macOS 14 及以上。开发环境使用 Conda 的 `codex-swarm`，应用内置 Python 3.15.3。交付文件在项目的 `dist/`。

## 测试范围

模型测试使用当前机器已登录 ChatGPT 的 Codex、临时管理员和独立数据库。测试程序创建一个真实的 AppKit 窗口，含随机编号、文本框、预览按钮、禁止操作的按钮和可滚动列表。测试入口只能指定本进程的这个窗口，使用与交付应用相同的原生截图、辅助功能、通信代码和包内服务。随机编号在画面中可见，没有写进提示词或提供给模型的控件描述。验收程序在结束后独立读取文本框、按钮触发次数和滚动位置。

**未向 GPTBot 授予其他应用的系统权限，未读取个人窗口。** 测试没有代替用户在 macOS 系统选择器中选窗，也未验证每种第三方应用的辅助功能兼容性。应用需要用户自行授权。测试窗口、自动批准测试内容的逻辑和测试账号均不在交付包内。

| 验收项 | 结果 |
| --- | --- |
| 已登录 Codex，按任务自动操作 | 识别随机编号 `3427CE`，填入项目名，预览按钮实际触发 1 次。重新识别确认预览结果，向下滚动后再次核实。4 次读取、3 次操作，结束后原凭据无法继续取图 |
| 原生蜂群中点名一位成员，逐次确认 | 识别 `40CA9E`。填写、预览、滚动分别生成确认卡。测试程序先检查控件、值和顺序，逐次批准，重复批准均返回 409。实际点击 1 次，输出与窗口一致 |
| Mac 应用内的 WebKit 界面 | 从关闭权限开始，设置成员、检查默认时长、选只读并停止。再以逐次确认发送任务，标出目标、放大预览、批准填写。包内界面回归验证「春季计划」确实出现在测试框，任务结束后共享栏消失 |
| 服务端隔离与停止 | 其他成员、会话、群、普通账号不能使用本轮授权。覆盖确认、拒绝、手动停止、删除成员、整轮中断、退出登录、超时、迟到画面、重复凭据均有测试 |
| 监督与任务时长 | 监督人可以在填写前暂停，只收到操作摘要。模拟时间验证 1、3、5 分钟边界和不另设分钟上限时的登录到期。成功的窗口操作会延长防卡死计时 |
| Mac 独立计时 | 不启动服务端计时器，单独给原生窗口授予 1 分钟权限。第 60.49 秒收到 Mac 停止通知，再用相同授权请求识别被拒绝。每次操作前也会检查截止时刻 |
| Mac 控件保护 | 同一控件编号只能使用一次。禁用、改名、原文字变化、无权限覆盖、密码框、疑似密钥、停止后读取均被拦截。文本框忽略写入时，即使系统返回成功也会通过回读识别异常 |

第一轮原生确认测试中，模型把确认请求写在聊天里后结束了任务。已改为明确要求通过工具发起确认。一次早期的界面测试未通过最终文字断言，当时没有保留足够回执来确定原因。后续增加了服务端步骤记录检查、独立读取测试控件和写后回读，多次复测通过。AppKit 测试按钮实际触发时有时返回缺少成功确认的系统回执，GPTBot 会标注系统未确认，阻止重复点击，交由成员重新识别画面。

本机首次加载系统文字识别有冷启动开销。一次自动测试中首次取图耗时约 16 秒，随后三次约 0.24 秒。这是该轮本机观测，不包含模型规划、网络和排队时间。

## 构建和回归

- 后端 558 项通过，覆盖 SQLite 和临时 MySQL 库。依赖项有一条 Starlette TestClient 的弃用警告。
- 前端 33 项通过，Vue 类型检查和 Vite 构建通过。
- 在临时目录用独立应用标识启动交付包副本，7 个岗位群均无初始消息，成员屏幕权限全为关闭，原生通道可用。
- 检查交付包及解压副本的本地签名、138 个二进制文件、329 项动态库依赖引用。40 个服务及前端文件与项目源文件、构建结果和 ZIP 一致。主程序、图标和版本信息与 ZIP 一致。内置运行环境、Office、PDF、大文件局部修改、冲突检测、重启回滚测试通过。
- `GPTBot-macOS-arm64.zip` 的 SHA-256 为 `adee1e758c99198eb56b3be9eb1cffcb0a9bb016f89b8469b2488a995f2c936a`。本地临时签名，未做 Apple 公证。

## 开发复测

从项目根目录运行。MySQL 测试使用项目的开发连接参数建立和清理临时库。没有 MySQL 时跳过第二条命令中的环境变量。

```bash
conda activate codex-swarm
SWARM_MYSQL_TESTS=1 python -m pytest -q
npm --prefix frontend test
./macos/build.sh
python -m macos.verify
python -m tests.screen_live
python -m tests.screen_live --ui
```

以下命令会实际使用本机 Codex 会员额度。每次产生新的随机测试内容。带 `--previews` 时开发测试程序会把自己的 WebKit 示例截图保存在 `.runtime/screen-qa/`，仅供验收和编写手册。

```bash
python -m tests.screen_live --live
python -m tests.screen_live --live --native --confirm
python -m tests.screen_live --live --ui --previews
```

原生控件与独立计时测试需要 macOS 14.4 或以上的图形会话。使用 `SCShareableContent.currentProcess`，只涉及测试程序自己的窗口。

```bash
mkdir -p .runtime/screen-qa
swiftc -target arm64-apple-macos14.0 macos/ScreenWindow.swift macos/tests/TestWindow.swift macos/tests/NativeSmoke.swift -o .runtime/screen-qa/NativeSmoke
.runtime/screen-qa/NativeSmoke
swiftc -target arm64-apple-macos14.0 macos/ScreenWindow.swift macos/ScreenChannel.swift macos/tests/TestWindow.swift macos/tests/WindowService.swift -o .runtime/screen-qa/WindowService
.runtime/screen-qa/WindowService dist/GPTBot.app/Contents/Resources/Service .runtime/screen-qa probe
```

[查看窗口共享指南](mac-1.7.md) · [查看原有功能验收记录](verification-1.6.md)
