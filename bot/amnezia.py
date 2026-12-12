"""Server-side AmneziaWG client generation.

Preferred path: create the peer through the wg-easy panel HTTP API. The panel
updates its in-memory config, writes wg0.json and runs `wg syncconf` — no
container restart. Direct wg0.json edits are kept for scripts/offline use only.
"""
from __future__ import annotations

import fcntl
import json
import os
import re
import subprocess
import uuid
from datetime import datetime, timezone
from pathlib import Path

import httpx

import routing


def export_config(server: dict, client: dict, values: dict[str, str]) -> str:
    host = values["WG_HOST"]
    port = values.get("WG_PORT", "443")
    dns = values.get("WG_DEFAULT_DNS", "1.1.1.1")
    allowed = values.get("WG_ALLOWED_IPS", "0.0.0.0/0")
    mtu = values.get("WG_MTU", "1280")
    keepalive = values.get("WG_PERSISTENT_KEEPALIVE", "25")
    return "\n".join(
        [
            "[Interface]",
            f"PrivateKey = {client['privateKey']}",
            f"Address = {client['address']}/32",
            f"DNS = {dns}",
            f"MTU = {mtu}",
            f"Jc = {server['jc']}",
            f"Jmin = {server['jmin']}",
            f"Jmax = {server['jmax']}",
            f"S1 = {server['s1']}",
            f"S2 = {server['s2']}",
            f"H1 = {server['h1']}",
            f"H2 = {server['h2']}",
            f"H3 = {server['h3']}",
            f"H4 = {server['h4']}",
            "",
            "[Peer]",
            f"PublicKey = {server['publicKey']}",
            f"PresharedKey = {client['preSharedKey']}",
            f"AllowedIPs = {allowed}",
            f"Endpoint = {host}:{port}",
            f"PersistentKeepalive = {keepalive}",
            "",
        ]
    )


def _wg(*args: str, stdin: str | None = None) -> str:
    out = subprocess.run(
        ["wg", *args], check=True, capture_output=True, text=True, input=stdin
    )
    return out.stdout.strip()


def _next_address(clients: dict, server_address: str) -> str:
    used: set[int] = set()
    m = re.match(r"^(\d+\.\d+\.\d+)\.(\d+)$", server_address)
    if not m:
        raise RuntimeError(f"unexpected server address: {server_address}")
    prefix = m.group(1)
    used.add(int(m.group(2)))
    for c in clients.values():
        am = re.match(r"^(\d+\.\d+\.\d+)\.(\d+)$", c.get("address", ""))
        if am and am.group(1) == prefix:
            used.add(int(am.group(2)))
    for host in range(2, 255):
        if host not in used:
            return f"{prefix}.{host}"
    raise RuntimeError("no free addresses in subnet")


def _write_json(path: Path, data: dict) -> None:
    # Direct write (like scripts/add-amnezia-client.py) so the wg-easy config
    # watcher sees a plain change event; fsync before chmod for durability.
    with open(path, "w", encoding="utf-8") as f:
        f.write(json.dumps(data, ensure_ascii=False, indent=2) + "\n")
        f.flush()
        os.fsync(f.fileno())
    os.chmod(path, 0o600)


async def create_via_panel(cfg: dict, name: str, *, profile: str = "full") -> dict:
    """Create a peer through wg-easy. Returns {client, conf, name, profile, meta}.

    The panel runs `wg syncconf` itself — existing tunnels stay up.
    Client AllowedIPs/DNS/MTU come from the baked routing profile, not the panel.
    """
    base = (cfg.get("AMNEZIA_UI_URL") or "").rstrip("/")
    if not base:
        raise RuntimeError("не задан AMNEZIA_UI_URL")
    password = cfg.get("AMNEZIA_PASSWORD") or ""
    label = (name or "").strip() or "client"
    seeded = f"{label}-{uuid.uuid4()}"
    meta = routing.load_profile_meta(profile, cfg)

    async with httpx.AsyncClient(timeout=30.0) as http:
        if password:
            r = await http.post(base + "/api/session", json={"password": password})
            r.raise_for_status()
        r = await http.post(base + "/api/wireguard/client", json={"name": seeded})
        r.raise_for_status()
        r = await http.get(base + "/api/wireguard/client")
        r.raise_for_status()
        data = r.json()
        clients = data.get("clients") if isinstance(data, dict) else data
        if not isinstance(clients, list):
            raise RuntimeError("панель вернула неожиданный список клиентов")
        match = next((c for c in clients if c.get("name") == seeded), None)
        if not match:
            raise RuntimeError(f"пир «{seeded}» не появился в панели")
        cid = match["id"]
        r = await http.get(f"{base}/api/wireguard/client/{cid}/configuration")
        r.raise_for_status()
        conf = r.text
        if not conf.strip().startswith("[Interface]"):
            raise RuntimeError("панель не отдала .conf")

    conf = routing.apply_client_routing(conf, meta)
    return {
        "client": match,
        "conf": conf if conf.endswith("\n") else conf + "\n",
        "name": seeded,
        "profile": profile,
        "meta": meta,
    }


def add_client(wg_json: Path, name: str) -> dict:
    """Add a new client to wg0.json and return {'server', 'client'}.

    Direct file write — the panel will not see this until restart. Prefer
    create_via_panel from the bot.
    """
    lock_path = wg_json.with_name(wg_json.name + ".lock")
    with open(lock_path, "a") as lock:
        fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
        try:
            data = json.loads(wg_json.read_text(encoding="utf-8"))  # fresh read
            server = data["server"]
            clients = data.setdefault("clients", {})

            priv = _wg("genkey")
            pub = _wg("pubkey", stdin=priv + "\n")
            psk = _wg("genpsk")
            addr = _next_address(clients, server["address"])
            now = (
                datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3]
                + "Z"
            )
            client_id = str(uuid.uuid4())
            label = (name or "").strip() or "client"
            client = {
                "id": client_id,
                "name": f"{label}-{client_id}",
                "address": addr,
                "privateKey": priv,
                "publicKey": pub,
                "preSharedKey": psk,
                "createdAt": now,
                "updatedAt": now,
                "enabled": True,
            }
            clients[client["id"]] = client
            _write_json(wg_json, data)
            return {"server": server, "client": client}
        finally:
            fcntl.flock(lock.fileno(), fcntl.LOCK_UN)
