#!/usr/bin/env python3
"""Idempotently merge managed A2A inbound keys into $HERMES_HOME/config.yaml.

Only two keys are managed by LeapAide (ADR-004):
  - gateway.platforms.a2a.enabled
  - gateway.platforms.a2a.extra.port (written only when enabled=true)

Every other user key under gateway.platforms.a2a and top-level a2a_agents is
preserved verbatim. The file is rewritten only when a managed value changes
(byte-stable otherwise).

Usage:
    python3 merge_a2a_config.py <config.yaml> <true|false> <port>

Exits 0 on success, 1 on failure, 2 on usage error.
"""

import sys

try:
    import yaml
except ImportError:  # pragma: no cover - pyyaml is baked into the image
    print("[merge-a2a-config] pyyaml not available", file=sys.stderr)
    sys.exit(1)


def _load(path):
    try:
        with open(path, "r", encoding="utf-8") as handle:
            data = yaml.safe_load(handle)
    except FileNotFoundError:
        return None
    if data is None:
        return {}
    if not isinstance(data, dict):
        raise ValueError(f"{path}: top level must be a mapping")
    return data


def _parse_bool(raw):
    val = str(raw).strip().lower()
    if val in ("1", "true", "yes", "on"):
        return True
    if val in ("0", "false", "no", "off"):
        return False
    raise ValueError(f"invalid boolean: {raw!r}")


def main(argv):
    if len(argv) != 4:
        print(
            "Usage: merge_a2a_config.py <config.yaml> <true|false> <port>",
            file=sys.stderr,
        )
        return 2

    cfg_path = argv[1]
    try:
        enabled = _parse_bool(argv[2])
        port = int(argv[3])
        if port < 1 or port > 65535:
            raise ValueError(f"port out of range: {port}")

        data = _load(cfg_path)
        if data is None:
            if not enabled:
                print("[merge-a2a-config] disabled and config absent — skipping")
                return 0
            data = {}

        if not enabled:
            gateway = data.get("gateway")
            platforms = gateway.get("platforms") if isinstance(gateway, dict) else None
            a2a = platforms.get("a2a") if isinstance(platforms, dict) else None
            if not isinstance(a2a, dict):
                print("[merge-a2a-config] disabled and gateway.platforms.a2a absent — skipping")
                return 0
            if a2a.get("enabled") is False:
                print("[merge-a2a-config] already disabled")
                return 0
            a2a["enabled"] = False
            changed = True
        else:
            changed = False
            gateway = data.get("gateway")
            if not isinstance(gateway, dict):
                gateway = {}
                data["gateway"] = gateway
                changed = True
            platforms = gateway.get("platforms")
            if not isinstance(platforms, dict):
                platforms = {}
                gateway["platforms"] = platforms
                changed = True
            a2a = platforms.get("a2a")
            if not isinstance(a2a, dict):
                a2a = {}
                platforms["a2a"] = a2a
                changed = True
            if a2a.get("enabled") is not True:
                a2a["enabled"] = True
                changed = True
            extra = a2a.get("extra")
            if not isinstance(extra, dict):
                extra = {}
                a2a["extra"] = extra
                changed = True
            if extra.get("port") != port:
                extra["port"] = port
                changed = True

        if changed:
            with open(cfg_path, "w", encoding="utf-8") as handle:
                yaml.safe_dump(
                    data,
                    handle,
                    default_flow_style=False,
                    sort_keys=False,
                    allow_unicode=True,
                )
            print(f"[merge-a2a-config] updated gateway.platforms.a2a (enabled={enabled}, port={port})")
        else:
            print("[merge-a2a-config] gateway.platforms.a2a already up to date")
    except Exception as exc:  # noqa: BLE001
        print(f"[merge-a2a-config] failed: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
