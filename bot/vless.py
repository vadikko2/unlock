"""VLESS clients in xray/clients.json, and the share link for V2Box.

The REALITY private key stays in .env. This file only stores client UUIDs.
After a write, render-xray-config.py rebuilds xray/config.json.
"""
from __future__ import annotations

import fcntl
import json
import os
import subprocess
import sys
import urllib.parse
import uuid
from datetime import datetime, timezone
from pathlib import Path


def share_link(client: dict, cfg: dict, *, label: str = "") -> str:
    host = cfg["values"]["WG_HOST"]
    port = str(cfg.get("VLESS_PORT") or "443")
    pbk = (cfg.get("VLESS_PUBLIC_KEY") or "").strip()
    sid = (cfg.get("VLESS_SHORT_ID") or "").strip()
    sni = (cfg.get("VLESS_SNI") or "www.microsoft.com").strip()
    if not pbk or not sid:
        raise RuntimeError("не заданы VLESS_PUBLIC_KEY / VLESS_SHORT_ID")
    query = urllib.parse.urlencode(
        {
            "encryption": "none",
            "flow": client.get("flow") or "xtls-rprx-vision",
            "security": "reality",
            "sni": sni,
            "fp": "chrome",
            "pbk": pbk,
            "sid": sid,
            "type": "tcp",
        },
        quote_via=urllib.parse.quote,
    )
    shown = (label or client.get("name") or "vless").strip() or "vless"
    name = urllib.parse.quote(shown)
    return f"vless://{client['id']}@{host}:{port}?{query}#{name}"


def compact_link(link: str) -> str:
    """Visible form without the query: vless://uuid@host:port."""
    base = link.split("#", 1)[0].split("?", 1)[0]
    return base or link


def copy_payload(link: str, limit: int = 256) -> str:
    """Link that fits Telegram's copy button.

    The profile name after # is dropped when the full link is too long.
    Clients still import it; the name stays on the QR and in the chat.
    """
    if len(link) <= limit:
        return link
    base = link.split("#", 1)[0]
    return base if len(base) <= limit else ""


def client_config(client: dict, cfg: dict, *, profile: str, label: str = "") -> str:
    """Xray/v2rayNG client JSON. daily = RU/private direct; full = all via proxy."""
    host = cfg["values"]["WG_HOST"]
    port = int(cfg.get("VLESS_PORT") or 443)
    pbk = (cfg.get("VLESS_PUBLIC_KEY") or "").strip()
    sid = (cfg.get("VLESS_SHORT_ID") or "").strip()
    sni = (cfg.get("VLESS_SNI") or "www.microsoft.com").strip()
    if not pbk or not sid:
        raise RuntimeError("не заданы VLESS_PUBLIC_KEY / VLESS_SHORT_ID")
    shown = (label or client.get("name") or "vless").strip() or "vless"
    flow = client.get("flow") or "xtls-rprx-vision"
    if profile == "daily":
        rules = [
            {"type": "field", "ip": ["geoip:private"], "outboundTag": "direct"},
            {"type": "field", "domain": ["geosite:private"], "outboundTag": "direct"},
            {"type": "field", "ip": ["geoip:ru"], "outboundTag": "direct"},
            {
                "type": "field",
                "domain": ["geosite:category-ru", "regexp:.*\\.ru$", "regexp:.*\\.рф$"],
                "outboundTag": "direct",
            },
            {"type": "field", "port": "0-65535", "outboundTag": "proxy"},
        ]
    else:
        rules = [{"type": "field", "port": "0-65535", "outboundTag": "proxy"}]
    doc = {
        "remarks": shown,
        "log": {"loglevel": "warning"},
        "dns": {
            "servers": [
                "1.1.1.1",
                "8.8.8.8",
                {"address": "77.88.8.8", "domains": ["geosite:category-ru", "regexp:.*\\.ru$"]},
            ]
        },
        "inbounds": [
            {
                "tag": "socks",
                "port": 10808,
                "listen": "127.0.0.1",
                "protocol": "socks",
                "settings": {"udp": True},
            }
        ],
        "outbounds": [
            {
                "tag": "proxy",
                "protocol": "vless",
                "settings": {
                    "vnext": [
                        {
                            "address": host,
                            "port": port,
                            "users": [
                                {
                                    "id": client["id"],
                                    "encryption": "none",
                                    "flow": flow,
                                }
                            ],
                        }
                    ]
                },
                "streamSettings": {
                    "network": "tcp",
                    "security": "reality",
                    "realitySettings": {
                        "fingerprint": "chrome",
                        "serverName": sni,
                        "publicKey": pbk,
                        "shortId": sid,
                        "spiderX": "",
                    },
                },
            },
            {"tag": "direct", "protocol": "freedom"},
            {"tag": "block", "protocol": "blackhole"},
        ],
        "routing": {
            "domainStrategy": "IPIfNonMatch",
            "rules": rules,
        },
    }
    return json.dumps(doc, ensure_ascii=False, indent=2) + "\n"


def _write_json(path: Path, data: dict) -> None:
    path.parent.mkdir(mode=0o755, exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(json.dumps(data, ensure_ascii=False, indent=2) + "\n")
        f.flush()
        os.fsync(f.fileno())
    os.chmod(path, 0o600)


def unique_name(label: str, seed: str) -> str:
    """Human label plus a UUID seed so Xray emails never collide case-insensitively."""
    base = label.strip() or "vless"
    return f"{base}-{seed}"


def add_client(path: Path, name: str) -> dict:
    """Append one VLESS client. Re-reads the file under an exclusive flock."""
    name = name.strip()
    if not name:
        raise ValueError("пустое имя")
    lock_path = path.with_name(path.name + ".lock")
    lock_path.parent.mkdir(mode=0o755, exist_ok=True)
    with open(lock_path, "a") as lock:
        fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
        try:
            if path.is_file():
                data = json.loads(path.read_text(encoding="utf-8"))
            else:
                data = {"clients": {}}
            clients = data.setdefault("clients", {})
            now = (
                datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"
            )
            client_id = str(uuid.uuid4())
            client = {
                "id": client_id,
                "name": unique_name(name, client_id),
                "flow": "xtls-rprx-vision",
                "createdAt": now,
                "enabled": True,
            }
            clients[client["id"]] = client
            _write_json(path, data)
            return client
        finally:
            fcntl.flock(lock.fileno(), fcntl.LOCK_UN)


def render(cfg: dict) -> None:
    root = Path(cfg.get("UNLOCK_ROOT") or "/opt/unlock")
    script = root / "scripts" / "render-xray-config.py"
    env = os.environ.copy()
    env["UNLOCK_ROOT"] = str(root)
    subprocess.run([sys.executable, str(script)], check=True, env=env)
