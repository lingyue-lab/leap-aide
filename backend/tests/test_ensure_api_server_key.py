"""Tests for backend/scripts/ensure-api-server-key.sh (issue #159)."""
import os
import pathlib
import re
import subprocess

SCRIPT = (pathlib.Path(__file__).resolve().parent.parent.parent
          / "backend" / "scripts" / "ensure-api-server-key.sh")


def _run(home, extra_env=None):
    env = {"PATH": os.environ["PATH"], "HERMES_HOME": str(home)}
    env.update(extra_env or {})
    code = f'source "{SCRIPT}" && ensure_api_server_key && printf %s "${{API_SERVER_KEY:-}}"'
    return subprocess.run(["bash", "-c", code], capture_output=True,
                          text=True, env=env, timeout=30)


def test_generates_key_file_and_exports(tmp_path):
    home = tmp_path / "home"
    result = _run(home)
    assert result.returncode == 0, result.stderr
    key = result.stdout
    assert re.fullmatch(r"[0-9a-f]{64}", key), key
    key_file = home / ".api_server_key"
    assert key_file.read_text(encoding="utf-8").strip() == key
    assert oct(key_file.stat().st_mode & 0o777) == "0o600"


def test_second_run_reuses_existing_key(tmp_path):
    home = tmp_path / "home"
    first = _run(home).stdout
    second = _run(home).stdout
    assert first == second


def test_two_homes_share_one_key(tmp_path):
    # Both sidecar containers mount the same host home: same file, same key.
    home = tmp_path / "shared"
    a = _run(home).stdout
    b = _run(home).stdout
    assert a == b


def test_existing_env_key_wins_without_file(tmp_path):
    home = tmp_path / "home"
    result = _run(home, {"API_SERVER_KEY": "host-provided-key-16plus"})
    assert result.returncode == 0, result.stderr
    assert result.stdout == "host-provided-key-16plus"
    assert not (home / ".api_server_key").exists()


def test_invalid_existing_key_file_fails_hard(tmp_path):
    # R3: an empty/corrupt key file (winner died mid-write, or a stale
    # file) must never be exported — the run fails non-zero instead.
    home = tmp_path / "home"
    home.mkdir()
    key_file = home / ".api_server_key"
    key_file.write_text("", encoding="utf-8")
    result = _run(home)
    assert result.returncode != 0, result.stdout
    assert not re.fullmatch(r"[0-9a-f]{64}", result.stdout), result.stdout
    assert str(key_file) in result.stderr, result.stderr
