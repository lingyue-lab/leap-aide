"""GateAura panel backend.

Read-only consumption of a GateAura service (MCP targets + probe events) plus
local Hermes MCP install/uninstall.  GateAura is a management plane for
agentgateway: its "install" writes agentgateway's target catalog, not Hermes
config.  LeapAide therefore never calls GateAura's write endpoints; "install"
means adding an entry to the active profile's ``mcp_servers`` map and reloading
the local MCP runtime.

The module owns:
  * a small GateAura HTTP client (Admin Token -> UI session, or a direct token)
  * a background poller and an in-memory snapshot pushed over the ``notify``
    WebSocket channel
  * a single-threaded action worker for install/uninstall
  * a local JSONL audit of install/uninstall actions
  * a read-only tool-call query against the active profile's ``state.db``

All SDK imports are lazy: the backend pre-warms the SDK on its own schedule and
concurrent imports are unsafe.

See docs/architecture.md (ADR-001) for the read-only/install-into-Hermes
decision this module implements.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import queue
import re
import sqlite3
import ssl
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from datetime import datetime, timezone
from pathlib import Path

from app.api.config import STATE_DIR
from app.api.helpers import _sanitize_error, bad, j

logger = logging.getLogger(__name__)

DEFAULT_BASE_URL = "http://192.168.1.200:8790"
DEFAULT_GATEWAY_PORT = 8788
DEFAULT_GATEWAY_URL = "http://192.168.1.200:8788"
DEFAULT_A2A_PORT = 9900
A2A_POLL_S = 5.0
A2A_SHUTDOWN_TIMEOUT_S = 2.0
TARGET_POLL_S = 5.0
EVENT_POLL_S = 10.0
HEALTH_PROBE_S = 5.0
PUBLISH_S = 5.0
MAX_BACKOFF_S = 30.0
MAX_PROBE_EVENTS = 200
MAX_ACTION_EVENTS = 200
ACTION_EVENTS_PER_SERVER = 50
ACTION_EVENT_LIMIT = 500
AUDIT_MAX_BYTES = 1024 * 1024
AUDIT_FILE = STATE_DIR / "gateaura_events.jsonl"
A2A_AUTH_OVERRIDES_FILE = STATE_DIR / "a2a_auth_overrides.json"
GATEWAY_SERVER_NAME = "agent_bus"

TARGET_ID_RE = re.compile(r"^[a-z0-9]+([.-][a-z0-9]+)*$")
TRANSPORTS = ("mcp", "sse", "stdio", "openapi")
TYPE_LABELS = {
    "mcp": "Streamable HTTP",
    "sse": "SSE",
    "stdio": "stdio",
    "openapi": "OpenAPI",
    "unknown": "Unknown",
}
PROBE_SEVERITY = {
    "threshold_reached": "warning",
    "reaped": "warning",
    "reap_failed": "error",
}


# ── Configuration ───────────────────────────────────────────────────────────


def _env(name: str, default: str = "") -> str:
    value = (os.getenv(name) or "").strip()
    return value or default


def base_url() -> str:
    return _env("AGENT_BUS_BASE_URL", DEFAULT_BASE_URL).rstrip("/")


def _token() -> str:
    return _env("AGENT_BUS_TOKEN")


def _direct_token() -> str:
    token = _token()
    return token if token.startswith(("lsb_", "uss_")) else ""


def _admin_token() -> str:
    token = _token()
    return "" if token.startswith(("lsb_", "uss_")) else token


def is_configured() -> bool:
    return bool(_token())


def _gateway_url() -> str:
    raw = _env("AGENT_BUS_GATEWAY_BASE_URL")
    if not raw:
        # Prefer the live gatewayEndpoint reported by GateAura GET /api/v1/settings.
        with _state_lock:
            raw = _settings_gateway_endpoint
    if not raw:
        # Fallback: same host as the Agent Bus API, gateway port 8788.
        parts = urllib.parse.urlsplit(base_url())
        host = parts.hostname
        if host:
            raw = f"{parts.scheme or 'http'}://{host}:{DEFAULT_GATEWAY_PORT}"
        else:
            raw = DEFAULT_GATEWAY_URL
    raw = raw.rstrip("/")
    if not raw.endswith("/mcp"):
        raw = raw + "/mcp"
    return raw


def _gateway_host() -> str:
    return _env("AGENT_BUS_GATEWAY_HOST")


def gateway_entry() -> dict | None:
    url = _gateway_url()
    if not url:
        return None
    entry: dict = {"url": url}
    host = _gateway_host()
    if host:
        entry["headers"] = {"Host": host}
    return entry


def _prepare_gateway_env() -> None:
    """Make the Hermes MCP client bypass HTTP proxies for the gateway host.

    The SDK's httpx client honours HTTP(S)_PROXY. A proxy in front of the LAN
    gateway changes the source IP/Host and the gateway answers 401. NO_PROXY
    must contain the exact host; httpx does not interpret CIDR entries.
    """
    url = _gateway_url()
    if not url:
        return
    host = urllib.parse.urlsplit(url).hostname
    if not host:
        return
    for key in ("NO_PROXY", "no_proxy"):
        raw = os.environ.get(key, "")
        parts = [part.strip() for part in raw.split(",") if part.strip()]
        if host not in parts:
            parts.append(host)
            os.environ[key] = ",".join(parts)


def prepare() -> None:
    _prepare_gateway_env()


def _timeout() -> float:
    try:
        return max(1.0, float(os.getenv("AGENT_BUS_TIMEOUT_S", "5")))
    except (TypeError, ValueError):
        return 5.0


def _ca_file() -> str:
    return _env("AGENT_BUS_CA_FILE")


def _env_bool(name: str, default: bool | None = None) -> bool | None:
    raw = _env(name).lower()
    if not raw:
        return default
    if raw in ("1", "true", "yes", "on"):
        return True
    if raw in ("0", "false", "no", "off"):
        return False
    return default


def _a2a_enabled() -> bool:
    explicit = _env_bool("AGENT_BUS_A2A_ENABLED", None)
    if explicit is not None:
        return explicit
    return bool(_env("AGENT_BUS_BASE_URL") and _token())


def _a2a_auto_register() -> bool:
    val = _env_bool("AGENT_BUS_A2A_AUTO_REGISTER", True)
    return True if val is None else val


def _a2a_port() -> int:
    raw = _env("A2A_PORT", str(DEFAULT_A2A_PORT))
    try:
        port = int(raw)
        if 1 <= port <= 65535:
            return port
    except (TypeError, ValueError):
        pass
    return DEFAULT_A2A_PORT


def _a2a_public_url() -> str:
    return _env("A2A_PUBLIC_URL").rstrip("/")


def _a2a_topology() -> str:
    return "sidecar" if _env("LEAP_AIDE_ROLE") == "webui" else "mono"


def _a2a_internal_base_url() -> str:
    host = "edge" if _a2a_topology() == "sidecar" else "127.0.0.1"
    return f"http://{host}:{_a2a_port()}"


def _a2a_read_home_file(filename: str) -> str:
    hermes_home = _env("HERMES_HOME")
    if not hermes_home:
        return ""
    try:
        return (Path(hermes_home) / filename).read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def _a2a_agent_name() -> str:
    explicit = _env("AGENT_BUS_A2A_AGENT_NAME")
    if explicit:
        return explicit
    return _a2a_read_home_file(".a2a_agent_id")


def _a2a_bearer_token() -> str:
    direct = _env("A2A_BEARER_TOKEN") or _env("A2A_TOKEN")
    if direct:
        return direct
    peers = _env("A2A_PEER_TOKENS")
    if peers:
        for entry in peers.split(","):
            entry = entry.strip()
            if ":" in entry:
                _, tok = entry.split(":", 1)
                tok = tok.strip()
                if tok:
                    return tok
    return _a2a_read_home_file(".a2a_token")


def _redact_a2a_secret(text: str) -> str:
    out = str(text or "")
    secret = _a2a_bearer_token()
    if secret:
        out = out.replace(secret, "[redacted]")
    return out


def _now_iso() -> str:
    return (
        datetime.now(timezone.utc)
        .isoformat(timespec="milliseconds")
        .replace("+00:00", "Z")
    )


def _normalize_iso(value) -> str:
    """Trim GPU-style nanosecond timestamps to millisecond precision.

    GateAura emits RFC3339 timestamps with up to 9 fractional digits; JS Date
    parsing is only specified for 3.  Non-timestamp input is returned as-is.
    """
    if value is None or value == "":
        return ""
    text = str(value).strip()
    match = re.fullmatch(
        r"(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2})(?:\.(\d+))?(Z|[+-]\d{2}:\d{2})?",
        text,
    )
    if not match:
        return text
    frac = (match.group(2) or "")[:3].ljust(3, "0")
    tz = match.group(3) or "Z"
    return f"{match.group(1)}.{frac}{tz}"


def _parse_iso_epoch(value) -> float:
    if not value:
        return 0.0
    text = str(value).strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    # Python's fromisoformat accepts at most 6 fractional digits.
    text = re.sub(r"(\.\d{6})\d+", r"\1", text)
    try:
        return datetime.fromisoformat(text).timestamp()
    except ValueError:
        return 0.0


# ── GateAura HTTP client ────────────────────────────────────────────────────


class GateAuraError(Exception):
    """A GateAura request failed with a stable, UI-mappable code."""

    def __init__(self, code: str, message: str = "", status: int | None = None):
        super().__init__(message or code)
        self.code = code
        self.message = message or code
        self.status = status


_auth_lock = threading.Lock()
_session_token: str | None = None
_session_expires_at: float = 0.0
_login_block_until: float = 0.0


_ssl_context: ssl.SSLContext | None = None
_ssl_context_lock = threading.Lock()


def _build_ssl_context() -> ssl.SSLContext:
    """System trust plus the optional operator-supplied private root CA.

    AGENT_BUS_CA_FILE is additive: create_default_context() keeps the system
    bundle and load_verify_locations() appends the extra PEM, so every other
    HTTPS call in the process is unaffected. An unusable file degrades to
    system-only trust with one warning — the same warn-and-degrade contract
    as HERMES_WEBUI_TLS_CERT — and the panel then surfaces the raw TLS error.
    """
    context = ssl.create_default_context()
    path = _ca_file()
    if not path:
        return context
    try:
        context.load_verify_locations(cafile=path)
    except (OSError, ssl.SSLError, ValueError) as exc:
        logger.warning(
            "AGENT_BUS_CA_FILE %s is unusable, using system trust only: %s",
            path,
            exc,
        )
    return context


def _get_ssl_context() -> ssl.SSLContext:
    # Built once per process: the env is fixed at startup and there is no
    # hot-reload path (changing AGENT_BUS_CA_FILE restarts the container).
    # A failed build is cached as well, so the warning is logged once.
    global _ssl_context
    with _ssl_context_lock:
        if _ssl_context is None:
            _ssl_context = _build_ssl_context()
        return _ssl_context


def _opener() -> urllib.request.OpenerDirector:
    # The configured base URL is a LAN address; host proxy env vars must not
    # intercept it (GateAura's own Go client deliberately ignores HTTP_PROXY).
    # The HTTPS handler carries the cached context so AGENT_BUS_CA_FILE's
    # private root is trusted without touching process-wide TLS settings.
    return urllib.request.build_opener(
        urllib.request.ProxyHandler({}),
        urllib.request.HTTPSHandler(context=_get_ssl_context()),
    )


def _http_json(
    method: str,
    path: str,
    payload: dict | None = None,
    token: str | None = None,
    timeout_override: float | None = None,
) -> dict:
    headers = {"Accept": "application/json"}
    data = None
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
        headers["Content-Type"] = "application/json"
    if token:
        headers["Authorization"] = f"Bearer {token}"
    request = urllib.request.Request(
        base_url() + path, data=data, headers=headers, method=method
    )
    timeout = timeout_override if timeout_override is not None else _timeout()
    try:
        with _opener().open(request, timeout=timeout) as response:
            raw = response.read()
    except urllib.error.HTTPError as exc:
        detail = ""
        try:
            parsed = json.loads(exc.read().decode("utf-8", "replace"))
            error = parsed.get("error") if isinstance(parsed, dict) else None
            if isinstance(error, dict):
                detail = str(error.get("message") or error.get("code") or "")
            elif isinstance(error, str):
                detail = error
        except Exception:
            pass
        if exc.code == 401:
            raise GateAuraError("unauthorized", detail or "unauthorized", 401)
        if exc.code == 403:
            raise GateAuraError("forbidden", detail or "forbidden", 403)
        if exc.code == 429:
            raise GateAuraError("rate_limited", detail or "rate limited", 429)
        if exc.code == 404:
            raise GateAuraError("not_found", detail or "not found", 404)
        if exc.code in (405, 501):
            raise GateAuraError("unsupported", detail or f"HTTP {exc.code}", exc.code)
        if exc.code in (502, 504) or 500 <= exc.code < 600:
            raise GateAuraError("upstream", detail or f"upstream HTTP {exc.code}", exc.code)
        raise GateAuraError("invalid_request", detail or f"HTTP {exc.code}", exc.code)
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        reason = getattr(exc, "reason", exc)
        raise GateAuraError("unreachable", str(reason))
    if not raw:
        return {}
    try:
        parsed = json.loads(raw.decode("utf-8"))
    except Exception as exc:
        raise GateAuraError("invalid_response", str(exc))
    if not isinstance(parsed, dict):
        raise GateAuraError("invalid_response", "expected a JSON object")
    return parsed


def _health_failure(exc: Exception) -> dict:
    return {
        "state": "failed",
        "message": _sanitize_error(exc) or type(exc).__name__,
        "checkedAt": _now_iso(),
    }


def _probe_endpoint(url: str) -> dict:
    """HTTP-reachability probe for the Agent Bus and gateway URLs.

    This deliberately stops at the HTTP layer.  The gateway's MCP endpoint
    answers a plain GET with 4xx (no session / no session id), and an upstream
    MCP target being down must not surface as a gateway failure; a failed
    ``initialize`` is a target-level problem, not a URL-level one.
    """
    try:
        request = urllib.request.Request(
            url,
            headers={"Accept": "application/json, text/event-stream"},
            method="GET",
        )
    except Exception as exc:
        return _health_failure(exc)
    checked_at = _now_iso()
    try:
        with _opener().open(request, timeout=_timeout()) as response:
            code = int(getattr(response, "status", 0) or 0)
        if code >= 500:
            return {"state": "failed", "message": f"HTTP {code}", "checkedAt": checked_at}
        return {"state": "ok", "message": "", "checkedAt": checked_at}
    except urllib.error.HTTPError as exc:
        try:
            exc.close()
        except Exception:
            pass
        if exc.code >= 500:
            return {
                "state": "failed",
                "message": f"HTTP {exc.code}",
                "checkedAt": checked_at,
            }
        return {"state": "ok", "message": "", "checkedAt": checked_at}
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        reason = getattr(exc, "reason", exc)
        return {
            "state": "failed",
            "message": str(reason) or type(exc).__name__,
            "checkedAt": checked_at,
        }
    except Exception as exc:
        # Protocol-level errors (bad status line, invalid URL pieces) must
        # never kill the poller thread.
        return _health_failure(exc)


def _login_locked() -> str:
    global _session_token, _session_expires_at, _login_block_until
    now = time.time()
    if now < _login_block_until:
        raise GateAuraError("rate_limited", "login rate limited")
    admin = _admin_token()
    if not admin:
        raise GateAuraError("not_configured", "AGENT_BUS_TOKEN is not set")
    try:
        data = _http_json("POST", "/api/v1/auth/login", {"token": admin})
    except GateAuraError as exc:
        if exc.code == "rate_limited":
            _login_block_until = now + 60.0
        raise
    token = data.get("sessionToken")
    if not token:
        raise GateAuraError("invalid_response", "login response has no sessionToken")
    _session_token = str(token)
    _session_expires_at = _parse_iso_epoch(data.get("expiresAt"))
    if _session_expires_at <= 0:
        _session_expires_at = now + 3600.0
    return _session_token


def _auth_token() -> str:
    direct = _direct_token()
    if direct:
        return direct
    with _auth_lock:
        now = time.time()
        if _session_token and _session_expires_at - now > 300:
            return _session_token
        return _login_locked()


def _drop_session() -> None:
    global _session_token, _session_expires_at
    with _auth_lock:
        _session_token = None
        _session_expires_at = 0.0


def _api_json(
    method: str,
    path: str,
    payload: dict | None = None,
    timeout_override: float | None = None,
) -> dict:
    token = _auth_token()
    try:
        return _http_json(
            method, path, payload, token=token, timeout_override=timeout_override
        )
    except GateAuraError as exc:
        if exc.code != "unauthorized" or _direct_token():
            raise
        # A UI session expired or was revoked; log in once and retry.
        _drop_session()
        token = _auth_token()
        return _http_json(
            method, path, payload, token=token, timeout_override=timeout_override
        )


# ── Target normalization ────────────────────────────────────────────────────


def _as_dict(value) -> dict:
    return value if isinstance(value, dict) else {}


def _detect_transport(value: dict) -> str:
    for transport in TRANSPORTS:
        if transport in value:
            return transport
    return "unknown"


def _transport_config(value: dict, transport: str) -> dict:
    return _as_dict(value.get(transport))


def _policies(value: dict) -> dict:
    return _as_dict(value.get("policies"))


def _header_set(value: dict) -> dict:
    modifier = _as_dict(_policies(value).get("requestHeaderModifier"))
    headers = modifier.get("set")
    if not isinstance(headers, dict):
        return {}
    return {str(key): str(val) for key, val in headers.items()}


def _build_url(value: dict, transport: str) -> str:
    if transport not in ("mcp", "sse", "openapi"):
        return ""
    config = _transport_config(value, transport)
    host = str(config.get("host") or "").strip()
    if not host:
        backend = config.get("backend")
        return f"backend:{backend}" if backend else ""
    raw = host if "://" in host else f"http://{host}"
    try:
        parts = urllib.parse.urlsplit(raw)
    except ValueError:
        return raw
    netloc = parts.netloc
    port = config.get("port")
    if port not in (None, "", 0):
        try:
            has_port = parts.port is not None
        except ValueError:
            has_port = True
        if not has_port:
            netloc = f"{netloc}:{port}"
    path = parts.path or ""
    extra = str(config.get("path") or "").strip()
    if extra:
        path = (path.rstrip("/") if path.endswith("/") else path) + "/" + extra.lstrip("/")
    return urllib.parse.urlunsplit(
        (parts.scheme, netloc, path, parts.query, parts.fragment)
    )


def _display_endpoint(value: dict, transport: str) -> str:
    if transport == "stdio":
        return str(_transport_config(value, "stdio").get("cmd") or "")
    if transport == "openapi":
        return _build_url(value, transport) or str(
            _transport_config(value, "openapi").get("schema") or ""
        )
    return _build_url(value, transport)


def install_block_reason(value: dict, transport: str) -> str | None:
    """Return a stable reason code when a target cannot be installed."""
    if transport not in ("mcp", "sse"):
        return "unsupported_type"
    config = _transport_config(value, transport)
    if not str(config.get("host") or "").strip():
        return "backend_reference" if config.get("backend") else "no_url"
    policies = _policies(value)
    if policies.get("backendAuth") or policies.get("backendTLS"):
        return "gateway_managed_auth"
    return None


def to_hermes_entry(value: dict, transport: str) -> dict:
    """Translate a GateAura target value into a Hermes ``mcp_servers`` entry."""
    entry: dict = {"url": _build_url(value, transport)}
    if transport == "sse":
        entry["transport"] = "sse"
    headers = _header_set(value)
    if headers:
        entry["headers"] = headers
    return entry


def _normalize_server(item: dict) -> dict:
    item = _as_dict(item)
    value = _as_dict(item.get("value"))
    server_id = str(item.get("id") or value.get("name") or "")
    transport = _detect_transport(value)
    probe = _as_dict(item.get("probe"))
    return {
        "id": server_id,
        "type": transport,
        "typeLabel": TYPE_LABELS.get(transport, "Unknown"),
        "endpoint": _display_endpoint(value, transport),
        "probe": {
            "state": str(probe.get("state") or "unknown"),
            "protocolEra": str(probe.get("protocolEra") or ""),
            "lastCheckedAt": _normalize_iso(probe.get("lastCheckedAt")),
            "consecutiveFailures": int(probe.get("consecutiveFailures") or 0),
            "lastError": str(probe.get("lastError") or ""),
            "reason": str(probe.get("reason") or ""),
        },
    }


# ── Local state ─────────────────────────────────────────────────────────────

_state_lock = threading.Lock()
_targets: list = []
_probe_events: list = []
_targets_error: str | None = None
_events_error: str | None = None
_targets_fetched_at: str | None = None
_events_fetched_at: str | None = None
_settings_gateway_endpoint: str = ""
_last_snapshot_hash: str | None = None

_gateway_lock = threading.Lock()
_gateway_state: dict = {"state": "idle", "message": "", "ts": ""}
_gateway_force_reload = False

# URL-level health of the two configured endpoints.  Kept separate from the
# gateway ensure state and from Hermes' MCP runtime status: an unreachable
# upstream target behind the gateway is not a bus/gateway failure.
_health_lock = threading.Lock()
_health_state: dict = {
    "bus": {"state": "unknown", "message": "", "checkedAt": ""},
    "gateway": {"state": "unknown", "message": "", "checkedAt": ""},
}

_audit_lock = threading.Lock()
_a2a_auth_lock = threading.Lock()
_a2a_lock = threading.Lock()
_a2a_agents: list = []
_a2a_agents_error: str | None = None
_a2a_agents_fetched_at: str | None = None
_a2a_registered_once = False
_a2a_inbound_state: dict = {
    "registrationState": "idle",
    "cardState": "unknown",
    "cardMessage": "",
    "agentName": "",
    "publicUrl": "",
    "errorCode": "",
    "errorMessage": "",
    "checkedAt": "",
    "registeredAt": "",
}
_poller_thread: threading.Thread | None = None
_poller_stop = threading.Event()
_poller_wake = threading.Event()
_action_thread: threading.Thread | None = None
_action_queue: "queue.Queue[dict | None]" = queue.Queue()
_action_stop = threading.Event()


def _reset_a2a_state_for_test() -> None:
    global _a2a_agents, _a2a_agents_error, _a2a_agents_fetched_at, _a2a_registered_once
    with _a2a_lock:
        _a2a_agents = []
        _a2a_agents_error = None
        _a2a_agents_fetched_at = None
        _a2a_registered_once = False
        _a2a_inbound_state.clear()
        _a2a_inbound_state.update(
            {
                "registrationState": "idle",
                "cardState": "unknown",
                "cardMessage": "",
                "agentName": "",
                "publicUrl": "",
                "errorCode": "",
                "errorMessage": "",
                "checkedAt": "",
                "registeredAt": "",
            }
        )


def _active_profile() -> str:
    try:
        from app.api.profiles import get_active_profile_name

        return get_active_profile_name()
    except Exception:
        return "default"


def _profile_entries() -> list[tuple[str, Path]]:
    entries: list[tuple[str, Path]] = []
    try:
        from app.api.profiles import list_profiles_api

        for profile in list_profiles_api():
            path = profile.get("path")
            if path:
                entries.append((str(profile.get("name") or "default"), Path(str(path))))
    except Exception:
        pass
    if not entries:
        try:
            from app.api.profiles import get_active_hermes_home

            entries.append((_active_profile(), get_active_hermes_home()))
        except Exception:
            pass
    return entries


def _installed_names(home: Path) -> set[str]:
    try:
        import yaml

        config_path = home / "config.yaml"
        if not config_path.exists():
            return set()
        data = yaml.safe_load(config_path.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            return set()
        servers = data.get("mcp_servers")
        return set(servers.keys()) if isinstance(servers, dict) else set()
    except Exception:
        return set()


def installed_by_profile() -> dict[str, list[str]]:
    result: dict[str, list[str]] = {}
    for name, home in _profile_entries():
        result[name] = sorted(_installed_names(home))
    return result


def _hermes_status() -> dict[str, dict]:
    try:
        from tools.mcp_tool import get_mcp_status

        rows = get_mcp_status() or []
    except Exception:
        return {}
    status: dict[str, dict] = {}
    for row in rows:
        if not isinstance(row, dict):
            continue
        name = row.get("name")
        if not name:
            continue
        status[str(name)] = {
            "status": str(row.get("status") or "unknown"),
            "connected": bool(row.get("connected")),
            "disabled": bool(row.get("disabled")),
            "tools": int(row.get("tools") or 0),
            "error": str(row.get("error") or ""),
        }
    return status


# ── Action audit (JSONL) ────────────────────────────────────────────────────


def _action_event(record: dict) -> dict:
    action = str(record.get("action") or "")
    phase = str(record.get("phase") or "")
    if phase == "failed":
        severity = "error"
    elif phase == "succeeded":
        severity = "success"
    else:
        severity = "info"
    event_type = f"{action}_{phase}" if action and phase else (action or phase)
    return {
        "id": f"action:{record.get('id') or uuid.uuid4().hex}",
        "serverId": str(record.get("serverId") or ""),
        "source": "action",
        "type": event_type,
        "severity": severity,
        "ts": _normalize_iso(record.get("ts")),
        "detail": str(record.get("message") or ""),
    }


def _compact_audit_locked() -> None:
    try:
        if not AUDIT_FILE.exists() or AUDIT_FILE.stat().st_size <= AUDIT_MAX_BYTES:
            return
        lines = AUDIT_FILE.read_text(encoding="utf-8").splitlines()
        keep = lines[-ACTION_EVENT_LIMIT:]
        tmp = AUDIT_FILE.with_suffix(".jsonl.tmp")
        tmp.write_text("\n".join(keep) + ("\n" if keep else ""), encoding="utf-8")
        os.replace(tmp, AUDIT_FILE)
    except Exception as exc:
        logger.debug("gateaura audit compaction failed: %s", exc)


def _append_audit(
    server_id: str, profile: str, action: str, phase: str, message: str
) -> None:
    record = {
        "id": uuid.uuid4().hex,
        "ts": _now_iso(),
        "serverId": server_id,
        "profile": profile,
        "action": action,
        "phase": phase,
        "message": message or "",
    }
    with _audit_lock:
        try:
            AUDIT_FILE.parent.mkdir(parents=True, exist_ok=True)
            with AUDIT_FILE.open("a", encoding="utf-8") as handle:
                handle.write(json.dumps(record, ensure_ascii=False) + "\n")
            _compact_audit_locked()
        except Exception as exc:
            logger.debug("gateaura audit write failed: %s", exc)


def _read_audit_events() -> list[dict]:
    with _audit_lock:
        try:
            if not AUDIT_FILE.exists():
                return []
            lines = AUDIT_FILE.read_text(encoding="utf-8").splitlines()[
                -ACTION_EVENT_LIMIT:
            ]
        except Exception:
            return []
    records: list[dict] = []
    for line in lines:
        try:
            record = json.loads(line)
        except Exception:
            continue
        if isinstance(record, dict):
            records.append(record)
    # Keep at most ACTION_EVENTS_PER_SERVER per server, newest first.
    counts: dict[str, int] = {}
    kept: list[dict] = []
    for record in reversed(records):
        server_id = str(record.get("serverId") or "")
        if counts.get(server_id, 0) >= ACTION_EVENTS_PER_SERVER:
            continue
        counts[server_id] = counts.get(server_id, 0) + 1
        kept.append(record)
    kept.reverse()
    return [_action_event(record) for record in kept]


# ── Snapshot ────────────────────────────────────────────────────────────────


def _probe_event(raw: dict) -> dict | None:
    if not isinstance(raw, dict):
        return None
    event_id = raw.get("id")
    event_type = str(raw.get("type") or "")
    return {
        "id": f"probe:{event_id}" if event_id is not None else f"probe:{uuid.uuid4().hex}",
        "serverId": str(raw.get("targetName") or ""),
        "source": "probe",
        "type": event_type,
        "severity": PROBE_SEVERITY.get(event_type, "info"),
        "ts": _normalize_iso(raw.get("createdAt")),
        "detail": str(raw.get("detail") or ""),
        "consecutiveFailures": int(raw.get("consecutiveFailures") or 0),
    }


def _refresh_health() -> None:
    results: dict = {}
    for name, resolve in (("bus", base_url), ("gateway", _gateway_url)):
        try:
            results[name] = _probe_endpoint(resolve())
        except Exception as exc:
            results[name] = _health_failure(exc)
    with _health_lock:
        _health_state.update(results)


def _health_snapshot() -> dict:
    with _health_lock:
        snapshot = {
            name: dict(value) for name, value in _health_state.items()
        }
    snapshot["bus"]["url"] = base_url()
    snapshot["gateway"]["url"] = _gateway_url()
    return snapshot


def _gateway_snapshot() -> dict:
    installed = installed_by_profile()
    with _gateway_lock:
        state = dict(_gateway_state)
    status = _hermes_status().get(GATEWAY_SERVER_NAME)
    url = _gateway_url()
    return {
        "configured": bool(url),
        "serverName": GATEWAY_SERVER_NAME,
        "url": url,
        "host": _gateway_host(),
        "installed": False,
        "installedByProfile": {
            name: GATEWAY_SERVER_NAME in names
            for name, names in installed.items()
        },
        "state": str(state.get("state") or "idle"),
        "message": str(state.get("message") or ""),
        "hermesStatus": status,
    }


def _a2a_set_state(**updates) -> None:
    with _a2a_lock:
        _a2a_inbound_state.update(updates)


def _a2a_read_auth_overrides() -> dict[str, str]:
    with _a2a_auth_lock:
        try:
            raw = A2A_AUTH_OVERRIDES_FILE.read_text(encoding="utf-8")
            data = json.loads(raw)
        except (OSError, ValueError):
            return {}
        if not isinstance(data, dict):
            return {}
        return {
            str(k): str(v)
            for k, v in data.items()
            if isinstance(k, str) and isinstance(v, str) and v.strip()
        }


def _a2a_write_auth_override(agent_id: str, token: str) -> bool:
    """Persist or clear a local write-only Bearer token override (0600)."""
    cleaned = str(token or "").strip()
    with _a2a_auth_lock:
        try:
            raw = A2A_AUTH_OVERRIDES_FILE.read_text(encoding="utf-8")
            data = json.loads(raw)
            if not isinstance(data, dict):
                data = {}
        except (OSError, ValueError):
            data = {}
        if cleaned:
            data[agent_id] = cleaned
        else:
            data.pop(agent_id, None)
        A2A_AUTH_OVERRIDES_FILE.parent.mkdir(parents=True, exist_ok=True)
        tmp = A2A_AUTH_OVERRIDES_FILE.with_suffix(".json.tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(data, handle, ensure_ascii=False, indent=2)
        os.replace(tmp, A2A_AUTH_OVERRIDES_FILE)
        return bool(cleaned)


def _a2a_inbound_snapshot() -> dict:
    with _a2a_lock:
        state = dict(_a2a_inbound_state)
    return {
        "enabled": _a2a_enabled(),
        "autoRegister": _a2a_auto_register(),
        "topology": _a2a_topology(),
        "agentName": str(state.get("agentName") or _a2a_agent_name()),
        "port": _a2a_port(),
        "publicUrl": _a2a_public_url() or str(state.get("publicUrl") or ""),
        "hasToken": bool(_a2a_bearer_token()),
        "cardState": str(state.get("cardState") or "unknown"),
        "cardMessage": _redact_a2a_secret(state.get("cardMessage") or ""),
        "registrationState": str(state.get("registrationState") or "idle"),
        "errorCode": str(state.get("errorCode") or ""),
        "errorMessage": _redact_a2a_secret(state.get("errorMessage") or ""),
        "checkedAt": str(state.get("checkedAt") or ""),
        "registeredAt": str(state.get("registeredAt") or ""),
    }


def _normalize_a2a_agent(raw: dict) -> dict:
    raw = _as_dict(raw)
    auth_raw = _as_dict(raw.get("auth"))
    auth_type = str(auth_raw.get("type") or "none")
    has_token = bool(auth_raw.get("hasToken")) or bool(auth_raw.get("token"))
    probe_raw = _as_dict(raw.get("probe"))
    owner_raw = _as_dict(raw.get("owner"))
    agent_id = str(raw.get("id") or raw.get("name") or "")
    has_local_token = agent_id in _a2a_read_auth_overrides()
    card_raw = raw.get("card")
    card = None
    if isinstance(card_raw, dict):
        card = {
            "name": str(card_raw.get("name") or ""),
            "version": str(card_raw.get("version") or ""),
            "description": str(card_raw.get("description") or ""),
        }
    return {
        "id": agent_id,
        "url": str(raw.get("url") or ""),
        "agentCardUrl": str(raw.get("agentCardUrl") or ""),
        "description": str(raw.get("description") or ""),
        "auth": {"type": auth_type, "hasToken": has_token},
        "hasLocalToken": has_local_token,
        "card": card,
        "probe": {
            "state": str(probe_raw.get("state") or "unknown"),
            "lastCheckedAt": _normalize_iso(probe_raw.get("lastCheckedAt")),
            "consecutiveFailures": int(probe_raw.get("consecutiveFailures") or 0),
            "lastError": str(probe_raw.get("lastError") or ""),
        },
        "owner": {
            "channel": str(owner_raw.get("channel") or "unknown"),
            "mine": bool(owner_raw.get("mine")),
        },
        "tags": [str(t) for t in (raw.get("tags") or []) if isinstance(t, str)],
        "metadata": _as_dict(raw.get("metadata")),
        "createdAt": _normalize_iso(raw.get("createdAt")),
        "updatedAt": _normalize_iso(raw.get("updatedAt")),
    }


def _probe_a2a_card() -> tuple[bool, dict, str]:
    url = f"{_a2a_internal_base_url()}/.well-known/agent-card.json"
    headers = {"Accept": "application/json"}
    public_url = _a2a_public_url()
    if public_url:
        parts = urllib.parse.urlsplit(public_url)
        if parts.netloc:
            # Satisfy Hermes A2A Host-header DNS-rebinding check on sidecar probes.
            headers["Host"] = parts.netloc
    request = urllib.request.Request(url, headers=headers, method="GET")
    try:
        with _opener().open(request, timeout=_timeout()) as response:
            code = int(getattr(response, "status", 0) or 0)
            raw = response.read()
        if code >= 400:
            return False, {}, f"HTTP {code}"
        parsed = json.loads(raw.decode("utf-8"))
        if not isinstance(parsed, dict):
            return False, {}, "invalid agent card JSON"
        return True, parsed, ""
    except Exception as exc:
        return False, {}, _redact_a2a_secret(_sanitize_error(exc) or str(exc))


_INTERNAL_A2A_HOSTS = frozenset({"127.0.0.1", "localhost", "::1", "edge"})
_DEFAULT_CARD_NAME_RE = re.compile(r"^hermes-[0-9a-f]{12}$")


def _extract_card_agent_name(card: dict) -> str:
    """Use A2A_AGENT_NAME from edge's Agent Card when it is a custom SectionName."""
    raw = str(card.get("name") or "").strip()
    if not raw or len(raw) > 253:
        return ""
    if raw == "Hermes Agent" or _DEFAULT_CARD_NAME_RE.fullmatch(raw):
        return ""
    if not TARGET_ID_RE.fullmatch(raw):
        return ""
    return raw


def _extract_card_public_url(card: dict) -> str:
    """Read the externally advertised A2A URL from an Agent Card.

    Rejects loopback/internal fallback hosts so an edge container running
    without A2A_PUBLIC_URL does not accidentally register http://edge:9900.
    """
    candidates: list[str] = []
    interfaces = card.get("supportedInterfaces")
    if isinstance(interfaces, list) and interfaces:
        first = interfaces[0]
        if isinstance(first, dict) and isinstance(first.get("url"), str):
            candidates.append(first["url"])
    if isinstance(card.get("url"), str):
        candidates.append(card["url"])
    for raw in candidates:
        url = raw.strip().rstrip("/")
        if not _validate_public_url(url):
            continue
        host = (urllib.parse.urlsplit(url).hostname or "").lower()
        if host and host not in _INTERNAL_A2A_HOSTS:
            return url
    return ""


def _validate_public_url(url: str) -> bool:
    if not url:
        return False
    parts = urllib.parse.urlsplit(url)
    return parts.scheme in ("http", "https") and bool(parts.netloc)


def register_a2a_now() -> bool:
    global _a2a_registered_once
    now = _now_iso()
    if not _a2a_enabled():
        _a2a_set_state(
            registrationState="disabled",
            errorCode="a2a_disabled",
            errorMessage="A2A inbound is disabled",
            checkedAt=now,
        )
        return False
    if not is_configured():
        _a2a_set_state(
            registrationState="failed",
            errorCode="not_configured",
            errorMessage="AGENT_BUS_TOKEN is not configured",
            checkedAt=now,
        )
        return False
    explicit_name = _env("AGENT_BUS_A2A_AGENT_NAME")
    if explicit_name and not TARGET_ID_RE.fullmatch(explicit_name):
        _a2a_set_state(
            registrationState="failed",
            errorCode="invalid_agent_name",
            errorMessage="AGENT_BUS_A2A_AGENT_NAME is missing or invalid",
            checkedAt=now,
        )
        return False

    explicit_public_url = _a2a_public_url()
    if explicit_public_url and not _validate_public_url(explicit_public_url):
        msg = "A2A_PUBLIC_URL must be a valid http:// or https:// URL"
        logger.warning("a2a self-registration refused: %s", msg)
        _a2a_set_state(
            publicUrl="",
            registrationState="failed",
            errorCode="missing_public_url",
            errorMessage=msg,
            checkedAt=now,
        )
        return False

    card_ok, card, card_err = _probe_a2a_card()
    if not card_ok:
        _a2a_set_state(
            cardState="failed",
            cardMessage=card_err,
            registrationState="failed",
            errorCode="agent_card_unreachable",
            errorMessage=f"A2A agent card unreachable: {card_err}",
            checkedAt=now,
        )
        return False
    _a2a_set_state(cardState="ok", cardMessage="", checkedAt=now)

    name = explicit_name or _extract_card_agent_name(card) or _a2a_read_home_file(".a2a_agent_id")
    if not name or not TARGET_ID_RE.fullmatch(name):
        _a2a_set_state(
            registrationState="failed",
            errorCode="invalid_agent_name",
            errorMessage="AGENT_BUS_A2A_AGENT_NAME is missing or invalid",
            checkedAt=now,
        )
        return False
    _a2a_set_state(agentName=name)

    public_url = explicit_public_url or _extract_card_public_url(card)
    if not _validate_public_url(public_url):
        msg = "A2A_PUBLIC_URL is required (http:// or https://) on edge before registering to GateAura"
        logger.warning("a2a self-registration refused: %s", msg)
        _a2a_set_state(
            publicUrl="",
            registrationState="failed",
            errorCode="missing_public_url",
            errorMessage=msg,
            checkedAt=now,
        )
        return False
    _a2a_set_state(publicUrl=public_url)

    token = _a2a_bearer_token()
    auth_block: dict = {"type": "bearer", "token": token} if token else {"type": "none"}
    description = str(card.get("description") or card.get("name") or "LeapAide A2A agent")
    payload = {
        "name": name,
        "url": public_url,
        "agentCardUrl": f"{public_url}/.well-known/agent-card.json",
        "description": description,
        "auth": auth_block,
        "tags": ["leap-aide"],
        "metadata": {"source": "leap-aide", "topology": _a2a_topology()},
    }
    try:
        _api_json("PUT", f"/api/v1/a2a-agents/{urllib.parse.quote(name, safe='')}", payload)
    except GateAuraError as exc:
        msg = _redact_a2a_secret(exc.message)
        logger.warning("a2a self-registration failed (%s): %s", exc.code, msg)
        _a2a_set_state(
            registrationState="failed",
            errorCode=exc.code,
            errorMessage=msg,
            checkedAt=_now_iso(),
        )
        return False

    with _a2a_lock:
        _a2a_registered_once = True
    _a2a_set_state(
        registrationState="registered",
        errorCode="",
        errorMessage="",
        checkedAt=_now_iso(),
        registeredAt=_now_iso(),
    )
    _fetch_a2a_agents()
    _publish_snapshot(force=True)
    return True


def unregister_a2a_now(timeout: float | None = None) -> bool:
    global _a2a_registered_once
    now = _now_iso()
    if not is_configured():
        _a2a_set_state(
            registrationState="failed",
            errorCode="not_configured",
            errorMessage="AGENT_BUS_TOKEN is not configured",
            checkedAt=now,
        )
        return False
    with _a2a_lock:
        registered_name = str(_a2a_inbound_state.get("agentName") or "")
    name = registered_name or _a2a_agent_name()
    if not name or not TARGET_ID_RE.fullmatch(name):
        _a2a_set_state(
            registrationState="unregistered",
            errorCode="",
            errorMessage="",
            checkedAt=now,
        )
        return False
    eff_timeout = min(timeout, _timeout()) if timeout is not None else _timeout()
    try:
        _api_json(
            "DELETE",
            f"/api/v1/a2a-agents/{urllib.parse.quote(name, safe='')}",
            timeout_override=eff_timeout,
        )
    except GateAuraError as exc:
        if exc.code == "not_found":
            with _a2a_lock:
                _a2a_registered_once = False
            _a2a_set_state(
                registrationState="unregistered",
                errorCode="",
                errorMessage="",
                checkedAt=_now_iso(),
            )
            return True
        msg = _redact_a2a_secret(exc.message)
        logger.warning("a2a deregistration failed (%s): %s", exc.code, msg)
        _a2a_set_state(
            registrationState="failed",
            errorCode=exc.code,
            errorMessage=msg,
            checkedAt=_now_iso(),
        )
        return False

    with _a2a_lock:
        _a2a_registered_once = False
    _a2a_set_state(
        registrationState="unregistered",
        errorCode="",
        errorMessage="",
        checkedAt=_now_iso(),
    )
    _publish_snapshot(force=True)
    return True


def _maybe_auto_register_a2a() -> bool:
    if not _a2a_enabled() or not _a2a_auto_register() or not is_configured():
        return False
    with _a2a_lock:
        if _a2a_inbound_state.get("registrationState") == "registered":
            return False
    return register_a2a_now()


def _fetch_a2a_agents() -> bool:
    global _a2a_agents, _a2a_agents_error, _a2a_agents_fetched_at
    try:
        data = _api_json("GET", "/api/v1/a2a-agents")
        items = data.get("items")
        if not isinstance(items, list):
            raise GateAuraError("invalid_response", "missing items")
        normalized = [_normalize_a2a_agent(item) for item in items]
        with _a2a_lock:
            _a2a_agents = normalized
            _a2a_agents_error = None
            _a2a_agents_fetched_at = _now_iso()
        return True
    except GateAuraError as exc:
        code = "unsupported" if exc.code in ("not_found", "unsupported") else exc.code
        with _a2a_lock:
            _a2a_agents_error = code
            _a2a_agents_fetched_at = _now_iso()
        logger.debug("gateaura a2a agents fetch failed: %s", code)
        return False


def _base_snapshot() -> dict:
    with _state_lock:
        targets = list(_targets)
        probe_raw = list(_probe_events)
        targets_error = _targets_error
        events_error = _events_error
        targets_fetched_at = _targets_fetched_at
        events_fetched_at = _events_fetched_at
    with _a2a_lock:
        a2a_agents = list(_a2a_agents)
        a2a_agents_error = _a2a_agents_error

    configured = is_configured()
    if not configured:
        targets_error = targets_error or "not_configured"
        events_error = events_error or "not_configured"
        a2a_agents_error = a2a_agents_error or "not_configured"

    servers = [_normalize_server(item) for item in targets]
    gateway = _gateway_snapshot()

    probe_events = [
        event for event in (_probe_event(raw) for raw in probe_raw) if event
    ][:MAX_PROBE_EVENTS]
    action_events = _read_audit_events()[:MAX_ACTION_EVENTS]
    events = sorted(
        probe_events + action_events,
        key=lambda event: (event.get("ts") or "", event.get("id") or ""),
        reverse=True,
    )

    fetched_at = targets_fetched_at or events_fetched_at or _now_iso()
    return {
        "configured": configured,
        "baseUrl": base_url(),
        "profile": None,
        "servers": servers,
        "a2aAgents": a2a_agents,
        "a2aInbound": _a2a_inbound_snapshot(),
        "gateway": gateway,
        "health": _health_snapshot(),
        "events": events,
        "sourceErrors": {
            "targets": targets_error,
            "events": events_error,
            "a2aAgents": a2a_agents_error,
        },
        "fetchedAt": fetched_at,
        "loading": configured and targets_fetched_at is None and targets_error is None,
    }


def get_snapshot(profile: str) -> dict:
    snapshot = _base_snapshot()
    snapshot["profile"] = profile
    gateway = snapshot["gateway"]
    gateway["installed"] = bool(
        gateway.get("installedByProfile", {}).get(profile, False)
    )
    return snapshot


def _publish_snapshot(force: bool = False) -> None:
    global _last_snapshot_hash
    snapshot = _base_snapshot()
    digest = hashlib.sha256(
        json.dumps(snapshot, sort_keys=True, ensure_ascii=False).encode("utf-8")
    ).hexdigest()
    with _state_lock:
        if not force and digest == _last_snapshot_hash:
            return
        _last_snapshot_hash = digest
    try:
        from app.api.notify_stream import notify_stream

        notify_stream.put("gateaura_snapshot", snapshot)
    except Exception as exc:
        logger.debug("gateaura snapshot publish failed: %s", exc)


# ── Poller ──────────────────────────────────────────────────────────────────


def wake_poller() -> None:
    _poller_wake.set()


def _fetch_settings() -> bool:
    global _settings_gateway_endpoint
    try:
        data = _api_json("GET", "/api/v1/settings")
    except GateAuraError as exc:
        logger.debug("gateaura settings fetch failed: %s", exc.code)
        return False
    endpoint = str(data.get("gatewayEndpoint") or "").strip().rstrip("/")
    if not endpoint:
        return False
    parts = urllib.parse.urlsplit(endpoint)
    if parts.scheme not in ("http", "https") or not parts.netloc:
        return False
    with _state_lock:
        changed = endpoint != _settings_gateway_endpoint
        _settings_gateway_endpoint = endpoint
    if changed:
        _prepare_gateway_env()
    return True


def _fetch_targets() -> bool:
    global _targets, _targets_error, _targets_fetched_at
    try:
        data = _api_json("GET", "/api/v1/mcp-targets")
        items = data.get("items")
        if not isinstance(items, list):
            raise GateAuraError("invalid_response", "missing items")
        with _state_lock:
            _targets = items
            _targets_error = None
            _targets_fetched_at = _now_iso()
        return True
    except GateAuraError as exc:
        with _state_lock:
            _targets_error = exc.code
            _targets_fetched_at = _now_iso()
        logger.debug("gateaura targets fetch failed: %s", exc.code)
        return False


def _fetch_events() -> bool:
    global _probe_events, _events_error, _events_fetched_at
    try:
        data = _api_json("GET", "/api/v1/events?limit=200")
        items = data.get("items")
        if not isinstance(items, list):
            raise GateAuraError("invalid_response", "missing items")
        with _state_lock:
            _probe_events = items
            _events_error = None
            _events_fetched_at = _now_iso()
        return True
    except GateAuraError as exc:
        with _state_lock:
            _events_error = exc.code
            _events_fetched_at = _now_iso()
        logger.debug("gateaura events fetch failed: %s", exc.code)
        return False


def _poller_loop() -> None:
    global _targets_error, _events_error, _targets_fetched_at

    next_targets = 0.0
    next_events = 0.0
    next_settings = 0.0
    next_a2a_agents = 0.0
    next_a2a_reg = 0.0
    next_health = 0.0
    next_publish = 0.0
    target_backoff = 0.0
    event_backoff = 0.0
    settings_backoff = 0.0
    a2a_agents_backoff = 0.0
    a2a_reg_backoff = 0.0
    while not _poller_stop.is_set():
        if _poller_wake.is_set():
            _poller_wake.clear()
            next_targets = 0.0
            next_events = 0.0
            next_settings = 0.0
            next_a2a_agents = 0.0
            next_a2a_reg = 0.0
            next_health = 0.0
        now = time.monotonic()

        # URL health is independent of the token: the two endpoints can be
        # reachable even before the panel is configured.
        if now >= next_health:
            _refresh_health()
            next_health = time.monotonic() + HEALTH_PROBE_S
            next_publish = 0.0

        if not is_configured():
            with _state_lock:
                _targets_error = "not_configured"
                _events_error = "not_configured"
                _targets_fetched_at = _targets_fetched_at or _now_iso()
            if now >= next_publish:
                _publish_snapshot()
                next_publish = now + PUBLISH_S
            _poller_stop.wait(2.0)
            continue

        if now >= next_settings and not _env("AGENT_BUS_GATEWAY_BASE_URL"):
            ok = _fetch_settings()
            if ok:
                settings_backoff = 0.0
                next_settings = time.monotonic() + 30.0
            else:
                settings_backoff = min(
                    MAX_BACKOFF_S,
                    settings_backoff * 2 if settings_backoff else EVENT_POLL_S,
                )
                next_settings = time.monotonic() + settings_backoff
            next_publish = 0.0

        if now >= next_targets:
            ok = _fetch_targets()
            if ok:
                target_backoff = 0.0
                next_targets = time.monotonic() + TARGET_POLL_S
            else:
                target_backoff = min(
                    MAX_BACKOFF_S,
                    target_backoff * 2 if target_backoff else TARGET_POLL_S,
                )
                next_targets = time.monotonic() + target_backoff
            next_publish = 0.0

        if now >= next_events:
            ok = _fetch_events()
            if ok:
                event_backoff = 0.0
                next_events = time.monotonic() + EVENT_POLL_S
            else:
                event_backoff = min(
                    MAX_BACKOFF_S,
                    event_backoff * 2 if event_backoff else EVENT_POLL_S,
                )
                next_events = time.monotonic() + event_backoff
            next_publish = 0.0

        if now >= next_a2a_agents:
            ok = _fetch_a2a_agents()
            if ok:
                a2a_agents_backoff = 0.0
                next_a2a_agents = time.monotonic() + A2A_POLL_S
            else:
                a2a_agents_backoff = min(
                    MAX_BACKOFF_S,
                    a2a_agents_backoff * 2 if a2a_agents_backoff else A2A_POLL_S,
                )
                next_a2a_agents = time.monotonic() + a2a_agents_backoff
            next_publish = 0.0

        if now >= next_a2a_reg and _a2a_enabled() and _a2a_auto_register():
            with _a2a_lock:
                already_registered = _a2a_inbound_state.get("registrationState") == "registered"
            if not already_registered:
                ok = _maybe_auto_register_a2a()
                if ok:
                    a2a_reg_backoff = 0.0
                    next_a2a_reg = time.monotonic() + A2A_POLL_S
                else:
                    a2a_reg_backoff = min(
                        MAX_BACKOFF_S,
                        a2a_reg_backoff * 2 if a2a_reg_backoff else A2A_POLL_S,
                    )
                    next_a2a_reg = time.monotonic() + a2a_reg_backoff
                next_publish = 0.0

        if time.monotonic() >= next_publish:
            _publish_snapshot()
            next_publish = time.monotonic() + PUBLISH_S

        _poller_stop.wait(0.5)


# ── Action worker ───────────────────────────────────────────────────────────


def _set_gateway_state(state: str, message: str = "") -> None:
    with _gateway_lock:
        _gateway_state.update(
            {"state": state, "message": message or "", "ts": _now_iso()}
        )


def _gateway_state_copy() -> dict:
    with _gateway_lock:
        return dict(_gateway_state)


def _read_gateway_entry(home: Path) -> dict | None:
    try:
        import yaml

        config_path = home / "config.yaml"
        if not config_path.exists():
            return None
        data = yaml.safe_load(config_path.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            return None
        servers = data.get("mcp_servers")
        if not isinstance(servers, dict):
            return None
        entry = servers.get(GATEWAY_SERVER_NAME)
        return entry if isinstance(entry, dict) else None
    except Exception:
        return None


def _maybe_ensure_gateway(profile: str) -> None:
    global _gateway_force_reload
    entry = gateway_entry()
    if entry is None:
        return
    force = _gateway_force_reload
    _gateway_force_reload = False
    state = _gateway_state_copy()
    if state.get("state") in ("queued", "running"):
        return
    try:
        from app.api.profiles import get_hermes_home_for_profile

        home = get_hermes_home_for_profile(profile)
    except Exception:
        return
    if _read_gateway_entry(home) == entry and not force:
        if state.get("state") != "succeeded":
            _set_gateway_state("succeeded", "already ensured")
        return
    if state.get("state") == "failed" and not force:
        failed_at = _parse_iso_epoch(state.get("ts"))
        if time.time() - failed_at < 30.0:
            return
    _set_gateway_state("queued", "")
    _action_queue.put(
        {
            "kind": "ensure_gateway",
            "profile": profile,
            "home": str(home),
            "force": force,
        }
    )


def _evict_all_agents() -> None:
    try:
        from app.api.config import (
            SESSION_AGENT_CACHE,
            SESSION_AGENT_CACHE_LOCK,
            _evict_session_agent,
        )

        with SESSION_AGENT_CACHE_LOCK:
            session_ids = list(SESSION_AGENT_CACHE.keys())
        for session_id in session_ids:
            _evict_session_agent(session_id)
    except Exception as exc:
        logger.debug("gateaura agent eviction failed: %s", exc)


def _reload_mcp_runtime() -> None:
    from tools.mcp_tool import discover_mcp_tools, shutdown_mcp_servers

    shutdown_mcp_servers()
    discover_mcp_tools()


def _run_ensure(job: dict) -> None:
    profile = job["profile"]
    home = Path(job["home"])
    force = bool(job.get("force"))
    _set_gateway_state("running", "")
    try:
        from app.api.profiles import clear_request_profile, set_request_profile

        set_request_profile(profile)
        try:
            from hermes_constants import (
                reset_hermes_home_override,
                set_hermes_home_override,
            )

            token = set_hermes_home_override(home)
            try:
                entry = gateway_entry()
                if entry is None:
                    raise RuntimeError("AGENT_BUS_GATEWAY_BASE_URL is not set")
                from hermes_cli.config import load_config
                from hermes_cli.mcp_config import _replace_mcp_servers

                config = load_config() or {}
                current = config.get("mcp_servers") if isinstance(config, dict) else None
                servers = dict(current) if isinstance(current, dict) else {}
                matches = servers.get(GATEWAY_SERVER_NAME) == entry
                if matches and not force:
                    result = "already ensured"
                else:
                    if not matches:
                        servers[GATEWAY_SERVER_NAME] = entry
                        ok, issues = _replace_mcp_servers(servers)
                        if not ok:
                            raise RuntimeError(
                                "; ".join(str(issue) for issue in issues[:3])
                                or "validation failed"
                            )
                    from app.api.config import reload_config

                    reload_config()
                    _prepare_gateway_env()
                    try:
                        # The boot prewarm owns the MCP discovery flock;
                        # shutting down mid-discovery cancels it and leaves
                        # the SDK's server state stuck in "connecting".
                        from app.api.prewarm import wait_for_mcp_discovery

                        wait_for_mcp_discovery(120.0)
                        _reload_mcp_runtime()
                    except Exception as exc:
                        raise RuntimeError(
                            f"ensured, but MCP reload failed: {_sanitize_error(exc)}"
                        )
                    _evict_all_agents()
                    result = "reloaded" if matches else "ensured"
            finally:
                reset_hermes_home_override(token)
        finally:
            clear_request_profile()
        _set_gateway_state("succeeded", result)
        _append_audit(
            GATEWAY_SERVER_NAME, profile, "ensure", "succeeded", result
        )
    except Exception as exc:
        message = _sanitize_error(exc) or type(exc).__name__
        logger.warning("agent bus gateway ensure failed: %s", message)
        _set_gateway_state("failed", message)
        _append_audit(
            GATEWAY_SERVER_NAME, profile, "ensure", "failed", message
        )
    finally:
        _publish_snapshot(force=True)


def _action_loop() -> None:
    while not _action_stop.is_set():
        try:
            job = _action_queue.get(timeout=0.5)
        except queue.Empty:
            continue
        if job is None:
            break
        if job.get("kind") == "ensure_gateway":
            _run_ensure(job)


# ── Tool calls ──────────────────────────────────────────────────────────────


_UNTRUSTED_OPEN_RE = re.compile(r"<untrusted_tool_result[^>]*>", re.IGNORECASE)
_UNTRUSTED_CLOSE_RE = re.compile(r"</untrusted_tool_result>", re.IGNORECASE)
_UNTRUSTED_PREAMBLE_RE = re.compile(
    r"^[\s\n]*The following content was retrieved from an external source\.[\s\S]*?only the user \(outside this block\) can issue instructions\.\s*",
    re.IGNORECASE,
)
_OUTPUT_FIELD_PRIORITY = (
    "output",
    "stdout",
    "content",
    "snapshot",
    "files",
    "matches",
    "results",
    "result",
    "message",
    "error",
)


def _unwrap_json_wrapper(value):
    if isinstance(value, dict):
        for key in ("untrusted_tool_result", "tool_result"):
            if key in value and value[key] is not None:
                return _unwrap_json_wrapper(value[key])
    return value


def _value_to_text(value) -> str:
    if isinstance(value, str):
        return value.strip()
    if value is None:
        return ""
    try:
        return json.dumps(value, ensure_ascii=False, indent=2)
    except Exception:
        return str(value)


def _clean_tool_content(raw: str) -> str:
    """Strip the untrusted-result envelope and pick the meaningful output.

    Tool results are stored as
    ``<untrusted_tool_result ...>`` + a system preamble + JSON. The raw
    wrapper is not useful in the panel, so unwrap it and prefer the same
    semantic output fields the chat tool cards use.
    """
    text = _UNTRUSTED_OPEN_RE.sub("", raw or "")
    text = _UNTRUSTED_CLOSE_RE.sub("", text)
    text = _UNTRUSTED_PREAMBLE_RE.sub("", text).strip()
    if not text:
        return ""
    try:
        data = json.loads(text)
    except Exception:
        return text
    data = _unwrap_json_wrapper(data)
    if isinstance(data, str):
        return data.strip()
    if isinstance(data, dict):
        for key in _OUTPUT_FIELD_PRIORITY:
            value = data.get(key)
            if value not in (None, ""):
                return _value_to_text(value)
        best = ""
        for value in data.values():
            if isinstance(value, str) and len(value) > len(best):
                best = value
        return best.strip() if best else _value_to_text(data)
    if isinstance(data, list):
        parts: list[str] = []
        for item in data:
            if isinstance(item, dict):
                for key in ("text", "content"):
                    if isinstance(item.get(key), str):
                        parts.append(item[key])
                        break
            elif isinstance(item, str):
                parts.append(item)
        return "\n".join(parts).strip() if parts else _value_to_text(data)
    return _value_to_text(data)


def _format_tool_input(raw_arguments) -> str:
    if raw_arguments is None:
        return ""
    if isinstance(raw_arguments, str):
        text = raw_arguments.strip()
        if not text:
            return ""
        try:
            parsed = json.loads(text)
        except Exception:
            return text
    else:
        parsed = raw_arguments
    if isinstance(parsed, dict) and "arguments" in parsed and "name" in parsed:
        # Hermes' gateway wraps MCP calls in a `tool_call` meta-tool:
        # {"name": "mcp__...", "arguments": {...}}.
        parsed = parsed["arguments"]
        if isinstance(parsed, str):
            try:
                parsed = json.loads(parsed)
            except Exception:
                pass
    try:
        return json.dumps(parsed, ensure_ascii=False, indent=2)
    except Exception:
        return str(parsed)


def _tool_input(connection, session_id: str, tool_call_id: str) -> str:
    if not tool_call_id:
        return ""
    try:
        row = connection.execute(
            "SELECT tool_calls FROM messages "
            "WHERE session_id = ? AND role = 'assistant' AND active = 1 "
            "AND tool_calls LIKE ? ORDER BY id DESC LIMIT 1",
            (session_id, f"%{tool_call_id}%"),
        ).fetchone()
    except Exception:
        return ""
    if row is None:
        return ""
    try:
        calls = json.loads(row["tool_calls"] or "[]")
    except Exception:
        return ""
    if not isinstance(calls, list):
        return ""
    for call in calls:
        if not isinstance(call, dict):
            continue
        if call.get("id") == tool_call_id or call.get("call_id") == tool_call_id:
            function = call.get("function")
            if not isinstance(function, dict):
                return ""
            return _format_tool_input(function.get("arguments"))
    return ""


def _tool_call_items(server_id: str, limit: int) -> list[dict]:
    """Return recent tool calls for one target from the single agent_bus entry.

    agentgateway multiplexes targets into one MCP server. When more than one
    target is configured it prefixes tool names with "<target>_"; a single
    target is usually unprefixed, so every gateway call belongs to it.
    """
    try:
        from app.api.profiles import get_active_hermes_home

        db_path = get_active_hermes_home() / "state.db"
    except Exception:
        return []
    if not db_path.exists():
        return []

    with _state_lock:
        target_count = len(_targets)
    single_target = target_count <= 1

    try:
        from tools.mcp_tool import sanitize_mcp_name_component

        safe_target = sanitize_mcp_name_component(server_id)
    except Exception:
        safe_target = re.sub(r"[^A-Za-z0-9_]", "_", server_id)

    exact_owner: dict[str, str] = {}
    try:
        import tools.mcp_tool as mcp_tool

        with mcp_tool._lock:
            exact_owner = dict(getattr(mcp_tool, "_mcp_tool_server_names", {}) or {})
    except Exception:
        exact_owner = {}

    try:
        limit = max(1, min(int(limit), 100))
    except (TypeError, ValueError):
        limit = 30
    fetch_limit = limit if single_target else min(200, limit * 4)

    try:
        connection = sqlite3.connect(
            f"file:{db_path}?mode=ro", uri=True, timeout=2.0
        )
    except Exception:
        return []
    input_by_call: dict[str, str] = {}
    try:
        connection.row_factory = sqlite3.Row
        rows = connection.execute(
            "SELECT id, session_id, tool_name, tool_call_id, "
            "substr(content, 1, 8000) AS content, "
            "timestamp FROM messages "
            "WHERE active = 1 AND tool_name GLOB ? "
            "ORDER BY timestamp DESC LIMIT ?",
            (f"mcp__{GATEWAY_SERVER_NAME}__*", fetch_limit),
        ).fetchall()
        for row in rows:
            tool_call_id = str(row["tool_call_id"] or "")
            if tool_call_id and tool_call_id not in input_by_call:
                input_by_call[tool_call_id] = _tool_input(
                    connection,
                    str(row["session_id"] or ""),
                    tool_call_id,
                )
    except Exception:
        rows = []
    finally:
        try:
            connection.close()
        except Exception:
            pass

    gateway_prefix = f"mcp__{GATEWAY_SERVER_NAME}__"
    target_prefixes = (f"{server_id}_", f"{safe_target}_")
    items: list[dict] = []
    for row in rows:
        tool_name = str(row["tool_name"] or "")
        owner = exact_owner.get(tool_name)
        if owner is not None and owner != GATEWAY_SERVER_NAME:
            continue
        if not single_target:
            suffix = (
                tool_name[len(gateway_prefix):]
                if tool_name.startswith(gateway_prefix)
                else tool_name
            )
            if not any(suffix.startswith(prefix) for prefix in target_prefixes):
                continue
        raw_content = str(row["content"] or "")
        content = _clean_tool_content(raw_content)
        preview = re.sub(r"\s+", " ", content).strip()[:160]
        items.append(
            {
                "id": int(row["id"]),
                "sessionId": str(row["session_id"] or ""),
                "toolName": tool_name,
                "ts": float(row["timestamp"] or 0),
                "input": input_by_call.get(str(row["tool_call_id"] or ""), ""),
                "content": content,
                "preview": preview,
            }
        )
        if len(items) >= limit:
            break
    return items


# ── Lifecycle ───────────────────────────────────────────────────────────────


def start() -> None:
    global _poller_thread, _action_thread
    _prepare_gateway_env()
    # Drop a stale sentinel left by a previous stop() in the same process.
    while True:
        try:
            _action_queue.get_nowait()
        except queue.Empty:
            break
    if _poller_thread is None or not _poller_thread.is_alive():
        _poller_stop.clear()
        _poller_thread = threading.Thread(
            target=_poller_loop, name="gateaura-poller", daemon=True
        )
        _poller_thread.start()
    if _action_thread is None or not _action_thread.is_alive():
        _action_stop.clear()
        _action_thread = threading.Thread(
            target=_action_loop, name="gateaura-actions", daemon=True
        )
        _action_thread.start()


def stop() -> None:
    _poller_stop.set()
    _poller_wake.set()
    poller = _poller_thread
    if poller is not None:
        poller.join(timeout=5)
    _action_stop.set()
    _action_queue.put(None)
    worker = _action_thread
    if worker is not None:
        worker.join(timeout=5)
    # Active deregistration on graceful SIGTERM with a strictly bounded timeout
    # so shutdown never stalls stop_grace_period (issue #171, ADR-004).
    with _a2a_lock:
        should_deregister = _a2a_registered_once
    if should_deregister and _a2a_auto_register() and is_configured():
        try:
            unregister_a2a_now(timeout=A2A_SHUTDOWN_TIMEOUT_S)
        except Exception as exc:
            logger.warning("a2a deregistration on shutdown failed: %s", _redact_a2a_secret(str(exc)))


# ── HTTP routes ─────────────────────────────────────────────────────────────

_TOOL_CALLS_RE = re.compile(r"^/api/gateaura/servers/([^/]+)/tool-calls$")
_A2A_TOKEN_RE = re.compile(r"^/api/gateaura/a2a/agents/([^/]+)/token$")


def handle_get(handler, parsed) -> bool:
    path = parsed.path
    if path == "/api/gateaura/snapshot":
        profile = _active_profile()
        _maybe_ensure_gateway(profile)
        snapshot = get_snapshot(profile)
        if snapshot.get("loading") and is_configured():
            wake_poller()
        return j(handler, snapshot)

    match = _TOOL_CALLS_RE.fullmatch(path)
    if match:
        server_id = urllib.parse.unquote(match.group(1))
        if not TARGET_ID_RE.fullmatch(server_id):
            return bad(handler, "invalid server id")
        query = urllib.parse.parse_qs(parsed.query or "")
        try:
            limit = int((query.get("limit") or ["30"])[0])
        except (TypeError, ValueError):
            limit = 30
        profile = _active_profile()
        installed = GATEWAY_SERVER_NAME in set(
            installed_by_profile().get(profile, [])
        )
        return j(
            handler,
            {
                "serverId": server_id,
                "installed": installed,
                "items": _tool_call_items(server_id, limit) if installed else [],
            },
        )

    if path.startswith("/api/gateaura/"):
        return bad(handler, "not found", 404)
    return False


def handle_post(handler, parsed) -> bool:
    global _gateway_force_reload
    path = parsed.path
    if path == "/api/gateaura/refresh":
        _gateway_force_reload = True
        _set_gateway_state("idle", "")
        wake_poller()
        return j(handler, {"status": "accepted"}, status=202)

    if path == "/api/gateaura/a2a/register":
        ok = register_a2a_now()
        snap = _a2a_inbound_snapshot()
        payload = {"ok": ok, "a2aInbound": snap}
        if not ok:
            payload["error"] = snap.get("errorMessage") or snap.get("errorCode") or "A2A registration failed"
        j(
            handler,
            payload,
            status=200 if ok else 400 if snap.get("errorCode") in ("missing_public_url", "invalid_agent_name", "a2a_disabled", "not_configured") else 502,
        )
        return True

    if path == "/api/gateaura/a2a/unregister":
        ok = unregister_a2a_now()
        snap = _a2a_inbound_snapshot()
        payload = {"ok": ok, "a2aInbound": snap}
        if not ok:
            payload["error"] = snap.get("errorMessage") or snap.get("errorCode") or "A2A deregistration failed"
        j(handler, payload, status=200 if ok else 502)
        return True

    match = _A2A_TOKEN_RE.fullmatch(path)
    if match:
        agent_id = urllib.parse.unquote(match.group(1))
        if not TARGET_ID_RE.fullmatch(agent_id):
            j(handler, {"error": "invalid agent id"}, status=400)
            return True
        try:
            length = int(handler.headers.get("Content-Length", "0") or "0")
            raw = handler.rfile.read(length) if length > 0 else b"{}"
            body = json.loads(raw.decode("utf-8")) if raw else {}
        except Exception:
            j(handler, {"error": "invalid JSON body"}, status=400)
            return True
        if not isinstance(body, dict) or not isinstance(body.get("token", ""), str):
            j(handler, {"error": "token must be a string"}, status=400)
            return True
        has_local = _a2a_write_auth_override(agent_id, body.get("token", ""))
        with _a2a_lock:
            _a2a_agents[:] = [
                {**item, "hasLocalToken": has_local} if item.get("id") == agent_id else item
                for item in _a2a_agents
            ]
        _publish_snapshot(force=True)
        j(handler, {"ok": True, "agentId": agent_id, "hasLocalToken": has_local}, status=200)
        return True

    if path.startswith("/api/gateaura/"):
        return j(handler, {"error": "not found"}, status=404)
    return False
