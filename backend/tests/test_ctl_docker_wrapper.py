"""Behavioural tests for `ctl.sh start-docker` / `stop-docker`.

The wrapper never talks to a real container engine here: `podman`, `docker` and
`podman-compose` are replaced by shell stubs on PATH that record their argv.
That makes every decision (engine preference, docker fallback, rootless
keep-id override, postflight failure) deterministic and runnable on a host with
no container runtime at all.

Run: python3 backend/tests/test_ctl_docker_wrapper.py -v
"""
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent.parent
CTL = REPO_ROOT / "scripts" / "ctl.sh"
COMPOSE = REPO_ROOT / "docker-compose.yml"

# Every stub appends its argv to $STUB_LOG, so tests can assert both "which
# engine ran" and "with which arguments". Podman/docker additionally simulate
# the postflight probe: their `exec` branch prints the uid the in-container
# `stat -c %u` would report ($STUB_STAT_UID), i.e. what the container says the
# probe file is owned by — no host-side file is involved anymore.
_PODMAN_STUB = r"""#!/usr/bin/env bash
printf 'podman %s\n' "$*" >>"${STUB_LOG:?}"
case "${1:-}" in
  info)
    if [[ "${2:-}" == "--format" ]]; then printf '%s\n' "${STUB_ROOTLESS:-false}"; fi
    exit 0 ;;
  ps)      printf '%s\n' "${STUB_CID:-cid123}"; exit 0 ;;
  inspect)
    case "$*" in
      *Config.Env*)      printf 'HERMES_WEBUI_PORT=%s\n' "${STUB_CONTAINER_PORT:-8787}" ;;
      *NetworkSettings*) printf '%s\n' "${STUB_HOST_PORT:-${STUB_CONTAINER_PORT:-8787}}" ;;
      *)                 printf '%s\n' "${STUB_RUNNING:-true}" ;;
    esac
    exit 0 ;;
  exec)
    [[ "${STUB_EXEC_FAIL:-0}" == "1" ]] && exit 1
    printf '%s\n' "${STUB_STAT_UID:?STUB_STAT_UID unset}"; exit 0 ;;
  logs)    printf 'stub container log: boom\n'; exit 0 ;;
  compose)
    if [[ "${2:-}" == "version" ]]; then exit "${STUB_PODMAN_COMPOSE_OK:-1}"; fi
    exit 0 ;;
esac
exit 0
"""

_DOCKER_STUB = r"""#!/usr/bin/env bash
printf 'docker %s\n' "$*" >>"${STUB_LOG:?}"
case "${1:-}" in
  info)
    if [[ "${2:-}" == "--format" ]]; then printf '%s\n' "${STUB_DOCKER_SECOPT:-name=seccomp}"; fi
    exit 0 ;;
  ps)      printf '%s\n' "${STUB_CID:-cid123}"; exit 0 ;;
  inspect)
    case "$*" in
      *Config.Env*)      printf 'HERMES_WEBUI_PORT=%s\n' "${STUB_CONTAINER_PORT:-8787}" ;;
      *NetworkSettings*) printf '%s\n' "${STUB_HOST_PORT:-${STUB_CONTAINER_PORT:-8787}}" ;;
      *)                 printf '%s\n' "${STUB_RUNNING:-true}" ;;
    esac
    exit 0 ;;
  exec)
    [[ "${STUB_EXEC_FAIL:-0}" == "1" ]] && exit 1
    printf '%s\n' "${STUB_STAT_UID:?STUB_STAT_UID unset}"; exit 0 ;;
  logs)    printf 'stub container log: boom\n'; exit 0 ;;
  compose)
    if [[ "${2:-}" == "version" ]]; then exit "${STUB_DOCKER_COMPOSE_OK:-0}"; fi
    exit 0 ;;
esac
exit 0
"""

_PODMAN_COMPOSE_STUB = r"""#!/usr/bin/env bash
printf 'podman-compose %s\n' "$*" >>"${STUB_LOG:?}"
printf 'ENV WANTED_UID=%s WANTED_GID=%s\n' "${WANTED_UID:-}" "${WANTED_GID:-}" >>"${STUB_LOG:?}"
for a in "$@"; do
  if [[ -f "$a" && "$a" == *leap-aide-userns* ]]; then
    cp "$a" "${STUB_OVERRIDE_CAPTURE:?}"
  fi
  if [[ "$a" == "exec" ]]; then
    printf '%s\n' "${STUB_STAT_UID:?STUB_STAT_UID unset}"
  fi
  # Stand-in for compose's interpolation of the edge service's
  # `image: ${LEAP_AIDE_EDGE_IMAGE:-...}`: only a compose file that actually
  # declares `  edge:` (and is not the generated userns overlay) launches it.
  if [[ -f "$a" && "$a" == *.yml && "$a" != *userns* ]] \
      && grep -q '^  edge:' "$a" 2>/dev/null; then
    printf 'podman run --name leap-aide-edge %s\n' \
      "${LEAP_AIDE_EDGE_IMAGE:-ghcr.io/lingyue-lab/leap-aide-edge:0.1.0}" \
      >>"${STUB_LOG:?}"
  fi
done
exit 0
"""

# --service-user tests simulate a root caller and a host account that only
# becomes resolvable after the useradd stub runs. $STUB_USER_EXISTS is the
# marker the id stub consults; without it `id -u NAME` / `id -g NAME` fail.
_ID_STUB = r"""#!/usr/bin/env bash
case "${1:-}" in
  -u)
    if [[ -n "${2:-}" ]]; then
      [[ -f "${STUB_USER_EXISTS:-/nonexistent}" ]] || exit 1
      printf '%s\n' "${STUB_USER_UID:-1234}"; exit 0
    fi
    printf '%s\n' "${STUB_ROOT_UID:-0}"; exit 0 ;;
  -g)
    if [[ -n "${2:-}" ]]; then
      [[ -f "${STUB_USER_EXISTS:-/nonexistent}" ]] || exit 1
      printf '%s\n' "${STUB_USER_GID:-1234}"; exit 0
    fi
    printf '%s\n' "${STUB_ROOT_GID:-0}"; exit 0 ;;
esac
exit 1
"""

_USERADD_STUB = r"""#!/usr/bin/env bash
printf 'useradd %s\n' "$*" >>"${STUB_LOG:?}"
: >"${STUB_USER_EXISTS:?}"
exit 0
"""

class _HealthHandler(BaseHTTPRequestHandler):
    """Minimal /health responder so the wrapper's host-side probe can pass."""

    def do_GET(self):  # noqa: N802 — BaseHTTPRequestHandler API
        body = b'{"status":"ok"}'
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


class CtlDockerWrapperTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = pathlib.Path(self._tmp.name)

        (self.root / "scripts").mkdir()
        shutil.copy2(CTL, self.root / "scripts" / "ctl.sh")
        shutil.copy2(COMPOSE, self.root / "docker-compose.yml")
        shutil.copy2(REPO_ROOT / "docker-compose.mono.yml",
                     self.root / "docker-compose.mono.yml")

        self.home = self.root / "home"
        (self.home / ".leap-aide-home").mkdir(parents=True)

        self.bin = self.root / "bin"
        self.bin.mkdir()

        self.log = self.root / "stub.log"
        self.log.touch()

        self.env = {
            "PATH": f"{self.bin}:/usr/bin:/bin",
            "HOME": str(self.home),
            "STUB_LOG": str(self.log),
            "STUB_OVERRIDE_CAPTURE": str(self.root / "override-captured.yml"),
            "TMPDIR": str(self.root),
            # The host running these tests may itself be inside a LeapAide
            # container (an image built with `touch /.within_container`), so
            # point the guard at a path that does not exist by default.
            "WITHIN_CONTAINER_MARKER": str(self.root / "not-a-container"),
            # start-docker waits for /health on the host (issue #3); the stub
            # engines below never serve one, so skip the wait in these tests.
            "CTL_HEALTH_WAIT_TIMEOUT": "0",
            # The postflight probe runs `stat -c %u` INSIDE the container and
            # the engine stubs print this value for it. Defaulting to the
            # runner's uid mirrors WANTED_UID's default, i.e. the happy path.
            "STUB_STAT_UID": str(os.getuid()),
        }

    def tearDown(self):
        self._tmp.cleanup()

    # ── helpers ──────────────────────────────────────────────────────────────

    def stub(self, name, body):
        path = self.bin / name
        path.write_text(body, encoding="utf-8")
        path.chmod(0o755)

    def run_ctl(self, *args, no_f=False, **overrides):
        # Issue #159: start/stop-docker require at least one explicit -f.
        # Inject the repository compose file unless the caller passes its
        # own -f (or opts out with no_f=True to test the refusal).
        if (not no_f and args and args[0] in ("start-docker", "stop-docker")
                and "-f" not in args):
            args = (args[0], "-f", "docker-compose.yml", *args[1:])
        env = dict(self.env)
        env.update(overrides)
        return subprocess.run(
            ["bash", str(self.root / "scripts" / "ctl.sh"), *args],
            capture_output=True, text=True, env=env, timeout=120, cwd="/",
        )

    def logged(self):
        return self.log.read_text(encoding="utf-8")

    # ── engine selection ─────────────────────────────────────────────────────

    def test_rootful_podman_prefers_podman_compose_with_host_uid(self):
        self.stub("podman", _PODMAN_STUB)
        self.stub("podman-compose", _PODMAN_COMPOSE_STUB)

        result = self.run_ctl("start-docker", "example/img:1")

        self.assertEqual(result.returncode, 0, result.stderr)
        log = self.logged()
        self.assertIn("podman-compose", log)
        self.assertIn("up -d", log)
        self.assertIn(f"WANTED_UID={os.getuid()}", log)
        self.assertIn(f"WANTED_GID={os.getgid()}", log)

    def test_rootless_podman_adds_keepid_override(self):
        self.stub("podman", _PODMAN_STUB)
        self.stub("podman-compose", _PODMAN_COMPOSE_STUB)

        result = self.run_ctl("start-docker", "example/img:1", STUB_ROOTLESS="true")

        self.assertEqual(result.returncode, 0, result.stderr)
        captured = pathlib.Path(self.env["STUB_OVERRIDE_CAPTURE"]).read_text(encoding="utf-8")
        self.assertIn("userns_mode: keep-id", captured)
        self.assertIn('leap-aide:\n    userns_mode: keep-id\n    user: "leap-aide-init"', captured)
        self.assertIn('edge:\n    userns_mode: keep-id\n    user: "leap-aide-init"', captured)
        up_lines = [line for line in self.logged().splitlines() if "up -d" in line]
        self.assertEqual(len(up_lines), 1, self.logged())
        self.assertEqual(up_lines[0].count(" -f "), 2, up_lines[0])

    def test_rootless_keepid_override_omits_edge_for_mono(self):
        self.stub("podman", _PODMAN_STUB)
        self.stub("podman-compose", _PODMAN_COMPOSE_STUB)

        result = self.run_ctl("start-docker", "example/img:1",
                              "-f", "docker-compose.mono.yml", STUB_ROOTLESS="true")

        self.assertEqual(result.returncode, 0, result.stderr)
        captured = pathlib.Path(self.env["STUB_OVERRIDE_CAPTURE"]).read_text(encoding="utf-8")
        self.assertIn('leap-aide:\n    userns_mode: keep-id\n    user: "leap-aide-init"', captured)
        self.assertNotIn("edge:", captured)

    def test_rootless_without_podman_compose_refuses_to_start(self):
        self.stub("podman", _PODMAN_STUB)

        result = self.run_ctl("start-docker", "example/img:1",
                              STUB_ROOTLESS="true", STUB_PODMAN_COMPOSE_OK="0")

        self.assertEqual(result.returncode, 1)
        self.assertIn("keep-id", result.stderr)
        self.assertNotIn("up -d", self.logged())

    def test_docker_engine_is_used_when_podman_is_absent(self):
        self.stub("docker", _DOCKER_STUB)

        result = self.run_ctl("start-docker", "example/img:1")

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("docker compose", self.logged())
        self.assertIn("up -d", self.logged())

    def test_falls_back_to_docker_when_podman_has_no_compose(self):
        self.stub("podman", _PODMAN_STUB)   # `podman compose version` exits 1
        self.stub("docker", _DOCKER_STUB)

        result = self.run_ctl("start-docker", "example/img:1")

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("falling back to docker compose", result.stderr)
        self.assertIn("docker compose", self.logged())
        self.assertIn("up -d", self.logged())

    def test_engine_flag_skips_detection(self):
        self.stub("podman", _PODMAN_STUB)
        self.stub("podman-compose", _PODMAN_COMPOSE_STUB)
        self.stub("docker", _DOCKER_STUB)

        result = self.run_ctl("start-docker", "example/img:1", "--engine", "docker")

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("falling back", result.stderr)
        self.assertIn("docker compose", self.logged())
        self.assertNotIn("podman-compose", self.logged())

    # ── safety rails ─────────────────────────────────────────────────────────

    def test_refuses_to_run_inside_the_container(self):
        marker = self.root / "within-container"
        marker.touch()
        self.stub("podman", _PODMAN_STUB)

        result = self.run_ctl("start-docker", "example/img:1",
                              WITHIN_CONTAINER_MARKER=str(marker))

        self.assertEqual(result.returncode, 1)
        self.assertIn("host-side command", result.stderr)
        self.assertEqual(self.logged(), "")

    def test_print_does_not_execute_anything(self):
        self.stub("podman", _PODMAN_STUB)
        self.stub("podman-compose", _PODMAN_COMPOSE_STUB)

        result = self.run_ctl("start-docker", "example/img:1", "--print")

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("WANTED_UID=", result.stdout)
        self.assertIn("up -d", result.stdout)
        self.assertNotIn("up -d", self.logged(), "print mode must not start anything")

    def test_ownership_mismatch_exits_nonzero(self):
        # The uid the in-container `stat` prints for the probe differs from
        # WANTED_UID → the postflight must warn and exit 1 (the stub keeps
        # reporting the runner's uid while the service asks for 4242).
        self.stub("podman", _PODMAN_STUB)
        self.stub("podman-compose", _PODMAN_COMPOSE_STUB)

        result = self.run_ctl("start-docker", "example/img:1",
                              WANTED_UID="4242", WANTED_GID="4242")

        self.assertEqual(result.returncode, 1)
        self.assertIn("ownership mismatch", result.stderr)
        self.assertIn("expected 4242", result.stderr)
        self.assertIn("stop-docker", result.stderr)

    def test_postflight_probe_runs_and_cleans_up_inside_the_container(self):
        # Success path: the probe is written and stat'ed inside the container
        # (so it works for the named volume too — no host-side stat), and the
        # probe file is removed inside the container afterwards.
        self.stub("podman", _PODMAN_STUB)
        self.stub("podman-compose", _PODMAN_COMPOSE_STUB)

        result = self.run_ctl("start-docker", "example/img:1")

        self.assertEqual(result.returncode, 0, result.stderr)
        log = self.logged()
        probe_lines = [line for line in log.splitlines()
                       if "touch /home/leap-aide/.uid_probe" in line]
        self.assertTrue(probe_lines, log)
        self.assertIn("stat -c %u /home/leap-aide/.uid_probe", probe_lines[0])
        self.assertIn(f"exec -u {os.getuid()}", probe_lines[0])
        cleanup = [line for line in log.splitlines()
                   if "rm -f /home/leap-aide/.uid_probe" in line]
        self.assertTrue(cleanup, f"probe must be cleaned up in-container:\n{log}")
        self.assertIn("postflight OK", result.stdout)

    def test_postflight_gives_up_after_the_deadline(self):
        # exec keeps failing while the container stays alive: the loop must
        # run to the deadline and then fail with the explicit warning, not
        # hang forever and not report success.
        self.stub("podman", _PODMAN_STUB)
        self.stub("podman-compose", _PODMAN_COMPOSE_STUB)

        started = time.monotonic()
        result = self.run_ctl("start-docker", "example/img:1",
                              STUB_EXEC_FAIL="1", STUB_RUNNING="true",
                              CTL_POSTFLIGHT_TIMEOUT="2")
        elapsed = time.monotonic() - started

        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn("could not verify /home/leap-aide ownership", result.stderr)
        self.assertIn("within 2s", result.stderr)
        self.assertLess(elapsed, 20, f"took {elapsed:.1f}s; deadline not honoured")

    def test_container_exit_is_reported_early_with_logs(self):
        self.stub("podman", _PODMAN_STUB)
        self.stub("podman-compose", _PODMAN_COMPOSE_STUB)

        started = time.monotonic()
        result = self.run_ctl("start-docker", "example/img:1",
                              STUB_EXEC_FAIL="1", STUB_RUNNING="false")
        elapsed = time.monotonic() - started

        self.assertEqual(result.returncode, 1)
        self.assertIn("container exited during startup", result.stderr)
        self.assertIn("stub container log", result.stderr)
        self.assertLess(elapsed, 10, f"took {elapsed:.1f}s; must fail fast instead of retrying")

    def test_health_wait_probes_the_published_host_port(self):
        self.stub("podman", _PODMAN_STUB)
        self.stub("podman-compose", _PODMAN_COMPOSE_STUB)

        server = ThreadingHTTPServer(("127.0.0.1", 0), _HealthHandler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        published = server.server_address[1]

        result = self.run_ctl("start-docker", "example/img:1",
                              STUB_CONTAINER_PORT="8787",
                              STUB_HOST_PORT=str(published),
                              CTL_HEALTH_WAIT_TIMEOUT="10")

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(f"waiting for /health on localhost:{published}", result.stdout)
        self.assertIn("healthy: /health ok", result.stdout)

    def test_extra_compose_file_is_passed_through(self):
        self.stub("podman", _PODMAN_STUB)
        self.stub("podman-compose", _PODMAN_COMPOSE_STUB)

        result = self.run_ctl("start-docker", "example/img:1",
                              "-f", "docker-compose.yml",
                              "-f", "docker-compose.dev.yml")

        self.assertEqual(result.returncode, 0, result.stderr)
        up_line = [line for line in self.logged().splitlines() if "up -d" in line][0]
        self.assertIn("docker-compose.dev.yml", up_line)
        self.assertEqual(up_line.count(" -f "), 2, up_line)

    def test_start_docker_requires_an_explicit_file(self):
        self.stub("podman", _PODMAN_STUB)
        self.stub("podman-compose", _PODMAN_COMPOSE_STUB)

        result = self.run_ctl("start-docker", "example/img:1", no_f=True)

        self.assertEqual(result.returncode, 1)
        self.assertIn("-f", result.stderr)
        self.assertIn("docker-compose.mono.yml", result.stderr)
        self.assertEqual(self.logged(), "", "compose must not run without a file")

    def test_start_docker_uses_only_given_files(self):
        self.stub("podman", _PODMAN_STUB)
        self.stub("podman-compose", _PODMAN_COMPOSE_STUB)
        custom = self.root / "alt" / "custom-compose.yml"
        custom.parent.mkdir()
        custom.write_text("services:\n  leap-aide:\n    image: example/img:1\n",
                          encoding="utf-8")

        result = self.run_ctl("start-docker", "example/img:1", "-f", str(custom))

        self.assertEqual(result.returncode, 0, result.stderr)
        up_line = [line for line in self.logged().splitlines() if "up -d" in line][0]
        self.assertIn(str(custom), up_line)
        self.assertNotIn(str(self.root / "docker-compose.yml"), up_line)
        self.assertEqual(up_line.count(" -f "), 1, up_line)

    def test_start_docker_custom_project_dir(self):
        self.stub("podman", _PODMAN_STUB)
        self.stub("podman-compose", _PODMAN_COMPOSE_STUB)
        custom = self.root / "alt" / "custom-compose.yml"
        custom.parent.mkdir()
        custom.write_text("services:\n  leap-aide:\n    image: example/img:1\n",
                          encoding="utf-8")

        result = self.run_ctl("start-docker", "example/img:1", "-f", str(custom))

        self.assertEqual(result.returncode, 0, result.stderr)
        ps_line = [line for line in self.logged().splitlines()
                   if line.startswith("podman ps")][0]
        self.assertIn(
            f"working_dir={os.path.realpath(custom.parent)}", ps_line,
            "postflight must look up the container under the custom project dir")

    # ── --edge-image (issue #159) ────────────────────────────────────────────

    def test_edge_image_flag_reaches_the_edge_service(self):
        # The sidecar topology declares `edge:`; the flag's value must reach
        # the compose invocation so it overrides that service's image.
        self.stub("podman", _PODMAN_STUB)
        self.stub("podman-compose", _PODMAN_COMPOSE_STUB)

        result = self.run_ctl("start-docker", "--edge-image", "example/edge:9")

        self.assertEqual(result.returncode, 0, result.stderr)
        run_lines = [line for line in self.logged().splitlines()
                     if line.startswith("podman run")]
        self.assertTrue(run_lines, "sidecar compose must start the edge service")
        self.assertTrue(any("example/edge:9" in line for line in run_lines),
                        run_lines)

    def test_edge_image_flag_is_harmless_in_mono_topology(self):
        # docker-compose.mono.yml has no edge service: the flag is accepted
        # and simply unused there.
        self.stub("podman", _PODMAN_STUB)
        self.stub("podman-compose", _PODMAN_COMPOSE_STUB)

        result = self.run_ctl("start-docker", "-f", "docker-compose.mono.yml",
                              "--edge-image", "example/edge:9")

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("example/edge:9", self.logged(),
                         "mono topology must not start an edge service")

    # ── service account ──────────────────────────────────────────────────────

    def _service_stubs(self, exists):
        # A simulated root caller (ID_STUB reports uid 0) and a host account
        # whose existence is controlled by the marker file.
        self.stub("id", _ID_STUB)
        self.stub("useradd", _USERADD_STUB)
        self.stub("podman", _PODMAN_STUB)
        self.stub("podman-compose", _PODMAN_COMPOSE_STUB)
        return {"STUB_USER_EXISTS": str(exists), "STUB_STAT_UID": "1234"}

    @unittest.skipUnless(sys.platform.startswith("linux"), "account creation is Linux-only")
    def test_service_user_is_created_when_missing(self):
        exists = self.root / "user-exists"
        env = self._service_stubs(exists)

        result = self.run_ctl("start-docker", "example/img:1",
                              "--service-user", "leap-aide", **env)

        self.assertEqual(result.returncode, 0, result.stderr)
        log = self.logged()
        self.assertIn("creating host service account 'leap-aide'", result.stdout)
        self.assertIn("useradd --create-home", log)
        self.assertIn("ENV WANTED_UID=1234 WANTED_GID=1234", log)

    def test_service_user_existing_account_is_reused(self):
        exists = self.root / "user-exists"
        exists.touch()
        env = self._service_stubs(exists)

        result = self.run_ctl("start-docker", "example/img:1",
                              "--service-user", "leap-aide", **env)

        self.assertEqual(result.returncode, 0, result.stderr)
        log = self.logged()
        self.assertNotIn("useradd", log)
        self.assertIn("ENV WANTED_UID=1234 WANTED_GID=1234", log)

    @unittest.skipIf(os.getuid() == 0, "test runner is root; cannot exercise the refusal")
    def test_service_user_requires_root(self):
        self.stub("podman", _PODMAN_STUB)
        self.stub("podman-compose", _PODMAN_COMPOSE_STUB)

        result = self.run_ctl("start-docker", "example/img:1",
                              "--service-user", "leap-aide")

        self.assertEqual(result.returncode, 1)
        self.assertIn("requires root", result.stderr)
        self.assertNotIn("up -d", self.logged())

    def test_service_user_refused_under_rootless_engine(self):
        exists = self.root / "user-exists"
        exists.touch()
        env = self._service_stubs(exists)

        result = self.run_ctl("start-docker", "example/img:1",
                              "--service-user", "leap-aide",
                              STUB_ROOTLESS="true", **env)

        self.assertEqual(result.returncode, 1)
        self.assertIn("rootless", result.stderr)
        self.assertNotIn("up -d", self.logged())

    def test_service_user_rejects_ids_reserved_in_the_image(self):
        exists = self.root / "user-exists"
        exists.touch()
        env = self._service_stubs(exists)

        for uid in ("0", "999", "1024", "1025", "65534"):
            with self.subTest(uid=uid):
                self.log.write_text("", encoding="utf-8")
                result = self.run_ctl(
                    "start-docker", "example/img:1", "--service-user", "leap-aide",
                    STUB_USER_UID=uid, STUB_USER_GID=uid, **env)
                self.assertEqual(result.returncode, 1, result.stderr)
                self.assertIn("--service-user", result.stderr)
                self.assertNotIn("up -d", self.logged())

    def test_service_user_print_does_not_create_a_missing_account(self):
        env = self._service_stubs(self.root / "absent-user")

        result = self.run_ctl("start-docker", "example/img:1", "--print",
                              "--service-user", "leap-aide", **env)

        self.assertEqual(result.returncode, 1)
        self.assertIn("--print does not create accounts", result.stderr)
        self.assertNotIn("useradd", self.logged())

    def test_service_user_print_shows_resolved_ids(self):
        exists = self.root / "user-exists"
        exists.touch()
        env = self._service_stubs(exists)

        result = self.run_ctl("start-docker", "example/img:1", "--print",
                              "--service-user", "leap-aide", **env)

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("WANTED_UID=1234 WANTED_GID=1234", result.stdout)
        self.assertNotIn("up -d", self.logged())

    def test_service_user_overrides_wanted_ids_with_a_notice(self):
        exists = self.root / "user-exists"
        exists.touch()
        env = self._service_stubs(exists)

        result = self.run_ctl("start-docker", "example/img:1",
                              "--service-user", "leap-aide",
                              WANTED_UID="4242", WANTED_GID="4242", **env)

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("overrides WANTED_UID=4242", result.stderr)
        self.assertIn("ENV WANTED_UID=1234 WANTED_GID=1234", self.logged())

    # ── stop ─────────────────────────────────────────────────────────────────

    def test_stop_docker_runs_compose_down(self):
        self.stub("podman", _PODMAN_STUB)
        self.stub("podman-compose", _PODMAN_COMPOSE_STUB)

        result = self.run_ctl("stop-docker")

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("down --remove-orphans", self.logged())

    def test_stop_docker_requires_an_explicit_file(self):
        self.stub("podman", _PODMAN_STUB)
        self.stub("podman-compose", _PODMAN_COMPOSE_STUB)

        result = self.run_ctl("stop-docker", no_f=True)

        self.assertEqual(result.returncode, 1)
        self.assertIn("-f", result.stderr)
        self.assertIn("docker-compose.mono.yml", result.stderr)
        self.assertEqual(self.logged(), "")

    def test_stop_docker_uses_only_given_files(self):
        self.stub("podman", _PODMAN_STUB)
        self.stub("podman-compose", _PODMAN_COMPOSE_STUB)
        custom = self.root / "alt" / "custom-compose.yml"
        custom.parent.mkdir()
        custom.write_text("services:\n  leap-aide:\n    image: example/img:1\n",
                          encoding="utf-8")

        result = self.run_ctl("stop-docker", "-f", str(custom))

        self.assertEqual(result.returncode, 0, result.stderr)
        down_line = [line for line in self.logged().splitlines()
                     if "down --remove-orphans" in line][0]
        self.assertIn(str(custom), down_line)
        self.assertNotIn(str(self.root / "docker-compose.yml"), down_line)
        self.assertEqual(down_line.count(" -f "), 1, down_line)


if __name__ == "__main__":
    unittest.main()
