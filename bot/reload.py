"""Apply new peers/users without restarting containers when possible.

Amnezia: the panel API already runs `wg syncconf` after createClient.
Xray: HandlerService (`xray api adu`) adds a user to the live inbound.
Full container restart remains a last-resort fallback.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import socket as socket_mod
import time
from typing import Any

import docker

log = logging.getLogger("tg-bot")

WG_CONTAINER = "amnezia-wg-easy"
XRAY_CONTAINER = "xray"
XRAY_API = os.environ.get("VLESS_API_ADDR", "127.0.0.1:10085")
XRAY_INBOUND_TAG = "vless-reality"
_ADU_ATTEMPTS = 5
_ADU_WAIT_SEC = 1.0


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


def _demux_docker_stream(raw: bytes) -> str:
    """Decode docker exec multiplexed stdout/stderr into plain text."""
    if not raw:
        return ""
    # Plain text (no header) — keep as-is.
    if raw[0] not in (0, 1, 2) or len(raw) < 8:
        return raw.decode("utf-8", "replace")
    chunks: list[bytes] = []
    i = 0
    while i + 8 <= len(raw):
        size = int.from_bytes(raw[i + 4 : i + 8], "big")
        i += 8
        chunks.append(raw[i : i + size])
        i += size
    if not chunks:
        return raw.decode("utf-8", "replace")
    return b"".join(chunks).decode("utf-8", "replace")


def _exec(
    container: Any,
    cmd: list[str],
    *,
    stdin: bytes | None = None,
) -> tuple[int, str]:
    api = container.client.api
    ex = api.exec_create(container.id, cmd, stdin=stdin is not None, tty=False)
    if stdin is None:
        raw = api.exec_start(ex)
        if isinstance(raw, tuple):
            raw = b"".join(part or b"" for part in raw)
        text = raw.decode("utf-8", "replace") if isinstance(raw, (bytes, bytearray)) else str(raw)
    else:
        sock = api.exec_start(ex, socket=True, tty=False)
        s = getattr(sock, "_sock", sock)
        payload = stdin if stdin.endswith(b"\n") else stdin + b"\n"
        s.sendall(payload)
        try:
            s.shutdown(socket_mod.SHUT_WR)
        except OSError:
            pass
        buf = b""
        while True:
            try:
                chunk = s.recv(4096)
            except OSError:
                break
            if not chunk:
                break
            buf += chunk
        text = _demux_docker_stream(buf)
    code = int(api.exec_inspect(ex).get("ExitCode") or 0)
    return code, text


def _api_ready(container: Any) -> bool:
    code, out = _exec(
        container,
        [
            "xray",
            "api",
            "inboundusercount",
            f"-s={XRAY_API}",
            f"-tag={XRAY_INBOUND_TAG}",
        ],
    )
    return code == 0 and "count" in out


def apply_xray_user_sync(client: dict, *, port: int, unlock_root: str = "") -> None:
    """Hot-add one VLESS user into the running xray process via stdin (no temp file)."""
    del unlock_root  # kept for call-site compatibility
    container = docker.from_env().containers.get(XRAY_CONTAINER)
    payload = json.dumps(_adu_payload(client, port)).encode("utf-8")
    cmd = ["xray", "api", "adu", f"-s={XRAY_API}", "stdin:"]
    last_err = "unknown"

    for attempt in range(1, _ADU_ATTEMPTS + 1):
        if not _api_ready(container):
            last_err = "Xray API ещё не слушает"
            log.warning("xray adu attempt %s: %s", attempt, last_err)
            time.sleep(_ADU_WAIT_SEC)
            continue
        code, out = _exec(container, cmd, stdin=payload)
        if code == 0 and "Added 0 user" not in out and (
            "Added 1 user" in out or "result: ok" in out
        ):
            log.info("xray adu ok: %s", out.strip().replace("\n", " | "))
            return
        last_err = out.strip() or f"exit {code}"
        log.warning("xray adu attempt %s failed: %s", attempt, last_err.replace("\n", " | "))
        time.sleep(_ADU_WAIT_SEC)

    raise RuntimeError(last_err)


async def apply_xray_user(client: dict, cfg: dict) -> tuple[bool, str]:
    port = int(cfg.get("VLESS_PORT") or 443)
    try:
        await asyncio.to_thread(apply_xray_user_sync, client, port=port)
        return True, ""
    except Exception as e:  # noqa: BLE001
        log.exception("xray hot-add failed after retries, falling back to restart: %s", e)
        ok, note = await reload_xray()
        if ok:
            # Client is already in clients.json / config.json — restart applies it.
            # Don't surface the fallback to the user; log is enough.
            return True, ""
        return False, note or str(e)
