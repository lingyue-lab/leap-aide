---
title: 术语表
---

<div align="center">

[English](GLOSSARY.md) | **中文**

</div>

# 术语表

LeapAide 在讨论 Agent Bus、GateAura、MCP server、A2A agent 与 agentgateway 连接时使用的术语。

## GateAura

与 agentgateway 协同运行的 MCP target 与 A2A agent 管理平面。LeapAide 消费 GateAura 的目录与健康观测；它对 MCP target 严格保持只读，仅可注册、更新或注销自身的 A2A agent 条目。

## Agent Bus

LeapAide 中承载 GateAura 集成的侧边栏界面。它展示 MCP target 目录、A2A agent 目录、各条目的健康状态，以及 agentgateway 连接与 LeapAide 自身 A2A 入站暴露的状态。

## Agent Gateway

位于 MCP target 与 A2A 路由前面的 agentgateway 数据平面。对于 MCP，它把目录多路复用在同一个 MCP 端点之后，因此一个客户端连接即可暴露全部 target。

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

## A2A Agent

注册在 GateAura 目录中的 A2A（Agent-to-Agent）协议对等节点，以 agent 名称标识。它描述一个可从外部调用的 agent 端点、其 Agent Card 地址以及认证方式。

## A2A 入站

由 LeapAide 自身 gateway 进程对外暴露的 A2A 服务端点，供 Agent Gateway 及其他 A2A 对等节点向 LeapAide 发送任务。

## 自注册

LeapAide 按自身生命周期在 GateAura 中自动注册、更新和注销自己对应的 A2A Agent 条目。它从不修改 MCP target 或归属其他实例的 A2A agent。

## A2A 上下文

A2A 入站请求的持久化会话边界，由调用方可见的 context id 标识。省略该 id 表示开启新上下文；显式传入该 id 仅允许续聊仍处于活动状态的上下文，若不存在或已失效则返回上下文不存在错误。
