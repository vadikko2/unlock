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
        text = ui.request_text(
            chat_type=notice.chat_type,
            title=notice.title,
            added_by=notice.added_by,
            chat_id=notice.chat_id,
        )
        markup = ui.decision_keyboard(notice.chat_id)
        for owner_chat in notices.owner_chat_ids:
            try:
                await bot.send_message(owner_chat, text, reply_markup=markup)
                sent = True
            except Exception:
                log.exception("failed to notify owner chat=%s", owner_chat)
        if sent:
            await mediator.send(engine.MarkNotifiedCommand(chat_id=notice.chat_id))


async def _set_prompt(bot: Bot, chat_id: int, prompt_id: int | None, text: str, style: str) -> None:
    if not prompt_id:
        return
    try:
        await bot.edit_message_reply_markup(
            chat_id=chat_id,
            message_id=prompt_id,
            reply_markup=ui.prompt_state(text, style),
        )
    except Exception:
        log.debug("could not update name prompt chat=%s", chat_id, exc_info=True)


async def _notify_config_created(bot: Bot, mediator, user, *, kind: str, label: str) -> None:
    owners = await mediator.send(engine.OwnerChatsQuery())
    if not owners.chat_ids:
        return
    text = (
        f"Новый конфиг {html.escape(kind)}.\n"
        f"Кто: {html.escape(_user_label(user))}\n"
        f"Имя: {html.escape(label)}\n"
        "Нужно синхронизировать с git."
    )
    for owner_chat in owners.chat_ids:
        try:
            await bot.send_message(owner_chat, text, reply_markup=ui.sync_keyboard())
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
            await event.answer("Владелец не подтвердил доступ к этому чату.")
        elif status == "created":
            await event.answer("Запрос отправлен владельцу. Напишу, когда он подтвердит.")
        else:
            await event.answer("Жду подтверждения владельца.")
        return


class ConfigForm(StatesGroup):
    name = State()


def build_router(cfg: dict, mediator) -> Router:
    router = Router(name="tg-bot")
    gate = AccessMiddleware(cfg, mediator)
    router.message.outer_middleware(gate)
    router.callback_query.outer_middleware(gate)

    def menu_for(user) -> InlineKeyboardMarkup:
        return ui.main_keyboard(admin=is_owner(user, cfg))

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
                await event.bot.send_message(
                    event.chat.id,
                    "Доступ открыт.",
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
                await event.bot.send_message(
                    event.chat.id,
                    "Доступ к этому чату уже открыт.",
                    reply_markup=menu_for(None),
                )
            elif opened.state == "created":
                await event.bot.send_message(
                    event.chat.id,
                    "Запрос отправлен владельцу. Напишу, когда он подтвердит.",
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
            note = "✅ Доступ открыт"
        else:
            await cb.answer("Отклонил")
            note = "❌ Доступ закрыт"
        if isinstance(cb.message, Message):
            try:
                await cb.message.edit_reply_markup(reply_markup=ui.outcome_keyboard(allowed=allow))
            except Exception:
                log.debug("could not settle access keyboard", exc_info=True)
            await cb.message.answer(note)
        try:
            if allow:
                await cb.bot.send_message(
                    chat_id,
                    "Владелец подтвердил доступ.",
                    reply_markup=menu_for(None),
                )
            else:
                await cb.bot.send_message(chat_id, "Владелец не подтвердил доступ.")
        except Exception:
            log.exception("could not message chat=%s after decision", chat_id)

    @router.message(CommandStart())
    async def on_start(message: Message, state: FSMContext):
        await state.clear()
        await message.answer(
            ui.welcome(admin=is_owner(message.from_user, cfg)),
            reply_markup=menu_for(message.from_user),
        )

    async def ask_name(cb: CallbackQuery, state: FSMContext, kind: str) -> None:
        await cb.answer()
        if not isinstance(cb.message, Message):
            return
        label = "Amnezia" if kind == "amnezia" else "VLESS"
        sent = await cb.message.answer(
            f"Как назвать устройство для {label}?\nНапиши имя ответом на это сообщение.",
            reply_markup=ui.name_keyboard(),
        )
        await state.set_state(ConfigForm.name)
        await state.update_data(kind=kind, prompt_id=sent.message_id)

    @router.callback_query(F.data == "get_amnezia")
    async def on_get_amnezia(cb: CallbackQuery, state: FSMContext):
        await ask_name(cb, state, "amnezia")

    @router.callback_query(F.data == "get_vless")
    async def on_get_vless(cb: CallbackQuery, state: FSMContext):
        await ask_name(cb, state, "vless")

    @router.callback_query(F.data == "status")
    async def on_status(cb: CallbackQuery):
        await cb.answer()
        if not isinstance(cb.message, Message):
            return
        restore = menu_for(cb.from_user)
        async with _frozen_menu(cb.message):
            await cb.message.answer("Проверяю…")
            view = await mediator.send(engine.VpnStatusQuery())
            await cb.message.answer(view.text, reply_markup=restore)

    @router.callback_query(F.data == "sync_git")
    async def on_sync_git(cb: CallbackQuery):
        if not is_owner(cb.from_user, cfg):
            await cb.answer("Это только для владельца", show_alert=True)
            return
        await cb.answer()
        if not isinstance(cb.message, Message):
            return
        restore = menu_for(cb.from_user)
        async with _frozen_menu(cb.message):
            await cb.message.answer("Синхронизирую конфиги в git…")
            result = await mediator.send(engine.SyncGitCommand())
            await cb.message.answer(
                ("✅ " if result.ok else "⚠️ ") + result.note,
                reply_markup=restore,
            )

    @router.callback_query(F.data == "proxy_help")
    async def on_proxy_help(cb: CallbackQuery):
        await cb.answer()
        if not isinstance(cb.message, Message):
            return
        restore = menu_for(cb.from_user)
        async with _frozen_menu(cb.message):
            help_view = await mediator.send(engine.ProxyHelpQuery())
            await cb.message.answer(
                help_view.text,
                reply_markup=ui.attach_copy(restore, help_view.copy_url),
            )

    async def issue(message: Message, name: str, kind: str, prompt_id: int | None) -> None:
        await _set_prompt(message.bot, message.chat.id, prompt_id, "Создаю…", "primary")
        if kind == "vless":
            result = await mediator.send(engine.IssueVlessCommand(name=name))
        else:
            result = await mediator.send(engine.IssueAmneziaCommand(name=name))
        if not result.ok or not result.body:
            fail = "❌ Не удалось создать VLESS." if kind == "vless" else "❌ Не удалось создать конфиг."
            await message.answer(fail)
            await _set_prompt(message.bot, message.chat.id, prompt_id, "Не вышло", "danger")
            return
        fname = ui.safe_filename(result.label)
        if result.kind == "VLESS":
            await message.answer(
                f"VLESS «{html.escape(result.label)}»\n"
                f"<code>{html.escape(result.body)}</code>\n\n"
                "Поставь приложение, вставь ссылку или отсканируй QR.",
                link_preview_options=NO_PREVIEW,
                reply_markup=ui.vless_keyboard(result.body),
            )
            await message.answer_photo(
                BufferedInputFile(qr.make_qr_png(result.body), filename=f"{fname}.png"),
                caption="QR — отсканируй в V2Rage",
            )
        else:
            await message.answer_document(
                BufferedInputFile(result.body.encode("utf-8"), filename=f"{fname}.conf"),
                caption=f"Конфиг «{html.escape(result.label)}»\nИмпортируй файл или отсканируй QR.",
                reply_markup=ui.amnezia_keyboard(),
            )
            await message.answer_photo(
                BufferedInputFile(qr.make_qr_png(result.body), filename=f"{fname}.png"),
                caption="QR — отсканируй в Amnezia",
            )
        if result.applied:
            await message.answer("✅ Готово.", reply_markup=menu_for(message.from_user))
            await _notify_config_created(
                message.bot, mediator, message.from_user, kind=result.kind, label=result.label
            )
            await _set_prompt(message.bot, message.chat.id, prompt_id, "Готово", "success")
        else:
            await message.answer("❌ Не удалось применить VLESS.")
            await _set_prompt(message.bot, message.chat.id, prompt_id, "Не применилось", "danger")

    @router.message(ConfigForm.name, F.text)
    async def on_name(message: Message, state: FSMContext):
        data = await state.get_data()
        await state.clear()
        kind = _prompt_kind(message.reply_to_message) or data.get("kind") or "amnezia"
        prompt_id = data.get("prompt_id")
        if _prompt_kind(message.reply_to_message) and message.reply_to_message:
            prompt_id = message.reply_to_message.message_id
        name = (message.text or "").strip()[:50]
        if not name:
            await message.answer("Имя пустое. Нажми кнопку конфига ещё раз.")
            await _set_prompt(message.bot, message.chat.id, prompt_id, "Отмена", "danger")
            return
        await issue(message, name, kind, prompt_id)

    @router.callback_query(F.data == "cancel_name")
    async def on_cancel_name(cb: CallbackQuery, state: FSMContext):
        await state.clear()
        await cb.answer("Отменил")
        if isinstance(cb.message, Message):
            chat_id = cb.message.chat.id
            try:
                await cb.message.delete()
            except Exception:
                log.debug("could not delete name prompt", exc_info=True)
            await cb.bot.send_message(chat_id, "Ок, отменил.", reply_markup=menu_for(cb.from_user))

    @router.message(F.text, StateFilter(None))
    async def on_plain_text(message: Message):
        if (message.text or "").startswith("/"):
            return
        await message.answer(
            "Нажми «Конфиг Amnezia» или «Конфиг VLESS».",
            reply_markup=menu_for(message.from_user),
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
