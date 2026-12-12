"""Telegram presentation: colored buttons, forced reply, copy and disabled keys.

Styles, inline force_reply and disabled buttons are Bot API 9.4 / August 2026.
"""
from __future__ import annotations

import html

from aiogram.types import (
    CopyTextButton,
    DisabledButton,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
)

VLESS_IOS = "https://apps.apple.com/ru/app/v2rage/id6761075402"
VLESS_ANDROID = "https://github.com/2dust/v2rayNG/releases/latest"
AMNEZIA_IOS = "https://apps.apple.com/app/amneziawg/id6478942365"
AMNEZIA_ANDROID = "https://play.google.com/store/apps/details?id=org.amnezia.awg"

COPY_LIMIT = 256


def safe_filename(name: str) -> str:
    cleaned = "".join(c if c.isalnum() else "_" for c in name).strip("_")
    return cleaned or "config"


def welcome() -> str:
    return (
        "Привет! Я выдаю конфиги Amnezia и VLESS.\n"
        "Для Amnezia сначала спросит режим: повседневный обычно то, что нужно."
    )


AMNEZIA_CHOOSER_TEXT = (
    "Сейчас сделаем конфиг Amnezia. Сначала выбери режим — от этого\n"
    "зависит, будет ли у тебя нормально открываться банк и российские\n"
    "приложения, пока VPN включён.\n"
    "\n"
    "Повседневный — то, что обычно и нужно.\n"
    "Зарубежное (YouTube, ChatGPT, сайты, которые без VPN не открываются)\n"
    "идёт через наш сервер. А банк, VK, MAX, Ozon и прочие российские\n"
    "сервисы VPN не трогает: они ходят по твоему обычному домашнему\n"
    "или мобильному интернету. Поэтому можно держать VPN включённым\n"
    "и параллельно пользоваться приложением банка или маркетплейсом.\n"
    "\n"
    "Весь трафик — более жёсткий вариант.\n"
    "Тут уже вообще всё пропускается через зарубежный сервер, в том числе\n"
    "банки и российские приложения. Многие из них такое не любят:\n"
    "не открываются, ругаются на «подозрительный вход» или просто\n"
    "висят. Имеет смысл, только если сознательно хочешь гнать всё\n"
    "через VPN.\n"
    "\n"
    "Если не уверен — бери повседневный."
)

AMNEZIA_NUDGE_TEXT = (
    "Ок, но на всякий случай уточню.\n"
    "\n"
    "Если выбрать «весь трафик», то банк, VK, MAX и магазины тоже\n"
    "пойдут через сервер за границей. Из‑за этого они часто перестают\n"
    "нормально открываться — как будто VPN «ломает» привычные приложения.\n"
    "\n"
    "В повседневном режиме наоборот: то, что режут в России, идёт\n"
    "через VPN, а российские сервисы остаются на твоём обычном интернете.\n"
    "Большинству так спокойнее на каждый день.\n"
    "\n"
    "Можешь всё равно взять весь трафик — просто предупредил."
)

AMNEZIA_LARGE_HINT = (
    "Импортируй файл в AmneziaWG.\n"
    "Скопировать весь конфиг кнопкой нельзя — он длинный из‑за списка маршрутов.\n"
    "QR тоже может не прийти по той же причине."
)

_NO_PROXY = "localhost,127.0.0.1,::1,.local,10.0.0.0/8,172.16.0.0/12,192.168.0.0/16"
MENU_CALLBACKS = frozenset({"get_amnezia", "get_vless", "status", "proxy_help"})


def request_text(*, chat_type: str, title: str, added_by: str, chat_id: int) -> str:
    kind = "личный чат" if chat_type == "private" else "группу"
    who = html.escape(added_by or "неизвестно")
    shown = html.escape(str(title or chat_id))
    return (
        f"Бота добавили в {kind}.\n"
        f"Чат: {shown}\n"
        f"Кто: {who}\n"
        f"id: <code>{chat_id}</code>"
    )


def main_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="Конфиг Amnezia", callback_data="get_amnezia", style="primary"
                )
            ],
            [InlineKeyboardButton(text="Конфиг VLESS", callback_data="get_vless", style="primary")],
            [InlineKeyboardButton(text="Статус", callback_data="status")],
            [InlineKeyboardButton(text="Подключиться к proxy", callback_data="proxy_help")],
        ]
    )


def device_keyboard(kind: str) -> InlineKeyboardMarkup:
    def data(choice: str) -> str:
        return f"dev:{kind}:{choice}"

    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="iPhone", callback_data=data("iPhone")),
                InlineKeyboardButton(text="Android", callback_data=data("Android")),
            ],
            [
                InlineKeyboardButton(text="Mac", callback_data=data("Mac")),
                InlineKeyboardButton(text="Другое имя", callback_data=data("custom")),
            ],
            [InlineKeyboardButton(text="Отмена", callback_data="cancel_name")],
        ]
    )


def amnezia_profile_keyboard(profiles: list[dict], *, default_id: str) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = []
    for item in profiles:
        pid = str(item.get("id") or "")
        label = str(item.get("label") or pid)
        style = "primary" if pid == default_id else None
        rows.append(
            [
                InlineKeyboardButton(
                    text=label,
                    callback_data=f"amnezia_profile:{pid}",
                    style=style,
                )
            ]
        )
    rows.append([InlineKeyboardButton(text="Отмена", callback_data="cancel_name")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def amnezia_nudge_keyboard(*, suggest_id: str, keep_id: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="Взять повседневный",
                    callback_data=f"amnezia_nudge:{suggest_id}",
                    style="primary",
                )
            ],
            [
                InlineKeyboardButton(
                    text="Оставить весь трафик",
                    callback_data=f"amnezia_nudge:{keep_id}",
                )
            ],
            [InlineKeyboardButton(text="Отмена", callback_data="cancel_name")],
        ]
    )


def name_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[[InlineKeyboardButton(text="Отмена", callback_data="cancel_name")]],
        force_reply=True,
    )


def prompt_state(text: str, style: str, *, force_reply: bool | None = None) -> InlineKeyboardMarkup:
    """Pass force_reply only when the original message already had it.

    Telegram rejects an edit that changes the field.
    """
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text=text, style=style, disabled=DisabledButton())]
        ],
        force_reply=force_reply,
    )


def decision_keyboard(chat_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="Разрешить", callback_data=f"access:ok:{chat_id}", style="success"
                ),
                InlineKeyboardButton(
                    text="Отклонить", callback_data=f"access:no:{chat_id}", style="danger"
                ),
            ]
        ]
    )


def outcome_keyboard(*, allowed: bool) -> InlineKeyboardMarkup:
    if allowed:
        text, style = "Доступ открыт", "success"
    else:
        text, style = "Доступ закрыт", "danger"
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text=text, style=style, disabled=DisabledButton())]
        ]
    )


def sync_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="Синхронизировать с git", callback_data="sync_git", style="success"
                )
            ]
        ]
    )


def freeze(markup: InlineKeyboardMarkup) -> InlineKeyboardMarkup:
    rows = []
    for row in markup.inline_keyboard:
        rows.append(
            [
                InlineKeyboardButton(
                    text=button.text,
                    style=button.style,
                    disabled=DisabledButton(),
                )
                for button in row
            ]
        )
    return InlineKeyboardMarkup(inline_keyboard=rows, force_reply=markup.force_reply)


def without_menu(markup: InlineKeyboardMarkup) -> InlineKeyboardMarkup | None:
    rows: list[list[InlineKeyboardButton]] = []
    for row in markup.inline_keyboard:
        kept = [button for button in row if button.callback_data not in MENU_CALLBACKS]
        if kept:
            rows.append(kept)
    if not rows:
        return None
    return InlineKeyboardMarkup(inline_keyboard=rows, force_reply=markup.force_reply)


def proxy_text(url: str) -> str:
    return f"Прокси: <code>{html.escape(url)}</code>"


def proxy_snippet_raw(tool: str, url: str) -> tuple[str, str, str, str]:
    """Title, lead sentence, language and the snippet body. The body is not escaped."""
    if tool == "check":
        return (
            "Проверка",
            "Вернёт внешний IP сервера.",
            "bash",
            f"curl -sS -x {url} https://api.ipify.org",
        )
    if tool == "claude":
        body = (
            "{\n"
            '  "env": {\n'
            f'    "HTTPS_PROXY": "{url}",\n'
            f'    "HTTP_PROXY": "{url}",\n'
            f'    "NO_PROXY": "{_NO_PROXY}"\n'
            "  }\n"
            "}"
        )
        return (
            "Claude Code",
            "В ~/.claude/settings.json. Остальные поля можно не трогать.",
            "json",
            body,
        )
    if tool == "codex":
        body = (
            f"export HTTPS_PROXY={url}\n"
            f"export HTTP_PROXY={url}\n"
            f"export NO_PROXY={_NO_PROXY}"
        )
        return ("Codex", "Перед запуском в том же терминале.", "bash", body)
    body = (
        f'"http.proxy": "{url}",\n'
        '"http.proxyStrictSSL": true,\n'
        '"http.proxySupport": "override",\n'
        '"cursor.general.disableHttp2": true'
    )
    return (
        "Cursor",
        "Preferences → Open User Settings (JSON).",
        "json",
        body,
    )


def proxy_snippet(tool: str, url: str) -> str:
    title, lead, _language, body = proxy_snippet_raw(tool, url)
    return (
        f"<b>{html.escape(title)}</b> — {html.escape(lead)}\n"
        f"<pre>{html.escape(body)}</pre>"
    )


def proxy_keyboard(url: str, menu: InlineKeyboardMarkup) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = []
    if url and len(url) <= COPY_LIMIT:
        rows.append(
            [
                InlineKeyboardButton(
                    text="Скопировать прокси",
                    style="success",
                    copy_text=CopyTextButton(text=url),
                )
            ]
        )
    rows.append([InlineKeyboardButton(text="Проверка", callback_data="px:check")])
    rows.append(
        [
            InlineKeyboardButton(text="Claude", callback_data="px:claude"),
            InlineKeyboardButton(text="Codex", callback_data="px:codex"),
            InlineKeyboardButton(text="Cursor", callback_data="px:cursor"),
        ]
    )
    rows.extend(menu.inline_keyboard)
    return InlineKeyboardMarkup(inline_keyboard=rows)


def vless_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="V2Rage · iPhone", url=VLESS_IOS),
                InlineKeyboardButton(text="v2rayNG · Android", url=VLESS_ANDROID),
            ]
        ]
    )


def amnezia_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="AmneziaWG · iPhone", url=AMNEZIA_IOS),
                InlineKeyboardButton(text="AmneziaWG · Android", url=AMNEZIA_ANDROID),
            ]
        ]
    )
