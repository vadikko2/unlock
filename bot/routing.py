"""Load baked Amnezia client-routing profiles from CLIENT_ROUTING_DIR."""

from __future__ import annotations

import json
import logging
import os
import re
from functools import lru_cache
from pathlib import Path

log = logging.getLogger("tg-bot")

_FALLBACK_PROFILES = {
    "default_profile": "full",
    "profiles": [
        {
            "id": "full",
            "label": "Весь трафик",
            "description": "Всё через зарубежный сервер — банк и VK могут не открыться.",
            "suggest_profile": None,
            "qr_ok": True,
            "copy_ok": False,
            "cidr_count": 1,
        }
    ],
}


def routing_dir(cfg: dict | None = None) -> Path:
    if cfg and cfg.get("CLIENT_ROUTING_DIR"):
        return Path(cfg["CLIENT_ROUTING_DIR"])
    return Path(os.environ.get("CLIENT_ROUTING_DIR", "/app/routing"))


@lru_cache(maxsize=4)
def _load_manifest(root: str) -> dict:
    path = Path(root) / "profiles.json"
    if not path.is_file():
        log.warning("routing manifest missing at %s; using full-tunnel fallback", path)
        return dict(_FALLBACK_PROFILES)
    return json.loads(path.read_text(encoding="utf-8"))


def clear_cache() -> None:
    _load_manifest.cache_clear()


def manifest(cfg: dict | None = None) -> dict:
    return _load_manifest(str(routing_dir(cfg)))


def list_profiles(cfg: dict | None = None) -> list[dict]:
    return list(manifest(cfg).get("profiles") or [])


def default_profile_id(cfg: dict | None = None) -> str:
    data = manifest(cfg)
    return str(data.get("default_profile") or (list_profiles(cfg)[0]["id"] if list_profiles(cfg) else "full"))


def get_profile(profile_id: str, cfg: dict | None = None) -> dict | None:
    for item in list_profiles(cfg):
        if item.get("id") == profile_id:
            return item
    return None


def load_profile_meta(profile_id: str, cfg: dict | None = None) -> dict:
    """Return meta.json for a profile, with sensible full-tunnel defaults."""
    root = routing_dir(cfg)
    meta_path = root / "profiles" / profile_id / "meta.json"
    allowed_path = root / "profiles" / profile_id / "allowed-ips.txt"
    summary = get_profile(profile_id, cfg) or {}
    if meta_path.is_file():
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
    else:
        meta = {
            "id": profile_id,
            "label": summary.get("label") or profile_id,
            "description": summary.get("description") or "",
            "suggest_profile": summary.get("suggest_profile"),
            "dns": "1.1.1.1",
            "mtu": 1280,
            "persistent_keepalive": 25,
            "cidr_count": 1,
            "qr_ok": True,
            "copy_ok": False,
        }
    if allowed_path.is_file():
        meta["allowed_ips"] = allowed_path.read_text(encoding="utf-8").strip()
    else:
        meta["allowed_ips"] = "0.0.0.0/0"
    return meta


_LINE = re.compile(
    r"^(AllowedIPs|DNS|MTU|PersistentKeepalive)\s*=\s*.*$",
    re.IGNORECASE | re.MULTILINE,
)


def apply_client_routing(conf: str, meta: dict) -> str:
    """Rewrite AllowedIPs / DNS / MTU / PersistentKeepalive in a panel .conf."""
    allowed = str(meta.get("allowed_ips") or "0.0.0.0/0").strip()
    dns = str(meta.get("dns") or "1.1.1.1")
    mtu = str(meta.get("mtu") or 1280)
    keepalive = str(meta.get("persistent_keepalive") or 25)

    def repl(match: re.Match[str]) -> str:
        key = match.group(1)
        low = key.lower()
        if low == "allowedips":
            return f"AllowedIPs = {allowed}"
        if low == "dns":
            return f"DNS = {dns}"
        if low == "mtu":
            return f"MTU = {mtu}"
        return f"PersistentKeepalive = {keepalive}"

    text = _LINE.sub(repl, conf)
    if not text.endswith("\n"):
        text += "\n"
    return text
