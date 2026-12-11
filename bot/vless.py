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


def share_link(client: dict, cfg: dict) -> str:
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
    name = urllib.parse.quote(client.get("name") or "vless")
    return f"vless://{client['id']}@{host}:{port}?{query}#{name}"


class NameTaken(Exception):
    """A VLESS client with this name already exists, ignoring case."""

    def __init__(self, name: str):
        self.name = name
        super().__init__(name)


def _write_json(path: Path, data: dict) -> None:
    path.parent.mkdir(mode=0o755, exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(json.dumps(data, ensure_ascii=False, indent=2) + "\n")
        f.flush()
        os.fsync(f.fileno())
    os.chmod(path, 0o600)


def name_taken(clients: dict, name: str) -> bool:
    """Xray compares client names case-insensitively, so iPhone and iphone collide."""
    key = name.strip().casefold()
    if not key:
        return False
    return any(str(c.get("name") or "").strip().casefold() == key for c in clients.values())


def add_client(path: Path, name: str) -> dict:
    """Append one VLESS client. Re-reads the file under an exclusive flock.

    Refuses a name that already exists, ignoring case, before anything is written.
    """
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
            if name_taken(clients, name):
                raise NameTaken(name)
            now = (
                datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"
            )
            client = {
                "id": str(uuid.uuid4()),
                "name": name,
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
