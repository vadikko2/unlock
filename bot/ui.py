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
VLESS_ANDROID = "https://play.google.com/store/apps/details?id=dev.hexasoftware.v2box"
V2BOX_IOS = "https://apps.apple.com/app/v2box-v2ray-client/id6446814690"
V2RAGE_IOS = VLESS_IOS
AMNEZIA_IOS = "https://apps.apple.com/app/amneziawg/id6478942365"
AMNEZIA_ANDROID = "https://play.google.com/store/apps/details?id=org.amnezia.awg"

COPY_LIMIT = 256


def safe_filename(name: str) -> str:
    cleaned = "".join(c if c.isalnum() else "_" for c in name).strip("_")
    return cleaned or "config"


def welcome() -> str:
    return (
        "Привет! Я выдаю конфиги Amnezia и VLESS.\n"
        "Сначала спросит режим: повседневный обычно то, что нужно."
    )


PROFILE_CHOOSER_LEAD = (
    "Выбери режим — от него зависит, будут ли банк и VK "
    "нормально открываться, пока VPN включён."
)

PROFILE_CHOOSER_ROWS = (
    (
        "Повседневный",
        "YouTube и зарубежное через VPN; банк, VK, MAX, Ozon — по обычному интернету",
    ),
    (
        "Весь трафик",
        "Всё через зарубежный сервер; банки и российские приложения часто ломаются",
    ),
)

PROFILE_CHOOSER_FOOT = "Если не уверен — бери повседневный."

PROFILE_NUDGE_LEAD = (
    "Точно весь трафик? Тогда банк, VK и магазины тоже пойдут "
    "через сервер за границей и часто перестанут открываться."
)

PROFILE_NUDGE_FOOT = (
    "В повседневном зарубежное через VPN, российские сервисы — "
    "по обычному интернету. Обычно так спокойнее."
)

AMNEZIA_LARGE_HINT = (
    "1. Скачай файл .conf из сообщения.\n"
    "2. Открой AmneziaWG → импорт из файла.\n"
    "3. Включи туннель.\n"
    "\n"
    "QR и «Скопировать» нет: конфиг слишком длинный из‑за списка маршрутов."
)

AMNEZIA_CONNECT_STEPS = (
    "1. Скачай файл .conf.\n"
    "2. AmneziaWG → импорт из файла (или QR, если есть).\n"
    "3. Включи туннель."
)

VLESS_CONNECT_STEPS = (
    "1. Нажми на ссылку ниже — она скопируется.\n"
    "2. В приложении: «+» → из буфера / Import from Clipboard "
    "(или отсканируй QR).\n"
    "3. Включи добавленный сервер."
)

VLESS_DAILY_BY_APP = (
    "Ссылка сама по себе не уводит банк и VK мимо VPN — "
    "нужен ещё шаг в приложении.\n"
    "\n"
    "V2Rage\n"
    "1. Импортируй ссылку (шаги выше).\n"
    "2. Настройки → маршрутизация / Direct Routing.\n"
    "3. Включи обход для России.\n"
    "4. Выключи VPN и включи снова.\n"
    "\n"
    "V2Box\n"
    "Вариант A — проще:\n"
    "1. Импортируй ссылку.\n"
    "2. Flexible Routing → обход для России.\n"
    "3. Переподключись.\n"
    "\n"
    "Вариант B — JSON (правила уже внутри):\n"
    "1. Скачай .json из этого сообщения.\n"
    "2. «+» → Custom config / из файла.\n"
    "3. Включи этот профиль."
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


def profile_keyboard(
    profiles: list[dict], *, kind: str, default_id: str
) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = []
    for item in profiles:
        pid = str(item.get("id") or "")
        label = str(item.get("label") or pid)
        style = "primary" if pid == default_id else None
        rows.append(
            [
                InlineKeyboardButton(
                    text=label,
                    callback_data=f"vpn_profile:{kind}:{pid}",
                    style=style,
                )
            ]
        )
    rows.append([InlineKeyboardButton(text="Отмена", callback_data="cancel_name")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def nudge_keyboard(*, kind: str, suggest_id: str, keep_id: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="Взять повседневный",
                    callback_data=f"vpn_nudge:{kind}:{suggest_id}",
                    style="primary",
                )
            ],
            [
                InlineKeyboardButton(
                    text="Оставить весь трафик",
                    callback_data=f"vpn_nudge:{kind}:{keep_id}",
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
                InlineKeyboardButton(text="V2Rage · iPhone", url=V2RAGE_IOS),
                InlineKeyboardButton(text="V2Box · iPhone", url=V2BOX_IOS),
            ],
            [
                InlineKeyboardButton(text="V2Box · Android", url=VLESS_ANDROID),
            ],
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
