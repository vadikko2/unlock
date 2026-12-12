"""Bot engine: commands and queries on a python-cqrs mediator.

aiogram only delivers Telegram updates and renders replies. Issuing a config,
approving a chat, and syncing git are commands. Status, proxy instructions,
and access state are queries.
"""
from __future__ import annotations

import asyncio
import logging
from dataclasses import field
from pathlib import Path

import cqrs
from cqrs.bootstrap import requests as bootstrap

import access
import amnezia
import git_sync
import reload as wg_reload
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
    body: str = ""
    applied: bool = False


class SyncResult(cqrs.Response):
    ok: bool
    note: str


class TextView(cqrs.Response):
    text: str


class ProxyHelp(cqrs.Response):
    text: str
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


class IssueVlessCommand(cqrs.Request[IssuedConfig]):
    name: str


class SyncGitCommand(cqrs.Request[SyncResult]):
    pass


class VpnStatusQuery(cqrs.Request[TextView]):
    pass


class ProxyHelpQuery(cqrs.Request[ProxyHelp]):
    pass


class ChatAccessQuery(cqrs.Request[ChatAccess]):
    chat_id: int


class OwnerChatsQuery(cqrs.Request[OwnerChats]):
    pass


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
    no_proxy = "localhost,127.0.0.1,::1,.local,10.0.0.0/8,172.16.0.0/12,192.168.0.0/16"
    claude_json = (
        "{\n"
        '  "env": {\n'
        f'    "HTTPS_PROXY": "{url}",\n'
        f'    "HTTP_PROXY": "{url}",\n'
        f'    "NO_PROXY": "{no_proxy}"\n'
        "  }\n"
        "}"
    )
    text = (
        f"Прокси: <code>{url}</code>\n\n"
        "<b>Проверка</b> — скопируй в консоль, вернёт внешний IP сервера:\n"
        f"<pre>curl -sS -x {url} https://api.ipify.org</pre>\n"
        "<b>Claude Code</b> — ~/.claude/settings.json (остальные поля опусти):\n"
        f"<pre>{claude_json}</pre>\n"
        "<b>Codex</b> — перед запуском:\n"
        f"<pre>export HTTPS_PROXY={url}\nexport HTTP_PROXY={url}\nexport NO_PROXY={no_proxy}</pre>\n"
        "<b>Cursor</b> — Preferences → Open User Settings (JSON):\n"
        f"<pre>\"http.proxy\": \"{url}\",\n\"http.proxyStrictSSL\": true,\n"
        "\"http.proxySupport\": \"override\",\n\"cursor.general.disableHttp2\": true</pre>"
    )
    copy_url = url if user and pwd and len(url) <= 256 else ""
    return ProxyHelp(text=text, copy_url=copy_url)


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
        try:
            result = await amnezia.create_via_panel(self._deps.cfg, name)
        except Exception:
            log.exception("amnezia panel create failed")
            return IssuedConfig(ok=False, kind="Amnezia")
        label = result.get("name") or name
        return IssuedConfig(
            ok=True, kind="Amnezia", label=label, body=result["conf"], applied=True
        )


class IssueVlessHandler(cqrs.RequestHandler[IssueVlessCommand]):
    def __init__(self, deps: Deps) -> None:
        self._deps = deps

    async def handle(self, request: IssueVlessCommand):
        name = request.name.strip()[:50]
        if not name:
            return IssuedConfig(ok=False, kind="VLESS")
        path = Path(self._deps.cfg["VLESS_CLIENTS_PATH"])
        try:
            client = await asyncio.to_thread(vless.add_client, path, name)
            link = vless.share_link(client, self._deps.cfg)
        except Exception:
            log.exception("vless add_client failed")
            return IssuedConfig(ok=False, kind="VLESS")
        try:
            await asyncio.to_thread(vless.render, self._deps.cfg)
        except Exception:
            log.exception("vless render failed")
            return IssuedConfig(ok=False, kind="VLESS", label=client.get("name") or name)
        label = client.get("name") or name
        applied, _note = await wg_reload.apply_xray_user(client, self._deps.cfg)
        if not applied:
            log.error("vless apply failed for %s", label)
        return IssuedConfig(ok=True, kind="VLESS", label=label, body=link, applied=applied)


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
        return TextView(text=await status_mod.build_status(self._deps.cfg))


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
