"""Bot engine: commands and queries on a python-cqrs mediator.

aiogram only delivers Telegram updates and renders replies. Issuing a config,
approving a chat, and syncing git are commands. Status, proxy instructions,
and access state are queries.
"""
from __future__ import annotations

import asyncio
import logging
import re
from dataclasses import field
from pathlib import Path

import cqrs
from cqrs.bootstrap import requests as bootstrap

import access
import amnezia
import git_sync
import reload as wg_reload
import routing
import status as status_mod
import vless

log = logging.getLogger("tg-bot")


class Deps:
    def __init__(self, cfg: dict, store: access.Store) -> None:
        self.cfg = cfg
        self.store = store


class AccessNotice(cqrs.Response):
    chat_id: int
    chat_type: str
    title: str
    added_by: str


class Notices(cqrs.Response):
    state: str = ""
    notices: list[AccessNotice] = field(default_factory=list)
    owner_chat_ids: list[int] = field(default_factory=list)


class AccessDecision(cqrs.Response):
    allowed: bool


class IssuedConfig(cqrs.Response):
    ok: bool
    kind: str
    label: str = ""
    stored: str = ""
    body: str = ""
    applied: bool = False
    profile: str = ""
    profile_label: str = ""
    profile_description: str = ""
    qr_ok: bool = True
    copy_ok: bool = False
    # VLESS: "link" (vless://) or "json" (client config with routing).
    deliver_as: str = "link"
    link: str = ""


class SyncResult(cqrs.Response):
    ok: bool
    note: str


class StatusLine(cqrs.Response):
    label: str
    value: str
    state: str = "ok"


class StatusView(cqrs.Response):
    lines: list[StatusLine] = field(default_factory=list)


class ProxyHelp(cqrs.Response):
    url: str
    copy_url: str


class ChatAccess(cqrs.Response):
    status: str


class OwnerChats(cqrs.Response):
    chat_ids: list[int] = field(default_factory=list)


class RememberOwnerCommand(cqrs.Request[Notices]):
    user_id: int
    chat_id: int


class OpenAccessCommand(cqrs.Request[Notices]):
    chat_id: int
    chat_type: str
    title: str
    added_by: str
    user_id: int | None
    reopen_denied: bool


class MarkNotifiedCommand(cqrs.Request[None]):
    chat_id: int


class DecideAccessCommand(cqrs.Request[AccessDecision]):
    chat_id: int
    allow: bool


class IssueAmneziaCommand(cqrs.Request[IssuedConfig]):
    name: str
    owner: str = ""
    profile: str = "full"


class IssueVlessCommand(cqrs.Request[IssuedConfig]):
    name: str
    owner: str = ""
    profile: str = "full"


class SyncGitCommand(cqrs.Request[SyncResult]):
    pass


class VpnStatusQuery(cqrs.Request[StatusView]):
    pass


class ProxyHelpQuery(cqrs.Request[ProxyHelp]):
    pass


class ChatAccessQuery(cqrs.Request[ChatAccess]):
    chat_id: int


class OwnerChatsQuery(cqrs.Request[OwnerChats]):
    pass


def _owner_token(raw: str) -> str:
    """Telegram login safe to embed in a peer name. Falls back to id123 or unknown."""
    token = re.sub(r"[^a-z0-9_]", "", (raw or "").lower())
    return (token or "unknown")[:32]


def _stored_name(owner: str, device: str) -> str:
    """Server-side peer name: login, then the name the user picked."""
    return f"{_owner_token(owner)}-{device}"


def _pending(store: access.Store) -> Notices:
    notices = [
        AccessNotice(
            chat_id=int(item["chat_id"]),
            chat_type=str(item.get("chat_type") or ""),
            title=str(item.get("title") or item["chat_id"]),
            added_by=str(item.get("added_by") or ""),
        )
        for item in store.unnotified()
    ]
    return Notices(notices=notices, owner_chat_ids=store.admin_chat_ids())


def _proxy_help(cfg: dict) -> ProxyHelp:
    user = cfg.get("PROXY_USER", "")
    pwd = cfg.get("PROXY_PASSWORD", "")
    domain = cfg["values"]["WG_HOST"]
    port = cfg.get("PROXY_PORT", "1080")
    url = f"http://{user}:{pwd}@{domain}:{port}"
    copy_url = url if user and pwd and len(url) <= 256 else ""
    return ProxyHelp(url=url, copy_url=copy_url)


class RememberOwnerHandler(cqrs.RequestHandler[RememberOwnerCommand]):
    def __init__(self, deps: Deps) -> None:
        self._deps = deps

    async def handle(self, request: RememberOwnerCommand):
        await asyncio.to_thread(self._deps.store.remember_admin, request.user_id, request.chat_id)
        return await asyncio.to_thread(_pending, self._deps.store)


class OpenAccessHandler(cqrs.RequestHandler[OpenAccessCommand]):
    def __init__(self, deps: Deps) -> None:
        self._deps = deps

    async def handle(self, request: OpenAccessCommand):
        info = {
            "chat_id": request.chat_id,
            "chat_type": request.chat_type,
            "title": request.title,
            "added_by": request.added_by,
            "user_id": request.user_id,
        }
        state = await asyncio.to_thread(
            self._deps.store.open_request, info, reopen_denied=request.reopen_denied
        )
        if state != "created":
            return Notices(state=state)
        pending = await asyncio.to_thread(_pending, self._deps.store)
        pending.state = state
        return pending


class MarkNotifiedHandler(cqrs.RequestHandler[MarkNotifiedCommand]):
    def __init__(self, deps: Deps) -> None:
        self._deps = deps

    async def handle(self, request: MarkNotifiedCommand):
        await asyncio.to_thread(self._deps.store.mark_notified, request.chat_id)


class DecideAccessHandler(cqrs.RequestHandler[DecideAccessCommand]):
    def __init__(self, deps: Deps) -> None:
        self._deps = deps

    async def handle(self, request: DecideAccessCommand):
        if request.allow:
            await asyncio.to_thread(self._deps.store.approve, request.chat_id)
        else:
            await asyncio.to_thread(self._deps.store.deny, request.chat_id)
        return AccessDecision(allowed=request.allow)


class IssueAmneziaHandler(cqrs.RequestHandler[IssueAmneziaCommand]):
    def __init__(self, deps: Deps) -> None:
        self._deps = deps

    async def handle(self, request: IssueAmneziaCommand):
        name = request.name.strip()[:50]
        if not name:
            return IssuedConfig(ok=False, kind="Amnezia")
        stored = _stored_name(request.owner, name)
        profile = (request.profile or "full").strip() or "full"
        try:
            result = await amnezia.create_via_panel(
                self._deps.cfg, stored, profile=profile
            )
        except Exception:
            log.exception("amnezia panel create failed")
            return IssuedConfig(ok=False, kind="Amnezia")
        meta = result.get("meta") or {}
        return IssuedConfig(
            ok=True,
            kind="Amnezia",
            label=name,
            stored=result["name"],
            body=result["conf"],
            applied=True,
            profile=str(meta.get("id") or profile),
            profile_label=str(meta.get("label") or profile),
            profile_description=str(meta.get("description") or ""),
            qr_ok=bool(meta.get("qr_ok", True)),
            copy_ok=bool(meta.get("copy_ok", False)),
        )


class IssueVlessHandler(cqrs.RequestHandler[IssueVlessCommand]):
    def __init__(self, deps: Deps) -> None:
        self._deps = deps

    async def handle(self, request: IssueVlessCommand):
        name = request.name.strip()[:50]
        if not name:
            return IssuedConfig(ok=False, kind="VLESS")
        profile = (request.profile or "full").strip() or "full"
        meta = routing.get_profile(profile, self._deps.cfg) or {
            "id": profile,
            "label": profile,
            "description": "",
        }
        stored = _stored_name(request.owner, name)
        path = Path(self._deps.cfg["VLESS_CLIENTS_PATH"])
        try:
            client = await asyncio.to_thread(vless.add_client, path, stored)
            link = vless.share_link(client, self._deps.cfg, label=name)
        except Exception:
            log.exception("vless add_client failed")
            return IssuedConfig(ok=False, kind="VLESS")
        try:
            await asyncio.to_thread(vless.render, self._deps.cfg)
        except Exception:
            log.exception("vless render failed")
            return IssuedConfig(ok=False, kind="VLESS", label=name, stored=client.get("name") or stored)
        applied, _note = await wg_reload.apply_xray_user(client, self._deps.cfg)
        if not applied:
            log.error("vless apply failed for %s", client.get("name") or stored)
        daily = profile == "daily"
        if daily:
            try:
                body = vless.client_config(
                    client, self._deps.cfg, profile="daily", label=name
                )
            except Exception:
                log.exception("vless client_config failed")
                return IssuedConfig(ok=False, kind="VLESS", label=name, stored=client.get("name") or stored)
            deliver_as = "json"
            qr_ok = False
            copy_ok = False
        else:
            body = link
            deliver_as = "link"
            qr_ok = True
            copy_ok = len(vless.copy_payload(link)) > 0
        return IssuedConfig(
            ok=True,
            kind="VLESS",
            label=name,
            stored=client.get("name") or stored,
            body=body,
            applied=applied,
            profile=str(meta.get("id") or profile),
            profile_label=str(meta.get("label") or profile),
            profile_description=str(meta.get("description") or ""),
            qr_ok=qr_ok,
            copy_ok=copy_ok,
            deliver_as=deliver_as,
            link=link,
        )


class SyncGitHandler(cqrs.RequestHandler[SyncGitCommand]):
    def __init__(self, deps: Deps) -> None:
        self._deps = deps

    async def handle(self, request: SyncGitCommand):
        ok, note = await git_sync.sync(self._deps.cfg)
        return SyncResult(ok=ok, note=note)


class VpnStatusHandler(cqrs.RequestHandler[VpnStatusQuery]):
    def __init__(self, deps: Deps) -> None:
        self._deps = deps

    async def handle(self, request: VpnStatusQuery):
        rows = await status_mod.collect(self._deps.cfg)
        return StatusView(
            lines=[StatusLine(label=label, value=value, state=state) for label, value, state in rows]
        )


class ProxyHelpHandler(cqrs.RequestHandler[ProxyHelpQuery]):
    def __init__(self, deps: Deps) -> None:
        self._deps = deps

    async def handle(self, request: ProxyHelpQuery):
        return _proxy_help(self._deps.cfg)


class ChatAccessHandler(cqrs.RequestHandler[ChatAccessQuery]):
    def __init__(self, deps: Deps) -> None:
        self._deps = deps

    async def handle(self, request: ChatAccessQuery):
        status = await asyncio.to_thread(self._deps.store.status, request.chat_id)
        return ChatAccess(status=status)


class OwnerChatsHandler(cqrs.RequestHandler[OwnerChatsQuery]):
    def __init__(self, deps: Deps) -> None:
        self._deps = deps

    async def handle(self, request: OwnerChatsQuery):
        chat_ids = await asyncio.to_thread(self._deps.store.admin_chat_ids)
        return OwnerChats(chat_ids=chat_ids)


def _commands(mapper: cqrs.RequestMap) -> None:
    mapper.bind(RememberOwnerCommand, RememberOwnerHandler)
    mapper.bind(OpenAccessCommand, OpenAccessHandler)
    mapper.bind(MarkNotifiedCommand, MarkNotifiedHandler)
    mapper.bind(DecideAccessCommand, DecideAccessHandler)
    mapper.bind(IssueAmneziaCommand, IssueAmneziaHandler)
    mapper.bind(IssueVlessCommand, IssueVlessHandler)
    mapper.bind(SyncGitCommand, SyncGitHandler)


def _queries(mapper: cqrs.RequestMap) -> None:
    mapper.bind(VpnStatusQuery, VpnStatusHandler)
    mapper.bind(ProxyHelpQuery, ProxyHelpHandler)
    mapper.bind(ChatAccessQuery, ChatAccessHandler)
    mapper.bind(OwnerChatsQuery, OwnerChatsHandler)


def build_mediator(cfg: dict, store: access.Store) -> cqrs.RequestMediator:
    deps = Deps(cfg, store)
    container = cqrs.SimpleContainer()
    for handler_type in (
        RememberOwnerHandler,
        OpenAccessHandler,
        MarkNotifiedHandler,
        DecideAccessHandler,
        IssueAmneziaHandler,
        IssueVlessHandler,
        SyncGitHandler,
        VpnStatusHandler,
        ProxyHelpHandler,
        ChatAccessHandler,
        OwnerChatsHandler,
    ):
        container.register(handler_type, handler_type(deps))
    return bootstrap.bootstrap(
        di_container=container,
        commands_mapper=_commands,
        queries_mapper=_queries,
    )
