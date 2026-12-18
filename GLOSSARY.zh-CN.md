---
title: 术语表
---

<div align="center">

[English](GLOSSARY.md) | **中文**

</div>

# 术语表

LeapAide 在讨论 Agent Bus、GateAura、MCP server、agentgateway 连接，以及聊天界面背后的会话流观看模型时使用的术语。

## GateAura

通过 agentgateway 提供 MCP target 的管理平面。LeapAide 消费 GateAura 的目录与健康观测；它从不修改 GateAura 的配置。

## Agent Bus

LeapAide 中承载 GateAura 集成的侧边栏界面。它展示 MCP target 目录、每个 target 的健康状态，以及唯一 agentgateway 连接的状态。

## Agent Gateway

位于 MCP target 前面的 agentgateway 数据平面。它把目录多路复用在同一个 MCP 端点之后，因此一个客户端连接即可暴露全部 target。

## MCP Target

注册在 GateAura 目录中的 server 条目，以 target id 标识。Target 描述如何访问一个 MCP server，也是 GateAura 探测的单位。

## MCP Server

本地 Hermes agent 的 server 配置中的一条条目。它是 agent 实际可以使用的单位。

## 网关条目

当前 Hermes profile 的 server 配置中唯一的 `agent_bus` 条目，指向 Agent Gateway 的 MCP 端点。

## 已安装

当当前 Hermes profile 的 server 配置中存在 `agent_bus` 条目时，Agent Bus 网关即为已安装。Target 本身是目录条目，不会单独安装。

## 探测状态

GateAura 对 target 的健康观测：健康、不健康、未知、未监控或不可探测。

## 探测事件

GateAura 探测器产生的健康生命周期记录：达到失败阈值、target 被回收，或回收尝试失败。

## URL 健康

LeapAide 自行探测的两个 Agent Bus URL 的可达性：Agent Bus API 与 agentgateway `/mcp` 端点，含 TLS 握手——LeapAide 无法信任的服务端证书即计为不可达，即使服务仍在正常响应。

## Hermes 运行时状态

本地 Hermes 进程对 `agent_bus` 网关条目的实时连接状态：已连接、连接中、失败、已禁用，或已配置但尚未启动。

## 操作事件

LeapAide 本地记录的 Agent Bus 网关 ensure 尝试及其阶段。

## 工具调用

本地 Hermes agent 对 MCP 工具的一次已记录调用，可归属到通过网关提供该工具的 target。

## 直播缓冲

会话流活跃期间累积的内存转录视图：流启动时已有的历史，加上此后以流式到达的一切。它是观看产物而非记录之源——流结束后由持久化转录取代，缓冲随即退役。

## 回放流

某会话流的有序事件历史，保留给迟到或重连的观看者从第一个事件重建该流。

## 完成事件

在流结束时恰好发出一次，宣告不再有事件到达，且持久化转录为权威。

## 子会话

由另一会话的 agent 派生的会话，以父链接标识，由子进程自身写入 store。
