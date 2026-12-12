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


def welcome(*, admin: bool) -> str:
    lines = [
        "Привет! Я выдаю конфиги Amnezia и VLESS.",
        "",
        "«Конфиг Amnezia» — файл и QR. Имя устройства пришли ответом на моё сообщение.",
        "«Конфиг VLESS» — ссылка и QR, так же ответом.",
    ]
    if admin:
        lines.append("«Синхронизировать с git» — сохранить новые конфиги в репозиторий.")
    return "\n".join(lines)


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


def main_keyboard(*, admin: bool) -> InlineKeyboardMarkup:
    rows = [
        [InlineKeyboardButton(text="Конфиг Amnezia", callback_data="get_amnezia", style="primary")],
        [InlineKeyboardButton(text="Конфиг VLESS", callback_data="get_vless", style="primary")],
        [InlineKeyboardButton(text="Статус", callback_data="status")],
        [
            InlineKeyboardButton(
                text="Подключиться к proxy", callback_data="proxy_help", style="primary"
            )
        ],
    ]
    if admin:
        rows.append(
            [
                InlineKeyboardButton(
                    text="Синхронизировать с git", callback_data="sync_git", style="success"
                )
            ]
        )
    return InlineKeyboardMarkup(inline_keyboard=rows)


def name_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="Отмена", callback_data="cancel_name", style="danger")]
        ],
        force_reply=True,
    )


def prompt_state(text: str, style: str) -> InlineKeyboardMarkup:
    """Keep force_reply: Telegram rejects edits that change it."""
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text=text, style=style, disabled=DisabledButton())]
        ],
        force_reply=True,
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


def attach_copy(menu: InlineKeyboardMarkup, url: str) -> InlineKeyboardMarkup:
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
    rows.extend(menu.inline_keyboard)
    return InlineKeyboardMarkup(inline_keyboard=rows)


def vless_keyboard(link: str) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = []
    if 0 < len(link) <= COPY_LIMIT:
        rows.append(
            [
                InlineKeyboardButton(
                    text="Скопировать ссылку",
                    style="success",
                    copy_text=CopyTextButton(text=link),
                )
            ]
        )
    rows.append(
        [
            InlineKeyboardButton(text="V2Rage · iPhone", url=VLESS_IOS, style="primary"),
            InlineKeyboardButton(text="v2rayNG · Android", url=VLESS_ANDROID),
        ]
    )
    return InlineKeyboardMarkup(inline_keyboard=rows)


def amnezia_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="AmneziaWG · iPhone", url=AMNEZIA_IOS, style="primary"),
                InlineKeyboardButton(text="AmneziaWG · Android", url=AMNEZIA_ANDROID),
            ]
        ]
    )
