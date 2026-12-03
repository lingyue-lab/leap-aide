"""Regression tests for pytest-process state isolation.

Some tests import api.config/api.models during collection and directly write
sessions from the pytest process. conftest must publish the test state env vars
before those imports, not only for the server subprocess.

This file also guards the *spawned*-server isolation contract (issue #117).
A test that boots its own ``app.server`` subprocess must not share the
pytest-wide state directory: two servers opening the same ``state.db`` make
each other's WAL sidecars disappear, and rows written by the test process stop
being visible to the server (the server answers "Session not found").
"""

import os
import subprocess
import tempfile
from pathlib import Path

import pytest


def test_api_config_uses_pytest_state_dir():
    import app.api.config as config
    from tests.conftest import TEST_STATE_DIR

    test_state_dir = TEST_STATE_DIR.resolve()
    production_state_dir = (Path.home() / ".hermes" / "webui").resolve()

    assert config.STATE_DIR == test_state_dir
    assert config.SESSION_DIR == test_state_dir / "sessions"
    assert config.STATE_DIR != production_state_dir
    assert production_state_dir not in config.SESSION_DIR.resolve().parents


# ── Spawned-server isolation (issue #117) ───────────────────────────────────


def _spawned_env():
    from tests._spawned_server import isolated_server_env

    return isolated_server_env()


def test_spawned_server_env_does_not_share_the_test_state_dir():
    """The spawned server's home must differ from the pytest-wide one."""
    from tests.conftest import TEST_STATE_DIR

    env = _spawned_env()

    assert Path(env["HERMES_HOME"]).resolve() != TEST_STATE_DIR.resolve()
    assert Path(env["HERMES_BASE_HOME"]).resolve() != TEST_STATE_DIR.resolve()
    assert Path(env["HERMES_WEBUI_STATE_DIR"]).resolve() != TEST_STATE_DIR.resolve()


def test_spawned_server_env_does_not_point_at_the_shared_state_db():
    """No spawned server may resolve state.db inside the shared state dir."""
    from tests.conftest import TEST_STATE_DIR

    env = _spawned_env()
    shared_db = (TEST_STATE_DIR / "state.db").resolve()

    for home_var in ("HERMES_HOME", "HERMES_BASE_HOME"):
        spawned_db = (Path(env[home_var]) / "state.db").resolve()
        assert spawned_db != shared_db, (
            f"{home_var} resolves state.db to the shared test database: {spawned_db}"
        )


def test_spawned_server_env_drops_shared_state_env_vars():
    """Test-only seed/state env vars must not reach the spawned server."""
    env = _spawned_env()

    assert "HERMES_WEBUI_TEST_SEED" not in env
    assert "HERMES_WEBUI_TEST_STATE_DIR" not in env
    assert "HERMES_WEBUI_TEST_PORT" not in env


def test_spawned_server_env_keeps_a_usable_config():
    """The isolated home needs a config.yaml, or the server cannot boot."""
    env = _spawned_env()
    config_path = Path(env["HERMES_HOME"]) / "config.yaml"

    assert config_path.is_file(), f"missing config.yaml in the isolated home: {config_path}"


def test_spawned_server_env_writes_a_config_when_the_parent_has_none():
    """A parent home without a config still yields a bootable isolated home.

    Some test files rewrite ``os.environ['HERMES_HOME']`` globally (e.g.
    ``test_profile_path_security.py``), so the copy source can be a temp dir
    with no config at all.  The helper must fall back to a stub config
    instead of leaving the spawned server without one.
    """
    from tests._spawned_server import isolated_server_env

    empty_home = tempfile.mkdtemp(prefix="leap-aide-empty-home-")
    base = dict(os.environ)
    base["HERMES_HOME"] = empty_home
    base["HERMES_BASE_HOME"] = empty_home

    env = isolated_server_env(base)
    config_path = Path(env["HERMES_HOME"]) / "config.yaml"

    assert config_path.is_file(), f"missing config.yaml in the isolated home: {config_path}"
    content = config_path.read_text(encoding="utf-8")
    assert content.strip()
    # The SDK's explicit-creds branch needs provider + base_url; a file that
    # merely exists cannot boot the spawned server.
    assert "provider: custom" in content
    assert "base_url:" in content


def test_spawned_server_env_refuses_to_reuse_the_parent_home():
    """The helper must fail loudly rather than silently share the home."""
    from tests._spawned_server import isolated_server_env

    parent = tempfile.mkdtemp(prefix="leap-aide-parent-home-")
    base = dict(os.environ)
    base["HERMES_HOME"] = parent
    base["HERMES_BASE_HOME"] = parent

    # Either home var pointed back at the parent is refused: the server
    # resolves state.db from HERMES_BASE_HOME first, so only guarding
    # HERMES_HOME would leave the shared state dir reachable.
    with pytest.raises(RuntimeError):
        isolated_server_env(base, extra_env={"HERMES_HOME": parent})
    with pytest.raises(RuntimeError):
        isolated_server_env(base, extra_env={"HERMES_BASE_HOME": parent})

    # A plain call still yields a fresh, different home.
    env = isolated_server_env(base)
    assert Path(env["HERMES_HOME"]).resolve() != Path(parent).resolve()
    assert Path(env["HERMES_BASE_HOME"]).resolve() != Path(parent).resolve()


def test_stop_server_kills_a_stubborn_child():
    """A server that ignores SIGTERM must still be dead after stop_server."""
    from tests._spawned_server import spawn_server, stop_server

    proc = spawn_server(
        [
            subprocess.sys.executable,
            "-c",
            "import signal, time\n"
            "signal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
            "time.sleep(300)\n",
        ],
        env=dict(os.environ),
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        stop_server(proc, timeout=2.0)
        assert proc.poll() is not None, "stop_server left the child running"
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=5)


def test_spawned_server_env_points_both_home_vars_at_one_fresh_dir():
    """HERMES_HOME and HERMES_BASE_HOME must be the same fresh dir.

    The server resolves state.db from HERMES_BASE_HOME first; two different
    dirs would let the two resolution paths disagree.
    """
    env = _spawned_env()

    assert env["HERMES_HOME"] == env["HERMES_BASE_HOME"]
    assert env["HERMES_HOME"] != env["HERMES_WEBUI_STATE_DIR"]


def test_spawn_server_starts_a_new_process_group():
    """The child must be in its own process group.

    stop_server() signals the whole group with killpg; a child left in the
    test runner's group would take the runner down with it.
    """
    from tests._spawned_server import spawn_server

    proc = spawn_server(
        [subprocess.sys.executable, "-c", "import time\ntime.sleep(30)\n"],
        env=dict(os.environ),
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        assert os.getpgid(proc.pid) != os.getpgid(os.getpid()), (
            "the spawned server shares the test runner's process group"
        )
    finally:
        # Kill the child directly, never the group: if the assertion above
        # failed the child is still in the runner's group.
        proc.kill()
        proc.wait(timeout=5)


def test_stop_server_is_a_noop_for_a_missing_or_dead_process():
    """Both teardown paths call stop_server with None or a dead process."""
    from tests._spawned_server import spawn_server, stop_server

    stop_server(None)

    proc = spawn_server(
        [subprocess.sys.executable, "-c", "import time\ntime.sleep(30)\n"],
        env=dict(os.environ),
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    proc.kill()
    proc.wait(timeout=5)
    stop_server(proc)


def test_spawned_server_env_drops_auth_tls_and_boot_stall_vars():
    """A leaked password, cert or stall hook breaks the spawned server.

    A password turns every plain GET into 401, a cert turns the server into
    HTTPS that the plain-HTTP poller cannot reach, and the stall hook must
    stay opt-in per call.

    The vars are seeded into an explicit base env on purpose: under the
    sanctioned pytest invocation they are already absent from
    os.environ, so asserting on the ambient environment would keep
    passing even if the helper stopped dropping them.
    """
    from tests._spawned_server import isolated_server_env

    base = {
        **os.environ,
        "HERMES_WEBUI_PASSWORD": "x",
        "HERMES_WEBUI_TLS_CERT": "x",
        "HERMES_WEBUI_TLS_KEY": "x",
        "LEAP_AIDE_TEST_BOOT_STALL": "1",
    }

    env = isolated_server_env(base)

    assert "HERMES_WEBUI_PASSWORD" not in env
    assert "HERMES_WEBUI_TLS_CERT" not in env
    assert "HERMES_WEBUI_TLS_KEY" not in env
    assert "LEAP_AIDE_TEST_BOOT_STALL" not in env


def test_spawned_server_env_refuses_to_reuse_the_parent_state_dir():
    """The guard must cover HERMES_WEBUI_STATE_DIR as well.

    ``extra_env`` is applied after the fresh state dir is assigned, so an
    override pointing back at the parent's state dir would silently share
    sessions, workspaces and settings with the parent process — the very
    interference this helper exists to prevent.
    """
    from tests._spawned_server import isolated_server_env

    parent_state = tempfile.mkdtemp(prefix="leap-aide-parent-state-")
    base = dict(os.environ)
    base["HERMES_WEBUI_STATE_DIR"] = parent_state

    with pytest.raises(RuntimeError):
        isolated_server_env(base, extra_env={"HERMES_WEBUI_STATE_DIR": parent_state})

    # A plain call still yields a fresh, different state dir.
    env = isolated_server_env(base)
    assert Path(env["HERMES_WEBUI_STATE_DIR"]).resolve() != Path(parent_state).resolve()


def test_spawned_server_env_copies_the_config_from_the_base_home():
    """The config copy source must follow the server's own precedence.

    The server reads config.yaml from the base home: HERMES_BASE_HOME wins
    over HERMES_HOME (see app/api/profiles.py::_resolve_base_hermes_home).
    Copying from HERMES_HOME instead would hand the spawned server a
    different model/provider configuration than the one it inherited.
    """
    from tests._spawned_server import isolated_server_env

    base_home = tempfile.mkdtemp(prefix="leap-aide-base-home-")
    profile_home = tempfile.mkdtemp(prefix="leap-aide-profile-home-")
    (Path(base_home) / "config.yaml").write_text(
        "model:\n"
        "  provider: custom\n"
        "  base_url: http://127.0.0.1:11434/v1\n"
        "  api_key: no-key-required\n"
        "  default: from-base-home\n",
        encoding="utf-8",
    )

    base = dict(os.environ)
    base["HERMES_HOME"] = profile_home
    base["HERMES_BASE_HOME"] = base_home

    env = isolated_server_env(base)
    config_path = Path(env["HERMES_HOME"]) / "config.yaml"
    content = config_path.read_text(encoding="utf-8")

    assert "default: from-base-home" in content, (
        f"config.yaml was not copied from HERMES_BASE_HOME: {config_path}"
    )
