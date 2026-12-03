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
import select
import subprocess
import tempfile
import time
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
    """Test-only seed/state env vars must not reach the spawned server.

    The vars are seeded into an explicit base env on purpose: under the
    sanctioned pytest invocation ``HERMES_WEBUI_TEST_SEED`` is absent from
    ``os.environ`` (conftest only puts it into the *subprocess* env dict of
    the shared test server), so asserting on the ambient environment would
    keep passing even if the helper stopped dropping the var.
    """
    from tests._spawned_server import isolated_server_env

    base = {
        **os.environ,
        "HERMES_WEBUI_TEST_SEED": "1",
        "HERMES_WEBUI_TEST_STATE_DIR": "/tmp/leap-aide-parent-state-dir",
        "HERMES_WEBUI_TEST_PORT": "12345",
    }

    env = isolated_server_env(base)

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


def _wait_for_ready(proc, timeout: float = 10.0) -> bool:
    """Wait until the child announces it installed its SIGTERM handler.

    The child prints ``READY`` on stdout *after* installing
    ``signal.signal(SIGTERM, signal.SIG_IGN)``.  Signalling the child before
    that point would land the SIGTERM with the default disposition and kill
    it outright, so the guard would never exercise the stubborn path it
    claims to test.
    """
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        ready, _, _ = select.select([proc.stdout], [], [], 0.05)
        if ready:
            line = proc.stdout.readline()
            if b"READY" in line:
                return True
            if not line:
                return False
        elif proc.poll() is not None:
            return False
    return False


def _spawn_stubborn_child(start_new_session: bool = True):
    """Spawn a child that ignores SIGTERM and announces READY.

    The child installs ``signal.signal(SIGTERM, signal.SIG_IGN)`` and only
    then prints ``READY`` on stdout.  A caller must wait for that marker
    before signalling the child: until the handler is installed the
    SIGTERM lands with the default disposition and kills the child, so the
    child would never actually be stubborn.
    """
    from tests._spawned_server import spawn_server

    return spawn_server(
        [
            subprocess.sys.executable,
            "-c",
            "import signal, sys, time\n"
            "signal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
            "sys.stdout.write('READY\\n')\n"
            "sys.stdout.flush()\n"
            "time.sleep(300)\n",
        ],
        env=dict(os.environ),
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        start_new_session=start_new_session,
    )


def _kill_leftover(proc) -> None:
    """Make sure a child never outlives its test."""
    if proc.poll() is None:
        proc.kill()
        proc.wait(timeout=5)
    if proc.stdout is not None:
        proc.stdout.close()


def test_stop_server_kills_a_stubborn_child():
    """A server that ignores SIGTERM must still be dead after stop_server."""
    from tests._spawned_server import stop_server

    proc = _spawn_stubborn_child()
    try:
        # Only stop the server once the child is really stubborn: without
        # this handshake the SIGTERM arrives before SIG_IGN is installed
        # and the child dies by default disposition, so the guard would
        # pass no matter how broken stop_server() is.
        assert _wait_for_ready(proc), (
            "the child never announced READY; the guard would be vacuous"
        )
        stop_server(proc, timeout=2.0)
        assert proc.poll() is not None, "stop_server left the child running"
    finally:
        _kill_leftover(proc)


def test_stop_server_kills_the_child_when_getpgid_fails(monkeypatch):
    """A failing os.getpgid() must not leave the server alive.

    ``os.getpgid`` can fail (the child may already be reaped, or the
    platform may refuse the query).  The group signal then has no target,
    and a server that survives keeps holding ``state.db`` and its WAL
    sidecars — the exact failure mode issue #117 exists to eliminate.
    """
    from tests._spawned_server import stop_server

    proc = _spawn_stubborn_child()
    real_getpgid = os.getpgid

    def failing_getpgid(pid):
        if pid == proc.pid:
            raise OSError("getpgid failed on purpose")
        return real_getpgid(pid)

    try:
        assert _wait_for_ready(proc), (
            "the child never announced READY; the guard would be vacuous"
        )
        monkeypatch.setattr(os, "getpgid", failing_getpgid)
        stop_server(proc, timeout=2.0)
        assert proc.poll() is not None, (
            "stop_server left the child running when os.getpgid() failed"
        )
    finally:
        monkeypatch.undo()
        _kill_leftover(proc)


def test_stop_server_never_signals_the_runners_process_group(monkeypatch):
    """A child in the runner's group must not drag the runner down with it.

    ``spawn_server`` only *defaults* to ``start_new_session=True``, so a
    caller can override it.  Signalling the shared group would then hit
    the pytest process itself, killing the whole test run.

    ``os.killpg`` is replaced by a recorder instead of being called for
    real: a buggy implementation would otherwise take this very test
    process down with it, which is exactly what must be proven impossible.
    """
    from tests._spawned_server import stop_server

    proc = _spawn_stubborn_child(start_new_session=False)
    own_pgid = os.getpgid(os.getpid())
    signalled_groups = []

    def recording_killpg(pgid, sig):
        signalled_groups.append((pgid, sig))

    try:
        assert os.getpgid(proc.pid) == own_pgid, (
            "the child was expected to share the runner's process group"
        )
        assert _wait_for_ready(proc), (
            "the child never announced READY; the guard would be vacuous"
        )
        monkeypatch.setattr(os, "killpg", recording_killpg)
        stop_server(proc, timeout=2.0)
        assert own_pgid not in [pgid for pgid, _ in signalled_groups], (
            "stop_server signalled the test runner's own process group: "
            f"{signalled_groups!r}"
        )
        assert proc.poll() is not None, "stop_server left the child running"
    finally:
        monkeypatch.undo()
        _kill_leftover(proc)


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


def test_spawned_server_env_refuses_a_symlink_alias_of_the_parent_home():
    """A symlink alias of the parent home must be refused too.

    The refusal guards compare *resolved* paths: an alias names the very
    same directory as the plain path, so a raw string comparison would let
    it through and the spawned server would open the parent's ``state.db``
    — the exact issue #117 failure mode, reachable through the very
    parameter the guard polices.
    """
    from tests._spawned_server import isolated_server_env

    parent = tempfile.mkdtemp(prefix="leap-aide-parent-home-")
    alias = tempfile.mkdtemp(prefix="leap-aide-parent-alias-")
    alias_link = Path(alias) / "home-link"
    alias_link.symlink_to(parent)
    base = dict(os.environ)
    base["HERMES_HOME"] = parent
    base["HERMES_BASE_HOME"] = parent

    with pytest.raises(RuntimeError):
        isolated_server_env(base, extra_env={"HERMES_HOME": str(alias_link)})
    with pytest.raises(RuntimeError):
        isolated_server_env(base, extra_env={"HERMES_BASE_HOME": str(alias_link)})

    # A trailing slash names the same directory too.
    with pytest.raises(RuntimeError):
        isolated_server_env(base, extra_env={"HERMES_HOME": parent + os.sep})


def test_spawned_server_env_refuses_a_symlink_alias_of_the_parent_state_dir():
    """The state-dir guard must compare resolved paths as well."""
    from tests._spawned_server import isolated_server_env

    parent_state = tempfile.mkdtemp(prefix="leap-aide-parent-state-")
    alias = tempfile.mkdtemp(prefix="leap-aide-parent-alias-")
    alias_link = Path(alias) / "state-link"
    alias_link.symlink_to(parent_state)
    base = dict(os.environ)
    base["HERMES_WEBUI_STATE_DIR"] = parent_state

    with pytest.raises(RuntimeError):
        isolated_server_env(
            base, extra_env={"HERMES_WEBUI_STATE_DIR": str(alias_link)}
        )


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
