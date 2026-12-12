"""Rich messages for the bot replies.

Blocks (headings, tables, code, in-message buttons, file and QR) are Bot API
10.2. The menu, the device picker and the access decision stay on reply_markup,
because those keyboards are edited in place. If Telegram rejects a rich
message, the caller sends the plain HTML fallback.
"""
from __future__ import annotations

import html
import logging

from aiogram import Bot
from aiogram.types import (
    BufferedInputFile,
    CopyTextButton,
    InlineKeyboardMarkup,
    InputMediaDocument,
    InputMediaPhoto,
    InputRichBlockButtons,
    InputRichBlockDocument,
    InputRichBlockParagraph,
    InputRichBlockPhoto,
    InputRichBlockPreformatted,
    InputRichBlockSectionHeading,
    InputRichBlockTable,
    InputRichMessage,
    Message,
    RichBlockCaption,
    RichBlockTableCell,
    RichMessageButton,
)

import ui
import vless

log = logging.getLogger("tg-bot")


class Card:
    def __init__(self, message: InputRichMessage, plain: str) -> None:
        self.message = message
        self.plain = plain


def _reason(exc: Exception) -> str:
    text = str(exc).replace("\n", " ")
    if "://" in text or len(text) > 160:
        return type(exc).__name__
    return f"{type(exc).__name__}: {text}"


def _card(*blocks, plain: str, linkify: bool = False) -> Card:
    return Card(
        InputRichMessage(
            blocks=list(blocks),
            skip_entity_detection=None if linkify else True,
        ),
        plain,
    )


def _heading(text: str, size: int = 1) -> InputRichBlockSectionHeading:
    return InputRichBlockSectionHeading(text=text, size=size)


def _paragraph(text: str) -> InputRichBlockParagraph:
    return InputRichBlockParagraph(text=text)


def _pre(text: str, language: str | None = None) -> InputRichBlockPreformatted:
    return InputRichBlockPreformatted(text=text, language=language)


def _cell(text: str, *, header: bool = False) -> RichBlockTableCell:
    return RichBlockTableCell(
        text=text,
        align="left",
        valign="middle",
        is_header=True if header else None,
    )


def _pairs(rows: list[tuple[str, str]]) -> InputRichBlockTable:
    return InputRichBlockTable(
        cells=[[_cell(label, header=True), _cell(value)] for label, value in rows],
        is_bordered=True,
        is_striped=True,
        is_compact=True,
    )


def _buttons(*buttons: RichMessageButton) -> InputRichBlockButtons:
    return InputRichBlockButtons(buttons=list(buttons), align="center")


def _button(
    text: str,
    *,
    callback_data: str | None = None,
    url: str | None = None,
    copy: str | None = None,
    style: str | None = None,
) -> RichMessageButton:
    return RichMessageButton(
        text=text,
        style=style,
        callback_data=callback_data,
        url=url,
        copy_text=CopyTextButton(text=copy) if copy is not None else None,
    )


def notice(title: str, body: str | None = None) -> Card:
    blocks = [_heading(title)]
    plain = title
    if body:
        blocks.append(_paragraph(body))
        plain = f"{title}\n{body}"
    return _card(*blocks, plain=html.escape(plain))


def welcome() -> Card:
    return _card(
        _heading("Привет"),
        _paragraph(
            "Я выдаю конфиги Amnezia и VLESS. Сначала спросит режим — "
            "повседневный обычно то, что нужно."
        ),
        plain=ui.welcome(),
    )


def profile_chooser(*, kind: str) -> Card:
    title = "Режим Amnezia" if kind == "amnezia" else "Режим VLESS"
    rows = list(ui.PROFILE_CHOOSER_ROWS)
    plain_rows = "\n".join(f"{label}: {value}" for label, value in rows)
    plain = (
        f"{title}\n{ui.PROFILE_CHOOSER_LEAD}\n{plain_rows}\n{ui.PROFILE_CHOOSER_FOOT}"
    )
    return _card(
        _heading(title),
        _paragraph(ui.PROFILE_CHOOSER_LEAD),
        _pairs(rows),
        _paragraph(ui.PROFILE_CHOOSER_FOOT),
        plain=plain,
    )


def profile_nudge() -> Card:
    plain = f"{ui.PROFILE_NUDGE_LEAD}\n{ui.PROFILE_NUDGE_FOOT}"
    return _card(
        _heading("Точно весь трафик?"),
        _paragraph(ui.PROFILE_NUDGE_LEAD),
        _paragraph(ui.PROFILE_NUDGE_FOOT),
        plain=plain,
    )


def device_prompt(label: str) -> Card:
    text = (
        f"Какое устройство для {label}?\n"
        "Можно нажать кнопку или написать своё имя."
    )
    return _card(_heading(label), _paragraph(text), plain=text)


def name_prompt(label: str) -> Card:
    text = f"Как назвать устройство для {label}?"
    return _card(_heading(label), _paragraph(text), plain=text)


_STATUS_MARK = {"ok": "✅", "warn": "⚠️", "bad": "❌"}


def status_card(lines: list[tuple[str, str, str]]) -> Card:
    states = [state for _, _, state in lines]
    if "bad" in states:
        lead = "❌ Есть сбои"
    elif "warn" in states:
        lead = "⚠️ Есть замечания"
    else:
        lead = "✅ Всё в порядке"
    rows = [
        (label, f"{_STATUS_MARK.get(state, '⚠️')} {value}")
        for label, value, state in lines
    ]
    plain = lead + "\n" + "\n".join(
        f"{html.escape(label)}: {html.escape(value)}" for label, value in rows
    )
    return _card(
        _heading("Статус"),
        _paragraph(lead),
        _pairs(rows) if rows else _paragraph("Проверки не запустились."),
        _buttons(_button("Обновить", callback_data="status_refresh")),
        plain=plain,
    )


def proxy_card(url: str, copy_url: str) -> Card:
    blocks = [
        _heading("Прокси"),
        _paragraph("Адрес для Claude, Codex и Cursor."),
        _pre(url),
    ]
    if copy_url and len(copy_url) <= ui.COPY_LIMIT:
        blocks.append(_buttons(_button("Скопировать", copy=copy_url, style="success")))
    blocks.append(_buttons(_button("Проверка", callback_data="px:check")))
    blocks.append(
        _buttons(
            _button("Claude", callback_data="px:claude"),
            _button("Codex", callback_data="px:codex"),
            _button("Cursor", callback_data="px:cursor"),
        )
    )
    return _card(*blocks, plain=ui.proxy_text(url))


def snippet_card(tool: str, url: str) -> Card:
    title, lead, language, body = ui.proxy_snippet_raw(tool, url)
    return _card(
        _heading(title),
        _paragraph(lead),
        _pre(body, language),
        plain=ui.proxy_snippet(tool, url),
    )


def access_request(*, chat_type: str, title: str, added_by: str, chat_id: int) -> Card:
    kind = "Личный чат" if chat_type == "private" else "Группа"
    rows = [
        ("Чат", str(title or chat_id)),
        ("Тип", kind),
        ("Кто", added_by or "неизвестно"),
        ("id", str(chat_id)),
    ]
    return _card(
        _heading("Новый чат"),
        _paragraph("Бота добавили. Подтверди доступ."),
        _pairs(rows),
        plain=ui.request_text(
            chat_type=chat_type, title=title, added_by=added_by, chat_id=chat_id
        ),
    )


def config_notice(*, kind: str, who: str, label: str, stored: str = "") -> Card:
    rows = [("Тип", kind), ("Кто", who), ("Имя", label)]
    if stored:
        rows.append(("На сервере", stored))
    plain = (
        f"Новый конфиг {html.escape(kind)}.\n"
        f"Кто: {html.escape(who)}\n"
        f"Имя: {html.escape(label)}\n"
        + (f"На сервере: {html.escape(stored)}\n" if stored else "")
        + "Нужно синхронизировать с git."
    )
    return _card(
        _heading("Новый конфиг"),
        _paragraph("Нужно синхронизировать с git."),
        _pairs(rows),
        plain=plain,
    )


def sync_result(*, ok: bool, note: str) -> Card:
    title = "Синхронизация" if ok else "Синхронизация не вышла"
    mark = "✅ " if ok else "⚠️ "
    return _card(
        _heading(title),
        _paragraph(note),
        plain=mark + html.escape(note),
        linkify=True,
    )


def config_card(
    *,
    kind: str,
    label: str,
    body: str,
    qr_png: bytes | None,
    filename: str,
    profile_label: str = "",
    profile_description: str = "",
    qr_ok: bool = True,
    copy_ok: bool = False,
    deliver_as: str = "link",
    link: str = "",
    extra_json: str = "",
) -> Card:
    blocks: list = [_heading(kind), _paragraph(label)]
    if kind == "VLESS":
        uri = link or body
        mode = f"Режим: {profile_label}" if profile_label else ""
        if mode:
            blocks.append(_paragraph(mode))
        blocks.append(_heading("Как подключить", size=2))
        blocks.append(_paragraph(ui.VLESS_CONNECT_STEPS))
        payload = vless.copy_payload(uri)
        if payload:
            blocks.append(
                _buttons(_button(vless.compact_link(uri), copy=payload, style="success"))
            )
        else:
            blocks.append(_pre(uri))
        if extra_json:
            blocks.append(_heading("Повседневный — по приложениям", size=2))
            blocks.append(_paragraph(ui.VLESS_DAILY_BY_APP))
            blocks.append(
                InputRichBlockDocument(
                    document=InputMediaDocument(
                        media=BufferedInputFile(
                            extra_json.encode("utf-8"), filename=f"{filename}.json"
                        )
                    ),
                    caption=RichBlockCaption(text="V2Box · вариант B — Custom JSON"),
                )
            )
        blocks.append(_heading("Приложения", size=2))
        apps = _buttons(
            _button("V2Rage · iPhone", url=ui.V2RAGE_IOS),
            _button("V2Box · iPhone", url=ui.V2BOX_IOS),
        )
        apps2 = _buttons(_button("V2Box · Android", url=ui.VLESS_ANDROID))
        plain_parts = [f"{kind} «{html.escape(label)}»"]
        if mode:
            plain_parts.append(html.escape(mode))
        plain_parts.append("Как подключить\n" + html.escape(ui.VLESS_CONNECT_STEPS))
        plain_parts.append(f"<code>{html.escape(uri)}</code>")
        if extra_json:
            plain_parts.append(
                "Повседневный — по приложениям\n" + html.escape(ui.VLESS_DAILY_BY_APP)
            )
        plain = "\n\n".join(plain_parts)
    else:
        mode = f"Режим: {profile_label}" if profile_label else ""
        if mode:
            blocks.append(_paragraph(mode))
        blocks.append(_heading("Как подключить", size=2))
        blocks.append(
            _paragraph(ui.AMNEZIA_CONNECT_STEPS if qr_ok else ui.AMNEZIA_FILE_STEPS)
        )
        blocks.append(
            InputRichBlockDocument(
                document=InputMediaDocument(
                    media=BufferedInputFile(body.encode("utf-8"), filename=f"{filename}.conf")
                ),
                caption=RichBlockCaption(text="Файл .conf для AmneziaWG"),
            )
        )
        if copy_ok and len(body) <= ui.COPY_LIMIT:
            blocks.append(
                _buttons(_button("Скопировать конфиг", copy=body, style="success"))
            )
        blocks.append(_heading("Приложения", size=2))
        apps = _buttons(
            _button("AmneziaWG · iPhone", url=ui.AMNEZIA_IOS),
            _button("AmneziaWG · Android", url=ui.AMNEZIA_ANDROID),
        )
        plain_parts = [f"{kind} «{html.escape(label)}»"]
        if mode:
            plain_parts.append(html.escape(mode))
        plain_parts.append(
            "Как подключить\n"
            + html.escape(ui.AMNEZIA_CONNECT_STEPS if qr_ok else ui.AMNEZIA_FILE_STEPS)
        )
        plain = "\n\n".join(plain_parts)
        apps2 = None
    blocks.append(apps)
    if kind == "VLESS":
        blocks.append(apps2)
    if qr_ok and qr_png:
        blocks.append(
            InputRichBlockPhoto(
                photo=InputMediaPhoto(
                    media=BufferedInputFile(qr_png, filename=f"{filename}.png")
                ),
                caption=RichBlockCaption(text="QR — тот же конфиг"),
            )
        )
    return _card(*blocks, plain=plain)


async def deliver(
    message: Message,
    card: Card,
    *,
    reply_markup: InlineKeyboardMarkup | None = None,
    fallback_markup: InlineKeyboardMarkup | None = None,
) -> Message:
    try:
        sent = await message.answer_rich(rich_message=card.message, reply_markup=reply_markup)
    except Exception as exc:
        log.warning("rich message failed: %s", _reason(exc))
        markup = reply_markup if fallback_markup is None else fallback_markup
        return await message.answer(card.plain, reply_markup=markup)
    return sent


async def deliver_chat(
    bot: Bot,
    chat_id: int,
    card: Card,
    *,
    reply_markup: InlineKeyboardMarkup | None = None,
    fallback_markup: InlineKeyboardMarkup | None = None,
) -> Message:
    try:
        sent = await bot.send_rich_message(
            chat_id=chat_id, rich_message=card.message, reply_markup=reply_markup
        )
    except Exception as exc:
        log.warning("rich message failed: %s", _reason(exc))
        markup = reply_markup if fallback_markup is None else fallback_markup
        return await bot.send_message(chat_id, card.plain, reply_markup=markup)
    return sent


def _flat_text(value, depth: int = 0) -> str:
    if value is None or depth > 6:
        return ""
    if isinstance(value, str):
        return value
    if isinstance(value, list):
        return "".join(_flat_text(item, depth + 1) for item in value)
    text = getattr(value, "text", None)
    if text is not None:
        return _flat_text(text, depth + 1)
    return ""


def is_status_message(message: Message) -> bool:
    """True when this bubble is a status card, not another message that carries the menu."""
    rich_msg = message.rich_message
    if rich_msg is not None:
        for block in rich_msg.blocks:
            if _flat_text(getattr(block, "text", None)).strip() == "Статус":
                return True
            for button in getattr(block, "buttons", None) or []:
                if getattr(button, "callback_data", None) == "status_refresh":
                    return True
    text = (message.text or message.caption or "").lstrip()
    return text.startswith(("❌ Есть сбои", "⚠️ Есть замечания", "✅ Всё в порядке"))


async def replace(
    message: Message,
    card: Card,
    *,
    reply_markup: InlineKeyboardMarkup | None = None,
) -> bool:
    """Rewrite a status bubble in place. A same-content edit counts as success."""
    try:
        await message.edit_text(
            rich_message=card.message,
            reply_markup=reply_markup,
            parse_mode=None,
            link_preview_options=None,
            disable_web_page_preview=None,
        )
        return True
    except Exception as exc:
        if "not modified" in str(exc).lower():
            return True
        log.warning("rich edit failed: %s", _reason(exc))
    try:
        await message.edit_text(card.plain, reply_markup=reply_markup)
        return True
    except Exception as exc:
        if "not modified" in str(exc).lower():
            return True
        log.warning("text edit failed: %s", _reason(exc))
        return False


async def replace_chat(
    bot: Bot,
    chat_id: int,
    message_id: int,
    card: Card,
) -> bool:
    """Rewrite a status bubble by id and leave its keyboard untouched."""
    try:
        await bot.edit_message_text(
            chat_id=chat_id,
            message_id=message_id,
            rich_message=card.message,
            parse_mode=None,
            link_preview_options=None,
            disable_web_page_preview=None,
        )
        return True
    except Exception as exc:
        if "not modified" in str(exc).lower():
            return True
        log.warning("rich edit failed: %s", _reason(exc))
    try:
        await bot.edit_message_text(card.plain, chat_id=chat_id, message_id=message_id)
        return True
    except Exception as exc:
        if "not modified" in str(exc).lower():
            return True
        log.warning("text edit failed: %s", _reason(exc))
        return False


async def try_answer(
    message: Message,
    card: Card,
    *,
    reply_markup: InlineKeyboardMarkup | None = None,
) -> Message | None:
    """Send a rich message, or return None so the caller can send the file itself."""
    try:
        return await message.answer_rich(rich_message=card.message, reply_markup=reply_markup)
    except Exception as exc:
        log.warning("rich message failed: %s", _reason(exc))
        return None
