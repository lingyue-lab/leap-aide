#!/bin/bash
# ensure-a2a-config.sh — env-driven A2A inbound bootstrap (issue #171, ADR-004).
# Sourced by backend/scripts/docker-entrypoint.sh for both sidecar (edge) and
# mono topologies before hermes gateway starts.
#
# Rules:
#   - AGENT_BUS_A2A_ENABLED: optional boolean. When unset, enabled iff both
#     AGENT_BUS_BASE_URL and AGENT_BUS_TOKEN are non-empty.
#   - AGENT_BUS_A2A_AUTO_REGISTER: optional boolean, default true.
#   - A2A_PORT: optional port, default 9900.
#   - A2A_HOST: defaults to 0.0.0.0 when enabled so container port mapping works.
#   - A2A_BEARER_TOKEN / A2A_PEER_TOKENS (A2A_TOKEN accepted as legacy alias):
#     explicit env wins without creating a file (A2A_TOKEN is mirrored to
#     A2A_BEARER_TOKEN so Hermes Agent SDK reads it). When none is set and A2A
#     is enabled, atomically create $HERMES_HOME/.a2a_token (O_EXCL, 0600, 64
#     hex chars) and export A2A_BEARER_TOKEN.
#   - AGENT_BUS_A2A_AGENT_NAME: explicit name is validated against the GateAura
#     SectionName rule; when unset and enabled, atomically create
#     $HERMES_HOME/.a2a_agent_id (O_EXCL, 0600, leap-aide-<8 hex>).
#   - Merges ONLY gateway.platforms.a2a.enabled and extra.port into
#     $HERMES_HOME/config.yaml via merge_a2a_config.py.

_a2a_normalize_bool() {
  local raw
  raw="$(printf '%s' "${1:-}" | tr '[:upper:]' '[:lower:]' | xargs)"
  case "$raw" in
    1|true|yes|on) printf 'true' ;;
    0|false|no|off) printf 'false' ;;
    "") printf '' ;;
    *) return 1 ;;
  esac
}

_a2a_atomic_file_value() {
  local path="$1"
  local mode="$2"
  python3 - "$path" "$mode" <<'PY'
import os
import re
import secrets
import sys
import time

path, mode = sys.argv[1], sys.argv[2]
if mode == "token":
    pattern = re.compile(r"^[0-9a-f]{64}$")
    gen = lambda: secrets.token_hex(32)
elif mode == "agent_id":
    pattern = re.compile(r"^[a-z0-9]+([.-][a-z0-9]+)*$")
    gen = lambda: f"leap-aide-{secrets.token_hex(4)}"
else:
    sys.exit(f"ensure-a2a-config: unknown mode {mode!r}")

try:
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
except FileExistsError:
    deadline = time.monotonic() + 1.0
    while True:
        with open(path, "r", encoding="utf-8") as f:
            content = f.read().strip()
        if content and len(content) <= 253 and pattern.fullmatch(content):
            break
        if time.monotonic() >= deadline:
            sys.exit(
                f"ensure-a2a-config: invalid existing file {path}; "
                "remove the corrupt file and retry"
            )
        time.sleep(0.05)
    sys.stdout.write(content)
else:
    value = gen()
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(value)
    with open(path, "r", encoding="utf-8") as f:
        sys.stdout.write(f.read().strip())
PY
}

ensure_a2a_config() {
  local script_dir
  script_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
  local merge_script="${script_dir}/merge_a2a_config.py"

  local enabled_raw=""
  if ! enabled_raw="$(_a2a_normalize_bool "${AGENT_BUS_A2A_ENABLED:-}")"; then
    echo "ensure-a2a-config: invalid AGENT_BUS_A2A_ENABLED='${AGENT_BUS_A2A_ENABLED:-}'" >&2
    return 1
  fi
  if [[ -z "$enabled_raw" ]]; then
    if [[ -n "${A2A_PUBLIC_URL:-}" || -n "${A2A_BEARER_TOKEN:-}" || -n "${A2A_PEER_TOKENS:-}" || -n "${A2A_TOKEN:-}" ]]; then
      enabled_raw="true"
    elif [[ -n "${HERMES_HOME:-}" && -f "${HERMES_HOME}/.a2a_token" ]]; then
      enabled_raw="true"
    elif [[ -n "${AGENT_BUS_BASE_URL:-}" && -n "${AGENT_BUS_TOKEN:-}" ]]; then
      enabled_raw="true"
    else
      enabled_raw="false"
    fi
  fi
  export AGENT_BUS_A2A_ENABLED="$enabled_raw"

  local auto_raw=""
  if ! auto_raw="$(_a2a_normalize_bool "${AGENT_BUS_A2A_AUTO_REGISTER:-}")"; then
    echo "ensure-a2a-config: invalid AGENT_BUS_A2A_AUTO_REGISTER='${AGENT_BUS_A2A_AUTO_REGISTER:-}'" >&2
    return 1
  fi
  export AGENT_BUS_A2A_AUTO_REGISTER="${auto_raw:-true}"

  local port="${A2A_PORT:-9900}"
  if ! [[ "$port" =~ ^[0-9]+$ ]] || (( port < 1 || port > 65535 )); then
    echo "ensure-a2a-config: invalid A2A_PORT='${port}'" >&2
    return 1
  fi
  export A2A_PORT="$port"

  if [[ -n "${HERMES_HOME:-}" ]]; then
    mkdir -p "${HERMES_HOME}"
  fi

  if [[ "$enabled_raw" == "true" ]]; then
    if [[ -z "${A2A_HOST:-}" ]]; then
      export A2A_HOST="0.0.0.0"
    fi

    if [[ -z "${A2A_BEARER_TOKEN:-}" && -n "${A2A_TOKEN:-}" ]]; then
      export A2A_BEARER_TOKEN="${A2A_TOKEN}"
    fi

    if [[ -z "${A2A_BEARER_TOKEN:-}" && -z "${A2A_PEER_TOKENS:-}" ]]; then
      local tok_val=""
      if ! tok_val="$(_a2a_atomic_file_value "${HERMES_HOME}/.a2a_token" "token")"; then
        return 1
      fi
      export A2A_BEARER_TOKEN="$tok_val"
    fi

    if [[ -n "${AGENT_BUS_A2A_AGENT_NAME:-}" ]]; then
      if ! python3 - "${AGENT_BUS_A2A_AGENT_NAME}" <<'PY'
import re, sys
name = sys.argv[1].strip()
if not (1 <= len(name) <= 253 and re.fullmatch(r"[a-z0-9]+([.-][a-z0-9]+)*", name)):
    sys.exit(
        f"ensure-a2a-config: invalid AGENT_BUS_A2A_AGENT_NAME={name!r} "
        "(must match ^[a-z0-9]+([.-][a-z0-9]+)*$, max 253 chars)"
    )
PY
      then
        return 1
      fi
      export AGENT_BUS_A2A_AGENT_NAME
    else
      # Ensure the fallback id file exists on disk, but do NOT export it into
      # AGENT_BUS_A2A_AGENT_NAME — otherwise gateaura.py treats it as an explicit
      # override and ignores A2A_AGENT_NAME advertised on edge's Agent Card.
      if ! _a2a_atomic_file_value "${HERMES_HOME}/.a2a_agent_id" "agent_id" >/dev/null; then
        return 1
      fi
    fi
  fi

  if [[ -n "${HERMES_HOME:-}" && -f "$merge_script" ]]; then
    python3 "$merge_script" "${HERMES_HOME}/config.yaml" "$enabled_raw" "$port" || return 1
  fi
}
