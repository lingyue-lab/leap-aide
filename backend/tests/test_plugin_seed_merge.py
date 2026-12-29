"""Failing (RED) tests for the boot-time default-plugin merge (PR #103 fix).

Spec: docker-compose bind-mounts ``${HOME}/.hermes`` over the runtime
HERMES_HOME, and docker-entrypoint.sh's seed copy skips top-level entries
that already exist (no recursion). Existing deployment volumes therefore
never receive the image's ``plugins/`` tree and/or ``plugins.enabled`` →
the Task 1-4 default-plugin feature is dead on upgrade volumes (fresh
volumes work). The fix merges at boot:

- ``backend/scripts/install-plugins.sh`` — install-skills.sh-style
  managed-marker merge of the seed ``plugins/`` tree into
  ``$HERMES_HOME/plugins`` (install / refresh / skip user-owned / prune).
- ``backend/scripts/merge_plugins_config.py`` — idempotent append of the
  seed ``plugins.enabled`` entries missing from the runtime config.yaml;
  every user entry and unrelated key is preserved; the runtime file is
  rewritten only when something changed (byte-stable otherwise).
- ``backend/scripts/docker-entrypoint.sh`` calls both right after the
  install-skills.sh block.

Pure stdlib (subprocess/tempfile/pathlib); behaviour tests run the real
scripts against tmp dirs, static tests read the entrypoint directly.
"""
import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
DOCKERFILE = REPO_ROOT / "Dockerfile"
ENTRYPOINT = REPO_ROOT / "backend" / "scripts" / "docker-entrypoint.sh"
INSTALL_PLUGINS = REPO_ROOT / "backend" / "scripts" / "install-plugins.sh"
MERGE_CONFIG = REPO_ROOT / "backend" / "scripts" / "merge_plugins_config.py"

MARKER = ".leap-aide-managed"

# ---------------------------------------------------------------------------
# install-plugins.sh behaviour
# ---------------------------------------------------------------------------


def _run_install(source: Path, home: Path) -> "subprocess.CompletedProcess":
    """Run install-plugins.sh with an explicit source and HERMES_HOME."""
    env = dict(os.environ)
    env["HERMES_HOME"] = str(home)
    env.pop("HERMES_SEED_DIR", None)
    return subprocess.run(
        ["bash", str(INSTALL_PLUGINS), "--source", str(source)],
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )


def _fixture(tmp_path: Path) -> tuple:
    """(source dir, hermes home, dest plugins root) all under tmp_path."""
    source = tmp_path / "seed_plugins"
    source.mkdir()
    home = tmp_path / "hermes_home"
    home.mkdir()
    return source, home, home / "plugins"


def test_install_missing_dest_installs_and_marks(tmp_path):
    """Destination missing -> cp -a + .leap-aide-managed marker."""
    source, home, dest = _fixture(tmp_path)
    plugin = source / "superpowers"
    plugin.mkdir()
    (plugin / "plugin.yaml").write_text("name: superpowers\n", encoding="utf-8")

    proc = _run_install(source, home)
    assert proc.returncode == 0, f"rc={proc.returncode}: {proc.stderr}"

    assert (dest / "superpowers" / "plugin.yaml").is_file(), (
        "source plugin dir must be copied into $HERMES_HOME/plugins"
    )
    assert (dest / "superpowers" / MARKER).is_file(), (
        "freshly installed plugin dir must carry the managed marker"
    )
    assert "install" in proc.stdout, f"expected an install log line: {proc.stdout}"


def test_install_marked_dest_refreshes_from_source(tmp_path):
    """Marker present -> contents refreshed so image updates propagate."""
    source, home, dest = _fixture(tmp_path)
    plugin = source / "superpowers"
    plugin.mkdir()
    (plugin / "plugin.yaml").write_text("name: superpowers\n", encoding="utf-8")

    # First run installs.
    assert _run_install(source, home).returncode == 0
    # Image update: file renamed + a stale file left behind in the dest.
    (plugin / "plugin.yaml").write_text("name: superpowers\nv: 2\n", encoding="utf-8")
    (dest / "superpowers" / "stale.txt").write_text("stale\n", encoding="utf-8")

    proc = _run_install(source, home)
    assert proc.returncode == 0, f"rc={proc.returncode}: {proc.stderr}"

    assert "v: 2" in (dest / "superpowers" / "plugin.yaml").read_text(
        encoding="utf-8"
    ), "marker'd dest must be refreshed from source"
    assert not (dest / "superpowers" / "stale.txt").exists(), (
        "refresh must replace contents so removed files do not accumulate"
    )
    assert (dest / "superpowers" / MARKER).is_file(), "marker must survive refresh"
    assert "refresh" in proc.stdout, f"expected a refresh log line: {proc.stdout}"


def test_install_user_owned_dest_is_skipped(tmp_path):
    """Dest exists WITHOUT the marker -> user-owned, never clobbered."""
    source, home, dest = _fixture(tmp_path)
    plugin = source / "superpowers"
    plugin.mkdir()
    (plugin / "plugin.yaml").write_text("name: superpowers\n", encoding="utf-8")

    user_dir = dest / "superpowers"
    user_dir.mkdir(parents=True)
    (user_dir / "plugin.yaml").write_text("name: superpowers\nmine: true\n",
                                         encoding="utf-8")

    proc = _run_install(source, home)
    assert proc.returncode == 0, f"rc={proc.returncode}: {proc.stderr}"

    body = (user_dir / "plugin.yaml").read_text(encoding="utf-8")
    assert "mine: true" in body, "user-owned plugin dir must not be overwritten"
    assert not (user_dir / MARKER).exists(), (
        "a skipped user-owned dir must not receive the managed marker"
    )
    assert "skip" in proc.stdout, f"expected a skip log line: {proc.stdout}"


def test_install_prunes_managed_dir_absent_from_source(tmp_path):
    """Marker'd dest whose source disappeared -> pruned (renames/removals)."""
    source, home, dest = _fixture(tmp_path)
    # Seed only has the new name; the volume still holds the old one.
    current = source / "superpowers"
    current.mkdir()
    (current / "plugin.yaml").write_text("name: superpowers\n", encoding="utf-8")

    old = dest / "superpowers-old"
    old.mkdir(parents=True)
    (old / "plugin.yaml").write_text("name: superpowers-old\n", encoding="utf-8")
    (old / MARKER).write_text("", encoding="utf-8")

    proc = _run_install(source, home)
    assert proc.returncode == 0, f"rc={proc.returncode}: {proc.stderr}"

    assert not old.exists(), "managed plugin absent from source must be pruned"
    assert (dest / "superpowers" / "plugin.yaml").is_file(), (
        "plugin present in source must still be installed"
    )
    assert "prune" in proc.stdout, f"expected a prune log line: {proc.stdout}"


def test_install_missing_source_is_a_clean_noop(tmp_path):
    """No seed plugins dir -> exit 0 (entrypoint guard also covers this)."""
    home = tmp_path / "hermes_home"
    home.mkdir()
    missing = tmp_path / "nope"
    env = dict(os.environ)
    env["HERMES_HOME"] = str(home)
    proc = subprocess.run(
        ["bash", str(INSTALL_PLUGINS), "--source", str(missing)],
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert proc.returncode == 0, f"rc={proc.returncode}: {proc.stderr}"


# ---------------------------------------------------------------------------
# merge_plugins_config.py behaviour
# ---------------------------------------------------------------------------

_SEED_CONFIG = """\
plugins:
  enabled:
    - superpowers
    - wiserkit
display:
  show_reasoning: true
"""


def _run_merge(seed: Path, runtime: Path) -> "subprocess.CompletedProcess":
    return subprocess.run(
        [sys.executable, str(MERGE_CONFIG), str(seed), str(runtime)],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )


def _merge_fixture(tmp_path: Path, runtime_text: str):
    seed = tmp_path / "seed_config.yaml"
    seed.write_text(_SEED_CONFIG, encoding="utf-8")
    runtime = tmp_path / "config.yaml"
    runtime.write_text(runtime_text, encoding="utf-8")
    return seed, runtime


def test_merge_runtime_without_plugins_key_gains_seed_enabled(tmp_path):
    """Runtime config has no plugins key at all -> gains the seed list."""
    seed, runtime = _merge_fixture(
        tmp_path, "display:\n  show_reasoning: true\n"
    )
    proc = _run_merge(seed, runtime)
    assert proc.returncode == 0, f"rc={proc.returncode}: {proc.stderr}"

    text = runtime.read_text(encoding="utf-8")
    assert "superpowers" in text and "wiserkit" in text, (
        f"seed plugins.enabled must land in the runtime config: {text}"
    )
    # Unrelated keys survive the rewrite.
    assert "show_reasoning: true" in text


def test_merge_partial_overlap_appends_and_preserves_user_entries(tmp_path):
    """User already enabled their own plugin -> seed entries appended, user kept."""
    seed, runtime = _merge_fixture(
        tmp_path,
        "plugins:\n"
        "  enabled:\n"
        "    - my-own-plugin\n"
        "  disabled:\n"
        "    - never-once\n",
    )
    proc = _run_merge(seed, runtime)
    assert proc.returncode == 0, f"rc={proc.returncode}: {proc.stderr}"

    text = runtime.read_text(encoding="utf-8")
    assert "my-own-plugin" in text, "user's enabled entry must be preserved"
    assert "never-once" in text, "user's disabled entry must be preserved"
    assert "superpowers" in text and "wiserkit" in text, (
        f"missing seed entries must be appended: {text}"
    )
    # Order: user's own entry stays first, seed entries are appended after it.
    assert text.index("my-own-plugin") < text.index("superpowers")


def test_merge_already_equal_leaves_bytes_unchanged(tmp_path):
    """Idempotent: when runtime already lists everything, no rewrite happens."""
    seed, runtime = _merge_fixture(
        tmp_path,
        "plugins:\n"
        "  enabled:\n"
        "    - my-own-plugin\n"
        "    - superpowers\n"
        "    - wiserkit\n",
    )
    before = runtime.read_bytes()
    proc = _run_merge(seed, runtime)
    assert proc.returncode == 0, f"rc={proc.returncode}: {proc.stderr}"
    assert runtime.read_bytes() == before, (
        "runtime config must not be rewritten when nothing is missing"
    )


def test_merge_disabled_list_and_unrelated_keys_untouched(tmp_path):
    """A disabled list and foreign top-level keys pass through verbatim."""
    seed, runtime = _merge_fixture(
        tmp_path,
        "display:\n"
        "  show_reasoning: false\n"
        "  theme: dark\n"
        "plugins:\n"
        "  enabled:\n"
        "    - superpowers\n"
        "    - wiserkit\n"
        "  disabled:\n"
        "    - never-once\n",
    )
    proc = _run_merge(seed, runtime)
    assert proc.returncode == 0, f"rc={proc.returncode}: {proc.stderr}"

    text = runtime.read_text(encoding="utf-8")
    assert "never-once" in text, "disabled list must be preserved"
    assert "show_reasoning: false" in text, (
        "unrelated key values must be preserved, not reset to seed defaults"
    )
    assert "theme: dark" in text, "unrelated keys must survive the merge"


# ---------------------------------------------------------------------------
# entrypoint wiring (static)
# ---------------------------------------------------------------------------


def test_entrypoint_invokes_both_merges():
    """docker-entrypoint.sh must call install-plugins.sh and the config merge."""
    assert ENTRYPOINT.is_file(), f"missing {ENTRYPOINT}"
    text = ENTRYPOINT.read_text(encoding="utf-8")
    assert "install-plugins.sh" in text, (
        "entrypoint must invoke backend/scripts/install-plugins.sh"
    )
    assert "merge_plugins_config.py" in text, (
        "entrypoint must invoke backend/scripts/merge_plugins_config.py"
    )


# ---------------------------------------------------------------------------
# Ticket 04: a2a-platform seed packaging & non-pruning unified boot sync
# ---------------------------------------------------------------------------


def _extract_sync_function() -> str:
    """Extract `_sync_managed_plugins() { ... }` from docker-entrypoint.sh."""
    text = ENTRYPOINT.read_text(encoding="utf-8")
    match = re.search(
        r"^_sync_managed_plugins\(\)\s*\{.*?^\}",
        text,
        re.MULTILINE | re.DOTALL,
    )
    assert match, "docker-entrypoint.sh must define _sync_managed_plugins()"
    return match.group(0)


def _run_sync(
    seed_dir: Path,
    app_plugins_dir: Path,
    hermes_home: Path,
    tmp_dir: Path,
) -> "subprocess.CompletedProcess":
    """Execute the entrypoint's _sync_managed_plugins without sudo."""
    fn_src = _extract_sync_function()
    script = (
        "set -euo pipefail\n"
        f"{fn_src}\n"
        '_sync_managed_plugins "$1" "$2" "$3" "$4" "$5" 0\n'
    )
    env = dict(os.environ)
    env["TMPDIR"] = str(tmp_dir)
    return subprocess.run(
        [
            "bash",
            "-c",
            script,
            "_",
            str(seed_dir),
            str(app_plugins_dir),
            str(hermes_home),
            str(INSTALL_PLUGINS),
            str(MERGE_CONFIG),
        ],
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )


def _make_plugin(root: Path, name: str, body: str = "", extra_files=None) -> Path:
    plugin = root / name
    plugin.mkdir(parents=True, exist_ok=True)
    content = body or f"name: {name}\n"
    (plugin / "plugin.yaml").write_text(content, encoding="utf-8")
    for rel, text in (extra_files or {}).items():
        target = plugin / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")
    return plugin


def _extract_dockerfile_seed_enable_block() -> str:
    """Return the Dockerfile RUN block that merges a2a-platform via merge_plugins_config.py."""
    dockerfile = DOCKERFILE.read_text(encoding="utf-8")
    pattern = (
        r"COPY backend/plugins/a2a-platform /var/lib/leap-aide/hermes-seed/plugins/a2a-platform\n"
        r"RUN (.*?hermes-seed/config\.yaml)"
    )
    match = re.search(pattern, dockerfile, re.DOTALL)
    assert match, (
        "Dockerfile must enable a2a-platform in "
        "/var/lib/leap-aide/hermes-seed/config.yaml via merge_plugins_config.py"
    )
    return match.group(1)


class TestA2APluginSeedPackaging(unittest.TestCase):
    """Behavior and invariant tests for Ticket 04 plugin seed packaging."""

    def test_dockerfile_copies_a2a_platform_into_seed_and_enables_it(self):
        dockerfile = DOCKERFILE.read_text(encoding="utf-8")
        copy_line = (
            "COPY backend/plugins/a2a-platform "
            "/var/lib/leap-aide/hermes-seed/plugins/a2a-platform"
        )
        self.assertIn(copy_line, dockerfile)
        # Ensure the seed copy happens in the sdk stage so both testing and
        # runtime (which copies /var/lib/leap-aide/hermes-seed from sdk) get it.
        testing_pos = dockerfile.index("FROM sdk AS testing")
        self.assertLess(dockerfile.index(copy_line), testing_pos)

        run_block = _extract_dockerfile_seed_enable_block()
        self.assertIn("/app/backend/scripts/merge_plugins_config.py", run_block)
        self.assertIn("a2a-platform", run_block)
        self.assertNotIn("python3 -c", run_block)
        with tempfile.TemporaryDirectory() as td:
            seed_cfg = Path(td) / "config.yaml"
            seed_cfg.write_text(
                "display:\n"
                "  show_reasoning: true\n"
                "plugins:\n"
                "  enabled:\n"
                "    - superpowers\n"
                "    - wiserkit\n"
                "  disabled:\n"
                "    - legacy\n",
                encoding="utf-8",
            )
            cmd = (
                run_block.replace("\\\n", " ")
                .replace("/app/backend/scripts/merge_plugins_config.py", str(MERGE_CONFIG))
                .replace("/var/lib/leap-aide/hermes-seed/config.yaml", str(seed_cfg))
            )
            proc = subprocess.run(
                ["sh", "-c", cmd],
                capture_output=True,
                text=True,
                timeout=30,
                check=False,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            parsed = yaml.safe_load(seed_cfg.read_text(encoding="utf-8"))
            self.assertEqual(
                parsed["plugins"]["enabled"],
                ["superpowers", "wiserkit", "a2a-platform"],
            )
            self.assertEqual(parsed["plugins"]["disabled"], ["legacy"])
            self.assertTrue(parsed["display"]["show_reasoning"])

            # Repeat run must be idempotent and byte-stable.
            before = seed_cfg.read_bytes()
            proc2 = subprocess.run(
                ["sh", "-c", cmd],
                capture_output=True,
                text=True,
                timeout=30,
                check=False,
            )
            self.assertEqual(proc2.returncode, 0, proc2.stderr)
            self.assertEqual(seed_cfg.read_bytes(), before)

    def test_entrypoint_calls_install_plugins_once(self):
        text = ENTRYPOINT.read_text(encoding="utf-8")
        # Normalize backslash line continuations and drop comment lines so we
        # catch duplicate single-line or multi-line invocations.
        code_lines = [
            line for line in text.splitlines() if not line.lstrip().startswith("#")
        ]
        joined = re.sub(r"\\\n\s*", " ", "\n".join(code_lines))
        calls = re.findall(r'bash\s+"?\$install_script"?\s+--source\b|install-plugins\.sh[^\n]*--source\b', joined)
        self.assertEqual(
            len(calls),
            1,
            f"expected exactly one install-plugins.sh --source call, got: {calls}",
        )
        self.assertIn("_sync_managed_plugins", text)

    def test_unified_staging_preserves_siblings_and_user_owned_plugins(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            seed_dir = root / "seed"
            app_plugins = root / "app_plugins"
            home = root / "hermes_home"
            tmp_dir = root / "tmp"
            for d in (seed_dir / "plugins", app_plugins, home / "plugins", tmp_dir):
                d.mkdir(parents=True)

            _make_plugin(seed_dir / "plugins", "superpowers")
            _make_plugin(seed_dir / "plugins", "wiserkit")
            (seed_dir / "config.yaml").write_text(
                "plugins:\n  enabled:\n    - superpowers\n    - wiserkit\n",
                encoding="utf-8",
            )
            _make_plugin(
                app_plugins,
                "a2a-platform",
                "name: a2a-platform\nversion: 1.0.0\n",
                {"adapter.py": "# overlay\n"},
            )
            # Non-plugin cache dir must be ignored.
            (app_plugins / "__pycache__").mkdir()
            (app_plugins / "__pycache__" / "junk.pyc").write_bytes(b"\x00")

            # Existing user-owned plugin without managed marker must survive.
            _make_plugin(
                home / "plugins",
                "user-custom",
                "name: user-custom\nmine: true\n",
            )
            # Pre-existing runtime config from an upgrade volume.
            runtime_cfg = home / "config.yaml"
            runtime_cfg.write_text(
                "display:\n"
                "  show_reasoning: false\n"
                "plugins:\n"
                "  enabled:\n"
                "    - user-custom\n"
                "  disabled:\n"
                "    - never-once\n",
                encoding="utf-8",
            )

            proc = _run_sync(seed_dir, app_plugins, home, tmp_dir)
            self.assertEqual(proc.returncode, 0, f"{proc.stdout}\n{proc.stderr}")

            dest = home / "plugins"
            for name in ("superpowers", "wiserkit", "a2a-platform"):
                self.assertTrue((dest / name / "plugin.yaml").is_file(), name)
                self.assertTrue((dest / name / MARKER).is_file(), name)
            self.assertFalse((dest / "__pycache__").exists())
            self.assertTrue((dest / "user-custom" / "plugin.yaml").is_file())
            self.assertFalse((dest / "user-custom" / MARKER).exists())
            self.assertIn(
                "mine: true",
                (dest / "user-custom" / "plugin.yaml").read_text(encoding="utf-8"),
            )

            # Even with an older seed config lacking a2a-platform, the overlay
            # plugin is appended to plugins.enabled while preserving user keys.
            parsed = yaml.safe_load(runtime_cfg.read_text(encoding="utf-8"))
            self.assertEqual(
                parsed["plugins"]["enabled"],
                ["user-custom", "superpowers", "wiserkit", "a2a-platform"],
            )
            self.assertEqual(parsed["plugins"]["disabled"], ["never-once"])
            self.assertFalse(parsed["display"]["show_reasoning"])

            # Temp staging dir and temp seed config must be cleaned up.
            self.assertEqual(list(tmp_dir.iterdir()), [])

            # Repeat run must leave runtime config.yaml byte-stable.
            before = runtime_cfg.read_bytes()
            proc2 = _run_sync(seed_dir, app_plugins, home, tmp_dir)
            self.assertEqual(proc2.returncode, 0, f"{proc2.stdout}\n{proc2.stderr}")
            self.assertEqual(runtime_cfg.read_bytes(), before)
            self.assertEqual(list(tmp_dir.iterdir()), [])

    def test_workspace_overlay_overrides_seed_and_refreshes_managed_dir(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            seed_dir = root / "seed"
            app_plugins = root / "app_plugins"
            home = root / "hermes_home"
            tmp_dir = root / "tmp"
            for d in (seed_dir / "plugins", app_plugins, home, tmp_dir):
                d.mkdir(parents=True)

            _make_plugin(seed_dir / "plugins", "superpowers")
            _make_plugin(
                seed_dir / "plugins",
                "a2a-platform",
                "name: a2a-platform\nsource: seed\n",
                {"stale.py": "# old seed file\n"},
            )
            (seed_dir / "config.yaml").write_text(
                "plugins:\n  enabled:\n    - superpowers\n    - a2a-platform\n",
                encoding="utf-8",
            )
            _make_plugin(
                app_plugins,
                "a2a-platform",
                "name: a2a-platform\nsource: workspace\n",
                {"adapter.py": "# workspace overlay\n"},
            )

            # First boot installs from unified source (workspace overrides seed).
            proc1 = _run_sync(seed_dir, app_plugins, home, tmp_dir)
            self.assertEqual(proc1.returncode, 0, f"{proc1.stdout}\n{proc1.stderr}")
            dest_a2a = home / "plugins" / "a2a-platform"
            self.assertIn(
                "source: workspace",
                (dest_a2a / "plugin.yaml").read_text(encoding="utf-8"),
            )
            self.assertFalse((dest_a2a / "stale.py").exists())
            self.assertTrue((home / "plugins" / "superpowers" / MARKER).is_file())

            # Simulate stale file left on volume and updated workspace overlay.
            (dest_a2a / "leftover.py").write_text("# stale\n", encoding="utf-8")
            (app_plugins / "a2a-platform" / "adapter.py").write_text(
                "# workspace v2\n", encoding="utf-8"
            )
            proc2 = _run_sync(seed_dir, app_plugins, home, tmp_dir)
            self.assertEqual(proc2.returncode, 0, f"{proc2.stdout}\n{proc2.stderr}")
            self.assertEqual(
                (dest_a2a / "adapter.py").read_text(encoding="utf-8"),
                "# workspace v2\n",
            )
            self.assertFalse((dest_a2a / "leftover.py").exists())
            self.assertTrue((dest_a2a / MARKER).is_file())
            self.assertTrue((home / "plugins" / "superpowers" / MARKER).is_file())
            self.assertEqual(list(tmp_dir.iterdir()), [])

    def test_sync_without_overlay_uses_seed_only(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            seed_dir = root / "seed"
            missing_overlay = root / "no_overlay"
            home = root / "hermes_home"
            tmp_dir = root / "tmp"
            for d in (seed_dir / "plugins", home, tmp_dir):
                d.mkdir(parents=True)

            _make_plugin(seed_dir / "plugins", "superpowers")
            _make_plugin(seed_dir / "plugins", "a2a-platform")
            (seed_dir / "config.yaml").write_text(
                "plugins:\n  enabled:\n    - superpowers\n    - a2a-platform\n",
                encoding="utf-8",
            )

            proc = _run_sync(seed_dir, missing_overlay, home, tmp_dir)
            self.assertEqual(proc.returncode, 0, f"{proc.stdout}\n{proc.stderr}")
            self.assertTrue((home / "plugins" / "superpowers" / MARKER).is_file())
            self.assertTrue((home / "plugins" / "a2a-platform" / MARKER).is_file())
            parsed = yaml.safe_load(
                (home / "config.yaml").read_text(encoding="utf-8")
            )
            self.assertEqual(
                parsed["plugins"]["enabled"], ["superpowers", "a2a-platform"]
            )
            self.assertEqual(list(tmp_dir.iterdir()), [])
