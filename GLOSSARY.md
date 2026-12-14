---
title: Glossary
---

<div align="center">

**English** | [中文](GLOSSARY.zh-CN.md)

</div>

# Glossary

The vocabulary LeapAide uses when it talks about Agent Bus, GateAura, MCP servers, and the agentgateway connection.

## GateAura

A management plane for MCP targets served through agentgateway. LeapAide consumes GateAura's catalog and health observations; it never changes GateAura's configuration.

## Agent Bus

The LeapAide sidebar surface for the GateAura integration. It shows the MCP target catalog, each target's health, and the status of the single agentgateway connection.

## Agent Gateway

The agentgateway data plane that fronts the MCP targets. It multiplexes the catalog behind one MCP endpoint, so one client connection exposes every target.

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
