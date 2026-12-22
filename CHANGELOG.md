---
title: Changelog
---

<div align="center">

**English** | [中文](CHANGELOG.zh-CN.md)

</div>

# Changelog

All notable changes to LeapAide are recorded in this file.

The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Added

- **Agent Bus panel** — a new sidebar destination lists the MCP targets registered in a GateAura service, shows each target's probe status and recent local tool calls, and connects Hermes to agentgateway through one auto-ensured `agent_bus` MCP entry. The main area reports the Agent Bus API and gateway URL health together with the managed gateway entry. GateAura is read-only: the gateway entry is written to the local `mcp_servers` configuration and the MCP runtime is reloaded once on the first panel activation, so every catalog target becomes usable through the gateway without editing `config.yaml` by hand.
- **Live token count on collapsed chat cards** — while a reply is streaming, the reasoning card now shows a live token count ("`42 toks`") next to the chevron, so you can tell the agent is still working without expanding the card. The number is counted in the browser from the reasoning text as it arrives, so it moves in step with what you see, and it disappears the moment the reasoning ends — when the answer starts or a tool is called — rather than lingering. It belongs to the message it describes, so it never appears on another message. Tool cards deliberately show no number: tool output arrives in one shot, so there is nothing to watch grow. It is an approximation, not the provider's exact usage: the provider only reports exact token counts on the final chunk of a stream. The count also disappears as soon as the reply is done.

### Changed

- The release notes are no longer hard-wrapped: the renderer joins the changelog prose into one line per paragraph and per list item, so the notes fill the width of the release page instead of stopping at the changelog's column.
- Markdown in the repository is no longer hard-wrapped either: every document is now written one line per paragraph and per list item.
- The language label on the release page is now a heading: a disclosure summary renders in the body font size, which made "English" and "中文" read as captions above the notes instead of the section titles they are.
- **The runtime image is about three times smaller** — `leap-aide-runtime` drops from ~5.9 GB to ~1.9 GB, and the compressed download from ~2.5 GB to ~0.9 GB. The runtime stage no longer derives from the test stage: deleting files in a later stage only wrote whiteouts, so the build chain, Node.js, the Playwright headless shell, the SDK's `.git` repository and its Electron app stayed in the published layers. The runtime stage now starts from a clean base and copies in only the paths the server actually reads.
- The image no longer ships the Playwright headless shell, 218 of the 220 Chromium language bundles (only `en-US` and `zh-CN` remain), the Widevine DRM plugin, the electron download cache and 573 unused Google API discovery documents. `ffmpeg` is installed without its optional extras, and the unused font sets are gone.
- The daily and release image workflows now publish a per-layer size report in the job summary, so a size regression is visible without rebuilding locally.
- The backend CI suite now runs with `--batch-size=20`: the 136 test files become 7 pytest batches, so the session-scoped testing server starts and stops ~7 times instead of ~136. Local runs keep the default batch size of 1.
- The default workspace moved into the single mounted home: `docker-compose.yml` and the image entrypoint now default `HERMES_WEBUI_DEFAULT_WORKSPACE` to `/home/leap-aide/default-workspace`, so the workspace persists in `~/.leap-aide-home` and is reachable from the host without a second volume mount. The README no longer describes the old `~/.hermes` + `~/.hermes_workspaces` mount pair.

### Fixed

- Workspaces Panel git history now works on directories owned by another user: each backend git read injects the workspace path as a per-invocation `safe.directory`, so the branch and commit history show up without first running `git config --global --add safe.directory` by hand.
- Background delegation (subagent) completion summaries are no longer silently dropped when they arrive while the session is still replying: the event now waits in the queue and is delivered as its own summary turn once the current turn finishes.
- A background delegation that runs longer than the idle timeout now still reports back: the session's completion poller no longer retires while the session owns a running delegation, and it drains the shared queue before deciding to stop, so a summary that arrives late is delivered instead of waiting for a service restart.
- Approval cards no longer come back to life after they are answered: a streamed approval now carries an id that the live approval, the response and the replay filter all share, so an answered card is dropped from the replay instead of reappearing on refresh or reconnect. A click on a card whose approval had already died is now reported as not applied, and no session allowlist is written for a command the agent never received.
- Switching a session to YOLO mode no longer claims that the command was denied: the switch auto-approves the pending approvals, so the card is now closed with an "approved by YOLO" resolution instead of a "this approval timed out; the command was not allowed" notice, and an approval that runs out of time still says so.
- Approval prompts reach the chat again: every approval lookup used the bare WebUI session id while the agent SDK keys its approval state by the prefixed `agent:main:webui:dm:<session_id>`, so the SDK answered `pending_approval` without ever emitting a stream event and no card appeared. Registration and every reader now use that one key.
- YOLO mode now survives a service restart: a session's persisted approval mode is re-applied to the agent runtime when the session loads, so a conversation that still shows YOLO in the UI no longer falls back to smart approvals and raises approval cards after the server restarts.
- Stopping a session no longer lets a background delegation wake it up again: when you choose "Stop everything now", the child task is interrupted and its result is dropped instead of arriving as a new turn, so the cancelled session stays cancelled. The sidebar can now abort a single subagent: a stop button next to each running delegate child interrupts only that child, and its partial result is still delivered back to the parent session. When you stop a subagent yourself, the parent is now told plainly that this was a deliberate user action rather than a failure, so it does not re-dispatch the child you just cancelled. Stop actions now have three explicit scopes: the Stop button interrupts only the current turn while subagents keep running and their results are still delivered, the sidebar button aborts a single subagent, and the new "Stop everything now" menu action marks the session stopped, interrupts the main turn and every running subagent, and drops their pending results.
- A subagent session no longer loses its newest messages when you open it: delegated child sessions stay in the in-memory cache, but every read now validates a cheap `state.db` watermark and reloads only when the child has written something, while a session refresh can no longer replace the live transcript with a shorter backend snapshot. Resuming an ended session now clears its ended state, so cleanup and status no longer treat it as finished. This is what made the last terminal tool card disappear from a running subagent's session view after `refreshFromBackend: checking stream`.
- `scripts/ctl.sh start-docker` verifies ownership on `/home/leap-aide`, the path `docker-compose.yml` actually mounts: the postflight probe used to touch `/workspaces/.uid_probe` inside the container and stat `~/.hermes_workspaces/.uid_probe` on the host, and neither path is a bind mount any more, so on Linux the check always timed out after 30s and the start failed.
- WebSocket replay subscriptions no longer leak their per-connection slots: the server reclaims a session's slot when its stream-close sentinel is drained (and `ReplayableStream.subscribe()` immediately enqueues a sentinel if the stream already closed); the per-connection limit is checked only for sessions that are not yet subscribed, so an already-subscribed session can re-subscribe to its own slot even when all slots are full, and a stale entry whose stream already ended is reclaimed; the frontend now actually sends `unsubscribe_replay` when a stream ends (including `cancel`) instead of only clearing local state, and a rejected subscription shows the backend's real error message instead of a misleading "Connection lost" card that had users debugging a disconnect that never happened.

## [0.1.0] - 2026-11-09

First public release. A chat front end with a shared, observable browser desktop, a workspace file browser, scheduled tasks, and one-click access to the mainstream LLM providers.

### Added

- **Streaming chat over WebSocket** — tool calls and reasoning traces render inline as they arrive; the composer carries model, reasoning effort, personality, skills and workspace pickers.
- **Shared, observable browser desktop** — one always-on Chrome desktop backs every session, and the observer window shows it live so you can watch the agent work and log in to a site by hand (SMS code, mobile app) instead of burning tokens on login attempts. Concurrent sessions stay isolated: each one owns its own tabs, and the receptionist refuses to let a session touch another one's.
- **Unified model identities** — every model is identified as `@provider:model`, so the same model reached through two providers is never confused for one another.
- **Provider catalog with live refresh** — the model picker shows the providers you actually configured, validates a key when you save it, and reports a rejected key instead of failing at chat time.
- **Configurable default model** — pick the default model in Settings; it is written to the profile's `config.yaml` and used for new sessions.
- **Scheduled tasks** — run a session on a schedule, with its own model, workspace, skills and tool set.
- **GitHub CLI in the image** — `gh` and the `gh token` extension ship in the runtime image, so the agent can drive `gh pr`, `gh issue` and `gh api` directly.
- **Pinyin input in the desktop** — the fcitx5 input profile is seeded with `keyboard-us` and `pinyin`, so `Shift+Space` switches to Chinese.
- **Bilingual release notes from the changelog** — the GitHub Release page is rendered from the `## [x.y.z]` section of `CHANGELOG.md` and `CHANGELOG.zh-CN.md` by a CI job, so the release page and the changelog cannot drift apart. The body carries a click-to-switch language header.

### Changed

- The container user is now aligned with the host user, so files written in the container belong to you.
- The provider key gate shows on first boot instead of only after a trip to Settings, and the dead onboarding API is gone.
- Markdown rendering: tables align their columns, and a fenced block nested inside another fence no longer splits the reply into two code boxes.
- Bilingual pairs under `docs/` and the repository root are now checked for structural and prose-level drift in CI.

### Fixed

- The first chat after a cold start no longer waits tens of seconds; the model catalog, MCP discovery and tool definitions are warmed up during boot instead of on the request path.
- The model picker no longer freezes the page while the catalog loads, and switching panels stays responsive.
- The first page load during container startup no longer fails; the server answers as soon as the socket is listening.
- Workspace file create/save/delete no longer fails on Docker bind mounts with mismatched ownership, and save feedback is now consistent across every editor.
- The add-workspace path field now has a working autocomplete.
- The welcome-state composer applies the workspace you pick, and `HERMES_WEBUI_DEFAULT_WORKSPACE` is honored.

### Docker

Pull the released image and start the service:

```bash
podman pull ghcr.io/lingyue-lab/leap-aide-runtime:0.1.0
bash scripts/ctl.sh start-docker -f docker-compose.mono.yml ghcr.io/lingyue-lab/leap-aide-runtime:0.1.0
```

Only `linux/amd64` is built — arm64 hosts need emulation. The `:latest` tag points at this release too, and `docker-compose.yml` defaults to the pinned `0.1.0` image.
