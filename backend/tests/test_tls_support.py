"""
Tests for optional TLS/HTTPS support (HERMES_WEBUI_TLS_CERT / TLS_KEY).

Tests use a self-signed certificate generated at test time via openssl.
"""
import http.client
import json
import os
import ssl
import subprocess
import textwrap
import time
import tempfile
import unittest
from contextlib import suppress
from pathlib import Path

from tests._spawned_server import isolated_server_env, spawn_server, stop_server

ROOT = Path(__file__).parent.parent


def _gen_test_cert(tmpdir: Path) -> tuple[str, str]:
    """Generate a self-signed cert and key pair for testing."""
    cert = str(tmpdir / "test_cert.pem")
    key = str(tmpdir / "test_key.pem")
    subprocess.run(
        ["openssl", "req", "-x509", "-newkey", "rsa:2048",
         "-keyout", key, "-out", cert, "-days", "1", "-nodes",
         "-subj", "/CN=localhost"],
        check=True, capture_output=True,
    )
    return cert, key


def _find_free_port() -> int:
    import socket
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _wait_for_server(host: str, port: int, use_ssl: bool = False,
                     timeout: float = 30.0) -> bool:
    """Poll until /health reports ready (status ok) or times out.

    /health answers 503 {"status": "initializing"} while the server thread
    is already serving but post-bind init is still running (issue #3), so
    any HTTP response is not enough — tests assert 200 afterwards.
    """
    ctx = None
    if use_ssl:
        ctx = ssl.create_default_context()
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            if use_ssl:
                c = http.client.HTTPSConnection(host, port, timeout=2, context=ctx)
            else:
                c = http.client.HTTPConnection(host, port, timeout=2)
            c.request("GET", "/health")
            resp = c.getresponse()
            body = resp.read()
            c.close()
            if resp.status == 200 and json.loads(body).get("status") == "ok":
                return True
        except Exception:
            pass
        time.sleep(0.5)
    return False


def _start_server(port: int, cert: str = None, key: str = None) -> tuple[subprocess.Popen, str]:
    """Start server.py as a subprocess with the given TLS env vars.

    Returns ``(proc, log_path)`` where ``log_path`` points to the captured
    stdout/stderr log file. Tests can read this file to debug startup failures
    without contending with the OS pipe buffer.
    """
    # The spawned server runs WITHOUT a password. isolated_server_env()
    # drops an ambient HERMES_WEBUI_PASSWORD (and the inherited TLS
    # cert/key) from the parent environment, and points the child at a
    # fresh state dir, so no password_hash is inherited from the parent's
    # settings.json either. Only the TLS variables this test explicitly
    # asks for are put back, via tls_env.
    #
    # Why it matters: with a password set, the child boots with auth
    # enabled, and every non-public path (the HTML routes and /api/*)
    # answers 401 instead of the status these tests expect — /health
    # happens to be public and would still answer, but the child would
    # then be running in an auth-enabled mode this file never intends to
    # exercise. An ambient credential must never leak into the child.
    tls_env = {}
    if cert:
        tls_env["HERMES_WEBUI_TLS_CERT"] = cert
    if key:
        tls_env["HERMES_WEBUI_TLS_KEY"] = key
    env = isolated_server_env(extra_env=tls_env)
    env["HERMES_WEBUI_HOST"] = "127.0.0.1"
    env["HERMES_WEBUI_PORT"] = str(port)
    log_path = Path(tempfile.mkdtemp()) / "server.log"
    log_file = open(log_path, "w+")
    proc = spawn_server(
        [os.sys.executable, "-m", "app.server"],
        env=env, stdout=log_file, stderr=subprocess.STDOUT,
        text=True, cwd=str(ROOT),
    )
    proc._log_path = str(log_path)
    proc._log_file = log_file
    return proc, str(log_path)


# ── Test class ──────────────────────────────────────────────────────────────

class TestTLSConfigFlag(unittest.TestCase):

    def test_tls_enabled_true_when_both_env_set(self):
        code = textwrap.dedent("""\
            import os
            os.environ['HERMES_WEBUI_TLS_CERT'] = '/tmp/cert.pem'
            os.environ['HERMES_WEBUI_TLS_KEY'] = '/tmp/key.pem'
            from app.api.config import TLS_ENABLED
            print(TLS_ENABLED)
        """)
        r = subprocess.run(
            [os.sys.executable, "-c", code],
            capture_output=True, text=True, timeout=10,
            cwd=str(ROOT),
        )
        self.assertEqual(r.stdout.strip(), "True")

    def test_tls_enabled_false_when_env_absent(self):
        env = {k: v for k, v in os.environ.items()
               if k not in ("HERMES_WEBUI_TLS_CERT", "HERMES_WEBUI_TLS_KEY")}
        code = textwrap.dedent("""\
            import os
            os.environ.pop('HERMES_WEBUI_TLS_CERT', None)
            os.environ.pop('HERMES_WEBUI_TLS_KEY', None)
            from app.api.config import TLS_ENABLED
            print(TLS_ENABLED)
        """)
        r = subprocess.run(
            [os.sys.executable, "-c", code],
            capture_output=True, text=True, timeout=10,
            cwd=str(ROOT), env=env,
        )
        self.assertEqual(r.stdout.strip(), "False")

    def test_tls_enabled_false_when_only_cert_set(self):
        env = {k: v for k, v in os.environ.items()
               if k not in ("HERMES_WEBUI_TLS_CERT", "HERMES_WEBUI_TLS_KEY")}
        env["HERMES_WEBUI_TLS_CERT"] = "/tmp/cert.pem"
        code = textwrap.dedent("""\
            from app.api.config import TLS_ENABLED
            print(TLS_ENABLED)
        """)
        r = subprocess.run(
            [os.sys.executable, "-c", code],
            capture_output=True, text=True, timeout=10,
            cwd=str(ROOT), env=env,
        )
        self.assertEqual(r.stdout.strip(), "False")


class TestTLSEndToEnd(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        cls._tmpdir = Path(tempfile.mkdtemp())
        cls._cert, cls._key = _gen_test_cert(cls._tmpdir)

    @classmethod
    def tearDownClass(cls):
        with suppress(Exception):
            import shutil
            shutil.rmtree(cls._tmpdir, ignore_errors=True)

    def tearDown(self):
        # Kill the whole process group: a survivor would keep state.db and
        # its WAL sidecars open past the test run (issue #117).
        stop_server(getattr(self, "_proc", None))
        if hasattr(self, "_proc"):
            log_file = getattr(self._proc, "_log_file", None)
            if log_file is not None:
                try:
                    log_file.close()
                except Exception:
                    pass

    def test_https_server_responds_to_health(self):
        port = _find_free_port()
        self._proc, self._log_path = _start_server(
            port, cert=self._cert, key=self._key,
        )
        self.assertTrue(
            _wait_for_server("127.0.0.1", port, use_ssl=True),
            f"TLS server did not start in time; see log: {self._log_path}",
        )
        ctx = ssl.create_default_context()
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
        conn = http.client.HTTPSConnection("127.0.0.1", port, timeout=5, context=ctx)
        conn.request("GET", "/health")
        resp = conn.getresponse()
        self.assertEqual(resp.status, 200)
        data = json.loads(resp.read())
        self.assertEqual(data.get("status"), "ok")
        conn.close()

    def test_http_without_tls_still_works(self):
        port = _find_free_port()
        self._proc, self._log_path = _start_server(port)
        self.assertTrue(
            _wait_for_server("127.0.0.1", port, use_ssl=False),
            f"HTTP server did not start in time; see log: {self._log_path}",
        )
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        conn.request("GET", "/health")
        resp = conn.getresponse()
        self.assertEqual(resp.status, 200)
        data = json.loads(resp.read())
        self.assertEqual(data.get("status"), "ok")
        conn.close()

    def test_tls_startup_failure_fallback_to_http(self):
        """Bad cert paths should print a warning and start HTTP anyway."""
        port = _find_free_port()
        self._proc, self._log_path = _start_server(
            port, cert="/nonexistent/cert.pem", key="/nonexistent/key.pem",
        )
        # Server should be reachable over plain HTTP even though TLS setup failed
        self.assertTrue(
            _wait_for_server("127.0.0.1", port, use_ssl=False),
            f"HTTP fallback server did not start after TLS failure; see log: {self._log_path}",
        )
        # Confirm TLS warning was printed to the captured log
        log_text = Path(self._log_path).read_text(errors="replace") if self._log_path else ""
        self.assertIn("TLS setup failed", log_text)


if __name__ == "__main__":
    unittest.main()
