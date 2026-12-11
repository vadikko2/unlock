"""Apply new peers/users without restarting containers when possible.

Amnezia: the panel API already runs `wg syncconf` after createClient.
Xray: HandlerService (`xray api adu`) adds a user to the live inbound.
Full container restart remains a fallback if the live path fails.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
from pathlib import Path

import docker

log = logging.getLogger("tg-bot")

WG_CONTAINER = "amnezia-wg-easy"
XRAY_CONTAINER = "xray"
XRAY_API = os.environ.get("VLESS_API_ADDR", "127.0.0.1:10085")
XRAY_INBOUND_TAG = "vless-reality"


def _restart_sync(name: str) -> None:
    client = docker.from_env()
    client.containers.get(name).restart()


async def reload_wg() -> tuple[bool, str]:
    try:
        await asyncio.to_thread(_restart_sync, WG_CONTAINER)
        return True, ""
    except Exception as e:  # noqa: BLE001
        log.exception("wg reload failed")
        return False, str(e)


async def reload_xray() -> tuple[bool, str]:
    try:
        await asyncio.to_thread(_restart_sync, XRAY_CONTAINER)
        return True, ""
    except Exception as e:  # noqa: BLE001
        log.exception("xray reload failed")
        return False, str(e)


def _adu_payload(client: dict, port: int) -> dict:
    # `adu` expects a mini config.json; clients (not users) and email are required.
    return {
        "inbounds": [
            {
                "tag": XRAY_INBOUND_TAG,
                "protocol": "vless",
                "listen": "0.0.0.0",
                "port": port,
                "settings": {
                    "decryption": "none",
                    "clients": [
                        {
                            "id": client["id"],
                            "email": client["name"],
                            "flow": client.get("flow") or "xtls-rprx-vision",
                        }
                    ],
                },
            }
        ]
    }


def apply_xray_user_sync(client: dict, *, port: int, unlock_root: str) -> None:
    """Hot-add one VLESS user into the running xray process."""
    root = Path(unlock_root)
    frag = root / "xray" / f".adu-{client['id']}.json"
    frag.write_text(json.dumps(_adu_payload(client, port)) + "\n", encoding="utf-8")
    # Xray runs as uid 65532; the shared dir must be traversable and the
    # fragment readable (no secrets beyond the UUID already in clients.json).
    try:
        frag.chmod(0o444)
        frag.parent.chmod(0o755)
    except OSError:
        pass
    try:
        container = docker.from_env().containers.get(XRAY_CONTAINER)
        result = container.exec_run(
            [
                "xray",
                "api",
                "adu",
                f"-s={XRAY_API}",
                f"/opt/unlock-xray/{frag.name}",
            ]
        )
        out = (result.output or b"").decode("utf-8", "replace")
        if result.exit_code != 0:
            raise RuntimeError(out.strip() or f"exit {result.exit_code}")
        if "Added 0 user" in out:
            raise RuntimeError(out.strip() or "Added 0 user(s)")
        log.info("xray adu ok: %s", out.strip().replace("\n", " | "))
    finally:
        frag.unlink(missing_ok=True)


async def apply_xray_user(client: dict, cfg: dict) -> tuple[bool, str]:
    port = int(cfg.get("VLESS_PORT") or 443)
    root = cfg.get("UNLOCK_ROOT") or "/opt/unlock"
    try:
        await asyncio.to_thread(apply_xray_user_sync, client, port=port, unlock_root=root)
        return True, ""
    except Exception as e:  # noqa: BLE001
        log.exception("xray hot-add failed, falling back to restart")
        ok, note = await reload_xray()
        if ok:
            return True, "hot-add не вышел, перезапустил xray"
        return False, note or str(e)
