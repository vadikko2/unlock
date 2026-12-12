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
