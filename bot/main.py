"""Telegram adapter for the unlock VPN bot.

Owners listed in TG_WHITELIST are allowed immediately. Anyone else can use the
bot only after an owner confirms that it was added to their chat. Business
actions go through the python-cqrs mediator in engine.py.
"""
from __future__ import annotations

import asyncio
import html
import logging
import os
from contextlib import asynccontextmanager
from pathlib import Path

from aiogram import BaseMiddleware, Bot, Dispatcher, F, Router
from aiogram.client.default import DefaultBotProperties
from aiogram.filters import CommandStart, StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import (
    BufferedInputFile,
    CallbackQuery,
    ChatMemberUpdated,
    InlineKeyboardMarkup,
    LinkPreviewOptions,
    Message,
)

import access
import engine
import qr
import rich
import routing
import ui

logging.basicConfig(
    level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s"
)
log = logging.getLogger("tg-bot")

NO_PREVIEW = LinkPreviewOptions(is_disabled=True)
_JOINED = {"member", "administrator", "restricted"}
_LEFT = {"left", "kicked"}


def load_cfg() -> dict:
    return {
        "TG_BOT_TOKEN": os.environ["TG_BOT_TOKEN"],
        "TG_WHITELIST": os.environ.get("TG_WHITELIST", ""),
        "TG_GITHUB_TOKEN": os.environ.get("TG_GITHUB_TOKEN", ""),
        "TG_GITHUB_REPO": os.environ.get("TG_GITHUB_REPO", ""),
        "TG_GITHUB_BRANCH": os.environ.get("TG_GITHUB_BRANCH", "master"),
        "WG_JSON_PATH": os.environ.get("WG_JSON_PATH", "/data/wg0.json"),
        "AMNEZIA_UI_URL": os.environ.get("AMNEZIA_UI_URL", "http://amnezia-wg-easy:51822"),
        "PROXY_URL": os.environ.get("PROXY_URL", "http://http-proxy:8080"),
        "PROXY_USER": os.environ.get("PROXY_USER", ""),
        "PROXY_PASSWORD": os.environ.get("PROXY_PASSWORD", ""),
        "PROXY_PORT": os.environ.get("PROXY_PORT", "1080"),
        "AMNEZIA_PASSWORD": os.environ.get("AMNEZIA_PASSWORD", ""),
        "VLESS_PORT": os.environ.get("VLESS_PORT", "443"),
        "VLESS_PUBLIC_KEY": os.environ.get("VLESS_PUBLIC_KEY", ""),
        "VLESS_SHORT_ID": os.environ.get("VLESS_SHORT_ID", ""),
        "VLESS_SNI": os.environ.get("VLESS_SNI", "www.microsoft.com"),
        "VLESS_CLIENTS_PATH": os.environ.get(
            "VLESS_CLIENTS_PATH", "/opt/unlock/xray/clients.json"
        ),
        "UNLOCK_ROOT": os.environ.get("UNLOCK_ROOT", "/opt/unlock"),
        "ACCESS_PATH": os.environ.get("ACCESS_PATH", "/var/lib/unlock-bot/access.json"),
        "CLIENT_ROUTING_DIR": os.environ.get("CLIENT_ROUTING_DIR", "/app/routing"),
        "values": {
            "WG_HOST": os.environ["WG_HOST"],
            "WG_PORT": os.environ.get("WG_PORT", "443"),
            "WG_DEFAULT_DNS": os.environ.get("WG_DEFAULT_DNS", "1.1.1.1"),
            "WG_ALLOWED_IPS": os.environ.get("WG_ALLOWED_IPS", "0.0.0.0/0"),
            "WG_MTU": os.environ.get("WG_MTU", "1280"),
            "WG_PERSISTENT_KEEPALIVE": os.environ.get("WG_PERSISTENT_KEEPALIVE", "25"),
        },
    }


def allowed_set(raw: str) -> set[str]:
    out: set[str] = set()
    for part in raw.split(","):
        p = part.strip().lstrip("@").lower()
        if p:
            out.add(p)
    return out


def is_owner(user, cfg: dict) -> bool:
    if not user:
        return False
    username = (getattr(user, "username", None) or "").lower()
    allowed = allowed_set(cfg["TG_WHITELIST"])
    return username in allowed or str(user.id) in allowed


def _member_status(member) -> str:
    status = member.status
    return status.value if hasattr(status, "value") else str(status)


def _chat_fields(chat, user) -> dict:
    title = chat.title or getattr(chat, "full_name", None) or chat.username or str(chat.id)
    who = ""
    if user:
        who = user.full_name
        if user.username:
            who += f" @{user.username}"
    return {
        "chat_id": chat.id,
        "chat_type": chat.type,
        "title": title,
        "added_by": who.strip(),
        "user_id": user.id if user else None,
    }


def _owner_login(user) -> str:
    """Telegram @login, or id123 when the account has no username."""
    if not user:
        return ""
    if user.username:
        return user.username
    return f"id{user.id}"


def _user_label(user) -> str:
    if not user:
        return "неизвестно"
    name = user.full_name or ""
    if user.username:
        login = f"@{user.username}"
    else:
        login = f"id {user.id}"
    return f"{name} ({login})".strip()


def _prompt_kind(message: Message | None) -> str | None:
    text = (message.text if message else "") or ""
    if "для Amnezia" in text:
        return "amnezia"
    if "для VLESS" in text:
        return "vless"
    return None


async def _fanout(bot: Bot, mediator, notices: engine.Notices) -> None:
    if not notices.notices or not notices.owner_chat_ids:
        return
    for notice in notices.notices:
        sent = False
        card = rich.access_request(
            chat_type=notice.chat_type,
            title=notice.title,
            added_by=notice.added_by,
            chat_id=notice.chat_id,
        )
        markup = ui.decision_keyboard(notice.chat_id)
        for owner_chat in notices.owner_chat_ids:
            try:
                await rich.deliver_chat(bot, owner_chat, card, reply_markup=markup)
                sent = True
            except Exception:
                log.exception("failed to notify owner chat=%s", owner_chat)
        if sent:
            await mediator.send(engine.MarkNotifiedCommand(chat_id=notice.chat_id))


async def _delete_message(bot: Bot, chat_id: int, message_id: int | None) -> None:
    if not message_id:
        return
    try:
        await bot.delete_message(chat_id, message_id)
    except Exception:
        log.debug("could not delete message chat=%s id=%s", chat_id, message_id, exc_info=True)


async def _set_prompt(
    bot: Bot,
    chat_id: int,
    prompt_id: int | None,
    text: str,
    style: str,
    *,
    force_reply: bool = False,
) -> None:
    if not prompt_id:
        return
    try:
        await bot.edit_message_reply_markup(
            chat_id=chat_id,
            message_id=prompt_id,
            reply_markup=ui.prompt_state(text, style, force_reply=True if force_reply else None),
        )
    except Exception:
        log.debug("could not update name prompt chat=%s", chat_id, exc_info=True)


async def _settle_prompt(
    bot: Bot,
    chat_id: int,
    prompt_id: int | None,
    text: str,
    button: str,
    style: str,
    *,
    force_reply: bool = False,
) -> None:
    if not prompt_id:
        return
    markup = ui.prompt_state(button, style, force_reply=True if force_reply else None)
    try:
        await bot.edit_message_text(text, chat_id=chat_id, message_id=prompt_id, reply_markup=markup)
    except Exception:
        await _set_prompt(bot, chat_id, prompt_id, button, style, force_reply=force_reply)


async def _take_menu(message: Message | None) -> None:
    if not isinstance(message, Message) or not message.reply_markup:
        return
    try:
        await message.edit_reply_markup(reply_markup=ui.without_menu(message.reply_markup))
    except Exception:
        log.debug("could not move menu", exc_info=True)


async def _restore_menu(bot: Bot, chat_id: int, message_id: int | None, *, menu_only: bool) -> None:
    if menu_only and message_id:
        try:
            await bot.edit_message_reply_markup(
                chat_id=chat_id,
                message_id=message_id,
                reply_markup=ui.main_keyboard(),
            )
            return
        except Exception:
            log.debug("could not restore menu chat=%s", chat_id, exc_info=True)
    await rich.deliver_chat(
        bot,
        chat_id,
        rich.notice("Меню", "Выбери действие ниже."),
        reply_markup=ui.main_keyboard(),
    )


async def _notify_config_created(
    bot: Bot, mediator, user, *, kind: str, label: str, stored: str
) -> None:
    owners = await mediator.send(engine.OwnerChatsQuery())
    if not owners.chat_ids:
        return
    card = rich.config_notice(kind=kind, who=_user_label(user), label=label, stored=stored)
    for owner_chat in owners.chat_ids:
        try:
            await rich.deliver_chat(bot, owner_chat, card, reply_markup=ui.sync_keyboard())
        except Exception:
            log.exception("failed to notify owner chat=%s about config", owner_chat)


@asynccontextmanager
async def _frozen_menu(message: Message | None):
    original = message.reply_markup if message else None
    if message and original:
        try:
            await message.edit_reply_markup(reply_markup=ui.freeze(original))
        except Exception:
            log.debug("could not freeze keyboard", exc_info=True)
    try:
        yield
    finally:
        if message and original:
            try:
                await message.edit_reply_markup(reply_markup=original)
            except Exception:
                log.debug("could not restore keyboard", exc_info=True)


class AccessMiddleware(BaseMiddleware):
    def __init__(self, cfg: dict, mediator) -> None:
        super().__init__()
        self.cfg = cfg
        self.mediator = mediator

    async def __call__(self, handler, event, data):
        user = getattr(event, "from_user", None)
        chat = getattr(event, "chat", None)
        if chat is None and getattr(event, "message", None) is not None:
            chat = event.message.chat
        if not user or chat is None:
            return
        bot = data["bot"]
        if is_owner(user, self.cfg):
            if chat.type == "private":
                notices = await self.mediator.send(
                    engine.RememberOwnerCommand(user_id=user.id, chat_id=chat.id)
                )
                await _fanout(bot, self.mediator, notices)
            return await handler(event, data)
        access_view = await self.mediator.send(engine.ChatAccessQuery(chat_id=chat.id))
        status = access_view.status
        if status == "new":
            opened = await self.mediator.send(
                engine.OpenAccessCommand(
                    **_chat_fields(chat, user),
                    reopen_denied=False,
                )
            )
            await _fanout(bot, self.mediator, opened)
            status = opened.state
        if status == "approved":
            return await handler(event, data)
        if isinstance(event, CallbackQuery):
            text = "Жду подтверждения владельца" if status != "denied" else "Доступ закрыт"
            await event.answer(text, show_alert=True)
            return
        if status == "denied":
            await rich.deliver(
                event,
                rich.notice("Доступ закрыт", "Владелец не подтвердил доступ к этому чату."),
            )
        elif status == "created":
            await rich.deliver(
                event,
                rich.notice("Запрос отправлен", "Напишу, когда владелец подтвердит."),
            )
        else:
            await rich.deliver(
                event,
                rich.notice("Жду подтверждения", "Владелец ещё не открыл доступ."),
            )
        return


class ConfigForm(StatesGroup):
    name = State()


def build_router(cfg: dict, mediator) -> Router:
    router = Router(name="tg-bot")
    gate = AccessMiddleware(cfg, mediator)
    router.message.outer_middleware(gate)
    router.callback_query.outer_middleware(gate)

    def menu_for(_user=None) -> InlineKeyboardMarkup:
        return ui.main_keyboard()

    @router.my_chat_member()
    async def on_bot_added(event: ChatMemberUpdated):
        old = _member_status(event.old_chat_member)
        new = _member_status(event.new_chat_member)
        if event.chat.type == "private" or old not in _LEFT or new not in _JOINED:
            return
        try:
            if is_owner(event.from_user, cfg):
                await mediator.send(
                    engine.DecideAccessCommand(chat_id=event.chat.id, allow=True)
                )
                await rich.deliver_chat(
                    event.bot,
                    event.chat.id,
                    rich.notice("Доступ открыт"),
                    reply_markup=menu_for(event.from_user),
                )
                return
            opened = await mediator.send(
                engine.OpenAccessCommand(
                    **_chat_fields(event.chat, event.from_user),
                    reopen_denied=True,
                )
            )
            await _fanout(event.bot, mediator, opened)
            if opened.state == "approved":
                await rich.deliver_chat(
                    event.bot,
                    event.chat.id,
                    rich.notice("Доступ открыт", "Этот чат уже подтверждён."),
                    reply_markup=menu_for(None),
                )
            elif opened.state == "created":
                await rich.deliver_chat(
                    event.bot,
                    event.chat.id,
                    rich.notice("Запрос отправлен", "Напишу, когда владелец подтвердит."),
                )
        except Exception:
            log.exception("failed to handle bot add chat=%s", event.chat.id)

    @router.callback_query(F.data.startswith("access:"))
    async def on_access_decision(cb: CallbackQuery):
        if not is_owner(cb.from_user, cfg):
            await cb.answer("Только владелец", show_alert=True)
            return
        try:
            _, decision, raw_id = (cb.data or "").split(":", 2)
            chat_id = int(raw_id)
        except ValueError:
            await cb.answer("Не понял запрос", show_alert=True)
            return
        allow = decision == "ok"
        await mediator.send(engine.DecideAccessCommand(chat_id=chat_id, allow=allow))
        if allow:
            await cb.answer("Разрешил")
            note = rich.notice("Доступ открыт")
        else:
            await cb.answer("Отклонил")
            note = rich.notice("Доступ закрыт")
        if isinstance(cb.message, Message):
            try:
                await cb.message.edit_reply_markup(reply_markup=ui.outcome_keyboard(allowed=allow))
            except Exception:
                log.debug("could not settle access keyboard", exc_info=True)
            await rich.deliver(cb.message, note)
        try:
            if allow:
                await rich.deliver_chat(
                    cb.bot,
                    chat_id,
                    rich.notice("Доступ открыт", "Можно запрашивать конфиги."),
                    reply_markup=menu_for(None),
                )
            else:
                await rich.deliver_chat(
                    cb.bot,
                    chat_id,
                    rich.notice("Доступ закрыт", "Владелец не подтвердил доступ."),
                )
        except Exception:
            log.exception("could not message chat=%s after decision", chat_id)

    async def dismiss_picker(bot: Bot, chat_id: int, state: FSMContext) -> None:
        data = await state.get_data()
        await state.clear()
        await _delete_message(bot, chat_id, data.get("prompt_id"))

    async def begin_pick(
        cb: CallbackQuery,
        state: FSMContext,
        kind: str,
        *,
        profile: str | None = None,
        take_menu: bool = True,
    ) -> None:
        await cb.answer()
        if not isinstance(cb.message, Message):
            return
        data = await state.get_data()
        if data.get("prompt_id"):
            await _delete_message(cb.bot, cb.message.chat.id, data["prompt_id"])
        menu_message_id = data.get("menu_message_id", cb.message.message_id)
        menu_only = data.get("menu_only", True)
        if take_menu:
            kept = ui.without_menu(cb.message.reply_markup) if cb.message.reply_markup else None
            await _take_menu(cb.message)
            menu_message_id = cb.message.message_id
            menu_only = kept is None
        label = "Amnezia" if kind == "amnezia" else "VLESS"
        sent = await rich.deliver(
            cb.message,
            rich.device_prompt(label),
            reply_markup=ui.device_keyboard(kind),
        )
        await state.set_state(ConfigForm.name)
        payload = {
            "kind": kind,
            "prompt_id": sent.message_id,
            "menu_message_id": menu_message_id,
            "menu_only": menu_only,
            "force_reply": False,
        }
        payload["profile"] = profile or routing.default_profile_id(cfg)
        payload["stage"] = "device"
        await state.update_data(**payload)

    async def begin_profiles(cb: CallbackQuery, state: FSMContext, kind: str) -> None:
        await cb.answer()
        if not isinstance(cb.message, Message):
            return
        data = await state.get_data()
        if data.get("prompt_id"):
            await _delete_message(cb.bot, cb.message.chat.id, data["prompt_id"])
        kept = ui.without_menu(cb.message.reply_markup) if cb.message.reply_markup else None
        await _take_menu(cb.message)
        profiles = routing.list_profiles(cfg)
        default_id = routing.default_profile_id(cfg)
        sent = await rich.deliver(
            cb.message,
            rich.profile_chooser(kind=kind),
            reply_markup=ui.profile_keyboard(
                profiles, kind=kind, default_id=default_id
            ),
        )
        await state.set_state(ConfigForm.name)
        await state.update_data(
            kind=kind,
            prompt_id=sent.message_id,
            menu_message_id=cb.message.message_id,
            menu_only=kept is None,
            force_reply=False,
            profile=None,
            stage="profile",
        )

    @router.message(CommandStart())
    async def on_start(message: Message, state: FSMContext):
        await dismiss_picker(message.bot, message.chat.id, state)
        await rich.deliver(message, rich.welcome(), reply_markup=menu_for())

    @router.callback_query(F.data == "get_amnezia")
    async def on_get_amnezia(cb: CallbackQuery, state: FSMContext):
        await begin_profiles(cb, state, "amnezia")

    @router.callback_query(F.data == "get_vless")
    async def on_get_vless(cb: CallbackQuery, state: FSMContext):
        await begin_profiles(cb, state, "vless")

    @router.callback_query(F.data.startswith("vpn_profile:"))
    async def on_vpn_profile(cb: CallbackQuery, state: FSMContext):
        try:
            _, kind, profile = (cb.data or "").split(":", 2)
        except ValueError:
            await cb.answer()
            return
        if kind not in {"amnezia", "vless"}:
            await cb.answer()
            return
        info = routing.get_profile(profile, cfg)
        if not info:
            await cb.answer("Неизвестный режим", show_alert=True)
            return
        suggest = info.get("suggest_profile")
        if suggest and routing.get_profile(str(suggest), cfg):
            await cb.answer()
            if not isinstance(cb.message, Message):
                return
            data = await state.get_data()
            sent = await rich.deliver(
                cb.message,
                rich.profile_nudge(),
                reply_markup=ui.nudge_keyboard(
                    kind=kind, suggest_id=str(suggest), keep_id=profile
                ),
            )
            try:
                await cb.message.delete()
            except Exception:
                log.debug("could not delete profile picker", exc_info=True)
            await state.update_data(
                kind=kind,
                prompt_id=sent.message_id,
                profile=profile,
                force_reply=False,
                menu_message_id=data.get("menu_message_id"),
                menu_only=data.get("menu_only", True),
                stage="nudge",
            )
            return
        await begin_pick(cb, state, kind, profile=profile, take_menu=False)
        if isinstance(cb.message, Message):
            try:
                await cb.message.delete()
            except Exception:
                log.debug("could not delete profile picker", exc_info=True)

    @router.callback_query(F.data.startswith("vpn_nudge:"))
    async def on_vpn_nudge(cb: CallbackQuery, state: FSMContext):
        try:
            _, kind, profile = (cb.data or "").split(":", 2)
        except ValueError:
            await cb.answer()
            return
        if kind not in {"amnezia", "vless"} or not routing.get_profile(profile, cfg):
            await cb.answer("Неизвестный режим", show_alert=True)
            return
        await begin_pick(cb, state, kind, profile=profile, take_menu=False)
        if isinstance(cb.message, Message):
            try:
                await cb.message.delete()
            except Exception:
                log.debug("could not delete nudge", exc_info=True)

    status_ids: dict[int, int] = {}

    async def _status_card() -> rich.Card:
        view = await mediator.send(engine.VpnStatusQuery())
        return rich.status_card([(line.label, line.value, line.state) for line in view.lines])

    async def _show_status(cb: CallbackQuery, state: FSMContext) -> None:
        await cb.answer("Проверяю…")
        if not isinstance(cb.message, Message):
            return
        await dismiss_picker(cb.bot, cb.message.chat.id, state)
        card = await _status_card()
        chat_id = cb.message.chat.id
        current_id = cb.message.message_id
        if rich.is_status_message(cb.message) or status_ids.get(chat_id) == current_id:
            if await rich.replace(cb.message, card, reply_markup=cb.message.reply_markup):
                status_ids[chat_id] = current_id
                return
        known = status_ids.get(chat_id)
        if known and known != current_id:
            if await rich.replace_chat(cb.bot, chat_id, known, card):
                return
            status_ids.pop(chat_id, None)
        await _take_menu(cb.message)
        sent = await rich.deliver(cb.message, card, reply_markup=menu_for())
        status_ids[chat_id] = sent.message_id

    @router.callback_query(F.data == "status")
    async def on_status(cb: CallbackQuery, state: FSMContext):
        await _show_status(cb, state)

    @router.callback_query(F.data == "status_refresh")
    async def on_status_refresh(cb: CallbackQuery, state: FSMContext):
        await _show_status(cb, state)

    @router.callback_query(F.data == "sync_git")
    async def on_sync_git(cb: CallbackQuery, state: FSMContext):
        if not is_owner(cb.from_user, cfg):
            await cb.answer("Это только для владельца", show_alert=True)
            return
        await cb.answer("Синхронизирую…")
        if not isinstance(cb.message, Message):
            return
        await dismiss_picker(cb.bot, cb.message.chat.id, state)
        async with _frozen_menu(cb.message):
            result = await mediator.send(engine.SyncGitCommand())
        await _take_menu(cb.message)
        await rich.deliver(
            cb.message,
            rich.sync_result(ok=result.ok, note=result.note),
            reply_markup=menu_for(),
        )

    @router.callback_query(F.data == "proxy_help")
    async def on_proxy_help(cb: CallbackQuery, state: FSMContext):
        await cb.answer()
        if not isinstance(cb.message, Message):
            return
        await dismiss_picker(cb.bot, cb.message.chat.id, state)
        help_view = await mediator.send(engine.ProxyHelpQuery())
        await _take_menu(cb.message)
        await rich.deliver(
            cb.message,
            rich.proxy_card(help_view.url, help_view.copy_url),
            reply_markup=menu_for(),
            fallback_markup=ui.proxy_keyboard(help_view.copy_url, menu_for()),
        )

    @router.callback_query(F.data.startswith("px:"))
    async def on_proxy_snippet(cb: CallbackQuery, state: FSMContext):
        tool = (cb.data or "").split(":", 1)[-1]
        if tool not in {"check", "claude", "codex", "cursor"}:
            await cb.answer()
            return
        await cb.answer()
        if not isinstance(cb.message, Message):
            return
        await dismiss_picker(cb.bot, cb.message.chat.id, state)
        help_view = await mediator.send(engine.ProxyHelpQuery())
        await _take_menu(cb.message)
        await rich.deliver(
            cb.message,
            rich.snippet_card(tool, help_view.url),
            reply_markup=menu_for(),
        )

    async def issue(
        message: Message,
        name: str,
        kind: str,
        prompt_id: int | None,
        *,
        user,
        force_reply: bool,
        profile: str | None = None,
    ) -> None:
        await _set_prompt(
            message.bot, message.chat.id, prompt_id, "Создаю…", "primary", force_reply=force_reply
        )
        owner = _owner_login(user)
        chosen = profile or routing.default_profile_id(cfg)
        if kind == "vless":
            result = await mediator.send(
                engine.IssueVlessCommand(name=name, owner=owner, profile=chosen)
            )
        else:
            result = await mediator.send(
                engine.IssueAmneziaCommand(name=name, owner=owner, profile=chosen)
            )
        menu = menu_for()
        if not result.ok or not result.body:
            body = (
                "Не удалось создать VLESS."
                if kind == "vless"
                else "Не удалось создать конфиг."
            )
            await rich.deliver(message, rich.notice("Не вышло", body), reply_markup=menu)
            await _set_prompt(
                message.bot, message.chat.id, prompt_id, "Не вышло", "danger", force_reply=force_reply
            )
            return
        fname = ui.safe_filename(result.label)
        shown = f"{result.kind} «{html.escape(result.label)}»"
        menu_here = menu if result.applied else None
        qr_ok = bool(result.qr_ok)
        qr_src = result.link or result.body
        qr_png = None
        if qr_ok and qr_src:
            try:
                qr_png = qr.make_qr_png(qr_src)
            except Exception:
                log.warning("QR encode failed", exc_info=True)
                qr_ok = False
        sent = None
        try:
            card = rich.config_card(
                kind=result.kind,
                label=result.label,
                body=result.body,
                qr_png=qr_png,
                filename=fname,
                profile_label=result.profile_label,
                profile_description=result.profile_description,
                qr_ok=qr_ok,
                copy_ok=bool(result.copy_ok),
                deliver_as=result.deliver_as or "link",
                link=result.link or "",
                extra_json=result.extra_json or "",
            )
            sent = await rich.try_answer(message, card, reply_markup=menu_here)
        except Exception as exc:
            log.warning("could not build config card: %s", type(exc).__name__)
        if sent is None:
            if result.kind == "VLESS":
                caption = shown
                if result.profile_label:
                    caption += f"\nРежим: {html.escape(result.profile_label)}"
                caption += f"\n\n{html.escape(ui.VLESS_CONNECT_STEPS)}"
                if result.extra_json:
                    caption += f"\n\n{html.escape(ui.VLESS_DAILY_BY_APP)}"
                await message.answer(
                    f"{caption}\n\n<code>{html.escape(result.body)}</code>",
                    link_preview_options=NO_PREVIEW,
                    reply_markup=ui.vless_keyboard(),
                )
                if result.extra_json:
                    await message.answer_document(
                        BufferedInputFile(
                            result.extra_json.encode("utf-8"), filename=f"{fname}.json"
                        ),
                        caption="V2Box · вариант B — Custom JSON",
                    )
            else:
                caption = shown
                if result.profile_label:
                    caption += f"\nРежим: {html.escape(result.profile_label)}"
                if result.profile_description:
                    caption += f"\n{html.escape(result.profile_description)}"
                if not qr_ok:
                    caption += f"\n\n{html.escape(ui.AMNEZIA_FILE_STEPS)}"
                await message.answer_document(
                    BufferedInputFile(result.body.encode("utf-8"), filename=f"{fname}.conf"),
                    caption=caption[:1024],
                    reply_markup=ui.amnezia_keyboard(),
                )
            if qr_ok and qr_png:
                await message.answer_photo(
                    BufferedInputFile(qr_png, filename=f"{fname}.png"),
                    caption="QR для приложения",
                    reply_markup=menu_here,
                )
            elif menu_here is not None:
                await message.answer("✅ Готово.", reply_markup=menu_here)
        if result.applied:
            await _settle_prompt(
                message.bot,
                message.chat.id,
                prompt_id,
                shown,
                "Готово",
                "success",
                force_reply=force_reply,
            )
            await _notify_config_created(
                message.bot,
                mediator,
                user,
                kind=result.kind,
                label=result.label,
                stored=result.stored,
            )
        else:
            await rich.deliver(
                message,
                rich.notice("Не применилось", "Конфиг создан, но Xray его не принял."),
                reply_markup=menu,
            )
            await _set_prompt(
                message.bot,
                message.chat.id,
                prompt_id,
                "Не применилось",
                "danger",
                force_reply=force_reply,
            )

    @router.callback_query(F.data.startswith("dev:"))
    async def on_device(cb: CallbackQuery, state: FSMContext):
        try:
            _, kind, choice = (cb.data or "").split(":", 2)
        except ValueError:
            await cb.answer()
            return
        if kind not in {"amnezia", "vless"}:
            await cb.answer()
            return
        await cb.answer()
        if not isinstance(cb.message, Message):
            return
        data = await state.get_data()
        if choice == "custom":
            label = "Amnezia" if kind == "amnezia" else "VLESS"
            sent = await rich.deliver(
                cb.message,
                rich.name_prompt(label),
                reply_markup=ui.name_keyboard(),
            )
            try:
                await cb.message.delete()
            except Exception:
                log.debug("could not delete device picker", exc_info=True)
                try:
                    await cb.message.edit_reply_markup(reply_markup=None)
                except Exception:
                    log.debug("could not clear device picker", exc_info=True)
            await state.set_state(ConfigForm.name)
            await state.update_data(
                kind=kind,
                prompt_id=sent.message_id,
                force_reply=True,
                menu_message_id=data.get("menu_message_id"),
                menu_only=data.get("menu_only", True),
                profile=data.get("profile"),
                stage="name",
            )
            return
        if choice not in {"iPhone", "Android", "Mac"}:
            return
        profile = data.get("profile")
        await state.clear()
        await issue(
            cb.message,
            choice,
            kind,
            cb.message.message_id,
            user=cb.from_user,
            force_reply=False,
            profile=profile,
        )

    @router.message(ConfigForm.name, F.text)
    async def on_name(message: Message, state: FSMContext):
        name = (message.text or "").strip()[:50]
        if not name:
            await rich.deliver(
                message,
                rich.notice("Имя пустое", "Напиши ещё раз или нажми «Отмена»."),
            )
            return
        data = await state.get_data()
        stage = data.get("stage") or "device"
        # Profile/nudge screens use the same FSM state; ignore free text there.
        if stage in {"profile", "nudge"}:
            return
        await state.clear()
        kind = _prompt_kind(message.reply_to_message) or data.get("kind") or "amnezia"
        prompt_id = data.get("prompt_id")
        if _prompt_kind(message.reply_to_message) and message.reply_to_message:
            prompt_id = message.reply_to_message.message_id
        await issue(
            message,
            name,
            kind,
            prompt_id,
            user=message.from_user,
            force_reply=bool(data.get("force_reply")),
            profile=data.get("profile"),
        )

    @router.callback_query(F.data == "cancel_name")
    async def on_cancel_name(cb: CallbackQuery, state: FSMContext):
        data = await state.get_data()
        await state.clear()
        await cb.answer("Отменил")
        if not isinstance(cb.message, Message):
            return
        await _delete_message(cb.bot, cb.message.chat.id, cb.message.message_id)
        await _restore_menu(
            cb.bot,
            cb.message.chat.id,
            data.get("menu_message_id"),
            menu_only=bool(data.get("menu_only", True)),
        )

    @router.message(F.text, StateFilter(None))
    async def on_plain_text(message: Message):
        if (message.text or "").startswith("/"):
            return
        await rich.deliver(
            message,
            rich.notice("Нужна кнопка", "Нажми «Конфиг Amnezia» или «Конфиг VLESS»."),
            reply_markup=menu_for(),
        )

    return router


async def main() -> None:
    cfg = load_cfg()
    bot = Bot(token=cfg["TG_BOT_TOKEN"], default=DefaultBotProperties(parse_mode="HTML"))
    dp = Dispatcher(storage=MemoryStorage())
    store = access.Store(Path(cfg["ACCESS_PATH"]))
    mediator = engine.build_mediator(cfg, store)
    dp.include_router(build_router(cfg, mediator))
    log.info("starting bot, owners=%s", sorted(allowed_set(cfg["TG_WHITELIST"])))
    await dp.start_polling(
        bot,
        allowed_updates=["message", "callback_query", "my_chat_member"],
    )


if __name__ == "__main__":
    asyncio.run(main())
