#!/bin/bash
# ensure-api-server-key.sh — one shared API_SERVER_KEY per mounted home
# (issue #159). Sourced by backend/scripts/docker-entrypoint.sh, which runs
# it in both compose topologies before any process starts. An explicitly
# provided API_SERVER_KEY (e.g. LEAP_AIDE_API_SERVER_KEY in compose) wins and
# no file is written; otherwise the key lives in $HERMES_HOME/.api_server_key
# so every container mounting the same home derives the identical value.
ensure_api_server_key() {
  if [[ -n "${API_SERVER_KEY:-}" ]]; then
    return 0
  fi
  local key_file="${HERMES_HOME}/.api_server_key"
  mkdir -p "${HERMES_HOME}"
  # O_EXCL: the two sidecar containers may race on first boot — the loser
  # reads the winner's file instead of overwriting it.
  API_SERVER_KEY="$(python3 - "$key_file" <<'PY'
import os
import secrets
import sys

path = sys.argv[1]
try:
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
except FileExistsError:
    with open(path, "r", encoding="utf-8") as f:
        sys.stdout.write(f.read().strip())
else:
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(secrets.token_hex(32))
    with open(path, "r", encoding="utf-8") as f:
        sys.stdout.write(f.read().strip())
PY
)"
  export API_SERVER_KEY
}
