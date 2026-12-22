"""Integration-style unit tests for A2A inbound self-registration & catalog (issue #171, ADR-004).

Uses local ThreadingHTTPServer mocks for both the internal A2A Agent Card
endpoint and the GateAura REST API — zero external network required.
"""

import io
import json
import os
import pathlib
import sys
import tempfile
import threading
import time
import unittest
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

BACKEND = pathlib.Path(__file__).resolve().parent.parent
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from app.api import gateaura  # noqa: E402


class _FakeHandler:
    """Minimal HTTP handler double compatible with app.api.helpers.j()."""

    def __init__(self, body: bytes = b""):
        self.rfile = io.BytesIO(body)
        self.wfile = io.BytesIO()
        self.headers = {"Content-Length": str(len(body))}
        self.status = None
        self.resp_headers = {}

    def send_response(self, status):
        self.status = status

    def send_header(self, key, value):
        self.resp_headers[key] = value

    def end_headers(self):
        pass

    def json_body(self):
        return json.loads(self.wfile.getvalue().decode("utf-8"))


class _MockServer(ThreadingHTTPServer):
    allow_reuse_address = True


class _A2ABackendTestBase(unittest.TestCase):
    def setUp(self):
        self._orig_env = dict(os.environ)
        self.tmp = tempfile.TemporaryDirectory()
        self.home = pathlib.Path(self.tmp.name)
        os.environ["HERMES_HOME"] = str(self.home)
        os.environ["AGENT_BUS_A2A_ENABLED"] = "true"
        os.environ["AGENT_BUS_A2A_AUTO_REGISTER"] = "true"
        os.environ["AGENT_BUS_A2A_AGENT_NAME"] = "leap-test-01"
        os.environ["A2A_TOKEN"] = "super-secret-a2a-token-xyz"
        os.environ["AGENT_BUS_TOKEN"] = "lsb_direct_token"
        os.environ["AGENT_BUS_TIMEOUT_S"] = "2"
        os.environ["LEAP_AIDE_ROLE"] = "mono"
        os.environ.pop("A2A_PEER_TOKENS", None)
        os.environ.pop("A2A_PUBLIC_URL", None)

        # Reset module state cleanly between tests.
        gateaura._drop_session()
        with gateaura._state_lock:
            gateaura._targets = []
            gateaura._probe_events = []
            gateaura._targets_error = None
            gateaura._events_error = None
            gateaura._targets_fetched_at = None
            gateaura._events_fetched_at = None
            gateaura._settings_gateway_endpoint = ""
            gateaura._last_snapshot_hash = None
        if hasattr(gateaura, "_reset_a2a_state_for_test"):
            gateaura._reset_a2a_state_for_test()

        self.audit_orig = gateaura.AUDIT_FILE
        self.overrides_orig = gateaura.A2A_AUTH_OVERRIDES_FILE
        gateaura.AUDIT_FILE = self.home / "audit.jsonl"
        gateaura.A2A_AUTH_OVERRIDES_FILE = self.home / "a2a_auth_overrides.json"

        self.bus_requests = []
        self.card_requests = []
        self.bus_a2a_status = 200
        self.bus_a2a_items = []
        self.bus_delete_delay = 0.0
        self.card_status = 200
        self.card_body = {"name": "Hermes Agent", "version": "1.0.0"}

        outer = self

        class BusHandler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def _record(self, body=b""):
                outer.bus_requests.append(
                    {
                        "method": self.command,
                        "path": self.path,
                        "auth": self.headers.get("Authorization", ""),
                        "body": body.decode("utf-8", "replace"),
                    }
                )

            def _send_json(self, code, obj):
                raw = json.dumps(obj).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_GET(self):
                self._record()
                if self.path == "/api/v1/mcp-targets":
                    return self._send_json(200, {"items": [{"id": "mcp1", "value": {"mcp": {"host": "http://m:80"}}}]})
                if self.path == "/api/v1/settings":
                    return self._send_json(200, {"gatewayEndpoint": "http://192.168.1.200:8788", "probeDryRun": False})
                if self.path.startswith("/api/v1/events"):
                    return self._send_json(200, {"items": []})
                if self.path == "/api/v1/a2a-agents":
                    if outer.bus_a2a_status != 200:
                        return self._send_json(outer.bus_a2a_status, {"error": {"code": "not_found", "message": "not implemented"}})
                    return self._send_json(200, {"items": outer.bus_a2a_items})
                return self._send_json(404, {"error": "not found"})

            def do_PUT(self):
                length = int(self.headers.get("Content-Length", "0") or "0")
                raw = self.rfile.read(length) if length else b""
                self._record(raw)
                if self.path.startswith("/api/v1/a2a-agents/"):
                    payload = json.loads(raw.decode("utf-8"))
                    name = self.path.rsplit("/", 1)[-1]
                    item = {
                        "id": name,
                        "url": payload.get("url", ""),
                        "agentCardUrl": payload.get("agentCardUrl", ""),
                        "description": payload.get("description", ""),
                        "auth": {"type": "bearer", "hasToken": True},
                        "probe": {"state": "healthy", "lastCheckedAt": "2026-12-21T00:00:00Z", "consecutiveFailures": 0, "lastError": ""},
                        "owner": {"channel": "api", "mine": True},
                    }
                    outer.bus_a2a_items = [item]
                    return self._send_json(200, item)
                return self._send_json(404, {"error": "not found"})

            def do_DELETE(self):
                self._record()
                if outer.bus_delete_delay:
                    time.sleep(outer.bus_delete_delay)
                if self.path.startswith("/api/v1/a2a-agents/"):
                    outer.bus_a2a_items = []
                    self.send_response(204)
                    self.end_headers()
                    return
                return self._send_json(404, {"error": "not found"})

        class CardHandler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                outer.card_requests.append(
                    {"path": self.path, "host": self.headers.get("Host", "")}
                )
                raw = json.dumps(outer.card_body).encode("utf-8")
                self.send_response(outer.card_status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

        self.bus_srv = _MockServer(("127.0.0.1", 0), BusHandler)
        self.card_srv = _MockServer(("127.0.0.1", 0), CardHandler)
        self.bus_port = self.bus_srv.server_address[1]
        self.card_port = self.card_srv.server_address[1]
        threading.Thread(target=self.bus_srv.serve_forever, daemon=True).start()
        threading.Thread(target=self.card_srv.serve_forever, daemon=True).start()

        os.environ["AGENT_BUS_BASE_URL"] = f"http://127.0.0.1:{self.bus_port}"
        os.environ["A2A_PORT"] = str(self.card_port)

    def tearDown(self):
        self.bus_srv.shutdown()
        self.bus_srv.server_close()
        self.card_srv.shutdown()
        self.card_srv.server_close()
        gateaura.AUDIT_FILE = self.audit_orig
        gateaura.A2A_AUTH_OVERRIDES_FILE = self.overrides_orig
        os.environ.clear()
        os.environ.update(self._orig_env)
        self.tmp.cleanup()


class TestGateAuraA2A(_A2ABackendTestBase):
    def test_missing_public_url_refuses_registration_without_put(self):
        ok = gateaura.register_a2a_now()
        self.assertFalse(ok)
        puts = [r for r in self.bus_requests if r["method"] == "PUT"]
        self.assertEqual(puts, [])
        snap = gateaura.get_snapshot("default")
        self.assertEqual(snap["a2aInbound"]["registrationState"], "failed")
        self.assertEqual(snap["a2aInbound"]["errorCode"], "missing_public_url")
        self.assertNotIn("super-secret-a2a-token-xyz", json.dumps(snap))

    def test_missing_public_url_rejects_internal_fallback_card_url(self):
        self.card_body = {
            "name": "Hermes Agent",
            "version": "1.0.0",
            "url": "http://edge:9900/",
            "supportedInterfaces": [{"url": "http://127.0.0.1:9900/"}],
        }
        ok = gateaura.register_a2a_now()
        self.assertFalse(ok)
        self.assertEqual([r for r in self.bus_requests if r["method"] == "PUT"], [])
        snap = gateaura.get_snapshot("default")
        self.assertEqual(snap["a2aInbound"]["errorCode"], "missing_public_url")

    def test_discovers_public_url_from_edge_agent_card_when_env_unset(self):
        self.card_body = {
            "name": "Hermes Agent",
            "version": "1.0.0",
            "url": "http://192.168.1.202:8791/",
            "supportedInterfaces": [{"url": "http://192.168.1.202:8791/"}],
        }
        ok = gateaura.register_a2a_now()
        self.assertTrue(ok)
        puts = [r for r in self.bus_requests if r["method"] == "PUT"]
        self.assertEqual(len(puts), 1)
        payload = json.loads(puts[0]["body"])
        self.assertEqual(payload["url"], "http://192.168.1.202:8791")
        self.assertEqual(
            payload["agentCardUrl"],
            "http://192.168.1.202:8791/.well-known/agent-card.json",
        )
        snap = gateaura.get_snapshot("default")
        self.assertEqual(snap["a2aInbound"]["publicUrl"], "http://192.168.1.202:8791")
        self.assertEqual(snap["a2aInbound"]["registrationState"], "registered")

    def test_register_probes_card_with_public_host_header_and_upserts(self):
        os.environ["A2A_PUBLIC_URL"] = "http://gateway.corp.local:9900"
        ok = gateaura.register_a2a_now()
        self.assertTrue(ok)
        self.assertTrue(self.card_requests)
        self.assertEqual(self.card_requests[0]["path"], "/.well-known/agent-card.json")
        self.assertEqual(self.card_requests[0]["host"], "gateway.corp.local:9900")

        puts = [r for r in self.bus_requests if r["method"] == "PUT"]
        self.assertEqual(len(puts), 1)
        self.assertEqual(puts[0]["path"], "/api/v1/a2a-agents/leap-test-01")
        self.assertEqual(puts[0]["auth"], "Bearer lsb_direct_token")
        payload = json.loads(puts[0]["body"])
        self.assertEqual(payload["url"], "http://gateway.corp.local:9900")
        self.assertEqual(
            payload["agentCardUrl"],
            "http://gateway.corp.local:9900/.well-known/agent-card.json",
        )
        self.assertEqual(payload["auth"]["type"], "bearer")
        self.assertEqual(payload["auth"]["token"], "super-secret-a2a-token-xyz")
        self.assertEqual(payload["metadata"]["source"], "leap-aide")
        self.assertEqual(payload["metadata"]["topology"], "mono")

        snap = gateaura.get_snapshot("default")
        self.assertEqual(snap["a2aInbound"]["registrationState"], "registered")
        self.assertEqual(snap["a2aInbound"]["cardState"], "ok")
        self.assertNotIn("super-secret-a2a-token-xyz", json.dumps(snap))

    def test_auto_register_disabled_skips_write_in_auto_tick(self):
        os.environ["A2A_PUBLIC_URL"] = "http://gateway.corp.local:9900"
        os.environ["AGENT_BUS_A2A_AUTO_REGISTER"] = "false"
        ran = gateaura._maybe_auto_register_a2a()
        self.assertFalse(ran)
        writes = [r for r in self.bus_requests if r["method"] in ("PUT", "POST", "DELETE")]
        self.assertEqual(writes, [])

    def test_mcp_targets_remain_strictly_read_only(self):
        os.environ["A2A_PUBLIC_URL"] = "http://gateway.corp.local:9900"
        gateaura._fetch_targets()
        gateaura.register_a2a_now()
        gateaura.unregister_a2a_now()
        mcp_writes = [
            r for r in self.bus_requests
            if r["path"].startswith("/api/v1/mcp-targets") and r["method"] != "GET"
        ]
        self.assertEqual(mcp_writes, [])

    def test_stop_actively_deregisters_within_bounded_timeout(self):
        os.environ["A2A_PUBLIC_URL"] = "http://gateway.corp.local:9900"
        self.assertTrue(gateaura.register_a2a_now())
        gateaura.stop()
        deletes = [r for r in self.bus_requests if r["method"] == "DELETE"]
        self.assertEqual(len(deletes), 1)
        self.assertEqual(deletes[0]["path"], "/api/v1/a2a-agents/leap-test-01")

    def test_stop_does_not_hang_when_gateaura_delete_is_slow(self):
        os.environ["A2A_PUBLIC_URL"] = "http://gateway.corp.local:9900"
        self.assertTrue(gateaura.register_a2a_now())
        self.bus_delete_delay = 5.0
        start = time.monotonic()
        gateaura.stop()
        elapsed = time.monotonic() - start
        self.assertLess(elapsed, 4.0)

    def test_fetch_a2a_agents_gracefully_degrades_on_404(self):
        self.bus_a2a_status = 404
        ok = gateaura._fetch_a2a_agents()
        self.assertFalse(ok)
        self.assertTrue(gateaura._fetch_targets())
        snap = gateaura.get_snapshot("default")
        self.assertEqual(snap["sourceErrors"]["a2aAgents"], "unsupported")
        self.assertIsNone(snap["sourceErrors"]["targets"])
        self.assertEqual(len(snap["servers"]), 1)
        self.assertEqual(snap["a2aAgents"], [])

    def test_fetch_a2a_agents_strips_any_unexpected_secret_fields(self):
        self.bus_a2a_items = [
            {
                "id": "peer-a",
                "url": "http://peer-a:9900",
                "agentCardUrl": "http://peer-a:9900/.well-known/agent-card.json",
                "description": "Peer A",
                "auth": {"type": "bearer", "hasToken": True, "token": "leak-me-not"},
                "probe": {"state": "healthy", "lastCheckedAt": "2026-12-21T00:00:00Z", "consecutiveFailures": 0, "lastError": ""},
            }
        ]
        self.assertTrue(gateaura._fetch_a2a_agents())
        snap = gateaura.get_snapshot("default")
        self.assertEqual(len(snap["a2aAgents"]), 1)
        self.assertEqual(snap["a2aAgents"][0]["auth"], {"type": "bearer", "hasToken": True})
        self.assertNotIn("leak-me-not", json.dumps(snap))

    def test_http_post_register_and_unregister_routes(self):
        os.environ["A2A_PUBLIC_URL"] = "http://gateway.corp.local:9900"
        h1 = _FakeHandler()
        handled1 = gateaura.handle_post(
            h1, urllib.parse.urlsplit("/api/gateaura/a2a/register")
        )
        self.assertTrue(handled1)
        self.assertEqual(h1.status, 200)
        self.assertEqual(h1.json_body()["a2aInbound"]["registrationState"], "registered")
        self.assertNotIn("super-secret-a2a-token-xyz", h1.wfile.getvalue().decode("utf-8"))

        h2 = _FakeHandler()
        handled2 = gateaura.handle_post(
            h2, urllib.parse.urlsplit("/api/gateaura/a2a/unregister")
        )
        self.assertTrue(handled2)
        self.assertEqual(h2.status, 200)
        self.assertEqual(h2.json_body()["a2aInbound"]["registrationState"], "unregistered")

    def test_failed_register_route_includes_error_field(self):
        h = _FakeHandler()
        handled = gateaura.handle_post(
            h, urllib.parse.urlsplit("/api/gateaura/a2a/register")
        )
        self.assertTrue(handled)
        self.assertEqual(h.status, 400)
        body = h.json_body()
        self.assertFalse(body["ok"])
        self.assertIn("A2A_PUBLIC_URL", body["error"])

    def test_gateway_url_discovered_from_settings_with_env_override(self):
        os.environ.pop("AGENT_BUS_GATEWAY_BASE_URL", None)
        self.assertTrue(gateaura._fetch_settings())
        self.assertEqual(gateaura._gateway_url(), "http://192.168.1.200:8788/mcp")
        os.environ["AGENT_BUS_GATEWAY_BASE_URL"] = "http://override.example:9000"
        self.assertEqual(gateaura._gateway_url(), "http://override.example:9000/mcp")

    def test_uses_valid_agent_card_name_when_explicit_env_unset(self):
        os.environ.pop("AGENT_BUS_A2A_AGENT_NAME", None)
        (self.home / ".a2a_agent_id").write_text("leap-aide-fallback1", encoding="utf-8")
        self.card_body = {
            "name": "ops-helper",
            "description": "Production diagnostics helper",
            "url": "http://192.168.1.202:8791/",
            "supportedInterfaces": [{"url": "http://192.168.1.202:8791/"}],
        }
        self.assertTrue(gateaura.register_a2a_now())
        puts = [r for r in self.bus_requests if r["method"] == "PUT"]
        self.assertEqual(puts[0]["path"], "/api/v1/a2a-agents/ops-helper")
        payload = json.loads(puts[0]["body"])
        self.assertEqual(payload["description"], "Production diagnostics helper")
        self.assertEqual(gateaura.get_snapshot("default")["a2aInbound"]["agentName"], "ops-helper")
        gateaura.stop()
        deletes = [r for r in self.bus_requests if r["method"] == "DELETE"]
        self.assertEqual(deletes[0]["path"], "/api/v1/a2a-agents/ops-helper")

    def test_ignores_hostname_derived_card_name_and_falls_back_to_agent_id(self):
        os.environ.pop("AGENT_BUS_A2A_AGENT_NAME", None)
        (self.home / ".a2a_agent_id").write_text("leap-aide-deadbeef", encoding="utf-8")
        self.card_body = {
            "name": "hermes-03f2aafef1b9",
            "url": "http://192.168.1.202:8791/",
            "supportedInterfaces": [{"url": "http://192.168.1.202:8791/"}],
        }
        self.assertTrue(gateaura.register_a2a_now())
        puts = [r for r in self.bus_requests if r["method"] == "PUT"]
        self.assertEqual(puts[0]["path"], "/api/v1/a2a-agents/leap-aide-deadbeef")

    def test_local_a2a_token_override_is_0600_and_never_leaked(self):
        self.bus_a2a_items = [
            {
                "id": "peer-a",
                "url": "http://peer-a:9900",
                "agentCardUrl": "http://peer-a:9900/.well-known/agent-card.json",
                "auth": {"type": "bearer", "hasToken": True},
                "probe": {"state": "unhealthy", "lastError": "HTTP 401 unauthorized"},
            }
        ]
        self.assertTrue(gateaura._fetch_a2a_agents())

        h1 = _FakeHandler(json.dumps({"token": "pasted-peer-secret-999"}).encode("utf-8"))
        self.assertTrue(
            gateaura.handle_post(h1, urllib.parse.urlsplit("/api/gateaura/a2a/agents/peer-a/token"))
        )
        self.assertEqual(h1.status, 200)
        self.assertTrue(h1.json_body()["hasLocalToken"])
        self.assertNotIn("pasted-peer-secret-999", h1.wfile.getvalue().decode("utf-8"))

        ov_file = gateaura.A2A_AUTH_OVERRIDES_FILE
        self.assertEqual(oct(ov_file.stat().st_mode & 0o777), "0o600")
        snap = gateaura.get_snapshot("default")
        self.assertTrue(snap["a2aAgents"][0]["hasLocalToken"])
        self.assertNotIn("pasted-peer-secret-999", json.dumps(snap))

        h2 = _FakeHandler(json.dumps({"token": ""}).encode("utf-8"))
        self.assertTrue(
            gateaura.handle_post(h2, urllib.parse.urlsplit("/api/gateaura/a2a/agents/peer-a/token"))
        )
        self.assertEqual(h2.status, 200)
        self.assertFalse(h2.json_body()["hasLocalToken"])
        self.assertFalse(gateaura.get_snapshot("default")["a2aAgents"][0]["hasLocalToken"])


if __name__ == "__main__":
    unittest.main()
