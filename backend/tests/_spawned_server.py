"""Shared helpers for tests that boot a real ``app.server`` subprocess.

Every test file that spawns its own server MUST use :func:`isolated_server_env`
so the spawned process cannot touch the shared pytest state directory
(``TEST_STATE_DIR``).  Two servers opening the same ``state.db`` corrupt each
other: the spawned server's shutdown unlinks the shared ``state.db-wal`` /
``state.db-shm`` sidecars, and the surviving test server keeps writing into
the now-unlinked WAL inode.  Rows written by the test process then land in a
different WAL and the server answers "Session not found" (issue #117).

The isolation contract enforced here:

* ``HERMES_HOME`` / ``HERMES_BASE_HOME`` — a fresh temp dir per spawned
  server, so ``state.db`` resolves under that dir and never under
  ``TEST_STATE_DIR``.
* ``HERMES_WEBUI_STATE_DIR`` — a fresh temp dir, so sessions / workspaces /
  settings stay out of the shared tree.
* ``HERMES_WEBUI_DEFAULT_WORKSPACE`` — a fresh temp dir, so the spawned
  server's default workspace is not the shared one.
* ``HERMES_WEBUI_TEST_SEED`` / ``HERMES_WEBUI_TEST_STATE_DIR`` — dropped, so
  the spawned server cannot expose the test-seed endpoints (which can nuke
  a ``state.db``) nor point at the shared state dir.
* ``config.yaml`` — copied from the parent home when present, so the spawned
  server's model/provider configuration is identical to what it inherited
  before the isolation was introduced.
"""
import os
import shutil
import signal
import subprocess
import tempfile
from pathlib import Path

# Env vars that point the spawned server at shared test state.
_SHARED_STATE_ENV_VARS = (
    "HERMES_WEBUI_TEST_STATE_DIR",
    "HERMES_WEBUI_TEST_SEED",
    "HERMES_WEBUI_TEST_PORT",
)

# Minimal hermes config, mirroring conftest's _STUB_HERMES_CONFIG_YAML.  It
# names a 'custom' provider so the server boots without contacting a real
# provider: the SDK's agent_init.py enters the explicit-creds branch and
# never resolves a provider client.
#
# This is the fallback when the parent home has no config.yaml to copy.  It
# matters because the parent home is not always the shared test state dir:
# a test file may rewrite os.environ['HERMES_HOME'] (e.g.
# test_profile_path_security.py), so the copy source can be a temp dir with
# no config at all.
_STUB_CONFIG_YAML = (
    "model:\n"
    "  provider: custom\n"
    "  base_url: http://127.0.0.1:11434/v1\n"
    "  api_key: no-key-required\n"
    "  default: stub-test-model\n"
)


def _resolved(path_str: str | os.PathLike) -> Path:
    """Resolve a path so two spellings of one directory compare equal.

    A symlink alias or a trailing slash names the same directory as the
    plain path, so the refusal guards must compare resolved paths: a raw
    string comparison would let an alias of the parent's home through,
    and the spawned server would then open the parent's ``state.db``
    (issue #117).  Unresolvable input falls back to the literal path.
    """
    try:
        return Path(path_str).resolve()
    except (OSError, RuntimeError, ValueError):
        return Path(path_str)


def _copy_config(src_home: str | os.PathLike | None, dst_home: Path) -> None:
    """Give the isolated home a usable ``config.yaml``.

    Copies the parent's config when there is one, so the spawned server's
    model/provider configuration matches what it inherited before the
    isolation was introduced.  Falls back to a stub config, because a
    spawned server with no config at all cannot boot reliably.
    """
    if src_home:
        src = Path(src_home) / "config.yaml"
        if src.is_file():
            shutil.copyfile(src, dst_home / "config.yaml")
            return
    (dst_home / "config.yaml").write_text(_STUB_CONFIG_YAML, encoding="utf-8")


def isolated_server_env(
    base_env: dict | None = None,
    extra_env: dict | None = None,
) -> dict:
    """Return an env for a spawned ``app.server`` that shares no state.

    ``base_env`` defaults to ``os.environ``.  ``extra_env`` is applied last
    and wins, so a test can still override anything (e.g. the boot-stall
    hook) — but it must not re-introduce the shared state dir.

    Raises ``RuntimeError`` if the resulting env would still point at the
    parent's home (the invariant this helper exists to guarantee).
    """
    env = dict(os.environ if base_env is None else base_env)
    # Both vars matter: the server resolves state.db from HERMES_BASE_HOME
    # first and falls back to HERMES_HOME, so a stray override of either one
    # can point the spawned server back at the shared state dir.
    #
    # The config copy source follows the server's own precedence (see
    # app/api/profiles.py::_resolve_base_hermes_home): HERMES_BASE_HOME wins
    # over HERMES_HOME.  Copying from HERMES_HOME instead would give the
    # spawned server a different model/provider configuration than the one
    # it inherited.
    parent_home = env.get("HERMES_BASE_HOME") or env.get("HERMES_HOME") or ""
    parent_homes = {
        _resolved(v)
        for v in (env.get("HERMES_HOME"), env.get("HERMES_BASE_HOME"))
        if v
    }
    # The parent's webui state dir must not be reused either: sessions,
    # workspaces and settings live there, so sharing it re-introduces the
    # cross-process interference this helper exists to prevent.
    parent_state = env.get("HERMES_WEBUI_STATE_DIR")
    parent_state_resolved = _resolved(parent_state) if parent_state else None

    home = Path(tempfile.mkdtemp(prefix="leap-aide-spawn-home-"))
    state = Path(tempfile.mkdtemp(prefix="leap-aide-spawn-state-"))
    workspace = Path(tempfile.mkdtemp(prefix="leap-aide-spawn-workspace-"))

    _copy_config(parent_home, home)

    env["HERMES_HOME"] = str(home)
    env["HERMES_BASE_HOME"] = str(home)
    env["HERMES_WEBUI_STATE_DIR"] = str(state)
    env["HERMES_WEBUI_DEFAULT_WORKSPACE"] = str(workspace)

    for key in _SHARED_STATE_ENV_VARS:
        env.pop(key, None)

    env.pop("HERMES_WEBUI_PASSWORD", None)
    env.pop("HERMES_WEBUI_TLS_CERT", None)
    env.pop("HERMES_WEBUI_TLS_KEY", None)
    env.pop("LEAP_AIDE_TEST_BOOT_STALL", None)

    for key, value in (extra_env or {}).items():
        env[key] = value

    for home_var in ("HERMES_HOME", "HERMES_BASE_HOME"):
        value = env.get(home_var)
        if value and _resolved(value) in parent_homes:
            raise RuntimeError(
                f"isolated_server_env must not reuse the parent {home_var} "
                f"({value!r})"
            )
    if (
        parent_state_resolved is not None
        and env.get("HERMES_WEBUI_STATE_DIR")
        and _resolved(env["HERMES_WEBUI_STATE_DIR"]) == parent_state_resolved
    ):
        raise RuntimeError(
            "isolated_server_env must not reuse the parent "
            f"HERMES_WEBUI_STATE_DIR ({parent_state!r})"
        )
    return env


# ── Process-group lifecycle for spawned servers ─────────────────────────────
#
# A spawned ``app.server`` outlives the test run unless it is killed as a
# group: it installs signal handlers and runs a multi-step shutdown cascade,
# so a plain ``terminate()`` can leave it alive for many seconds — and it
# keeps the ``state.db`` / ``-wal`` / ``-shm`` files open while it does.
# A stale server holding the shared state dir orphans the WAL sidecars the
# same way a concurrently-running server does (issue #117).
#
# ``start_new_session=True`` puts the child in its own process group, so the
# whole group can be signalled at once; ``killpg`` then reaches any helper
# process the server spawned.

def spawn_server(argv, env, **kwargs) -> subprocess.Popen:
    """Spawn a server process in its own process group."""
    kwargs.setdefault("start_new_session", True)
    return subprocess.Popen(argv, env=env, **kwargs)


def stop_server(proc: subprocess.Popen | None, timeout: float = 5.0) -> None:
    """Terminate a spawned server, escalating to SIGKILL on its process group.

    Safe to call on an already-dead process.
    """
    if proc is None or proc.poll() is not None:
        return
    try:
        pgid = os.getpgid(proc.pid)
    except (OSError, ProcessLookupError):
        pgid = None
    try:
        own_pgid = os.getpgid(0)
    except (OSError, ProcessLookupError):
        own_pgid = None

    # The group is only signalled when it is provably a separate one.
    # ``spawn_server`` merely *defaults* to start_new_session=True, so a
    # caller can override it; a child that then shares the runner's process
    # group would take the runner down with it when the group is signalled.
    group_signallable = (
        pgid is not None and own_pgid is not None and pgid != own_pgid
    )

    def _signal_group(sig):
        if not group_signallable:
            return
        try:
            os.killpg(pgid, sig)
        except (OSError, ProcessLookupError):
            pass

    def _signal_process(sig):
        # Fallback for the cases where the group cannot be signalled: the
        # process itself must still die, otherwise it keeps holding
        # state.db and its WAL sidecars (issue #117).
        try:
            if sig == signal.SIGKILL:
                proc.kill()
            else:
                proc.terminate()
        except (OSError, ProcessLookupError):
            pass

    def _signal(sig):
        if group_signallable:
            _signal_group(sig)
        else:
            _signal_process(sig)

    _signal(signal.SIGTERM)
    try:
        proc.wait(timeout=timeout)
        return
    except subprocess.TimeoutExpired:
        pass

    _signal(signal.SIGKILL)
    try:
        proc.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        pass
