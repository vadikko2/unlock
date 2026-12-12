"""Composite VPN/proxy availability check.

Layered, best-effort: every check degrades gracefully if a dependency is
unavailable instead of failing the whole report.

The wg-easy panel API requires a session, so we log in with AMNEZIA_PASSWORD
first and reuse the session cookie for the client list.
"""
from __future__ import annotations

import asyncio
import json
from datetime import datetime, timezone
from pathlib import Path

import httpx


async def _panel_ok(cfg: dict) -> bool:
    try:
        async with httpx.AsyncClient(timeout=5) as c:
            await c.get(cfg["AMNEZIA_UI_URL"].rstrip("/") + "/")
        return True
    except Exception:  # noqa: BLE001
        return False


async def _handshakes(cfg: dict) -> tuple[int | None, int | None]:
    """Return (total, active) from wg-easy's API, or (None, None) if unavailable."""
    base = cfg["AMNEZIA_UI_URL"].rstrip("/")
    password = cfg.get("AMNEZIA_PASSWORD")
    async with httpx.AsyncClient(timeout=6) as c:
        if password:
            try:
                await c.post(base + "/api/session", json={"password": password})
            except Exception:  # noqa: BLE001
                pass
        try:
            r = await c.get(base + "/api/wireguard/client")
            r.raise_for_status()
            data = r.json()
        except Exception:  # noqa: BLE001
            return None, None

    if isinstance(data, dict):
        data = data.get("clients") or []
    if not isinstance(data, list):
        return None, None

    now = datetime.now(timezone.utc)
    active = 0
    for cl in data:
        ts = cl.get("latestHandshakeAt")
        if not ts:
            continue
        try:
            dt = datetime.fromisoformat(str(ts).replace("Z", "+00:00"))
            if (now - dt).total_seconds() < 120:
                active += 1
        except Exception:  # noqa: BLE001
            continue
    return len(data), active


async def _proxy_egress(cfg: dict) -> str | None:
    """Return the exit IP over the GOST proxy, an error string, or None if skipped."""
    user = cfg.get("PROXY_USER")
    pwd = cfg.get("PROXY_PASSWORD")
    if not user or not pwd:
        return None
    hostport = cfg["PROXY_URL"].split("://", 1)[-1]
    proxy = f"http://{user}:{pwd}@{hostport}"
    try:
        async with httpx.AsyncClient(timeout=8, proxy=proxy) as c:
            r = await c.get("https://api.ipify.org")
            r.raise_for_status()
            return r.text.strip()
    except Exception as e:  # noqa: BLE001
        return f"ошибка: {type(e).__name__}"


async def _xray_up(cfg: dict) -> bool:
    port = int(cfg.get("VLESS_PORT") or 443)
    try:
        _, writer = await asyncio.wait_for(asyncio.open_connection("xray", port), timeout=3)
    except Exception:  # noqa: BLE001
        return False
    writer.close()
    try:
        await writer.wait_closed()
    except Exception:  # noqa: BLE001
        pass
    return True


async def collect(cfg: dict) -> list[tuple[str, str, str]]:
    """Rows for the status table: (label, value, state).

    state is ok, warn, or bad.
    """
    lines: list[tuple[str, str, str]] = []

    wg_json = Path(cfg["WG_JSON_PATH"])
    try:
        data = json.loads(wg_json.read_text(encoding="utf-8"))
        clients = data.get("clients") or {}
        total = len(clients)
        enabled = sum(1 for c in clients.values() if c.get("enabled", True))
        state = "ok" if enabled else "bad"
        lines.append(("Amnezia", f"{enabled} из {total} включено", state))
    except Exception as e:  # noqa: BLE001
        lines.append(("Amnezia", str(e), "bad"))

    panel_ok = await _panel_ok(cfg)
    lines.append(("Панель", "доступна" if panel_ok else "недоступна", "ok" if panel_ok else "bad"))

    total, active = await _handshakes(cfg)
    if total is None:
        lines.append(("Онлайн", "нет данных", "warn"))
    elif not active:
        lines.append(("Онлайн", f"0 из {total}, handshake до 2 мин", "warn"))
    else:
        lines.append(("Онлайн", f"{active} из {total}, handshake до 2 мин", "ok"))

    vless_path = Path(cfg.get("VLESS_CLIENTS_PATH") or "/opt/unlock/xray/clients.json")
    try:
        vless = json.loads(vless_path.read_text(encoding="utf-8"))
        vless_clients = vless.get("clients") or {}
        vless_on = sum(1 for c in vless_clients.values() if c.get("enabled", True))
        listening = await _xray_up(cfg)
        if listening:
            lines.append(("VLESS", f"{vless_on} клиентов, слушает", "ok"))
        else:
            lines.append(("VLESS", f"{vless_on} клиентов, не слушает", "bad"))
    except Exception as e:  # noqa: BLE001
        lines.append(("VLESS", str(e), "bad"))

    ip = await _proxy_egress(cfg)
    if ip is None:
        lines.append(("Прокси", "нет кредов", "warn"))
    elif ip.startswith("ошибка:"):
        lines.append(("Прокси", ip, "bad"))
    else:
        lines.append(("Прокси", ip, "ok"))

    return lines
