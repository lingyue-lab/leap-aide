"""Proxy client for triggering a manual cron run on the edge gateway (issue #159).

The WebUI never executes cron jobs locally; it forwards
``POST /api/jobs/{job_id}/run`` to the gateway api_server and reports
whether the trigger was accepted. The API key only ever travels in the
request header -- never into logs, exception messages, or response bodies.
"""
import json
import os
import re
import socket
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

# Mirror the SDK gateway/platforms/api_server.py defaults.
DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8642
_KEY_FILE_RE = re.compile(r"^[0-9a-f]{64}$")


def _resolve_api_server_key() -> str:
    """Return API_SERVER_KEY from env, falling back to $HERMES_HOME/.api_server_key."""
    key = os.environ.get("API_SERVER_KEY", "").strip()
    if key:
        return key
    hermes_home = os.environ.get("HERMES_HOME", "").strip()
    if not hermes_home:
        return ""
    key_file = Path(hermes_home) / ".api_server_key"
    try:
        content = key_file.read_text(encoding="utf-8").strip()
    except OSError:
        return ""
    return content if _KEY_FILE_RE.fullmatch(content) else ""


class EdgeProxyError(Exception):
    """A proxy call failure with a client-safe message and HTTP status."""

    def __init__(self, message: str, status: int):
        super().__init__(message)
        self.message = message
        self.status = status


def trigger_edge_job(job_id: str, *, timeout: float = 10.0) -> dict:
    """Ask the edge gateway to run ``job_id`` now.

    Returns the edge's parsed JSON body on 2xx (``{}`` when the body is
    not JSON). Raises :class:`EdgeProxyError` otherwise; the message never
    contains the API key.
    """
    host = os.environ.get("API_SERVER_HOST") or DEFAULT_HOST
    port_raw = os.environ.get("API_SERVER_PORT") or str(DEFAULT_PORT)
    try:
        port = int(port_raw)
    except ValueError:
        port = DEFAULT_PORT
    key = _resolve_api_server_key()
    if not key:
        raise EdgeProxyError(
            "API_SERVER_KEY is not configured; the WebUI cannot reach the edge gateway",
            500,
        )

    encoded_job_id = urllib.parse.quote(job_id, safe="")
    url = f"http://{host}:{port}/api/jobs/{encoded_job_id}/run"
    request = urllib.request.Request(
        url,
        data=b"{}",
        method="POST",
        headers={
            "Authorization": f"Bearer {key}",
            "Content-Type": "application/json",
        },
    )

    # Bypass HTTP_PROXY/HTTPS_PROXY: edge is a local or compose-network sidecar
    # whose hostname (e.g. "edge") is often absent from NO_PROXY.
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(request, timeout=timeout) as response:
            raw = response.read()
    except urllib.error.HTTPError as e:
        # Edge answered with an error: pass its status through verbatim.
        detail = ""
        try:
            payload = json.loads(e.read().decode("utf-8", "replace"))
            if isinstance(payload, dict):
                err = payload.get("error")
                if isinstance(err, str):
                    detail = err
                elif isinstance(err, dict) and isinstance(
                    err.get("message"), str
                ):
                    # SDK api_server 401 shape: {"error": {"message": ...}}.
                    detail = err["message"]
        except Exception:
            detail = ""
        # Defensive: never let the key leak into a client-facing message.
        detail = detail.replace(key, "[redacted]")
        raise EdgeProxyError(
            detail or f"edge gateway returned HTTP {e.code}", e.code
        ) from None
    except (TimeoutError, socket.timeout) as e:
        raise EdgeProxyError(
            f"edge gateway timed out at {host}:{port}", 504
        ) from None
    except urllib.error.URLError as e:
        if isinstance(e.reason, (TimeoutError, socket.timeout)):
            raise EdgeProxyError(
                f"edge gateway timed out at {host}:{port}", 504
            ) from None
        raise EdgeProxyError(
            f"edge gateway unreachable at {host}:{port}: {e.reason}", 502
        ) from None
    except OSError as e:
        # Connection refused/reset and other socket-level failures.
        raise EdgeProxyError(
            f"edge gateway unreachable at {host}:{port}: {e}", 502
        ) from None

    try:
        payload = json.loads(raw.decode("utf-8", "replace"))
    except Exception:
        return {}
    return payload if isinstance(payload, dict) else {}
