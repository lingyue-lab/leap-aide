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
  # R3: if python cannot publish a valid key (corrupt pre-existing file,
  # or the winner died mid-write leaving an empty file), fail hard here —
  # the entrypoint's set -e aborts the boot loudly instead of silently
  # exporting an empty/invalid key and diverging between containers.
  if ! API_SERVER_KEY="$(python3 - "$key_file" <<'PY'
import os
import re
import secrets
import sys
import time

path = sys.argv[1]
try:
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
except FileExistsError:
    # Read path (R3): the winner may still be inside its open→write
    # window (0-byte file) or the file may be corrupt. Retry briefly for
    # a valid key, then fail hard — never export an empty/invalid value.
    deadline = time.monotonic() + 1.0
    while True:
        with open(path, "r", encoding="utf-8") as f:
            content = f.read().strip()
        if re.fullmatch(r"[0-9a-f]{64}", content):
            break
        if time.monotonic() >= deadline:
            sys.exit(
                f"ensure-api-server-key: invalid key file {path} "
                "(expected 64 hex chars); remove the corrupt file "
                "and retry"
            )
        time.sleep(0.05)
    sys.stdout.write(content)
else:
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(secrets.token_hex(32))
    with open(path, "r", encoding="utf-8") as f:
        sys.stdout.write(f.read().strip())
PY
)"; then
    return 1
  fi
  export API_SERVER_KEY
}
