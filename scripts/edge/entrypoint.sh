#!/bin/bash
# edge entrypoint — run ONLY the Hermes gateway (issue #159 sidecar topology).
#
# Invoked by backend/scripts/docker-entrypoint.sh when LEAP_AIDE_ROLE=edge,
# after the shared prelude (uid alignment, env load, API_SERVER_KEY export).
# `hermes gateway` runs in the foreground so `podman logs edge` shows the
# gateway output directly; container stop sends SIGTERM to it (PID 1) and
# stop_grace_period: 30s covers the shutdown.
set -euo pipefail

echo "== edge: starting hermes gateway (api_server ${API_SERVER_HOST:-127.0.0.1}:${API_SERVER_PORT:-8642})"

exec hermes gateway
