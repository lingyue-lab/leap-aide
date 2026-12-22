"""Tests for A2A bootstrap helpers (ensure-a2a-config.sh & merge_a2a_config.py)."""

import os
import pathlib
import re
import subprocess
import sys
import tempfile
import unittest

import yaml

ROOT = pathlib.Path(__file__).resolve().parent.parent.parent
ENSURE_SCRIPT = ROOT / "backend" / "scripts" / "ensure-a2a-config.sh"
MERGE_SCRIPT = ROOT / "backend" / "scripts" / "merge_a2a_config.py"


def _run_ensure(home: pathlib.Path, extra_env=None):
    env = {"PATH": os.environ["PATH"], "HERMES_HOME": str(home)}
    env.update(extra_env or {})
    code = (
        f'source "{ENSURE_SCRIPT}" && ensure_a2a_config && '
        'printf "EN=%s\\nAUTO=%s\\nPORT=%s\\nHOST=%s\\nTOK=%s\\nPEER=%s\\nNAME=%s\\n" '
        '"${AGENT_BUS_A2A_ENABLED:-}" '
        '"${AGENT_BUS_A2A_AUTO_REGISTER:-}" '
        '"${A2A_PORT:-}" '
        '"${A2A_HOST:-}" '
        '"${A2A_BEARER_TOKEN:-}" '
        '"${A2A_PEER_TOKENS:-}" '
        '"${AGENT_BUS_A2A_AGENT_NAME:-}"'
    )
    return subprocess.run(
        ["bash", "-c", code],
        capture_output=True,
        text=True,
        env=env,
        timeout=30,
    )


def _parse_kv(stdout: str) -> dict:
    out = {}
    for line in stdout.splitlines():
        if "=" in line:
            k, v = line.split("=", 1)
            out[k] = v
    return out


class TestEnsureA2AConfig(unittest.TestCase):
    def test_disabled_when_bus_unconfigured(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = pathlib.Path(tmp) / "home"
            res = _run_ensure(home)
            self.assertEqual(res.returncode, 0, res.stderr)
            kv = _parse_kv(res.stdout)
            self.assertEqual(kv["EN"], "false")
            self.assertFalse((home / ".a2a_token").exists())
            self.assertFalse((home / ".a2a_agent_id").exists())

    def test_enabled_generates_token_and_agent_id_with_0600(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = pathlib.Path(tmp) / "home"
            res = _run_ensure(
                home,
                {
                    "AGENT_BUS_BASE_URL": "http://bus.example:8790",
                    "AGENT_BUS_TOKEN": "tok-123",
                },
            )
            self.assertEqual(res.returncode, 0, res.stderr)
            kv = _parse_kv(res.stdout)
            self.assertEqual(kv["EN"], "true")
            self.assertEqual(kv["AUTO"], "true")
            self.assertEqual(kv["PORT"], "9900")
            self.assertEqual(kv["HOST"], "0.0.0.0")
            self.assertRegex(kv["TOK"], r"^[0-9a-f]{64}$")
            # Auto-generated fallback id stays in the file (must NOT override
            # A2A_AGENT_NAME from edge's Agent Card via AGENT_BUS_A2A_AGENT_NAME).
            self.assertEqual(kv["NAME"], "")

            tok_file = home / ".a2a_token"
            id_file = home / ".a2a_agent_id"
            self.assertEqual(tok_file.read_text(encoding="utf-8").strip(), kv["TOK"])
            self.assertEqual(oct(tok_file.stat().st_mode & 0o777), "0o600")
            self.assertRegex(
                id_file.read_text(encoding="utf-8").strip(),
                r"^leap-aide-[0-9a-f]{8}$",
            )
            self.assertEqual(oct(id_file.stat().st_mode & 0o777), "0o600")

            cfg = yaml.safe_load((home / "config.yaml").read_text(encoding="utf-8"))
            self.assertEqual(cfg["gateway"]["platforms"]["a2a"]["enabled"], True)
            self.assertEqual(cfg["gateway"]["platforms"]["a2a"]["extra"]["port"], 9900)

    def test_second_run_reuses_token_and_agent_id(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = pathlib.Path(tmp) / "home"
            env = {
                "AGENT_BUS_BASE_URL": "http://bus.example:8790",
                "AGENT_BUS_TOKEN": "tok-123",
            }
            first = _parse_kv(_run_ensure(home, env).stdout)
            second = _parse_kv(_run_ensure(home, env).stdout)
            self.assertEqual(first["TOK"], second["TOK"])
            self.assertEqual(first["NAME"], "")
            self.assertEqual(second["NAME"], "")
            self.assertRegex(
                (home / ".a2a_agent_id").read_text(encoding="utf-8").strip(),
                r"^leap-aide-[0-9a-f]{8}$",
            )

    def test_explicit_token_and_name_win_without_creating_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = pathlib.Path(tmp) / "home"
            res = _run_ensure(
                home,
                {
                    "AGENT_BUS_BASE_URL": "http://bus.example:8790",
                    "AGENT_BUS_TOKEN": "tok-123",
                    "A2A_BEARER_TOKEN": "explicit-secret",
                    "AGENT_BUS_A2A_AGENT_NAME": "leap-prod.01",
                    "A2A_PORT": "9911",
                    "AGENT_BUS_A2A_AUTO_REGISTER": "false",
                },
            )
            self.assertEqual(res.returncode, 0, res.stderr)
            kv = _parse_kv(res.stdout)
            self.assertEqual(kv["TOK"], "explicit-secret")
            self.assertEqual(kv["NAME"], "leap-prod.01")
            self.assertEqual(kv["PORT"], "9911")
            self.assertEqual(kv["AUTO"], "false")
            self.assertFalse((home / ".a2a_token").exists())
            self.assertFalse((home / ".a2a_agent_id").exists())

            cfg = yaml.safe_load((home / "config.yaml").read_text(encoding="utf-8"))
            self.assertEqual(cfg["gateway"]["platforms"]["a2a"]["extra"]["port"], 9911)

    def test_edge_enables_with_public_url_without_gateaura_vars(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = pathlib.Path(tmp) / "home"
            res = _run_ensure(
                home,
                {
                    "A2A_PUBLIC_URL": "http://192.168.1.202:8791",
                },
            )
            self.assertEqual(res.returncode, 0, res.stderr)
            kv = _parse_kv(res.stdout)
            self.assertEqual(kv["EN"], "true")
            self.assertEqual(kv["HOST"], "0.0.0.0")
            self.assertRegex(kv["TOK"], r"^[0-9a-f]{64}$")

    def test_edge_enables_when_shared_token_file_already_exists(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = pathlib.Path(tmp) / "home"
            home.mkdir()
            existing = "a" * 64
            tok_file = home / ".a2a_token"
            tok_file.write_text(existing, encoding="utf-8")
            os.chmod(tok_file, 0o600)
            res = _run_ensure(home)
            self.assertEqual(res.returncode, 0, res.stderr)
            kv = _parse_kv(res.stdout)
            self.assertEqual(kv["EN"], "true")
            self.assertEqual(kv["HOST"], "0.0.0.0")
            self.assertEqual(kv["TOK"], existing)

    def test_explicit_peer_tokens_skips_auto_token_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = pathlib.Path(tmp) / "home"
            res = _run_ensure(
                home,
                {
                    "AGENT_BUS_BASE_URL": "http://bus.example:8790",
                    "AGENT_BUS_TOKEN": "tok-123",
                    "A2A_PEER_TOKENS": "agentbus:peer-secret-1",
                },
            )
            self.assertEqual(res.returncode, 0, res.stderr)
            kv = _parse_kv(res.stdout)
            self.assertEqual(kv["TOK"], "")
            self.assertEqual(kv["PEER"], "agentbus:peer-secret-1")
            self.assertFalse((home / ".a2a_token").exists())

    def test_invalid_explicit_agent_name_fails_loudly(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = pathlib.Path(tmp) / "home"
            res = _run_ensure(
                home,
                {
                    "AGENT_BUS_BASE_URL": "http://bus.example:8790",
                    "AGENT_BUS_TOKEN": "tok-123",
                    "AGENT_BUS_A2A_AGENT_NAME": "Bad_Name!",
                },
            )
            self.assertNotEqual(res.returncode, 0)
            self.assertIn("AGENT_BUS_A2A_AGENT_NAME", res.stderr)

    def test_explicit_disable_sets_existing_config_false_and_preserves_custom_keys(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = pathlib.Path(tmp) / "home"
            home.mkdir()
            cfg_path = home / "config.yaml"
            cfg_path.write_text(
                yaml.safe_dump(
                    {
                        "gateway": {
                            "platforms": {
                                "a2a": {
                                    "enabled": True,
                                    "extra": {"port": 9900, "custom": "keep"},
                                    "allow_from": ["peer-a"],
                                }
                            }
                        },
                        "a2a_agents": {"researcher": {"url": "http://r:9999"}},
                    },
                    sort_keys=False,
                ),
                encoding="utf-8",
            )
            res = _run_ensure(
                home,
                {
                    "AGENT_BUS_BASE_URL": "http://bus.example:8790",
                    "AGENT_BUS_TOKEN": "tok-123",
                    "AGENT_BUS_A2A_ENABLED": "false",
                },
            )
            self.assertEqual(res.returncode, 0, res.stderr)
            updated = yaml.safe_load(cfg_path.read_text(encoding="utf-8"))
            a2a = updated["gateway"]["platforms"]["a2a"]
            self.assertEqual(a2a["enabled"], False)
            self.assertEqual(a2a["extra"]["port"], 9900)
            self.assertEqual(a2a["extra"]["custom"], "keep")
            self.assertEqual(a2a["allow_from"], ["peer-a"])
            self.assertEqual(
                updated["a2a_agents"], {"researcher": {"url": "http://r:9999"}}
            )


class TestMergeA2AConfig(unittest.TestCase):
    def test_merge_is_byte_stable_when_unchanged(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = pathlib.Path(tmp) / "config.yaml"
            original = (
                "gateway:\n"
                "  platforms:\n"
                "    a2a:\n"
                "      enabled: true\n"
                "      extra:\n"
                "        port: 9900\n"
            )
            cfg.write_text(original, encoding="utf-8")
            mtime_before = cfg.stat().st_mtime_ns
            res = subprocess.run(
                [sys.executable, str(MERGE_SCRIPT), str(cfg), "true", "9900"],
                capture_output=True,
                text=True,
                timeout=15,
            )
            self.assertEqual(res.returncode, 0, res.stderr)
            self.assertEqual(cfg.read_text(encoding="utf-8"), original)
            self.assertEqual(cfg.stat().st_mtime_ns, mtime_before)

    def test_disabled_leaves_missing_section_absent(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = pathlib.Path(tmp) / "config.yaml"
            res = subprocess.run(
                [sys.executable, str(MERGE_SCRIPT), str(cfg), "false", "9900"],
                capture_output=True,
                text=True,
                timeout=15,
            )
            self.assertEqual(res.returncode, 0, res.stderr)
            self.assertFalse(cfg.exists())


if __name__ == "__main__":
    unittest.main()
