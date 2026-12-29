---
title: Glossary
---

<div align="center">

**English** | [中文](GLOSSARY.zh-CN.md)

</div>

# Glossary

The vocabulary LeapAide uses when it talks about Agent Bus, GateAura, MCP servers, A2A agents, and the agentgateway connection.

## GateAura

A management plane for MCP targets and A2A agents served alongside agentgateway. LeapAide consumes GateAura's catalog and health observations; it keeps MCP targets strictly read-only and may only register, update, or remove its own A2A agent entry.

## Agent Bus

The LeapAide sidebar surface for the GateAura integration. It shows the MCP target catalog, the A2A agent catalog, each entry's health, and the status of the agentgateway connection and LeapAide's own A2A inbound exposure.

## Agent Gateway

The agentgateway data plane that fronts MCP targets and A2A routes. For MCP, it multiplexes the catalog behind one MCP endpoint, so one client connection exposes every target.

## MCP Target

A server entry registered in GateAura's catalog, identified by a target id. A target describes how to reach an MCP server and is the unit GateAura probes.

## MCP Server

An entry in the local Hermes agent's server configuration. This is the unit the agent can actually use.

## Gateway Entry

The single `agent_bus` entry in the active Hermes profile's server configuration that points at the Agent Gateway's MCP endpoint.

## Installed

The Agent Bus gateway is installed when the active Hermes profile's server configuration contains the `agent_bus` entry. Targets themselves are catalog entries and are not installed individually.

## Probe Status

GateAura's health observation for a target: healthy, unhealthy, unknown, not monitored, or unprobeable.

## Probe Event

A health-lifecycle record produced by GateAura's prober: a failure threshold was reached, a target was reaped, or a reap attempt failed.

## URL Health

The reachability of the two configured Agent Bus URLs — the Agent Bus API and the agentgateway `/mcp` endpoint — as observed by LeapAide's own probes, including the TLS handshake: a server certificate LeapAide cannot trust counts as unreachable even while the server keeps serving.

## Hermes Runtime Status

The local Hermes process's live connection state for the `agent_bus` gateway entry: connected, connecting, failed, disabled, or configured but not started.

## Action Event

A LeapAide-local audit record of an Agent Bus gateway ensure attempt and its phases.

## Tool Call

A recorded invocation of an MCP tool by the local Hermes agent, attributable to the target that provides the tool through the gateway.

## A2A Agent

An Agent-to-Agent (A2A) protocol peer registered in GateAura's catalog, identified by an agent name. It describes an externally callable agent endpoint, its Agent Card location, and its authentication mode.

## A2A Inbound

The A2A server endpoint exposed by LeapAide's own gateway process so Agent Gateway and other A2A peers can send tasks to LeapAide.

## Self-Registration

LeapAide registering, updating, and deregistering its own A2A Agent entry in GateAura automatically according to its lifecycle. It never modifies MCP targets or A2A agents owned by other instances.

## A2A Context

A durable conversation boundary for A2A Inbound requests, identified by a caller-visible context id. Omitting the id starts a new context; supplying an explicit id resumes only an active context and fails with a context-not-found error when missing or expired.
