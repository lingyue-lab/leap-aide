#!/bin/bash

# watch-gateway.sh — mono PID 1 watchdog for the in-container gateway (issue #159)
#
# WHY: in the mono topology the hermes gateway (api_server, cron ticker and
# executor) runs inside the leap-aide container, but it is started by ctl.sh
# as a plain background child. If it dies, PID 1 (docker-entrypoint.sh) keeps
# running the WebUI, so `restart: unless-stopped` never fires and cron/IM
# delivery silently stops until someone notices.
#
# HOW: stay alive while `pgrep` still finds the gateway; exit 1 the moment it
# is gone. docker-entrypoint.sh waits on this script (`wait -n`), so exit 1
# ends PID 1 and the engine restarts the container cleanly.
#
# IMPACT: a dead mono gateway now restarts the container instead of leaving a
# half-alive one behind. The sidecar WebUI container never has an in-container
# gateway, so LEAP_AIDE_ROLE=webui idles here forever and must never fire.

set -u

if [ "${LEAP_AIDE_ROLE:-}" = "webui" ]; then
  # Sidecar WebUI container: the gateway lives in the `edge` container, so
  # there is nothing to watch here. Idle forever rather than risk a restart
  # loop driven by a process that is not supposed to exist.
  while true; do
    sleep 3600
  done
fi

# GATEWAY_WATCH_INTERVAL is env-overridable so tests can run the loop fast.
while true; do
  if ! pgrep -f "hermes gateway" >/dev/null 2>&1; then
    echo "[watch-gateway] gateway process gone; requesting container restart" >&2
    exit 1
  fi
  sleep "${GATEWAY_WATCH_INTERVAL:-10}"
done
