#!/usr/bin/env python3
"""Render xray/config.json from .env. The file contains the REALITY private key."""

from __future__ import annotations

import json
import os
from pathlib import Path

ROOT = Path(os.environ.get("UNLOCK_ROOT") or Path(__file__).resolve().parents[1])
ENV_PATH = ROOT / ".env"
CLIENTS_PATH = ROOT / "xray" / "clients.json"
OUT_PATH = ROOT / "xray" / "config.json"

REQUIRED = ("VLESS_UUID", "VLESS_PRIVATE_KEY", "VLESS_SHORT_ID")


def load_env(path: Path) -> dict[str, str]:
    data: dict[str, str] = {}
    if not path.is_file():
        return data
    for raw in path.read_text().splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        data[key] = value
    return data


def setting(env: dict[str, str], name: str, default: str = "") -> str:
    return os.environ.get(name) or env.get(name) or default


def unique_email(name: str, uid: str, used: set[str]) -> str:
    """Xray treats this field as a user id and compares it case-insensitively."""
    base = (name or uid).strip() or uid
    candidate = base
    n = 2
    while candidate.casefold() in used:
        candidate = f"{base}-{n}"
        n += 1
    used.add(candidate.casefold())
    return candidate


def load_users(bootstrap_id: str) -> list[dict]:
    """Enabled clients from xray/clients.json, plus the bootstrap UUID if missing."""
    users: list[dict] = []
    seen: set[str] = set()
    emails: set[str] = set()
    if CLIENTS_PATH.is_file():
        doc = json.loads(CLIENTS_PATH.read_text(encoding="utf-8"))
        for client in (doc.get("clients") or {}).values():
            if not client.get("enabled", True):
                continue
            uid = str(client.get("id") or "")
            if not uid or uid in seen:
                continue
            seen.add(uid)
            users.append(
                {
                    "id": uid,
                    "flow": client.get("flow") or "xtls-rprx-vision",
                    "email": unique_email(str(client.get("name") or ""), uid, emails),
                }
            )
    if bootstrap_id and bootstrap_id not in seen:
        users.append(
            {
                "id": bootstrap_id,
                "flow": "xtls-rprx-vision",
                "email": unique_email("iphone", bootstrap_id, emails),
            }
        )
    if not users:
        raise SystemExit("no VLESS clients in xray/clients.json")
    return users


def main() -> None:
    env = load_env(ENV_PATH)
    values = {name: setting(env, name) for name in REQUIRED}
    missing = [name for name, value in values.items() if not value]
    if missing:
        raise SystemExit(f"missing {', '.join(missing)} in .env")

    port = int(setting(env, "VLESS_PORT", "443"))
    dest = setting(env, "VLESS_DEST", "www.microsoft.com:443")
    sni = setting(env, "VLESS_SNI", "www.microsoft.com")
    short_id = values["VLESS_SHORT_ID"]
    if len(short_id) > 16 or len(short_id) % 2 or any(c not in "0123456789abcdef" for c in short_id.lower()):
        raise SystemExit("VLESS_SHORT_ID must be 2-16 hex chars, even length")

    # API listen stays on loopback inside the container. The bot calls
    # `xray api adu` via docker exec so new users apply without a restart.
    api_addr = setting(env, "VLESS_API_ADDR", "127.0.0.1:10085")
    config = {
        "log": {"loglevel": "warning"},
        "api": {
            "tag": "api",
            "listen": api_addr,
            "services": ["HandlerService"],
        },
        "inbounds": [
            {
                "tag": "vless-reality",
                "listen": "0.0.0.0",
                "port": port,
                "protocol": "vless",
                "settings": {
                    "users": load_users(values["VLESS_UUID"]),
                    "decryption": "none",
                },
                "streamSettings": {
                    "method": "raw",
                    "security": "reality",
                    "realitySettings": {
                        "show": False,
                        "target": dest,
                        "xver": 0,
                        "serverNames": [sni],
                        "privateKey": values["VLESS_PRIVATE_KEY"],
                        "shortIds": [short_id.lower()],
                    },
                },
                "sniffing": {
                    "enabled": True,
                    "destOverride": ["http", "tls", "quic"],
                },
            }
        ],
        "outbounds": [{"protocol": "freedom", "tag": "direct"}],
    }

    OUT_PATH.parent.mkdir(mode=0o755, exist_ok=True)
    # Directory must stay world-traversable: the container user (65532) needs to
    # reach config.json and temporary adu payloads under the shared mount.
    try:
        OUT_PATH.parent.chmod(0o755)
    except OSError:
        pass
    OUT_PATH.write_text(json.dumps(config, indent=2) + "\n")
    # The official image runs as uid 65532 and cannot read a root-owned 0600 file.
    os.chown(OUT_PATH, 65532, 65532)
    OUT_PATH.chmod(0o400)
    print(f"wrote {OUT_PATH}")


if __name__ == "__main__":
    main()
