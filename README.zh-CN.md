---
title: LeapAide
---

<div align="center">

[English](README.md) | **中文**

</div>

# LeapAide — Your agent for the next leap.

LeapAide 是一个开箱可用的智能体，可一键接入业界主流的 LLM 提供商。智能体当前基于 [Hermes Agent](https://hermes-agent.nousresearch.com/) 框架开发，提供自托管的 Web 浏览器界面，因此 LeapAide 具备所有 Hermes Agent 的能力，Hermes CLI 能做到的一切，都可在 LeapAide  里完成。

项目后端基于 Python  标准库（无 Web 框架），前端为 React 18 + TypeScript + Vite，遵循 Material 3前端设计规范。

界面为三栏布局，主界面左侧边栏用于会话与导航，中间是聊天区，右侧是工作区文件浏览。模型、工作区选择等控件位于**输入区页脚**；所有设置与会话工具集中在**配置中心**（入口在侧边栏底部）。

<img alt="LeapAide —— 三栏布局" src="docs/images/ui-overview.png" width="1200" />

---

## 为什么使用 LeapAide

相对于业界其它开源 Agent，LeapAide 在目标上有着显著区别：

- 提供开箱可用的智能体 Web App，提供极致流畅、丝滑的用户体验。
- 解决业界智能体使用过程的痛点，比如 Web 浏览器使用过程中登录认证繁琐等。
- 通过扩展(工具、Skill 等)针对线上基础软件诊断场景(LLVM、JDK、操作系统、K8S等)进行能力增强，为线上 IT 系统提供强大、可靠的故障诊断能力。

LeapAide 整体 Web App 架构方案追求精简，UI 方案也追求符合使用直觉，提供极致丝滑的用户使用体验。

针对业界智能体使用过程的痛点，LeapAide 也提供了针对性的解决方案。比如，很多 AI 任务会使用第三方 Web 系统，一方面，这些 Web 系统往往会有着短信验证、手机 App 验证等复杂的登录机制，导致 AI 无法进入 Web 系统，另一方面，AI 如何使用 Web 系统对用户也不透明，用户无法实时跟踪 AI 在 Web 系统中进行了哪些操作，从而影响用户收集现场任务信息，导致最终的决策错误。LeapAide 提供了一个所有 LLM Session 均可使用的共享浏览器桌面环境，如果 LLM Session 中的任务涉及的网站需要登录认证，用户可以在观察窗口提前打开页面，人工使用微信、手机进行认证登录，这些操作产生的 Cookie 信息会被系统保留下来，这样后续 Agent 在自动化访问网站时就无需浪费 Token 进行各种注定会失败的登录尝试。另外，观察者窗口中也会实时显示 Web 浏览器的跳转变化，从而确保用户能够实时掌握现场的第一手信息。

众所周知，线上 IT 系统依赖大量的基础软件，比如 LLVM 编译器、JDK 运行时、操作系统、K8S 集群管控系统等，很多线上 IT 故障都是来自于这些基础软件的错误。这些问题的诊断排查面临着很多障碍，比如网络环境隔离（线上系统高度敏感，往往权限受控且无法访问外网）、基础软件复杂且不透明（多为大型复杂开源软件，需要相关领域专家维护）等。项目提供专业工具、Skill、MCP 及上下文背景知识库等系统扩展，提供线上IT系统的故障诊断排查能力。

---

## 功能特性

### 聊天 ###
- 基于 WebSocket 的消息流式实时传输展示。
- 消息展示包括工具调用、思考/推理过程等详细轨迹信息。
- 聊天输入框底部支持模型选择、推理力度选择、个性选择、Skills 选择、Workspace 选择。
- 聊天输入框支持文字/语音输入，用户可以取消当前轮次对话。
- 聊天输入框底部可以展示 Token 统计、上下占比，并支持自动/手动触发上下文压缩。
- 聊天输入框底部支持 Manual/Smart/YOLO审批模式切换，并可以管理审批规则。
- 聊天进行过程中，用户可以根据配置选择中断、排队等待、Steer（在对话过程中见缝插针插入消息）当前轮次对话。
- 用户可以通过配置接入 OpenAI、Anthropic、Gemini、DeepSeek、GLM、KIMI 等主流LLM提供商。
- 支持通过 `slash /` 调用 Skill 和内部命令。

### 会话 ###
- 支持会话的创建、删除、重命名、搜索。
- 所有会话在左侧边栏按照 Workspace聚合分组展示。
- 支持会话的置顶，置顶后该会话会排在列表顶部。浏览器桌面由所有会话共享，并在观察者窗口中实时显示，用户可以通过它操作、监视浏览器的行为。
- 主 Agent 会话根据对话内容，自主决策是否生成子 Agent 会话，子 Agent 会话创建后，主 Agent 会话会有图标呼吸闪烁提示，并可以点击切换到子 Agent 会话。

### 定时任务 ###
- 支持定时任务的创建。
- 定时任务创建支持用户选择模型、Workspace、技能、上下文来源、工具集。

### 其它 ###
- 支持用户搜索、上传技能。
- 支持技能的浏览、编辑。
- 支持 Workspace 的创建、浏览，如果 Workspace 是 git 目录，可以展示最近的 git 历史。
- 支持 Web Shell。
- 支持 Dark/Light 外观风格切换。
- **Agent Bus 面板：** 浏览 GateAura 服务管理的 MCP target 与 A2A agent，查看每个 MCP target 的探测状态与本地最近工具调用，并通过自动 ensure 的 `agent_bus` MCP 条目把 Hermes 连接到 agentgateway。主区域展示 Agent Bus API 与网关 URL 的健康状态、受管网关条目以及本实例的 A2A 入站状态与注册控制；MCP Target 严格保持只读（ADR-004）。通过 `AGENT_BUS_BASE_URL` 与 `AGENT_BUS_TOKEN`（GateAura Admin Token，或 `lsb_...`/`uss_...` 形式的 Management/UI 会话令牌）配置。网关 URL 默认取同一主机的 `8788` 端口；需要时用 `AGENT_BUS_GATEWAY_BASE_URL` 覆盖。`AGENT_BUS_GATEWAY_HOST` 是可选的固定 Host 回退项，仅当 gateway 不会按 target 重写 Host 时需要；`AGENT_BUS_TIMEOUT_S` 可选。A2A 入站（在 sidecar 与 mono 两种拓扑下配置 `AGENT_BUS_BASE_URL` 与 `AGENT_BUS_TOKEN` 后自动启用，发布 `${A2A_PORT:-9900}` 且保持 `8642` 不发布）需设置 `A2A_PUBLIC_URL` 指向本实例对外可达地址以完成向 GateAura 的自注册（可通过 `AGENT_BUS_A2A_ENABLED` 与 `AGENT_BUS_A2A_AUTO_REGISTER` 控制开关；可通过 `A2A_TOKEN` / `A2A_PEER_TOKENS` 与 `AGENT_BUS_A2A_AGENT_NAME` 覆写凭证与实例名，未配置时会在 `HERMES_HOME` 下自动生成 `.a2a_token` 与 `.a2a_agent_id`；可通过 `A2A_MAX_PINGPONG_TURNS`（默认 `5`；`0` 表示不限；正整数 `N` 表示上限 `N`）与 `A2A_REPLY_TIMEOUT`（默认 `300` 秒）调整多轮行为）。容器收到 `SIGTERM` 优雅停止时会以有限超时主动向 GateAura 注销。若 GateAura 端点使用私有 CA 签发的证书，把 `AGENT_BUS_CA_FILE` 指向其根证书 PEM（推荐：容器内的 `/home/leap-aide/.certs/rootCA.pem`——home 位于 `leap-aide-home` 卷中，若宿主机工具需要该文件，用 `podman cp <容器>:/home/leap-aide/.certs/rootCA.pem .` 取出）；该证书在系统信任之外追加信任，且只作用于 GateAura 客户端。
- **共享浏览器桌面：** 默认启用（`HERMES_GLOBAL_DESKTOP=1`）；在低内存无桌面部署场景下可设为 `HERMES_GLOBAL_DESKTOP=0` 以关闭。

---

## 快速开始

### Docker 方式(推荐) ###

发布的镜像是 `ghcr.io/lingyue-lab/leap-aide-runtime:0.1.0`，仅提供 `linux/amd64` —— arm64 主机需要模拟执行。

Web App 启动运行：

```bash
# Run the service as the invoking user's UID/GID — for rootless execution
# (a normal, unprivileged account running the script)
bash scripts/ctl.sh start-docker -f docker-compose.mono.yml ghcr.io/lingyue-lab/leap-aide-runtime:0.1.0
# Run the service as the given UID/GID — for rootful execution (sudo or the
# root account running the script)
WANTED_UID=1000 WANTED_GID=1000 bash scripts/ctl.sh start-docker -f docker-compose.mono.yml ghcr.io/lingyue-lab/leap-aide-runtime:0.1.0
# Rootful execution as a dedicated host account — created if missing (root only)
bash scripts/ctl.sh start-docker -f docker-compose.mono.yml --service-user leap-aide ghcr.io/lingyue-lab/leap-aide-runtime:0.1.0
# compose down
bash scripts/ctl.sh stop-docker -f docker-compose.mono.yml
```

Docker 容器启动成功后，用户直接访问 [http://localhost:8787](http://localhost:8787) 即可使用系统。默认登录密码为 `lingyue-lab`。

当前配置让两个容器共享一个命名卷 `leap-aide-home`（在每个 compose 文件的顶层声明一次），并挂载到 `/home/leap-aide`。这一个持久化 home 承载全部运行数据——hermes 状态位于 `/home/leap-aide/.hermes`，另有会话数据和默认工作区 `/home/leap-aide/default-workspace`——确保服务重启能够正常恢复。它没有对应的宿主机目录：本机环境和 LeapAide 的数据交换通过容器进行（`podman cp`、容器终端，或 WebUI 自带的文件工具）。

容器启动时会把容器内 home 的所有者对齐到 `WANTED_UID`/`WANTED_GID`，因此两个容器与 Workspace 的文件创建、保存都一致使用执行者的 UID/GID。`scripts/ctl.sh start-docker` 会自动使用执行者的 UID/GID；直接使用 `docker compose up` 时，若宿主机用户不是 1000:1000，请设置 `WANTED_UID=$(id -u) WANTED_GID=$(id -g)`。

`--service-user NAME` 是 rootful 场景下 `WANTED_UID`/`WANTED_GID` 的替代写法：它把容器内服务映射到指定宿主机账户的 UID/GID，账户不存在时会自动创建（仅限 root、Linux）。容器内的用户名仍然是 `leap-aide`，变化的只是数字 UID/GID。该选项要求 rootful 引擎——rootless podman 会把容器 uid 固定为执行者——优先级高于 `WANTED_UID`/`WANTED_GID`，home 的所有者会在容器启动时由入口脚本重新对齐。

镜像内置 GitHub CLI(`gh`)以及 `gh token` 扩展，Agent 可以直接执行 `gh pr`、`gh issue`、`gh api` 等命令，也可以用 `gh token generate --app-id <id> --key <private-key.pem> --installation-id <id>` 签发短期有效的 GitHub App installation access token。在容器终端里执行一次 `gh auth login` 即可完成认证；凭据保存在 `GH_CONFIG_DIR=/home/leap-aide/.hermes/gh`，即持久化的 `leap-aide-home` 卷内（该卷在容器重启、镜像重建后依然保留），因此凭据同样有效。也可以在 `docker compose up` 之前导出 `GH_TOKEN`，通过环境变量传入令牌。

更多详细配置见 `docker-compose.mono.yml`（单容器）与 `docker-compose.yml`（sidecar），用户可根据需要更改发布端口以及更改系统配置。系统的配置全部通过环境变量进行。

构建 Docker 镜像：

```bash
./scripts/build.sh --docker-image leap-aide-runtime:X.Y.Z
```
> [!NOTE]
> 当前 `scripts/build.sh` Docker 镜像构建仅支持 buildah(version >= 1.24)。

如果网络环境不稳定，用户可以通过下面的 MIRROR 配置加速构建过程。如果你配置了 HERMES_AGENT_REPO_URL 为内部 Git 仓库来加速 Hermes Agent SDK 的 Git Clone，则需要将 BUILD_GIT_IDENTITY_KEY_FILE 指向你的Git私钥，该 Git  私钥通过`--mount=type=secret`的方式被使用，具体内容不会泄漏进 Docker 镜像，没有安全风险。HERMES_AGENT_REPO_URL 为空时，会使用 github 的 https 地址来克隆 Hermes Agent SDK，无需配置 BUILD_GIT_IDENTITY_KEY_FILE。

```bash
export BUILD_APT_MIRROR="http://mirrors.tuna.tsinghua.edu.cn/ubuntu"
export BUILD_PIP_INDEX_URL="http://pypi.tuna.tsinghua.edu.cn/simple"
export BUILD_NPM_REGISTRY="https://registry.npmmirror.com"
export BUILD_PLAYWRIGHT_DOWNLOAD_HOST="https://registry.npmmirror.com/-/binary/playwright"
# Base URL serving the gh-token release assets; defaults to https://github.com
export BUILD_GH_TOKEN_DOWNLOAD_HOST="https://github.com"
# Must end with slash
export BUILD_ELECTRON_MIRROR="https://registry.npmmirror.com/-/binary/electron/"
export BUILD_ELECTRON_BUILDER_BINARIES_MIRROR="https://registry.npmmirror.com/-/binary/electron-builder-binaries"

export BUILD_GIT_IDENTITY_KEY_FILE="$HOME/.ssh/id_ed25519"
export HERMES_AGENT_REPO_URL="ssh://git@<path-to-your-internal-mirror-repo>/hermes-agent.git"
export HERMES_AGENT_COMMIT="fcbd1076a93841fa88855acce810e342a5b78101"
```

SDK 的 commit pin 默认取自仓库根目录的 [`.build.env`](.build.env)。像上面这样 export 会覆盖该默认值；把 `.build.env` 里那一行注释掉则构建不带 pin，SDK 安装会跟随其克隆来源仓库的默认分支。同一个文件里还存放构建期 npm warmup 使用的 Playwright 回退版本。

除了上述镜像，用户也可以自行添加 HTTP_PROXY HTTPS_PROXY NO_PROXY 环境变量来加速安装过程。

### 主机方式 ###

主机环境的启动方式如下

```bash
# install all deps
bash ./scripts/install.sh --deps-only

# build frontend into static/ + pre-compile backend
bash ./scripts/build.sh

# start server + hermes gateway
bash ./scripts/ctl.sh start

# check health
bash ./scripts/ctl.sh status
```

打开 [http://localhost:8787](http://localhost:8787) 即可访问。

> [!NOTE]
> 引导脚本不支持原生 Windows。请使用 Linux、macOS 或 WSL2。

## 测试

参见 [docs/testing.zh-CN.md](docs/testing.zh-CN.md)。

---

## 架构

参见 [docs/architecture.zh-CN.md](docs/architecture.zh-CN.md)。

---

## 发布

参见 [docs/release.zh-CN.md](docs/release.zh-CN.md)。

---

## 参与贡献

参见 [CONTRIBUTING.zh-CN.md](CONTRIBUTING.zh-CN.md)。

---

## 致谢

LeapAide 项目最早脱胎于 [hermes-webui](https://github.com/nesquena/hermes-webui) 项目，当前也保留了很多 hermes-webui 的代码，但由于项目目标不同，目前2个项目分叉越来越远，LeapAide 未来也没有同步 hermes-webui 的计划。

感谢 hermes-webui 社区。

---

## 许可证

[MIT](LICENSE)
