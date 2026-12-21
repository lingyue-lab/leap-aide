"""Tests: the manual cron run proxies to the edge gateway (issue #159)."""
import io
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from app.api.edge_proxy import EdgeProxyError, trigger_edge_job
from app.api.routes import _handle_cron_run

TEST_KEY = "test-key-0123456789abcdef"  # >= 16 bytes, mirrors the real gate


class _EdgeStub:
    """In-process stand-in for the gateway api_server."""

    def __init__(self, status=200, body=None, delay=0.0):
        self.records = []
        self.status = status
        self.body = body if body is not None else {"job": {"id": "job-abc"}}
        self.delay = delay
        stub = self

        class _Handler(BaseHTTPRequestHandler):
            def do_POST(self):  # noqa: N802
                length = int(self.headers.get("Content-Length") or 0)
                stub.records.append({
                    "path": self.path,
                    "auth": self.headers.get("Authorization"),
                    "body": self.rfile.read(length),
                })
                if stub.delay:
                    time.sleep(stub.delay)
                payload = json.dumps(stub.body).encode()
                self.send_response(stub.status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            def log_message(self, *args):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    @property
    def port(self):
        return self.server.server_address[1]

    def close(self):
        self.server.shutdown()
        self.server.server_close()


class _FakeHandler:
    """Minimal BaseHTTPRequestHandler stand-in for helpers.j()/bad()."""

    def __init__(self):
        self.status = None
        self.headers = None  # _accepts_gzip sees no Accept-Encoding
        self.wfile = io.BytesIO()

    def send_response(self, code):
        self.status = code

    def send_header(self, key, value):
        pass

    def end_headers(self):
        pass

    @property
    def body(self):
        return json.loads(self.wfile.getvalue().decode("utf-8"))


@pytest.fixture
def edge_stub():
    stub = _EdgeStub()
    yield stub
    stub.close()


@pytest.fixture
def edge_env(monkeypatch, edge_stub):
    monkeypatch.setenv("API_SERVER_HOST", "127.0.0.1")
    monkeypatch.setenv("API_SERVER_PORT", str(edge_stub.port))
    monkeypatch.setenv("API_SERVER_KEY", TEST_KEY)


@pytest.fixture
def cron_home(tmp_path, monkeypatch):
    home = tmp_path / "hermes"
    (home / "cron").mkdir(parents=True)
    (home / "cron" / "jobs.json").write_text(
        json.dumps({"jobs": [{"id": "job-abc", "name": "manual-run-job"}]}),
        encoding="utf-8")
    monkeypatch.setenv("HERMES_HOME", str(home))
    return home


# ── trigger_edge_job (proxy client) ─────────────────────────────────────────

def test_trigger_edge_job_posts_run_path_with_bearer_key(edge_env, edge_stub):
    result = trigger_edge_job("job-abc")
    assert result == {"job": {"id": "job-abc"}}
    rec = edge_stub.records[-1]
    assert rec["path"] == "/api/jobs/job-abc/run"
    assert rec["auth"] == f"Bearer {TEST_KEY}"


def test_trigger_edge_job_missing_key_raises_500(monkeypatch, edge_stub):
    monkeypatch.setenv("API_SERVER_HOST", "127.0.0.1")
    monkeypatch.setenv("API_SERVER_PORT", str(edge_stub.port))
    monkeypatch.delenv("API_SERVER_KEY", raising=False)
    with pytest.raises(EdgeProxyError) as exc:
        trigger_edge_job("job-abc")
    assert exc.value.status == 500
    assert "API_SERVER_KEY" in exc.value.message
    assert edge_stub.records == []


def test_trigger_edge_job_http_error_propagates_status(edge_env, edge_stub):
    edge_stub.status = 404
    edge_stub.body = {"error": "Job not found"}
    with pytest.raises(EdgeProxyError) as exc:
        trigger_edge_job("job-abc")
    assert exc.value.status == 404
    assert "Job not found" in exc.value.message


def test_trigger_edge_job_dict_error_surfaces_inner_message(edge_env, edge_stub):
    # SDK api_server auth failure shape: {"error": {"message": ...}} (dict,
    # not string) — the inner message must surface instead of the generic
    # "edge gateway returned HTTP 401".
    edge_stub.status = 401
    edge_stub.body = {"error": {"message": "Invalid gateway API key"}}
    with pytest.raises(EdgeProxyError) as exc:
        trigger_edge_job("job-abc")
    assert exc.value.status == 401
    assert "Invalid gateway API key" in exc.value.message


def test_trigger_edge_job_unreachable_raises_502(edge_env, edge_stub):
    edge_stub.close()
    with pytest.raises(EdgeProxyError) as exc:
        trigger_edge_job("job-abc")
    assert exc.value.status == 502
    assert "unreachable" in exc.value.message


def test_trigger_edge_job_timeout_raises_504(monkeypatch):
    stub = _EdgeStub(delay=1.0)
    try:
        monkeypatch.setenv("API_SERVER_HOST", "127.0.0.1")
        monkeypatch.setenv("API_SERVER_PORT", str(stub.port))
        monkeypatch.setenv("API_SERVER_KEY", TEST_KEY)
        with pytest.raises(EdgeProxyError) as exc:
            trigger_edge_job("job-abc", timeout=0.1)
        assert exc.value.status == 504
        assert "timed out" in exc.value.message
    finally:
        stub.close()


# ── _handle_cron_run (route) ────────────────────────────────────────────────

def test_cron_run_forwards_to_edge_and_keeps_contract(cron_home, edge_env, edge_stub):
    handler = _FakeHandler()
    _handle_cron_run(handler, {"job_id": "job-abc"})
    assert handler.status == 200
    assert handler.body == {"ok": True, "job_id": "job-abc", "status": "triggered"}
    assert edge_stub.records[-1]["path"] == "/api/jobs/job-abc/run"
    assert edge_stub.records[-1]["auth"] == f"Bearer {TEST_KEY}"


def test_cron_run_forwards_without_local_execution(cron_home, edge_env, edge_stub, monkeypatch):
    import cron.scheduler

    local_runs = []
    monkeypatch.setattr(cron.scheduler, "run_job", lambda *a, **k: local_runs.append(a))
    handler = _FakeHandler()
    _handle_cron_run(handler, {"job_id": "job-abc"})
    time.sleep(0.3)  # a leftover local thread would fire within this window
    assert local_runs == [], "local execution path still present"
    assert handler.status == 200
    assert len(edge_stub.records) == 1


def test_cron_run_unreachable_edge_returns_clear_error(cron_home, edge_env, edge_stub):
    edge_stub.close()
    handler = _FakeHandler()
    _handle_cron_run(handler, {"job_id": "job-abc"})
    assert handler.status == 502
    assert "edge" in handler.body["error"]
    assert TEST_KEY not in handler.body["error"]


def test_cron_run_unknown_job_still_404_without_proxy(cron_home, edge_env, edge_stub):
    handler = _FakeHandler()
    _handle_cron_run(handler, {"job_id": "nope"})
    assert handler.status == 404
    assert edge_stub.records == []


def test_cron_run_requires_job_id(edge_env, edge_stub):
    handler = _FakeHandler()
    _handle_cron_run(handler, {})
    assert handler.status == 400
    assert edge_stub.records == []


def test_error_messages_never_contain_the_api_key(edge_env, edge_stub):
    edge_stub.status = 503
    edge_stub.body = {"error": "gateway draining"}
    with pytest.raises(EdgeProxyError) as http_exc:
        trigger_edge_job("job-abc")
    edge_stub.close()
    with pytest.raises(EdgeProxyError) as down_exc:
        trigger_edge_job("job-abc")
    for exc in (http_exc, down_exc):
        assert TEST_KEY not in exc.value.message


def test_trigger_edge_job_bypasses_http_proxy(edge_env, edge_stub, monkeypatch):
    for var in ("HTTP_PROXY", "http_proxy", "HTTPS_PROXY", "https_proxy"):
        monkeypatch.setenv(var, "http://127.0.0.1:1")
    for var in ("NO_PROXY", "no_proxy"):
        monkeypatch.delenv(var, raising=False)
    result = trigger_edge_job("job-abc")
    assert result == {"job": {"id": "job-abc"}}
    assert len(edge_stub.records) == 1


def test_trigger_edge_job_reads_key_from_hermes_home_fallback(
    tmp_path, edge_stub, monkeypatch
):
    key = "a" * 64
    (tmp_path / ".api_server_key").write_text(key + "\n", encoding="utf-8")
    monkeypatch.setenv("API_SERVER_HOST", "127.0.0.1")
    monkeypatch.setenv("API_SERVER_PORT", str(edge_stub.port))
    monkeypatch.delenv("API_SERVER_KEY", raising=False)
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    result = trigger_edge_job("job/abc")
    assert result == {"job": {"id": "job-abc"}}
    rec = edge_stub.records[-1]
    assert rec["path"] == "/api/jobs/job%2Fabc/run"
    assert rec["auth"] == f"Bearer {key}"
