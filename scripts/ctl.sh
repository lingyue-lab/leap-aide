#!/usr/bin/env bash
# ctl.sh — leap-aide unified control script
# Usage: ./ctl.sh <command> [command...]
set -euo pipefail

PROJECT_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

# ── Load .env ──
# Only fills in variables that are not already set. Values already present in
# the environment (docker-compose `environment:`, an exported shell variable)
# win over .env; .env is skipped for those keys. Pre-existing values are
# snapshotted and restored after sourcing so we reuse bash's own .env parsing
# without its override side effect.
if [[ -f "${PROJECT_ROOT}/.env" ]]; then
  _dotenv_keep=()
  while IFS= read -r _line || [[ -n "${_line}" ]]; do
    _stmt="${_line#export }"
    case "${_stmt}" in
      *=*) ;;
      *) continue ;;
    esac
    _key="${_stmt%%=*}"
    _key="${_key#"${_key%%[![:space:]]*}"}"
    _key="${_key%"${_key##*[![:space:]]}"}"
    case "${_key}" in
      ''|*[!A-Za-z0-9_]*|[0-9]*) continue ;;
    esac
    if eval "[ -n \"\${${_key}+set}\" ]"; then
      _dotenv_keep+=("$(declare -p "${_key}")")
    fi
  done < "${PROJECT_ROOT}/.env"
  set -a; source "${PROJECT_ROOT}/.env"; set +a
  if [[ ${#_dotenv_keep[@]} -gt 0 ]]; then
    for _stmt in "${_dotenv_keep[@]}"; do eval "${_stmt}"; done
  fi
  unset _line _stmt _key _dotenv_keep
fi

# WEBUI_PORT names the pid/log files below. Prefer an explicit WEBUI_PORT,
# then the server's bind port (HERMES_WEBUI_PORT), then the default. Resolved
# AFTER the .env load so a port configured in .env names the files correctly.
WEBUI_PORT=${WEBUI_PORT:-${HERMES_WEBUI_PORT:-8787}}
PORT_HEX=$(printf '%04X' "$WEBUI_PORT")
# Mirror bootstrap.py, which writes server-<port>.pid and bootstrap-<port>.log
# into $HERMES_WEBUI_STATE_DIR (default ~/.hermes/webui).
STATE_DIR="${HERMES_WEBUI_STATE_DIR:-$HOME/.hermes/webui}"
PID_FILE="$STATE_DIR/server-${WEBUI_PORT}.pid"
LOG_FILE="$STATE_DIR/bootstrap-${WEBUI_PORT}.log"
SHUTDOWN_TIMEOUT=8

# ── Timing helpers ──
_CTL_T0=$SECONDS
_CTL_START=$SECONDS
_CTL_STAGE=""

_stage() {
  _CTL_T0=$SECONDS
  _CTL_STAGE="<$1>"
  echo "[ctl] ${_CTL_STAGE} begin"
}

_ok() {
  printf "[ctl] %s take %ds. OK\n\n" "${_CTL_STAGE}" "$((SECONDS - _CTL_T0))"
}

_fail() {
  printf "[ctl] %s take %ds. %s\n\n" "${_CTL_STAGE}" "$((SECONDS - _CTL_T0))" "$1" >&2
}

_warn() {
  printf "[ctl] %s take %ds. %s\n\n" "${_CTL_STAGE}" "$((SECONDS - _CTL_T0))" "$1" >&2
}

# ── Utilities ──
info()  { echo "[ctl] $*"; }
warn()  { echo "[ctl] WARNING: $*" >&2; }
die()   { echo "[ctl] ERROR: $*" >&2; exit 1; }

_find_python() {
  local python="${HERMES_WEBUI_PYTHON:-}"
  if [[ -z "$python" ]]; then
    python="$(command -v python3 2>/dev/null || command -v python 2>/dev/null || true)"
  fi
  [[ -n "$python" ]] || die "Python 3 is required"
  echo "$python"
}

_server_pid() {
  # Prefer PID file, fallback to process table
  if [[ -f "$PID_FILE" ]]; then
    local pid
    pid=$(cat "$PID_FILE")
    if kill -0 "$pid" 2>/dev/null; then
      echo "$pid"
      return
    fi
  fi
  # Fallback: find from process table (port is in env, not cmdline).
  # Match both legacy ``python backend/app/server.py`` and the FastAPI-style
  # ``python -m app.server`` invocation.
  pgrep -f "python.*backend/app/server\.py" 2>/dev/null | head -1 || true
  pgrep -f "python.*-m app\.server" 2>/dev/null | head -1 || true
}

_port_in_use() {
  grep -qi ":${PORT_HEX}[[:space:]]\\+00000000:0000[[:space:]]\\+0A" /proc/net/tcp 2>/dev/null
}

# ── Command: stop ──
cmd_stop() {
  _stage "server_stop"

  # 1. PID file first → SIGTERM
  local pid
  pid=$(_server_pid)
  if [[ -n "$pid" ]]; then
    info "Sending SIGTERM to server.py (PID $pid)..."
    kill -TERM "$pid" 2>/dev/null || true
    for _ in $(seq 1 $((SHUTDOWN_TIMEOUT * 2))); do
      kill -0 "$pid" 2>/dev/null || break
      sleep 0.5
    done
    if kill -0 "$pid" 2>/dev/null; then
      warn "Server did not exit in ${SHUTDOWN_TIMEOUT}s, sending SIGKILL..."
      kill -9 "$pid" 2>/dev/null || true
    fi
  fi
  rm -f "$PID_FILE"

  # 2. Fallback cleanup. Match both the old ``python backend/app/server.py``
  # and the new ``python -m app.server`` invocations so restart always kills
  # the right process regardless of which entry point started it.
  pkill -f "backend/app/bootstrap.py.*--no-browser" 2>/dev/null || true
  pkill -f "python.*backend/app/server\.py" 2>/dev/null || true
  pkill -f "python.*-m app\.server" 2>/dev/null || true
  pkill -f "hermes gateway" 2>/dev/null || true
  sleep 1

  # 3. Wait for port release
  for _ in $(seq 1 12); do
    _port_in_use || break
    sleep 0.5
  done

  # 4. Clean up browser-related processes
  #    Bare binary names use `pkill -x` (exact process-name match). A `-f`
  #    substring match on e.g. "openbox" also hits any command whose argv
  #    merely contains that word — notably the runtime image build's
  #    `apt-get install ... x11vnc openbox ...`, which a concurrent
  #    ctl.sh stop/restart would SIGTERM mid-build (exit 143).
  pkill -f "chrome.*remote-debugging" 2>/dev/null || true
  pkill -x openbox 2>/dev/null || true
  pkill -x Xvfb 2>/dev/null || true
  pkill -x x11vnc 2>/dev/null || true
  pkill -f "agent-browser" 2>/dev/null || true

  _ok
}

# ── Command: start ──
cmd_start() {
  # Check if already running
  if [[ -n "$(_server_pid)" ]]; then
    die "Server already running (PID $(_server_pid)). Use 'restart' or 'stop' first."
  fi

  _stage "server_start"

  # Re-export API_SERVER_KEY from $HERMES_HOME/.api_server_key when empty
  # (e.g. `ctl.sh restart` run inside an exec shell without PID 1's env).
  if [[ -z "${API_SERVER_KEY:-}" && -n "${HERMES_HOME:-}" && -r "${HERMES_HOME}/.api_server_key" ]]; then
    local _key_from_file
    _key_from_file=$(tr -d '[:space:]' < "${HERMES_HOME}/.api_server_key" 2>/dev/null || true)
    if [[ "$_key_from_file" =~ ^[0-9a-f]{64}$ ]]; then
      export API_SERVER_KEY="$_key_from_file"
    fi
  fi

  # 1. Rotate old log to old_logs/
  OLD_LOGS_DIR="$STATE_DIR/old_logs"
  mkdir -p "$OLD_LOGS_DIR"
  if [[ -f "$LOG_FILE" ]]; then
    _seq=1
    while [[ -f "${OLD_LOGS_DIR}/bootstrap-${WEBUI_PORT}.${_seq}.log" ]]; do
      ((_seq++))
    done
    mv "$LOG_FILE" "${OLD_LOGS_DIR}/bootstrap-${WEBUI_PORT}.${_seq}.log" 2>/dev/null || true
  fi
  # Keep only last 10 rotated logs
  ls -t "${OLD_LOGS_DIR}"/bootstrap-${WEBUI_PORT}.*.log 2>/dev/null | tail -n +11 | xargs rm -f 2>/dev/null || true

  # 2. Start server (foreground, NOT exec — we need to start gateway after)
  local python
  python=$(_find_python)
  unset ANTHROPIC_BASE_URL
  HOST=0.0.0.0 LOG_LEVEL=DEBUG "${python}" "${PROJECT_ROOT}/backend/app/bootstrap.py" --no-browser
  local rc=$?
  if [[ $rc -ne 0 ]]; then
    _fail "Server failed to start (exit code $rc)"
    return 1
  fi
  _ok

  # 3. Start gateway AFTER server health check passes.
  #    Starting gateway before server causes a race condition: both load
  #    hermes-agent modules concurrently (plugin scanning, logging setup),
  #    which can deadlock the server's import chain at stage 8.
  _stage "gateway_start"
  # Sidecar topology (issue #159): with LEAP_AIDE_ROLE=webui the gateway runs
  # in the edge container. Starting a second gateway here would create a
  # second cron ticker/executor — an anti-goal of #159.
  if [[ "${LEAP_AIDE_ROLE:-mono}" == "webui" ]]; then
    info "LEAP_AIDE_ROLE=webui: gateway runs in the edge container; not starting it here"
    _ok
    return 0
  fi
  hermes gateway 1>/dev/null 2>&1 &
  info "Gateway started (PID $!)"

  _ok
}

# ── Command: restart ──
cmd_restart() {
  cmd_stop
  cmd_start
}

# ── Command: status ──
cmd_status() {
  _stage "Checking status..."

  local pid
  pid=$(_server_pid)
  if [[ -n "$pid" ]]; then
    info "Server is running (PID $pid)"
    if _port_in_use; then
      info "Port ${WEBUI_PORT} is listening"
    else
      warn "Port ${WEBUI_PORT} is NOT listening (server may be starting)"
    fi
    # Health check
    local scheme="http"
    [[ -n "${HERMES_WEBUI_TLS_CERT:-}" ]] && scheme="https"
    # Match "status":"ok" specifically — /health answers 503 {"status":"initializing"}
    # during boot (issue #3), which would false-match a bare "status" grep.
    if curl -sk "${scheme}://localhost:${WEBUI_PORT}/health" 2>/dev/null | grep -q '"status":"ok"'; then
      info "Health check: OK"
    else
      warn "Health check: FAILED"
    fi
  else
    info "Server is NOT running"
  fi

  # Gateway status
  if pgrep -f "hermes gateway" >/dev/null 2>&1; then
    info "Gateway is running (PID $(pgrep -f 'hermes gateway' | head -1))"
  else
    info "Gateway is NOT running"
  fi

  _ok
}

# ── Command: log-path ──
# Print the resolved server log path and exit. Used by docker-entrypoint.sh to
# follow the server log for `docker logs`. Exits immediately so stdout carries
# only the path (no "[ctl] Total:" trailer) and is safe to capture with $( ).
cmd_log_path() {
  printf '%s\n' "$LOG_FILE"
  exit 0
}

# ── Container helpers (host side) ────────────────────────────────────────────
# start-docker / stop-docker drive a compose implementation; they never build a
# `podman run` argv themselves, so docker-compose.yml stays the single source of
# truth for ports, volumes and environment. The wrapper only decides *how* to
# run it: which engine, which compose implementation, and which host uid/gid the
# container must map itself onto.
#
# Why a wrapper at all: compose interpolation cannot run `id -u`, and YAML
# cannot branch on "rootless vs rootful". Both decisions need runtime state, so
# they belong here.
WITHIN_CONTAINER_MARKER="${WITHIN_CONTAINER_MARKER:-/.within_container}"

_ENGINE=""
_COMPOSE_KIND=""
_COMPOSE=()
_CTL_TMP_FILES=()
_OVERRIDE_FILE=""

_ctl_cleanup() {
  local f
  for f in "${_CTL_TMP_FILES[@]:-}"; do
    if [[ -n "$f" ]]; then
      rm -f "$f"
    fi
  done
  # An EXIT trap must not leak its own status: bash adopts the trap's return
  # value when the script ends normally, so a "nothing to clean" no-op would
  # turn a successful run into exit code 1.
  return 0
}
trap _ctl_cleanup EXIT

_container_guard() {
  if [[ -e "$WITHIN_CONTAINER_MARKER" ]]; then
    die "$1 is a host-side command and cannot run inside the container"
  fi
}

# Can this engine actually be talked to? `podman info` fails on a broken
# storage root and `docker info` fails when the daemon is down; both mean
# "unusable", not "not installed".
_engine_usable() {
  command -v "$1" >/dev/null 2>&1 || return 1
  case "$1" in
    podman) podman info >/dev/null 2>&1 ;;
    docker) docker info >/dev/null 2>&1 ;;
    *) return 1 ;;
  esac
}

_set_compose() {
  _ENGINE="$1"
  _COMPOSE_KIND="$2"
  shift 2
  _COMPOSE=("$@")
}

# Detection order: podman-compose → podman compose → docker compose.
# podman-compose wins on purpose: it is the only implementation that can
# express `userns_mode: keep-id`, which rootless podman needs (see
# _prepare_userns_override). `podman compose` merely forwards to an external
# provider that may be docker-compose, which rejects keep-id.
_detect_compose() {
  local forced="${1:-${LEAP_AIDE_ENGINE:-}}"
  case "$forced" in
    ""|podman|docker) ;;
    *) die "unknown engine '$forced' (expected podman or docker)" ;;
  esac

  if [[ "$forced" == "podman" ]]; then
    _engine_usable podman || die "engine 'podman' requested but not usable"
    if command -v podman-compose >/dev/null 2>&1; then
      _set_compose podman podman-compose podman-compose
    elif podman compose version >/dev/null 2>&1; then
      _set_compose podman "podman compose" podman compose
    else
      die "engine 'podman' requested but no compose implementation found (install podman-compose)"
    fi
    return 0
  fi

  if [[ "$forced" == "docker" ]]; then
    _engine_usable docker || die "engine 'docker' requested but not usable"
    docker compose version >/dev/null 2>&1 \
      || die "engine 'docker' requested but 'docker compose' is not available"
    _set_compose docker "docker compose" docker compose
    return 0
  fi

  local podman_seen=false
  if _engine_usable podman; then
    podman_seen=true
    if command -v podman-compose >/dev/null 2>&1; then
      _set_compose podman podman-compose podman-compose
      return 0
    fi
    if podman compose version >/dev/null 2>&1; then
      _set_compose podman "podman compose" podman compose
      return 0
    fi
  fi
  if _engine_usable docker && docker compose version >/dev/null 2>&1; then
    if [[ "$podman_seen" == "true" ]]; then
      warn "podman found but no usable compose implementation; falling back to docker compose"
      info "install podman-compose (or pass --engine podman) if the image exists only in podman storage"
    fi
    _set_compose docker "docker compose" docker compose
    return 0
  fi
  die "no usable container engine: need podman (+podman-compose) or docker (+docker compose)"
}

_engine_rootless() {
  case "$_ENGINE" in
    podman) [[ "$(podman info --format '{{.Host.Security.Rootless}}' 2>/dev/null || echo false)" == "true" ]] ;;
    docker) docker info --format '{{.SecurityOptions}}' 2>/dev/null | grep -q rootless ;;
    *) return 1 ;;
  esac
}

# Compose files come only from explicit -f flags; there is no default file.
# start-docker and stop-docker must receive the same set of -f files so both
# resolve the same compose project. Relative -f paths resolve against the repo
# root because every compose call runs from there (_compose_run's cd).

_compose_run() {
  ( cd "$PROJECT_ROOT" && "${_COMPOSE[@]}" "$@" )
}

# Compose derives the project name and the
# com.docker.compose.project.working_dir label from the directory of the first
# -f file (podman-compose and docker compose v2 agree). Relative paths resolve
# against PROJECT_ROOT because _compose_run always starts there.
_compose_project_dir() {
  local first="$1" dir
  case "$first" in
    /*) ;;
    *) first="$PROJECT_ROOT/$first" ;;
  esac
  dir=$(dirname "$first")
  ( cd "$dir" 2>/dev/null && pwd -P ) || printf '%s\n' "$dir"
}

# Resolve the container compose just created. Compose labels are stable across
# implementations (docker compose v2 and podman-compose both set them), which is
# more reliable than guessing "<project>_<service>_1" — and it lets the
# postflight check use `<engine> exec` directly instead of `compose exec`,
# whose behaviour differs between providers.
_container_id() {
  local project_dir="${1:-$PROJECT_ROOT}"
  local cid=""
  cid=$("$_ENGINE" ps -q \
      --filter "label=com.docker.compose.service=leap-aide" \
      --filter "label=com.docker.compose.project.working_dir=${project_dir}" \
      2>/dev/null | head -1 || true)
  if [[ -z "$cid" ]]; then
    cid=$("$_ENGINE" ps -q \
        --filter "label=com.docker.compose.service=leap-aide" \
        2>/dev/null | head -1 || true)
  fi
  printf '%s\n' "$cid"
}

_container_running() {
  [[ "$("$_ENGINE" inspect -f '{{.State.Running}}' "$1" 2>/dev/null || echo false)" == "true" ]]
}

# Host port the web UI is reachable on. The server listens on
# HERMES_WEBUI_PORT inside the container (image default 8787), and compose may
# publish it on a different host port (e.g. "8788:8787"). Probing the container
# port on the host would miss the service — and with several LeapAide
# containers on one host it could even hit a different one — so resolve the
# published binding from the container itself. Fall back to the container port
# (host networking) or to the caller-provided port when inspection fails.
_host_webui_port() {
  local cid="$1" fallback="$2" cport="" hport=""
  cport=$("$_ENGINE" inspect -f '{{range .Config.Env}}{{println .}}{{end}}' "$cid" 2>/dev/null \
    | sed -n 's/^HERMES_WEBUI_PORT=//p' | head -1 || true)
  cport="${cport:-$fallback}"
  hport=$("$_ENGINE" inspect -f \
    "{{range \$p, \$b := .NetworkSettings.Ports}}{{if eq \$p \"${cport}/tcp\"}}{{range \$b}}{{println .HostPort}}{{end}}{{end}}{{end}}" \
    "$cid" 2>/dev/null | head -1 || true)
  printf '%s\n' "${hport:-$cport}"
}

# Rootless podman maps container uid 0 to the invoking host user and everything
# else into the subuid range (e.g. container 1000 → host 100999), so a plain
# `WANTED_UID=$(id -u)` would write files the host user cannot modify.
# userns_mode=keep-id pins the invoking uid 1:1 instead. Only podman-compose
# understands keep-id; docker-compose accepts just `host`.
#
# K1 (issue #159): rootless keep-id on podman >=5 starts the container as the
# nameless invoking uid by default, and the image entrypoint dies on
# `whoami` under `set -e` (crash-loop; 391 restarts observed). So each
# keep-id service starts as the image's designed entry user
# (`user: "leap-aide-init"`, uid 1025): starting as root fails too — the
# entrypoint rejects uid 0 unless WANTED_UID=0 — while leap-aide-init runs
# the designed user-alignment flow (usermod leap-aide -> WANTED_UID, chown,
# re-exec), and the final `su leap-aide` stage lands on a named uid because
# usermod has rewritten /etc/passwd — the same path podman 4.9 keep-id used
# implicitly.
_compose_has_edge() {
  local f
  for f in "$@"; do
    [[ "$f" = /* ]] || f="$PROJECT_ROOT/$f"
    if grep -qE '^  edge:' "$f" 2>/dev/null; then
      return 0
    fi
  done
  return 1
}

_prepare_userns_override() {
  _OVERRIDE_FILE=""
  if [[ "$_COMPOSE_KIND" != "podman-compose" ]] || ! _engine_rootless; then
    return 0
  fi
  local f
  f=$(mktemp "${TMPDIR:-/tmp}/leap-aide-userns.XXXXXX") || return 1
  printf 'services:\n  leap-aide:\n    userns_mode: keep-id\n    user: "leap-aide-init"\n' >"$f" || return 1
  # Sidecar topology (issue #159): keep-id must cover every service that
  # mounts the shared home — check all -f files in case edge is in an overlay.
  if _compose_has_edge "$@"; then
    printf '  edge:\n    userns_mode: keep-id\n    user: "leap-aide-init"\n' >>"$f" || return 1
  fi
  _CTL_TMP_FILES+=("$f")
  _OVERRIDE_FILE="$f"
}

# ── Service account (--service-user) ─────────────────────────────────────────
# `--service-user NAME` names a HOST account whose uid/gid the container
# service is mapped to. The in-container username stays `leap-aide`; the
# entrypoint remaps that account's numeric id. Only a rootful engine maps
# container uid N to host uid N — rootless podman's userns keep-id pins the
# invoking uid — so the flag is root-only, and its account is created on
# demand. Ownership of the mounted dirs is left to the entrypoint, which
# re-owns them to WANTED_UID on every start.
_check_service_id() {
  local kind="$1" id="$2"
  case "$id" in
    ''|*[!0-9]*) die "--service-user: could not resolve a numeric $kind ('$id')" ;;
  esac
  if [[ "$id" -eq 0 ]]; then
    die "--service-user: $kind 0 is root; choose a non-root account"
  fi
  if [[ "$id" -lt 1000 ]]; then
    die "--service-user: $kind $id falls in the image's system-$kind range (<1000); use an account with $kind >= 1000, or set WANTED_UID/WANTED_GID explicitly"
  fi
  case "$id" in
    1024|1025|65534)
      die "--service-user: $kind $id is reserved inside the image (leap-aide 1024, leap-aide-init 1025, nobody 65534); choose another account" ;;
  esac
}

_resolve_service_user() {
  local name="$1" print_only="$2" uid="" gid="" shell=""
  case "$name" in
    ''|-*) die "--service-user: invalid account name '$name'" ;;
  esac

  [[ "$(id -u)" -eq 0 ]] \
    || die "--service-user '$name' requires root: the account is created/selected by root and its ids must map 1:1 through a rootful engine"

  if _engine_rootless; then
    die "--service-user cannot map another host uid through rootless '${_COMPOSE_KIND}' (userns keep-id pins the invoking uid); run as the target user instead"
  fi

  if uid=$(id -u "$name" 2>/dev/null); then
    gid=$(id -g "$name" 2>/dev/null) \
      || die "--service-user: host account '$name' has no resolvable gid"
  else
    uid=""
    if [[ "$print_only" == "true" ]]; then
      die "--service-user '$name' does not exist (--print does not create accounts)"
    fi
    [[ "$(uname -s)" == "Linux" ]] \
      || die "--service-user '$name' does not exist and cannot be created on $(uname -s); create it manually and re-run"
    command -v useradd >/dev/null 2>&1 \
      || die "--service-user '$name' does not exist and useradd is unavailable; create it manually and re-run"
    info "creating host service account '$name'"
    shell=$(command -v nologin 2>/dev/null || true)
    if [[ -n "$shell" ]]; then
      useradd --create-home --user-group --shell "$shell" -- "$name" \
        || die "failed to create host account '$name'"
    else
      useradd --create-home --user-group -- "$name" \
        || die "failed to create host account '$name'"
    fi
    uid=$(id -u "$name" 2>/dev/null) \
      || die "host account '$name' was created but its uid cannot be resolved"
    gid=$(id -g "$name" 2>/dev/null) \
      || die "host account '$name' was created but its gid cannot be resolved"
  fi

  _check_service_id uid "$uid"
  _check_service_id gid "$gid"

  if [[ -n "${WANTED_UID:-}" && "${WANTED_UID:-}" != "$uid" ]] \
    || [[ -n "${WANTED_GID:-}" && "${WANTED_GID:-}" != "$gid" ]]; then
    warn "--service-user '$name' overrides WANTED_UID=${WANTED_UID:-<unset>} WANTED_GID=${WANTED_GID:-<unset>} with ${uid}:${gid}"
  fi
  export WANTED_UID="$uid"
  export WANTED_GID="$gid"
  info "service account: $name (uid ${uid}, gid ${gid}); the container re-owns the mounted dirs to these ids on start"
}

# ── Command: start-docker ──
cmd_start_docker() {
  local image="" engine_opt="" service_user="" edge_image="" print_only=false pull=false follow=false
  local -a extra_files=()
  while [[ $# -gt 0 ]]; do
    case "$1" in
      --engine)
        [[ -n "${2:-}" ]] || die "--engine needs a value (podman|docker)"
        engine_opt="$2"; shift 2 ;;
      --engine=*) engine_opt="${1#*=}"; [[ -n "$engine_opt" ]] || die "--engine needs a value (podman|docker)"; shift ;;
      --edge-image)
        [[ -n "${2:-}" ]] || die "--edge-image needs a value (image ref)"
        edge_image="$2"; shift 2 ;;
      --edge-image=*)
        edge_image="${1#*=}"
        [[ -n "$edge_image" ]] || die "--edge-image needs a value (image ref)"
        shift ;;
      --service-user)
        [[ -n "${2:-}" ]] || die "--service-user needs a host account name"
        service_user="$2"; shift 2 ;;
      --service-user=*)
        service_user="${1#*=}"
        [[ -n "$service_user" ]] || die "--service-user needs a host account name"
        shift ;;
      -f|--file)
        [[ -n "${2:-}" ]] || die "$1 needs a compose file argument"
        extra_files+=("$2"); shift 2 ;;
      --print)    print_only=true; shift ;;
      --pull)     pull=true; shift ;;
      --logs)     follow=true; shift ;;
      -h|--help)
        cat <<'USAGE'
Usage: ctl.sh start-docker [IMAGE] [OPTIONS]
  IMAGE            container image (default: $LEAP_AIDE_IMAGE or the compose default)
  --engine ENGINE  podman | docker (default: auto-detect, podman first)
  --edge-image REF edge service image (sidecar; default: compose's leap-aide-edge)
  --service-user NAME
                   run the service as this host account (created if missing;
                   root + rootful engine only)
  -f FILE          compose file; required, repeat for overlays
  --print          print the resolved command instead of running it
  --pull           pull the image before starting
  --logs           follow the container log after start
USAGE
        return 0 ;;
      -*) die "start-docker: unknown option '$1'" ;;
      *)
        [[ -z "$image" ]] || die "start-docker: unexpected argument '$1'"
        image="$1"; shift ;;
    esac
  done

  if [[ ${#extra_files[@]} -eq 0 ]]; then
    die "start-docker requires at least one -f <compose-file> (e.g. -f docker-compose.mono.yml or -f docker-compose.yml)"
  fi
  _container_guard start-docker
  _detect_compose "$engine_opt"

  if [[ -n "$image" ]]; then
    export LEAP_AIDE_IMAGE="$image"
  fi

  # --edge-image (issue #159): overrides the `edge` service image in the
  # sidecar topology. The mono compose file has no edge service, so the
  # export is simply unused there.
  if [[ -n "$edge_image" ]]; then
    export LEAP_AIDE_EDGE_IMAGE="$edge_image"
  fi

  # --service-user resolves (and, when needed, creates) the host account before
  # the WANTED_UID defaults below, so the account's ids win over both $(id -u)
  # and values inherited from .env (the latter with a notice).
  if [[ -n "$service_user" ]]; then
    _resolve_service_user "$service_user" "$print_only"
  fi

  # Bind mounts are not uid-translated by the kernel: the container's numeric
  # uid must equal the owner of the host directories, or the service writes
  # files the host user cannot modify. Callers may override; otherwise use the
  # invoking user, which is who owns $HOME (and therefore the mounts).
  export WANTED_UID="${WANTED_UID:-$(id -u)}"
  export WANTED_GID="${WANTED_GID:-$(id -g)}"
  if [[ -z "$service_user" ]] && [[ "$WANTED_UID" != "$(id -u)" || "$WANTED_GID" != "$(id -g)" ]]; then
    warn "WANTED_UID:WANTED_GID ${WANTED_UID}:${WANTED_GID} differs from the invoking user $(id -u):$(id -g); mounted files will be owned by the container uid"
  fi
  if [[ $EUID -eq 0 ]]; then
    warn "running as root (HOME=$HOME): the mounts come from root's home and the service runs as uid ${WANTED_UID}"
  fi

  local -a files=()
  local ef
  for ef in "${extra_files[@]}"; do
    files+=(-f "$ef")
  done
  _prepare_userns_override "${extra_files[@]}" || die "could not create the userns override file"
  if [[ -n "$_OVERRIDE_FILE" ]]; then
    files+=(-f "$_OVERRIDE_FILE")
    info "rootless podman detected: adding userns_mode=keep-id (container uid == host uid)"
  elif _engine_rootless; then
    if [[ "$_ENGINE" == "docker" ]]; then
      warn "rootless docker detected: ownership follows the daemon's userns-remap; the postflight check will verify"
    else
      die "rootless podman with '${_COMPOSE_KIND}' cannot express userns_mode=keep-id; install podman-compose or pass --engine docker"
    fi
  fi

  # The first -f file fixes the compose project dir, and therefore the
  # working_dir label that _container_id matches on. Relative paths resolve
  # against PROJECT_ROOT because _compose_run cds there first.
  local project_dir
  project_dir=$(_compose_project_dir "${files[1]}")

  if [[ "$print_only" == "true" ]]; then
    printf 'WANTED_UID=%s WANTED_GID=%s' "$WANTED_UID" "$WANTED_GID"
    if [[ -n "${LEAP_AIDE_IMAGE:-}" ]]; then
      printf ' LEAP_AIDE_IMAGE=%s' "$LEAP_AIDE_IMAGE"
    fi
    if [[ -n "${LEAP_AIDE_EDGE_IMAGE:-}" ]]; then
      printf ' LEAP_AIDE_EDGE_IMAGE=%s' "$LEAP_AIDE_EDGE_IMAGE"
    fi
    printf ' (cd %s && %s %s up -d)\n' "$PROJECT_ROOT" "${_COMPOSE[*]}" "${files[*]}"
    return 0
  fi

  if [[ "$pull" == "true" ]]; then
    info "pulling the image for service leap-aide"
    _compose_run "${files[@]}" pull
  fi

  info "starting leap-aide (engine: ${_COMPOSE_KIND}, uid: ${WANTED_UID}, gid: ${WANTED_GID})"
  _compose_run "${files[@]}" up -d

  # ── postflight: prove the mapping instead of assuming it ──
  # A successful `up -d` says nothing about file ownership, and nothing about
  # whether the container is even still alive (the entrypoint may have exited
  # immediately — e.g. a uid collision). Every step below runs inside the
  # container: write one file as WANTED_UID, read its owner back there, and
  # bail out the moment the container dies. Running it in-container covers
  # both mount mechanisms — a host bind mount and the `leap-aide-home` named
  # volume: `touch` proves WANTED_UID can write the shared home (the
  # load-bearing check), `stat` proves no fs-level uid remap would break the
  # containers sharing that volume. A host-side stat could only ever see a
  # bind mount's file, which is why it is gone.
  local expected="$WANTED_UID"
  local actual="" cid=""
  cid=$(_container_id "$project_dir")
  if [[ -z "$cid" ]]; then
    warn "postflight: no container found for service leap-aide"
    warn "  check: $_ENGINE ps -a --filter label=com.docker.compose.service=leap-aide"
    exit 1
  fi

  local postflight_timeout="${CTL_POSTFLIGHT_TIMEOUT:-30}"
  local deadline=$((SECONDS + postflight_timeout))
  while (( SECONDS < deadline )); do
    # Exec as WANTED_UID — the uid the service actually runs as — not the
    # image's default USER (leap-aide-init). The default user cannot write a
    # 755 /home/leap-aide owned by another uid, so the probe fails and the
    # check times out even when the service itself runs fine. The probe must
    # land on the home every service shares (the `leap-aide-home` volume at
    # /home/leap-aide), never on an unmounted path, so the stat below
    # describes the real home.
    if actual=$("$_ENGINE" exec -u "$WANTED_UID" "$cid" sh -c 'touch /home/leap-aide/.uid_probe && stat -c %u /home/leap-aide/.uid_probe' 2>/dev/null) && [[ -n "$actual" ]]; then
      break
    elif ! _container_running "$cid"; then
      warn "container exited during startup — recent logs:"
      "$_ENGINE" logs --tail 40 "$cid" >&2 || true
      warn "the container is left in place for inspection; remove it with: $0 stop-docker"
      exit 1
    fi
    sleep 1
  done
  "$_ENGINE" exec "$cid" sh -c 'rm -f /home/leap-aide/.uid_probe' >/dev/null 2>&1 || true

  if [[ -z "$actual" ]]; then
    warn "postflight: could not verify /home/leap-aide ownership within ${postflight_timeout}s (container ${cid})"
    warn "  check: $_ENGINE exec ${cid} stat -c '%u' /home/leap-aide"
    exit 1
  elif [[ "$actual" != "$expected" ]]; then
    warn "ownership mismatch: container writes files as host uid ${actual}, expected ${expected}"
    warn "rootless podman needs userns_mode=keep-id (install podman-compose); rootless docker needs daemon-level userns-remap"
    warn "container left running for inspection; remove it with: $0 stop-docker"
    exit 1
  else
    info "postflight OK: files written by the container are owned by host uid ${actual}"
  fi

  # ── wait for /health (issue #3) ──
  # The port is published as soon as the container exists, but the UI only
  # answers once boot finishes; daemonless podman never runs the compose
  # healthcheck probes, so readiness must be proven from the host. /health
  # answers 503 {"status":"initializing"} until init completes, then 200.
  # CTL_HEALTH_WAIT_TIMEOUT: seconds to wait (default 180); 0 skips the wait —
  # used by the stubbed-engine wrapper tests, which never serve /health.
  local health_timeout="${CTL_HEALTH_WAIT_TIMEOUT:-180}"
  if (( health_timeout <= 0 )); then
    info "health wait skipped (CTL_HEALTH_WAIT_TIMEOUT=$health_timeout)"
  else
    local health_ok="false" health_t0=${SECONDS} scheme hcode
    local cid=$(_container_id "$project_dir")
    # Compose may publish the UI on any host port (e.g. "8788:8787"), so probe
    # the binding the container actually has — WEBUI_PORT can belong to a
    # different container on the same host.
    local health_port="$WEBUI_PORT"
    if [[ -n "$cid" ]]; then
      health_port=$(_host_webui_port "$cid" "$WEBUI_PORT")
    fi
    info "waiting for /health on localhost:${health_port} (503 until the server is ready)"
    while (( SECONDS - health_t0 < health_timeout )); do
      for scheme in https http; do
        # --noproxy: host proxy env vars must not intercept localhost probes.
        hcode=$(curl -sk --noproxy '*' --max-time 3 -o /dev/null -w '%{http_code}' \
                 "${scheme}://localhost:${health_port}/health" 2>/dev/null || echo 000)
        if [[ "$hcode" == "200" ]]; then health_ok="true"; break; fi
      done
      [[ "$health_ok" == "true" ]] && break
      # A container that dies while we wait must fail fast instead of burning
      # the whole timeout. inspect by id (not ps -q) so a stopped container
      # stays visible; fall back to a fresh lookup if no id was found yet.
      if [[ -z "$cid" ]]; then
        cid=$(_container_id "$project_dir")
        if [[ -n "$cid" ]]; then health_port=$(_host_webui_port "$cid" "$WEBUI_PORT"); fi
      fi
      if [[ -n "$cid" ]] && ! _container_running "$cid"; then
        warn "container exited during boot; check: $_ENGINE logs $cid"
        exit 1
      fi
      sleep 1
    done
    if [[ "$health_ok" != "true" ]]; then
      warn "/health did not report ok within ${health_timeout}s; container left running for inspection"
      exit 1
    fi
    info "healthy: /health ok after $((SECONDS - health_t0))s"
  fi

  if _compose_has_edge "${extra_files[@]}"; then
    local edge_cid=""
    edge_cid=$("$_ENGINE" ps -aq \
      --filter "label=com.docker.compose.service=edge" \
      --filter "label=com.docker.compose.project.working_dir=${project_dir}" \
      2>/dev/null | head -1 || true)
    if [[ -n "$edge_cid" ]] && ! _container_running "$edge_cid"; then
      warn "edge container exited during startup — recent logs:"
      "$_ENGINE" logs --tail 40 "$edge_cid" >&2 || true
      warn "the container is left in place for inspection; remove it with: $0 stop-docker"
      exit 1
    fi
  fi

  if [[ "$follow" == "true" ]]; then
    _compose_run "${files[@]}" logs -f
  fi
}

# ── Command: stop-docker ──
cmd_stop_docker() {
  local engine_opt=""
  local -a extra_files=()
  while [[ $# -gt 0 ]]; do
    case "$1" in
      --engine)
        [[ -n "${2:-}" ]] || die "--engine needs a value (podman|docker)"
        engine_opt="$2"; shift 2 ;;
      --engine=*) engine_opt="${1#*=}"; [[ -n "$engine_opt" ]] || die "--engine needs a value (podman|docker)"; shift ;;
      -f|--file)
        [[ -n "${2:-}" ]] || die "$1 needs a compose file argument"
        extra_files+=("$2"); shift 2 ;;
      -h|--help) echo "Usage: ctl.sh stop-docker [--engine podman|docker] -f FILE..."; return 0 ;;
      *) die "stop-docker: unknown option '$1'" ;;
    esac
  done
  if [[ ${#extra_files[@]} -eq 0 ]]; then
    die "stop-docker requires at least one -f <compose-file> (e.g. -f docker-compose.mono.yml or -f docker-compose.yml)"
  fi
  _container_guard stop-docker
  _detect_compose "$engine_opt"

  local -a files=()
  local ef
  for ef in "${extra_files[@]}"; do
    files+=(-f "$ef")
  done
  _prepare_userns_override "${extra_files[@]}" || die "could not create the userns override file"
  if [[ -n "$_OVERRIDE_FILE" ]]; then
    files+=(-f "$_OVERRIDE_FILE")
  fi
  info "stopping leap-aide (engine: ${_COMPOSE_KIND})"
  _compose_run "${files[@]}" down --remove-orphans
}

# ── Main entry ──
_usage() {
  cat <<'USAGE'
Usage: ctl.sh <command> [args...]
       (one command per invocation)

Server (inside the container / local dev):
  start       Start leap-aide (server + gateway)
  stop        Gracefully stop all services
  restart     Restart (stop + start)
  status      Show running status
  log-path    Print the server log path (for log following/tailing)

Container (host side, drives compose):
  start-docker [IMAGE] [--engine podman|docker] [--service-user NAME]
              [--print] [--pull] [--logs] -f FILE...
              Start the container; podman is preferred over docker.
              --service-user runs the service as a host account (rootful
              engines only; the account is created when missing).
              At least one -f compose file is required — e.g.
              -f docker-compose.mono.yml — and start and stop must be given
              the same set; pass -f again for overlay files.
  stop-docker [--engine podman|docker] -f FILE...
              Stop and remove the container (compose down); requires the same
              -f files as start-docker (e.g. -f docker-compose.mono.yml)

For build operations, use: ./scripts/build.sh
USAGE
}

if [[ $# -eq 0 ]]; then
  _usage
  exit 1
fi

cmd="$1"
shift

case "$cmd" in
  start)        cmd_start ;;
  stop)         cmd_stop ;;
  restart)      cmd_restart ;;
  status)       cmd_status ;;
  log-path)     cmd_log_path ;;
  start-docker) cmd_start_docker "$@" ;;
  stop-docker)  cmd_stop_docker "$@" ;;
  build|install)
    echo "[ctl] WARNING: '$cmd' command is deprecated."
    echo "[ctl] Use './scripts/build.sh' for build operations."
    echo "[ctl] Use './install.sh' for installation."
    exit 1
    ;;
  *) die "Unknown command: $cmd" ;;
esac

echo "[ctl] Total: $((SECONDS - _CTL_START))s"
