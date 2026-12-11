"""Who may use the bot.

TG_WHITELIST users are the owners. Everyone else can use a chat only after an
owner confirms that the bot was added there. State lives on disk so a restart
does not forget approvals.
"""
from __future__ import annotations

import fcntl
import json
import os
from datetime import datetime, timezone
from pathlib import Path


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


def _empty() -> dict:
    return {"admins": {}, "approved": {}, "pending": {}, "denied": {}}


def _load(path: Path) -> dict:
    if not path.is_file():
        return _empty()
    data = json.loads(path.read_text(encoding="utf-8"))
    for key in ("admins", "approved", "pending", "denied"):
        data.setdefault(key, {})
    return data


def _save(path: Path, data: dict) -> None:
    path.parent.mkdir(mode=0o755, exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(json.dumps(data, ensure_ascii=False, indent=2) + "\n")
        f.flush()
        os.fsync(f.fileno())
    os.chmod(path, 0o600)


class Store:
    def __init__(self, path: Path) -> None:
        self.path = path

    def _mutate(self, fn):
        self.path.parent.mkdir(mode=0o755, exist_ok=True)
        lock_path = self.path.with_name(self.path.name + ".lock")
        with open(lock_path, "a") as lock:
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
            try:
                data = _load(self.path)
                result = fn(data)
                _save(self.path, data)
                return result
            finally:
                fcntl.flock(lock.fileno(), fcntl.LOCK_UN)

    def remember_admin(self, user_id: int, chat_id: int) -> None:
        def fn(data: dict) -> None:
            data["admins"][str(user_id)] = chat_id

        self._mutate(fn)

    def admin_chat_ids(self) -> list[int]:
        data = _load(self.path)
        return list(dict.fromkeys(int(v) for v in data["admins"].values()))

    def status(self, chat_id: int) -> str:
        key = str(chat_id)
        data = _load(self.path)
        if key in data["approved"]:
            return "approved"
        if key in data["pending"]:
            return "pending"
        if key in data["denied"]:
            return "denied"
        return "new"

    def open_request(self, info: dict, *, reopen_denied: bool) -> str:
        """Record a join. Returns approved, pending, or created."""

        def fn(data: dict) -> str:
            key = str(info["chat_id"])
            if key in data["approved"]:
                return "approved"
            if key in data["pending"]:
                return "pending"
            if key in data["denied"] and not reopen_denied:
                return "denied"
            data["denied"].pop(key, None)
            data["pending"][key] = {**info, "requested_at": _now(), "notified": False}
            return "created"

        return self._mutate(fn)

    def unnotified(self) -> list[dict]:
        data = _load(self.path)
        return [dict(v) for v in data["pending"].values() if not v.get("notified")]

    def mark_notified(self, chat_id: int) -> None:
        def fn(data: dict) -> None:
            item = data["pending"].get(str(chat_id))
            if item is not None:
                item["notified"] = True

        self._mutate(fn)

    def approve(self, chat_id: int) -> dict:
        def fn(data: dict) -> dict:
            key = str(chat_id)
            info = (
                data["pending"].pop(key, None)
                or data["denied"].pop(key, None)
                or data["approved"].get(key)
                or {"chat_id": chat_id}
            )
            info["approved_at"] = _now()
            data["approved"][key] = info
            data["denied"].pop(key, None)
            data["pending"].pop(key, None)
            return info

        return self._mutate(fn)

    def deny(self, chat_id: int) -> dict | None:
        def fn(data: dict) -> dict | None:
            key = str(chat_id)
            info = data["pending"].pop(key, None)
            if info is None:
                return None
            info["denied_at"] = _now()
            data["denied"][key] = info
            return info

        return self._mutate(fn)
