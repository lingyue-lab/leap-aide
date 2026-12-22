---
title: 更新日志
---

<div align="center">

[English](CHANGELOG.md) | **中文**

</div>

# 更新日志

本文件记录 LeapAide 的所有重要变更。

格式遵循 [Keep a Changelog](https://keepachangelog.com/zh-CN/1.1.0/)，版本号遵循 [语义化版本](https://semver.org/lang/zh-CN/)。

## [Unreleased]

### Added

- **Agent Bus 面板** —— 侧边栏新增入口，列出 GateAura 服务中注册的 MCP target，展示每个 target 的探测状态与本地最近工具调用，并通过自动 ensure 的 `agent_bus` MCP 条目把 Hermes 连接到 agentgateway。主区域展示 Agent Bus API 与网关 URL 的健康状态以及受管网关条目。GateAura 侧只读：网关条目写入本地 `mcp_servers` 配置，并在首次激活面板时重新加载一次 MCP 运行时，因此全部目录 target 无需手动编辑 `config.yaml` 即可经由网关使用。
- **折叠卡片上的实时 Token 计数** —— 回复流式生成期间，reasoning 卡片会在 chevron 旁边显示实时 token 数（"`42 toks`"），不用展开卡片也能看出 agent 还在干活。这个数字由浏览器按实时收到的 reasoning 文本统计，因此与所见同步，并且在 reasoning 一结束就立刻消失——正文开始或模型调用工具时——而不是一直挂着。它属于它所描述的那条消息，因此不会显示到别的消息上。tool 卡片则有意不显示任何数字：工具输出是一次性到达的，没有可观察的增长过程。它是近似值，不是服务商侧的精确用量：服务商只在一轮流的最后一个 chunk 上给出精确 token 数。回复一结束，数字也会消失。

### Changed

- 发布说明不再硬折行：渲染器把更新日志的散文接成一段一行、一个列表项一行，发布说明因此铺满页面宽度，而不是停在更新日志的列宽上。
- 仓库里的 Markdown 也不再硬折行：所有文档改为一个段落一行、一个列表项一行。
- 发布页上的语言标签改为标题：折叠条默认用正文字号，"English" 与 "中文" 看着像说明文字上方的题注，而不是它们本来的小节标题。
- **运行时镜像缩小到原来的三分之一** —— `leap-aide-runtime` 从约 5.9 GB 降到约 1.9 GB，压缩后的下载体积从约 2.5 GB 降到约 0.9 GB。runtime 阶段不再从 testing 阶段派生：在后一层里删除文件只会写下白障，编译工具链、Node.js、Playwright 的 headless shell、SDK 的 `.git` 仓库和 Electron 应用仍然留在发布出去的层里。现在 runtime 阶段从一个干净的 base 起步，只拷贝服务端真正会读取的路径。
- 镜像不再携带 Playwright 的 headless shell、220 个 Chromium 语言包中的 218 个（只保留 `en-US` 与 `zh-CN`）、Widevine DRM 插件、electron 下载缓存，以及 573 份用不到的 Google API discovery 文档。`ffmpeg` 以不安装可选依赖的方式装入，用不到的字体集也已移除。
- 每日构建与发布构建的 workflow 现在会把逐层体积报告写进 job summary，不用在本地重新构建就能发现体积回退。
- 后端 CI 套件现在以 `--batch-size=20` 运行：136 个测试文件合并为 7 个 pytest batch，会话级 testing server 因此只启停约 7 次而不是约 136 次。本地运行仍保持默认批大小 1。
- 默认工作区移入唯一的挂载卷：`docker-compose.yml` 与镜像 entrypoint 现在把 `HERMES_WEBUI_DEFAULT_WORKSPACE` 默认为 `/home/leap-aide/default-workspace`，工作区因此持久化在 `~/.leap-aide-home` 中，宿主机无需第二个挂载卷即可访问。README 也不再描述旧的 `~/.hermes` + `~/.hermes_workspaces` 双挂载。

### Fixed

- Workspaces Panel 的 git 历史现在在属主不一致的目录上也能工作：后端每次 git 读取都按调用注入 workspace 路径作为 `safe.directory`，分支与提交历史直接显示，无需先手动执行 `git config --global --add safe.directory`。
- 后台委派（子 Agent）的完成摘要不再在会话仍在回复时被静默丢弃：事件会先留在队列中，等当前这一轮结束后再作为独立的一条摘要回复送达。
- 跑得比空闲超时更久的后台委派现在也能把结果汇报回去：会话的完成轮询器在该会话还有未完成的委派时不再提前退出，并且总是先把共享队列取空再做退出判定，迟到的摘要会被正常送达，而不必等服务重启。
- 审批卡片在已被答复之后不再"复活"：推送出来的审批事件现在带一个 id，实时审批、应答接口与回放过滤器共用同一个 id，因此已答复的卡片会在回放时被丢弃，而不是在刷新或重连后重新出现。点击一个审批早已死掉的卡片现在会如实上报"未生效"，也不会为 Agent 从未收到的命令写入会话级允许列表。
- 把会话切到 YOLO 模式时不再谎称命令被拒绝：该切换会自动批准待处理的审批，因此卡片现在以"已由 YOLO 批准"的方式关闭，而不是弹出"本次审批已超时、命令未被允许"的提示；真正超时的审批仍然照常提示超时。
- 审批提示重新回到聊天里：此前每次审批查询用的都是裸的 WebUI 会话 id，而 Agent SDK 以带前缀的 `agent:main:webui:dm:<session_id>` 作为审批状态的键，SDK 于是只返回 `pending_approval` 而从不推送流事件，卡片也就不会出现。现在注册与所有读取方都使用这同一个键。
- YOLO 模式在服务重启后继续生效：加载会话时会把持久化的审批模式重新应用到 Agent 运行时，重启后仍显示 YOLO 的会话不再退回智能审批、弹出审批卡片。
- 停止会话后，后台委派不再把它重新唤醒：选择"立刻停止所有"之后，仍在跑的子任务会被中断，其结果也被丢弃而不会作为新的一轮投递回来，因此已取消的会话会保持取消状态。 侧边栏现在可以单独中止某个 subagent：每个正在运行的委派子代理旁边有一个中止按钮，点一下只中断那一个子代理，它已产生的部分结果仍会照常投递回父会话。当你手动中止某个子代理时，父会话会明确知道这是用户主动操作而非失败，因此不会把刚被你中止的子任务再派发一遍。停止操作现在有三个明确的作用域：Stop 按钮只中断当前回合，子代理继续运行且结果照常投递；侧边栏按钮只中止一个子代理；新增的"立刻停止所有"菜单操作会标记会话已停止、中断主回合与所有正在运行的子代理，并丢弃它们的结果。
- 打开子 Agent 会话时不再丢失最新消息：委派产生的子会话继续留在内存缓存中，但每次读取都会校验一条轻量的 `state.db` 水位线，只有子进程写入后才重新加载；同时会话刷新不会再用更短的后端快照覆盖当前实时转写。恢复已结束的会话时会清除其结束状态，清理与状态展示不再把它当作已完成。此前子 Agent 会话视图里最后一条 terminal 工具调用在 `refreshFromBackend: checking stream` 之后自行消失，正是由此造成。
- `scripts/ctl.sh start-docker` 现在在 `/home/leap-aide`（`docker-compose.yml` 实际挂载的路径）上校验属主：此前 postflight 在容器内 touch `/workspaces/.uid_probe`、在宿主机 stat `~/.hermes_workspaces/.uid_probe`，这两个路径都不再是挂载点，于是在 Linux 上检查必然在 30 秒后超时、启动以失败告终。
- WebSocket 回放订阅不再泄漏每连接的坑位：服务端在消费到流关闭哨兵时回收该会话的坑位（若流已关闭，`ReplayableStream.subscribe()` 会立即写入哨兵）；每连接限额只对尚未订阅的会话生效，因此已订阅的会话即使在坑位全满时也能重订自己的坑位，流已结束的过期残留条目也会被回收；前端现在在流结束时（包括 `cancel`）真正发送 `unsubscribe_replay`，而不是只清理本地状态；订阅被拒时展示后端的真实错误信息，而不是误导性的 "Connection lost" 卡片——那会让用户去排查一次从未发生的断连。

## [0.1.0] - 2026-11-09

首个公开发布版。聊天前端配一套共享且可观察的浏览器桌面，另有工作区文件浏览、定时任务，以及对主流 LLM 提供商的一键接入。

### Added

- **基于 WebSocket 的流式聊天** —— 工具调用与思考过程随到达随渲染；输入区页脚集成了模型、推理力度、个性、Skills 与 Workspace 选择器。
- **共享且可观察的浏览器桌面** —— 一套常驻的 Chrome 桌面为所有会话提供支撑，观察者窗口实时显示它，你可以观察 Agent 的行为，也可以人工完成登录（短信验证码、手机 App），而不必把 Token 浪费在注定失败的登录尝试上。并发会话之间仍然隔离：每个会话只拥有自己的标签页，接待员会拒绝它触碰别人的标签页。
- **统一的模型标识** —— 所有模型统一标识为 `@provider:model`，同一个模型经由不同提供商接入时不会被混淆。
- **带实时刷新的提供商目录** —— 模型选择器只展示你真正配置过的提供商，保存时即校验密钥，被拒绝的密钥会明确报错，而不是等到聊天时才失败。
- **可配置的默认模型** —— 在设置中指定默认模型，它会写入当前 profile 的 `config.yaml`，并用于新建会话。
- **定时任务** —— 按计划运行会话，可单独指定模型、Workspace、技能与工具集。
- **镜像内置 GitHub CLI** —— `gh` 与 `gh token` 扩展随运行时镜像一起发布，Agent 可以直接执行 `gh pr`、`gh issue`、`gh api`。
- **桌面端拼音输入** —— fcitx5 输入法 profile 会预置 `keyboard-us` 与 `pinyin`，`Shift+Space` 即可切换到中文。
- **由更新日志生成双语发布说明** —— GitHub Release 页面由 CI 任务从 `CHANGELOG.md` 与 `CHANGELOG.zh-CN.md` 的 `## [x.y.z]` 小节渲染而成，发布页与更新日志因此不会漂移。正文带有可点击切换的语言头部。

### Changed

- 容器用户现在与宿主机用户对齐，容器内写出的文件归属于你自己。
- 提供商密钥门槛在首次启动时即展示，而不再需要先去设置页转一圈；同时删除了已无人使用的 onboarding API。
- Markdown 渲染：表格各列对齐，嵌套在另一个围栏里的代码块不再把一条回复拆成两个代码框。
- `docs/` 与仓库根目录下的双语配对，现在会在 CI 中检查结构与正文是否漂移。

### Fixed

- 冷启动后的第一轮对话不再要等待几十秒；模型目录、MCP 发现与工具定义改为在启动阶段预热，而不是在请求路径上。
- 加载模型目录时选择器不再卡住页面，切换面板也保持响应。
- 容器启动期间的首屏加载不再失败；socket 一进入监听状态，服务端就开始应答。
- Docker bind mount 属主不匹配时，Workspace 的文件创建/保存/删除不再失败；各编辑器的保存反馈也统一了。
- 添加 Workspace 的路径输入框现在有了可用的自动补全。
- 欢迎态输入框会应用你选择的 Workspace，`HERMES_WEBUI_DEFAULT_WORKSPACE` 也会被正确遵守。

### Docker

拉取发布的镜像并启动服务：

```bash
podman pull ghcr.io/lingyue-lab/leap-aide-runtime:0.1.0
bash scripts/ctl.sh start-docker -f docker-compose.mono.yml ghcr.io/lingyue-lab/leap-aide-runtime:0.1.0
```

仅构建 `linux/amd64` —— arm64 主机需要模拟执行。`:latest` tag 也指向本次发布，`docker-compose.yml` 的默认镜像即为固定的 `0.1.0` 镜像。
