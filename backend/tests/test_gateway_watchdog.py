"""Tests: the mono PID 1 gateway watchdog (issue #159 amendment A1).

`backend/scripts/watch-gateway.sh` exits 1 the moment the in-container
gateway disappears, so docker-entrypoint.sh (PID 1) can exit and let
`restart: unless-stopped` bring the container back. The sidecar WebUI role
must never fire it.

pgrep is replaced by a PATH stub, exactly like
backend/tests/test_ctl_gateway_role.py, so the loop is deterministic on any
host (a real `hermes gateway` may well be running where these tests run).

Run: env -u HERMES_WEBUI_TLS_CERT -u HERMES_WEBUI_TLS_KEY \
         -u HERMES_WEBUI_PASSWORD .venv/bin/pytest \
         backend/tests/test_gateway_watchdog.py -v
"""
import os
import pathlib
import signal
import subprocess
import time

REPO = pathlib.Path(__file__).resolve().parent.parent.parent
WATCH = REPO / "backend" / "scripts" / "watch-gateway.sh"
ENTRYPOINT = REPO / "backend" / "scripts" / "docker-entrypoint.sh"

# Short interval everywhere: it makes (a)/(c) run several loop iterations
# inside their 2s window and keeps the cleanup kill prompt.
_INTERVAL = "0.2"


def _spawn(tmp_path, *, role=None, pgrep_alive=True):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    pgrep = bin_dir / "pgrep"
    pgrep.write_text(
        "#!/usr/bin/env bash\nexit 0\n" if pgrep_alive
        else "#!/usr/bin/env bash\nexit 1\n",
        encoding="utf-8",
    )
    pgrep.chmod(0o755)

    env = dict(os.environ)
    env["PATH"] = f"{bin_dir}:{env['PATH']}"
    env["GATEWAY_WATCH_INTERVAL"] = _INTERVAL
    if role is None:
        env.pop("LEAP_AIDE_ROLE", None)
    else:
        env["LEAP_AIDE_ROLE"] = role

    # Own session: the cleanup kills the whole group, so a sleeping child
    # (`sleep 3600` in the webui branch) can never leak out of the test.
    return subprocess.Popen(
        ["bash", str(WATCH)],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env=env,
        start_new_session=True,
    )


def _stop(proc):
    """Terminate the watchdog's process group; never leave a sleeper behind."""
    if proc.poll() is None:
        try:
            os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass
    try:
        return proc.wait(timeout=5)
    except subprocess.TimeoutExpired:  # pragma: no cover - defensive
        proc.kill()
        return proc.wait(timeout=5)


def _drain(proc):
    try:
        return proc.communicate(timeout=5)
    except subprocess.TimeoutExpired:  # pragma: no cover - defensive
        proc.kill()
        return proc.communicate()


def test_watchdog_keeps_running_while_the_gateway_is_alive(tmp_path):
    proc = _spawn(tmp_path, pgrep_alive=True)
    try:
        time.sleep(2.0)
        assert proc.poll() is None, _drain(proc)
    finally:
        rc = _stop(proc)
    assert rc != 1, "an alive gateway must not trigger a restart"
    assert "gateway process gone" not in (_drain(proc)[1] or "")


def test_watchdog_exits_1_when_the_gateway_disappears(tmp_path):
    proc = _spawn(tmp_path, pgrep_alive=False)
    stdout, stderr = _drain(proc)
    assert proc.returncode == 1, (stdout, stderr)
    assert "[watch-gateway] gateway process gone" in stderr
    assert "requesting container restart" in stderr


def test_webui_role_never_fires_even_without_a_gateway(tmp_path):
    # The sidecar WebUI container has no in-container gateway: the watchdog
    # must idle forever instead of restarting the container in a loop.
    proc = _spawn(tmp_path, role="webui", pgrep_alive=False)
    try:
        time.sleep(2.0)
        assert proc.poll() is None, _drain(proc)
    finally:
        rc = _stop(proc)
    assert rc != 1, "webui role must never request a container restart"
    assert "gateway process gone" not in (_drain(proc)[1] or "")


def test_watchdog_is_executable():
    assert WATCH.is_file(), "watch-gateway.sh must exist"
    assert os.access(WATCH, os.X_OK), "watch-gateway.sh must be executable"


def test_entrypoint_spawns_the_watchdog_and_waits_on_it():
    # Text-level pin: PID 1 must hand the loop its pid and wait on exactly
    # that pid (a bare `wait` would block on `tail -F` forever instead).
    text = ENTRYPOINT.read_text(encoding="utf-8")
    assert "bash /app/backend/scripts/watch-gateway.sh &" in text
    assert "_watch_pid=$!" in text
    assert 'wait -n "$_watch_pid"' in text
