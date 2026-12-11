"""Restart amnezia-wg-easy so it re-reads wg0.json.

wg-easy (and its Amnezia fork) loads wg0.json only at startup — there is no
live file watcher. After the bot appends a peer to wg0.json we restart the
sibling container, which re-reads the file, regenerates wg0.conf and re-syncs
the running WireGuard interface. This also refreshes the panel API, so the new
peer shows up in the Amnezia UI.
"""
from __future__ import annotations

import asyncio
import logging

import docker

log = logging.getLogger("tg-bot")

WG_CONTAINER = "amnezia-wg-easy"
XRAY_CONTAINER = "xray"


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
