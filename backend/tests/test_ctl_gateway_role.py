"""Tests: ctl.sh start honours LEAP_AIDE_ROLE (issue #159 sidecar split)."""
import os
import pathlib
import subprocess
import time

REPO = pathlib.Path(__file__).resolve().parent.parent.parent
CTL = REPO / "scripts" / "ctl.sh"


def _run_start(tmp_path, role=None):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    log = tmp_path / "stub.log"
    log.touch()
    # pgrep stub: pretend no server is running regardless of the host.
    (bin_dir / "pgrep").write_text("#!/usr/bin/env bash\nexit 1\n")
    (bin_dir / "hermes").write_text(
        '#!/usr/bin/env bash\nprintf "hermes %s\\n" "$*" >>"${STUB_LOG}"\n')
    (bin_dir / "python3").write_text(
        '#!/usr/bin/env bash\nprintf "python %s\\n" "$*" >>"${STUB_LOG}"\nexit 0\n')
    for f in bin_dir.iterdir():
        f.chmod(0o755)
    env = dict(os.environ)
    env.update({
        "PATH": f"{bin_dir}:{env['PATH']}",
        "STUB_LOG": str(log),
        "HERMES_WEBUI_STATE_DIR": str(tmp_path / "state"),
        "HERMES_WEBUI_PYTHON": str(bin_dir / "python3"),
    })
    if role is None:
        env.pop("LEAP_AIDE_ROLE", None)
    else:
        env["LEAP_AIDE_ROLE"] = role
    # Drive ctl.sh as a subprocess (same pattern as test_ctl_docker_wrapper):
    # its main entry is unguarded, so sourcing it from an argless shell would
    # _usage + exit 1 before cmd_start ever runs.
    result = subprocess.run(["bash", str(CTL), "start"], capture_output=True,
                            text=True, env=env, timeout=60)
    # `hermes gateway ... &` is backgrounded — ctl.sh may exit before the
    # stub appends its line. Poll for it; when the gateway must NOT start
    # this doubles as the grace window in which a stray line would appear.
    deadline = time.monotonic() + 2.0
    while time.monotonic() < deadline:
        if "hermes gateway" in log.read_text(encoding="utf-8"):
            break
        time.sleep(0.05)
    return result, log.read_text(encoding="utf-8")


def test_cmd_start_skips_gateway_in_webui_role(tmp_path):
    result, log = _run_start(tmp_path, role="webui")
    assert result.returncode == 0, result.stdout + result.stderr
    assert "bootstrap.py" in log, "server must still start"
    assert "hermes gateway" not in log, "webui role must not start a gateway"


def test_cmd_start_starts_gateway_by_default(tmp_path):
    result, log = _run_start(tmp_path, role=None)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "hermes gateway" in log


def test_cmd_start_starts_gateway_in_mono_role(tmp_path):
    result, log = _run_start(tmp_path, role="mono")
    assert result.returncode == 0, result.stdout + result.stderr
    assert "hermes gateway" in log
