"""Telegram bot for the unlock VPN: AmneziaWG and VLESS configs, plus status.

Whitelist-only. Runs with long polling, no webhook.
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
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
)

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


class WhitelistMiddleware(BaseMiddleware):
    def __init__(self, allowed: set[str]) -> None:
        super().__init__()
        self.allowed = allowed

    async def __call__(self, handler, event, data):
        user = getattr(event, "from_user", None)
        if not user:
            return
        username = (getattr(user, "username", None) or "").lower()
        if username in self.allowed or str(user.id) in self.allowed:
            return await handler(event, data)
        log.info("ignored non-whitelisted user id=%s username=%s", user.id, username)
        return


class ConfigForm(StatesGroup):
    name = State()


def safe_filename(name: str) -> str:
    cleaned = "".join(c if c.isalnum() else "_" for c in name).strip("_")
    return cleaned or "config"


def main_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="Конфиг Amnezia", callback_data="get_amnezia")],
            [InlineKeyboardButton(text="Конфиг VLESS", callback_data="get_vless")],
            [InlineKeyboardButton(text="Статус", callback_data="status")],
            [InlineKeyboardButton(text="Подключиться к proxy", callback_data="proxy_help")],
            [InlineKeyboardButton(text="Синхронизировать с git", callback_data="sync_git")],
        ]
    )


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


async def issue_vless(message: Message, name: str, cfg: dict) -> None:
    path = Path(cfg["VLESS_CLIENTS_PATH"])
    try:
        client = await asyncio.to_thread(vless.add_client, path, name)
        link = vless.share_link(client, cfg)
    except Exception as e:  # noqa: BLE001
        log.exception("vless add_client failed")
        await message.answer(f"❌ Не удалось создать VLESS: {e}")
        return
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
        f"VLESS «{html.escape(name)}»\n<code>{html.escape(link)}</code>"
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
            reply_markup=main_keyboard(),
        )
    else:
        await message.answer(
            f"⚠️ Клиент записан, но Xray не перезапустился: {note}\n"
            "Перезапусти вручную: docker restart xray\n" + SYNC_HINT,
            reply_markup=main_keyboard(),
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
        caption=f"Конфиг «{html.escape(name)}» · {result['client']['address']}",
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
            reply_markup=main_keyboard(),
        )
    else:
        await message.answer(
            f"⚠️ Пир записан, но VPN не перезапустился: {note}\n"
            "Перезапусти вручную: docker restart amnezia-wg-easy",
            reply_markup=main_keyboard(),
        )


def build_router(cfg: dict) -> Router:
    router = Router(name="tg-bot")
    allowed = allowed_set(cfg["TG_WHITELIST"])
    router.message.outer_middleware(WhitelistMiddleware(allowed))
    router.callback_query.outer_middleware(WhitelistMiddleware(allowed))

    kb = main_keyboard()

    @router.message(CommandStart())
    async def on_start(message: Message):
        await message.answer(
            "Привет! Я выдаю конфиги Amnezia и VLESS и показываю статус VPN.\n\n"
            "«Конфиг Amnezia» — файл и QR для AmneziaWG.\n"
            "«Конфиг VLESS» — ссылка и QR для V2Box.\n"
            "«Синхронизировать с git» — сохранить новые конфиги в репозиторий.",
            reply_markup=kb,
        )

    async def ask_name(cb: CallbackQuery, state: FSMContext, kind: str) -> None:
        await cb.answer()
        if not cb.message:
            return
        await state.set_state(ConfigForm.name)
        await state.update_data(kind=kind)
        label = "Amnezia" if kind == "amnezia" else "VLESS"
        await cb.message.answer(
            f"Как назвать устройство для {label}? Пришли имя текстом.",
            reply_markup=InlineKeyboardMarkup(
                inline_keyboard=[
                    [InlineKeyboardButton(text="Отмена", callback_data="cancel_name")],
                ]
            ),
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
        await cb.message.answer(await status_mod.build_status(cfg), reply_markup=kb)

    @router.callback_query(F.data == "sync_git")
    async def on_sync_git(cb: CallbackQuery):
        await cb.answer()
        if not cb.message:
            return
        await cb.message.answer("Синхронизирую конфиги в git…")
        ok, note = await git_sync.sync(cfg)
        await cb.message.answer(("✅ " if ok else "⚠️ ") + note, reply_markup=kb)

    @router.callback_query(F.data == "proxy_help")
    async def on_proxy_help(cb: CallbackQuery):
        await cb.answer()
        if not cb.message:
            return
        await cb.message.answer(proxy_help_text(cfg), reply_markup=kb)

    @router.message(ConfigForm.name, F.text)
    async def on_name(message: Message, state: FSMContext):
        data = await state.get_data()
        await state.clear()
        name = (message.text or "").strip()[:50]
        if not name:
            await message.answer("Имя пустое. Нажми кнопку конфига ещё раз.")
            return
        if data.get("kind") == "vless":
            await issue_vless(message, name, cfg)
        else:
            await issue_config(message, name, cfg)

    @router.callback_query(F.data == "cancel_name")
    async def on_cancel_name(cb: CallbackQuery, state: FSMContext):
        await cb.answer()
        await state.clear()
        if cb.message:
            await cb.message.answer("Ок, отменил.", reply_markup=kb)

    @router.message(F.text, StateFilter(None))
    async def on_plain_text(message: Message):
        if (message.text or "").startswith("/"):
            return
        await message.answer(
            "Нажми «Конфиг Amnezia» или «Конфиг VLESS».",
            reply_markup=kb,
        )

    return router


async def main() -> None:
    cfg = load_cfg()
    bot = Bot(token=cfg["TG_BOT_TOKEN"], default=DefaultBotProperties(parse_mode="HTML"))
    dp = Dispatcher(storage=MemoryStorage())
    dp.include_router(build_router(cfg))
    log.info("starting bot, whitelist=%s", sorted(allowed_set(cfg["TG_WHITELIST"])))
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
