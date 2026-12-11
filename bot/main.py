"""Telegram bot for the unlock VPN: AmneziaWG and VLESS configs, plus status.

Owners listed in TG_WHITELIST are allowed immediately. Anyone else can use the
bot only after an owner confirms that it was added to their chat.
"""
from __future__ import annotations

import asyncio
import html
import logging
import os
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
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    LinkPreviewOptions,
    Message,
)

import access
import amnezia
import git_sync
import qr
import reload as wg_reload
import status as status_mod
import vless

logging.basicConfig(
    level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s"
)
log = logging.getLogger("tg-bot")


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


def keyboard_for(user, cfg: dict) -> InlineKeyboardMarkup:
    return main_keyboard(admin=is_owner(user, cfg))


_JOINED = {"member", "administrator", "restricted"}
_LEFT = {"left", "kicked"}


def _member_status(member) -> str:
    status = member.status
    return status.value if hasattr(status, "value") else str(status)


def _chat_info(chat, user) -> dict:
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


def _request_text(info: dict) -> str:
    kind = "личный чат" if info.get("chat_type") == "private" else "группу"
    who = html.escape(info.get("added_by") or "неизвестно")
    title = html.escape(str(info.get("title") or info["chat_id"]))
    return (
        f"Бота добавили в {kind}.\n"
        f"Чат: {title}\n"
        f"Кто: {who}\n"
        f"id: <code>{info['chat_id']}</code>"
    )


def _decision_keyboard(chat_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="Разрешить", callback_data=f"access:ok:{chat_id}"),
                InlineKeyboardButton(text="Отклонить", callback_data=f"access:no:{chat_id}"),
            ]
        ]
    )


async def _notify_owners(bot, store: access.Store) -> None:
    pending = await asyncio.to_thread(store.unnotified)
    owners = await asyncio.to_thread(store.admin_chat_ids)
    if not owners:
        return
    for info in pending:
        sent = False
        for owner_chat in owners:
            try:
                await bot.send_message(
                    owner_chat,
                    _request_text(info),
                    reply_markup=_decision_keyboard(int(info["chat_id"])),
                )
                sent = True
            except Exception:  # noqa: BLE001
                log.exception("failed to notify owner chat=%s", owner_chat)
        if sent:
            await asyncio.to_thread(store.mark_notified, int(info["chat_id"]))


async def _ask_access(bot, store: access.Store, chat, user, *, reopen_denied: bool) -> str:
    info = _chat_info(chat, user)
    state = await asyncio.to_thread(store.open_request, info, reopen_denied=reopen_denied)
    if state == "created":
        await _notify_owners(bot, store)
    return state


class AccessMiddleware(BaseMiddleware):
    def __init__(self, cfg: dict, store: access.Store) -> None:
        super().__init__()
        self.cfg = cfg
        self.store = store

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
                await asyncio.to_thread(self.store.remember_admin, user.id, chat.id)
                await _notify_owners(bot, self.store)
            return await handler(event, data)
        state = await asyncio.to_thread(self.store.status, chat.id)
        if state == "approved":
            return await handler(event, data)
        if state == "new":
            state = await _ask_access(bot, self.store, chat, user, reopen_denied=False)
        if isinstance(event, CallbackQuery):
            text = "Жду подтверждения владельца" if state != "denied" else "Доступ закрыт"
            await event.answer(text, show_alert=True)
            return
        if state == "denied":
            await event.answer("Владелец не подтвердил доступ к этому чату.")
        elif state == "created":
            await event.answer("Запрос отправлен владельцу. Напишу, когда он подтвердит.")
        else:
            await event.answer("Жду подтверждения владельца.")
        return


class ConfigForm(StatesGroup):
    name = State()


def safe_filename(name: str) -> str:
    cleaned = "".join(c if c.isalnum() else "_" for c in name).strip("_")
    return cleaned or "config"


def main_keyboard(*, admin: bool) -> InlineKeyboardMarkup:
    rows = [
        [InlineKeyboardButton(text="Конфиг Amnezia", callback_data="get_amnezia")],
        [InlineKeyboardButton(text="Конфиг VLESS", callback_data="get_vless")],
        [InlineKeyboardButton(text="Статус", callback_data="status")],
        [InlineKeyboardButton(text="Подключиться к proxy", callback_data="proxy_help")],
    ]
    if admin:
        rows.append([InlineKeyboardButton(text="Синхронизировать с git", callback_data="sync_git")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def proxy_help_text(cfg: dict) -> str:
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
    return (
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


SYNC_HINT = "Чтобы конфиг пережил следующий деплой, нажми «Синхронизировать с git»."

VLESS_APPS = (
    "\n\nПриложения:\n"
    'iPhone — <a href="https://apps.apple.com/app/v2box-v2ray-client/id6446814690">V2Box</a>\n'
    'Android — <a href="https://github.com/2dust/v2rayNG/releases/latest">v2rayNG</a>\n\n'
    "Поставь приложение, затем вставь ссылку или отсканируй QR."
)

NO_PREVIEW = LinkPreviewOptions(is_disabled=True)

AMNEZIA_APPS = (
    "\n\nПриложения:\n"
    'iPhone — <a href="https://apps.apple.com/app/amneziawg/id6478942365">AmneziaWG</a>\n'
    'Android — <a href="https://play.google.com/store/apps/details?id=org.amnezia.awg">AmneziaWG</a>\n\n'
    "Импортируй файл или отсканируй QR."
)


def _name_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[[InlineKeyboardButton(text="Отмена", callback_data="cancel_name")]]
    )


async def issue_vless(message: Message, name: str, cfg: dict, state: FSMContext | None = None) -> None:
    path = Path(cfg["VLESS_CLIENTS_PATH"])
    try:
        client = await asyncio.to_thread(vless.add_client, path, name)
        link = vless.share_link(client, cfg)
    except vless.NameTaken:
        if state is not None:
            await state.set_state(ConfigForm.name)
            await state.update_data(kind="vless")
        await message.answer(
            f"Имя «{html.escape(name)}» уже занято. Пришли другое.",
            reply_markup=_name_keyboard(),
        )
        return
    except Exception as e:  # noqa: BLE001
        if state is not None:
            await state.clear()
        log.exception("vless add_client failed")
        await message.answer(f"❌ Не удалось создать VLESS: {e}")
        return
    if state is not None:
        await state.clear()
    try:
        await asyncio.to_thread(vless.render, cfg)
    except Exception as e:  # noqa: BLE001
        log.exception("vless render failed")
        await message.answer(
            f"❌ Клиент записан, но конфиг Xray не собрался: {e}\n"
            f"<code>{html.escape(link)}</code>"
        )
        return

    fname = safe_filename(name)
    await message.answer(
        f"VLESS «{html.escape(name)}»\n<code>{html.escape(link)}</code>{VLESS_APPS}",
        link_preview_options=NO_PREVIEW,
    )
    await message.answer_photo(
        BufferedInputFile(qr.make_qr_png(link), filename=f"{fname}.png"),
        caption="QR — отсканируй в V2Box",
    )
    await message.answer("Перезапускаю VLESS, чтобы применить клиента…")
    ok, note = await wg_reload.reload_xray()
    if ok:
        await message.answer(
            "✅ Готово, можно подключаться.\n" + SYNC_HINT,
            reply_markup=keyboard_for(message.from_user, cfg),
        )
    else:
        await message.answer(
            f"⚠️ Клиент записан, но Xray не перезапустился: {note}\n"
            "Перезапусти вручную: docker restart xray\n" + SYNC_HINT,
            reply_markup=keyboard_for(message.from_user, cfg),
        )


async def issue_config(message: Message, name: str, cfg: dict) -> None:
    wg_json = Path(cfg["WG_JSON_PATH"])
    try:
        result = await asyncio.to_thread(amnezia.add_client, wg_json, name)
    except Exception as e:  # noqa: BLE001
        log.exception("add_client failed")
        await message.answer(f"❌ Не удалось создать конфиг: {e}")
        return

    conf = amnezia.export_config(result["server"], result["client"], cfg["values"])
    fname = safe_filename(name)
    await message.answer_document(
        BufferedInputFile(conf.encode("utf-8"), filename=f"{fname}.conf"),
        caption=(
            f"Конфиг «{html.escape(name)}» · {result['client']['address']}"
            f"{AMNEZIA_APPS}"
        ),
    )
    await message.answer_photo(
        BufferedInputFile(qr.make_qr_png(conf), filename=f"{fname}.png"),
        caption="QR — отсканируй в Amnezia",
    )
    await message.answer("Перезапускаю VPN, чтобы применить новый пир…")
    ok, note = await wg_reload.reload_wg()
    if ok:
        await message.answer(
            "✅ Готово, пир активен — можно подключаться.\n" + SYNC_HINT,
            reply_markup=keyboard_for(message.from_user, cfg),
        )
    else:
        await message.answer(
            f"⚠️ Пир записан, но VPN не перезапустился: {note}\n"
            "Перезапусти вручную: docker restart amnezia-wg-easy",
            reply_markup=keyboard_for(message.from_user, cfg),
        )


def welcome(user, cfg: dict) -> str:
    lines = [
        "Привет! Я выдаю конфиги Amnezia и VLESS.",
        "",
        "«Конфиг Amnezia» — файл и QR для AmneziaWG.",
        "«Конфиг VLESS» — ссылка и QR для V2Box.",
    ]
    if is_owner(user, cfg):
        lines.append("«Синхронизировать с git» — сохранить новые конфиги в репозиторий.")
    return "\n".join(lines)


def build_router(cfg: dict, store: access.Store) -> Router:
    router = Router(name="tg-bot")
    gate = AccessMiddleware(cfg, store)
    router.message.outer_middleware(gate)
    router.callback_query.outer_middleware(gate)

    @router.my_chat_member()
    async def on_bot_added(event: ChatMemberUpdated):
        old = _member_status(event.old_chat_member)
        new = _member_status(event.new_chat_member)
        if event.chat.type == "private" or old not in _LEFT or new not in _JOINED:
            return
        try:
            if is_owner(event.from_user, cfg):
                await asyncio.to_thread(store.approve, event.chat.id)
                await event.bot.send_message(
                    event.chat.id,
                    "Доступ открыт.",
                    reply_markup=keyboard_for(event.from_user, cfg),
                )
                return
            state = await _ask_access(
                event.bot, store, event.chat, event.from_user, reopen_denied=True
            )
            if state == "approved":
                await event.bot.send_message(
                    event.chat.id,
                    "Доступ к этому чату уже открыт.",
                    reply_markup=keyboard_for(None, cfg),
                )
            elif state == "created":
                await event.bot.send_message(
                    event.chat.id,
                    "Запрос отправлен владельцу. Напишу, когда он подтвердит.",
                )
        except Exception:  # noqa: BLE001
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
        if decision == "ok":
            await asyncio.to_thread(store.approve, chat_id)
            await cb.answer("Разрешил")
            note = "✅ Доступ открыт"
        else:
            await asyncio.to_thread(store.deny, chat_id)
            await cb.answer("Отклонил")
            note = "❌ Доступ закрыт"
        if cb.message:
            await cb.message.edit_reply_markup(reply_markup=None)
            await cb.message.answer(note)
        try:
            if decision == "ok":
                await cb.bot.send_message(
                    chat_id,
                    "Владелец подтвердил доступ.",
                    reply_markup=keyboard_for(None, cfg),
                )
            else:
                await cb.bot.send_message(chat_id, "Владелец не подтвердил доступ.")
        except Exception:  # noqa: BLE001
            log.exception("could not message chat=%s after decision", chat_id)

    @router.message(CommandStart())
    async def on_start(message: Message):
        await message.answer(welcome(message.from_user, cfg), reply_markup=keyboard_for(message.from_user, cfg))

    async def ask_name(cb: CallbackQuery, state: FSMContext, kind: str) -> None:
        await cb.answer()
        if not cb.message:
            return
        await state.set_state(ConfigForm.name)
        await state.update_data(kind=kind)
        label = "Amnezia" if kind == "amnezia" else "VLESS"
        await cb.message.answer(
            f"Как назвать устройство для {label}? Пришли имя текстом.",
            reply_markup=_name_keyboard(),
        )

    @router.callback_query(F.data == "get_amnezia")
    async def on_get_amnezia(cb: CallbackQuery, state: FSMContext):
        await ask_name(cb, state, "amnezia")

    @router.callback_query(F.data == "get_vless")
    async def on_get_vless(cb: CallbackQuery, state: FSMContext):
        await ask_name(cb, state, "vless")

    @router.callback_query(F.data == "status")
    async def on_status(cb: CallbackQuery):
        await cb.answer()
        if not cb.message:
            return
        await cb.message.answer("Проверяю…")
        await cb.message.answer(
            await status_mod.build_status(cfg),
            reply_markup=keyboard_for(cb.from_user, cfg),
        )

    @router.callback_query(F.data == "sync_git")
    async def on_sync_git(cb: CallbackQuery):
        if not is_owner(cb.from_user, cfg):
            await cb.answer("Это только для владельца", show_alert=True)
            return
        await cb.answer()
        if not cb.message:
            return
        await cb.message.answer("Синхронизирую конфиги в git…")
        ok, note = await git_sync.sync(cfg)
        await cb.message.answer(
            ("✅ " if ok else "⚠️ ") + note,
            reply_markup=keyboard_for(cb.from_user, cfg),
        )

    @router.callback_query(F.data == "proxy_help")
    async def on_proxy_help(cb: CallbackQuery):
        await cb.answer()
        if not cb.message:
            return
        await cb.message.answer(proxy_help_text(cfg), reply_markup=keyboard_for(cb.from_user, cfg))

    @router.message(ConfigForm.name, F.text)
    async def on_name(message: Message, state: FSMContext):
        data = await state.get_data()
        name = (message.text or "").strip()[:50]
        if not name:
            await message.answer("Имя пустое. Пришли другое.", reply_markup=_name_keyboard())
            return
        if data.get("kind") == "vless":
            await issue_vless(message, name, cfg, state)
        else:
            await state.clear()
            await issue_config(message, name, cfg)

    @router.callback_query(F.data == "cancel_name")
    async def on_cancel_name(cb: CallbackQuery, state: FSMContext):
        await cb.answer()
        await state.clear()
        if cb.message:
            await cb.message.answer("Ок, отменил.", reply_markup=keyboard_for(cb.from_user, cfg))

    @router.message(F.text, StateFilter(None))
    async def on_plain_text(message: Message):
        if (message.text or "").startswith("/"):
            return
        await message.answer(
            "Нажми «Конфиг Amnezia» или «Конфиг VLESS».",
            reply_markup=keyboard_for(message.from_user, cfg),
        )

    return router


async def main() -> None:
    cfg = load_cfg()
    bot = Bot(token=cfg["TG_BOT_TOKEN"], default=DefaultBotProperties(parse_mode="HTML"))
    dp = Dispatcher(storage=MemoryStorage())
    store = access.Store(Path(cfg["ACCESS_PATH"]))
    dp.include_router(build_router(cfg, store))
    log.info("starting bot, owners=%s", sorted(allowed_set(cfg["TG_WHITELIST"])))
    await dp.start_polling(
        bot,
        allowed_updates=["message", "callback_query", "my_chat_member"],
    )


if __name__ == "__main__":
    asyncio.run(main())
