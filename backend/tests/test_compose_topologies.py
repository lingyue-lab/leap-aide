"""Topology consistency tests for the dual compose files (issue #159)."""
import pathlib
import re

import pytest
import yaml

ROOT = pathlib.Path(__file__).resolve().parent.parent.parent


def _load(name: str) -> dict:
    return yaml.safe_load((ROOT / name).read_text(encoding="utf-8"))


def _env_keys(service: dict) -> set:
    env = service.get("environment") or []
    keys = set()
    for item in env:
        if isinstance(item, str):
            keys.add(item.split("=", 1)[0])
        elif isinstance(item, dict):
            keys.update(item.keys())
    return keys


def _env_map(service: dict) -> dict:
    out = {}
    for item in service.get("environment") or []:
        if isinstance(item, str) and "=" in item:
            k, v = item.split("=", 1)
            out[k] = v
    return out


def test_both_topologies_define_leap_aide_service():
    mono = _load("docker-compose.mono.yml")
    side = _load("docker-compose.yml")
    assert "leap-aide" in mono["services"]
    assert "leap-aide" in side["services"]


def test_sidecar_leap_aide_env_superset_of_mono():
    mono = _load("docker-compose.mono.yml")["services"]["leap-aide"]
    side = _load("docker-compose.yml")["services"]["leap-aide"]
    # A2A_PUBLIC_URL, A2A_AGENT_NAME, A2A_AGENT_DESCRIPTION,
    # A2A_MAX_PINGPONG_TURNS, and A2A_REPLY_TIMEOUT belong solely to the
    # gateway container (`edge` in sidecar topology); sidecar leap-aide
    # discovers the agent card from edge and never handles inbound A2A turns.
    gateway_only = {
        "A2A_PUBLIC_URL",
        "A2A_AGENT_NAME",
        "A2A_AGENT_DESCRIPTION",
        "A2A_MAX_PINGPONG_TURNS",
        "A2A_REPLY_TIMEOUT",
    }
    missing = _env_keys(mono) - _env_keys(side) - gateway_only
    assert not missing, f"sidecar leap-aide env missing mono keys: {sorted(missing)}"
    # Value pin (R2): a flip to edge would ship a second cron executor
    # (spec §2 anti-goal) while keeping key-presence green.
    assert _env_map(side)["LEAP_AIDE_ROLE"] == "webui"


def test_no_compose_file_sets_leap_aide_role_edge():
    # Text-level guard (R2): LEAP_AIDE_ROLE=edge belongs to the Dockerfile
    # edge stage (Task 6), never to compose — a compose-level edge role on
    # the leap-aide service would be a second cron ticker/executor.
    for name in ("docker-compose.yml", "docker-compose.mono.yml"):
        text = (ROOT / name).read_text(encoding="utf-8")
        assert "LEAP_AIDE_ROLE=edge" not in text, f"{name} must not set LEAP_AIDE_ROLE=edge"


def test_api_server_env_is_injected_in_both_topologies():
    mono = _env_map(_load("docker-compose.mono.yml")["services"]["leap-aide"])
    side = _env_map(_load("docker-compose.yml")["services"]["leap-aide"])
    for env in (mono, side):
        assert env["API_SERVER_PORT"] == "${LEAP_AIDE_GATEWAY_PORT:-8642}"
        assert env["API_SERVER_KEY"] == "${LEAP_AIDE_GATEWAY_KEY:-}"
    # Same-value rule: each topology points the proxy at its gateway location.
    assert mono["API_SERVER_HOST"] == "127.0.0.1"
    assert side["API_SERVER_HOST"] == "edge"


def _port_specs(service: dict) -> list[str]:
    return [str(p) for p in (service.get("ports") or [])]


def test_sidecar_defines_edge_service_sharing_home_mount():
    side = _load("docker-compose.yml")
    edge = side["services"]["edge"]
    assert "leap-aide-home:/home/leap-aide" in edge["volumes"]
    # The edge container reaches the same home as the WebUI: one named
    # volume declared at the top of the file, not a host path.
    assert "leap-aide-home" in (side.get("volumes") or {})
    edge_ports = _port_specs(edge)
    assert "${A2A_PORT:-9900}:${A2A_PORT:-9900}" in edge_ports
    assert all("8642" not in p for p in edge_ports), "api_server 8642 must not be published"
    assert edge["restart"] == "unless-stopped"


def test_mono_publishes_a2a_port_without_8642():
    mono = _load("docker-compose.mono.yml")["services"]["leap-aide"]
    ports = _port_specs(mono)
    assert "${A2A_PORT:-9900}:${A2A_PORT:-9900}" in ports
    assert all("8642" not in p for p in ports), "api_server 8642 must not be published"


def test_a2a_env_contract_is_present_in_both_topologies():
    mono_svc = _load("docker-compose.mono.yml")["services"]["leap-aide"]
    side_web_svc = _load("docker-compose.yml")["services"]["leap-aide"]
    side_edge_svc = _load("docker-compose.yml")["services"]["edge"]
    mono_env = _env_keys(mono_svc)
    side_web_env = _env_keys(side_web_svc)
    side_edge_env = _env_keys(side_edge_svc)
    side_webui_required = {
        "AGENT_BUS_A2A_ENABLED",
        "AGENT_BUS_A2A_AUTO_REGISTER",
        "AGENT_BUS_A2A_AGENT_NAME",
        "A2A_PORT",
        "A2A_BEARER_TOKEN",
        "A2A_TOKEN",
        "A2A_PEER_TOKENS",
    }
    gateway_a2a_passthrough = {
        "A2A_MAX_PINGPONG_TURNS": "${A2A_MAX_PINGPONG_TURNS:-}",
        "A2A_REPLY_TIMEOUT": "${A2A_REPLY_TIMEOUT:-}",
    }
    mono_required = (
        side_webui_required
        | {"A2A_PUBLIC_URL", "A2A_AGENT_NAME", "A2A_AGENT_DESCRIPTION"}
        | set(gateway_a2a_passthrough)
    )
    edge_required = {
        "AGENT_BUS_A2A_ENABLED",
        "A2A_PORT",
        "A2A_PUBLIC_URL",
        "A2A_AGENT_NAME",
        "A2A_AGENT_DESCRIPTION",
        "A2A_BEARER_TOKEN",
        "A2A_TOKEN",
        "A2A_PEER_TOKENS",
    } | set(gateway_a2a_passthrough)
    assert mono_required <= mono_env
    assert side_webui_required <= side_web_env
    assert "A2A_PUBLIC_URL" not in side_web_env
    assert "A2A_MAX_PINGPONG_TURNS" not in side_web_env
    assert "A2A_REPLY_TIMEOUT" not in side_web_env
    assert edge_required <= side_edge_env
    assert "AGENT_BUS_BASE_URL" not in side_edge_env
    assert "AGENT_BUS_TOKEN" not in side_edge_env
    mono_map = _env_map(mono_svc)
    edge_map = _env_map(side_edge_svc)
    for key, expected in gateway_a2a_passthrough.items():
        assert mono_map[key] == expected, f"mono {key} must be {expected}"
        assert edge_map[key] == expected, f"edge {key} must be {expected}"


def test_global_desktop_env_defaults_to_enabled_in_both_topologies():
    mono_map = _env_map(_load("docker-compose.mono.yml")["services"]["leap-aide"])
    side_map = _env_map(_load("docker-compose.yml")["services"]["leap-aide"])
    assert mono_map.get("HERMES_GLOBAL_DESKTOP") == "${HERMES_GLOBAL_DESKTOP:-1}"
    assert side_map.get("HERMES_GLOBAL_DESKTOP") == "${HERMES_GLOBAL_DESKTOP:-1}"


def test_every_service_mounts_the_shared_named_volume():
    # Anti-drift guard (spec amendment, Plan B): the shared home is the ONE
    # named volume `leap-aide-home` declared at the top of each compose file
    # with a null value (a string there is invalid compose syntax), and every
    # service of every topology mounts exactly that volume at /home/leap-aide.
    # A service drifting back to a host bind — or to a second volume — would
    # silently split the containers' state while all other tests stay green.
    for name in ("docker-compose.yml", "docker-compose.mono.yml"):
        doc = _load(name)
        volumes = doc.get("volumes") or {}
        assert "leap-aide-home" in volumes, f"{name} must declare the volume"
        assert volumes["leap-aide-home"] is None, (
            f"{name}: leap-aide-home must be a null volume (no host path)")
        for svc_name, svc in doc["services"].items():
            mounts = svc.get("volumes") or []
            home_mounts = [v for v in mounts if v.endswith(":/home/leap-aide")]
            assert home_mounts == ["leap-aide-home:/home/leap-aide"], (
                f"{name}:{svc_name} must mount leap-aide-home:/home/leap-aide "
                f"exactly once, got {mounts}")


def test_sidecar_edge_binds_all_interfaces_without_publishing():
    edge = _env_map(_load("docker-compose.yml")["services"]["edge"])
    assert edge["API_SERVER_HOST"] == "0.0.0.0"
    assert edge["HERMES_HOME"] == "/home/leap-aide/.hermes"
    assert edge["WANTED_UID"] == "${WANTED_UID:-1000}"


def test_dockerfile_edge_stage_is_from_runtime():
    # Green since Task 6 landed the edge stage (issue #159).
    text = (ROOT / "Dockerfile").read_text(encoding="utf-8")
    assert re.search(r"^FROM runtime AS edge$", text, re.M)


def test_edge_role_dispatch_is_pinned():
    # Edge-role pin (final review): these three artifacts are what make
    # the edge image an edge image. Deleting any of them silently demotes
    # it to mono behavior (a second WebUI server on shared state, role
    # dispatch dead) with zero other unit tests failing — only a live
    # boot would catch it. Text-level assertions, real file contents.
    dockerfile = (ROOT / "Dockerfile").read_text(encoding="utf-8")
    assert "ENV LEAP_AIDE_ROLE=edge" in dockerfile
    shared = (ROOT / "backend" / "scripts" / "docker-entrypoint.sh").read_text(
        encoding="utf-8"
    )
    assert 'if [[ "${LEAP_AIDE_ROLE:-mono}" == "edge" ]]; then' in shared
    edge_entry = ROOT / "scripts" / "edge" / "docker-entrypoint.sh"
    assert edge_entry.is_file()
    assert "exec hermes gateway" in edge_entry.read_text(encoding="utf-8")
