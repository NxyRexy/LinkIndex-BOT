# © 𝟸𝟶𝟸𝟼 Rᴇxʏ (@NyxRexy)
# Licensed under the REXY V14-Pro Proprietary License.
# Unauthorized use, redistribution, or commercial deployment is prohibited.

from __future__ import annotations

import asyncio
import hashlib
import io
import logging
import re
import sys
import time
import unicodedata
from datetime import datetime
from typing import Optional, Dict, Any, List, Tuple

from pyrogram import Client, filters
from pyrogram.enums import ParseMode, ButtonStyle, ChatType, ChatMemberStatus
from pyrogram.errors import MessageNotModified
from pyrogram.types import (
    InlineKeyboardMarkup,
    InlineKeyboardButton,
    Message,
    CallbackQuery,
    LinkPreviewOptions,
    InputMediaPhoto,
    DisabledButton,
    InputRichMessage,
    InputRichBlockParagraph,
    InputRichBlockButtons,
    InputRichBlockPhoto,
    RichMessageButton,
    ReplyParameters,
)

from bot import Bot
from helper_func import is_owner_or_admin
from database.database import (
    create_or_get_managed_post,
    get_managed_post,
    get_all_managed_posts,
    update_managed_post,
    delete_managed_post,
    find_auto_reply_post,
    set_post_index,
    get_all_indexed_posts,
    total_indexed_posts_count,
    get_post_reply_mode,
    set_post_reply_mode,
    add_cgc_group,
    remove_cgc_group,
    get_all_cgc_groups,
    is_cgc_group,
    total_cgc_groups_count,
    get_all_categories,
    get_category,
    set_post_category,
    save_post_media,
    get_post_media,
    delete_post_media,
    set_post_bot_file_id
)

logger = logging.getLogger(__name__)

NO_PREVIEW = LinkPreviewOptions(is_disabled=True)
MANAGE_POST_PIC = "https://iili.io/nwKmlku.jpg"
PAGE_SIZE = 6

SMALL_CAPS_MAP = {
    'a': 'ᴀ', 'b': 'ʙ', 'c': 'ᴄ', 'd': 'ᴅ', 'e': 'ᴇ',
    'f': 'ғ', 'g': 'ɢ', 'h': 'ʜ', 'i': 'ɪ', 'j': 'ᴊ',
    'k': 'ᴋ', 'l': 'ʟ', 'm': 'ᴍ', 'n': 'ɴ', 'o': 'ᴏ',
    'p': 'ᴘ', 'q': 'ǫ', 'r': 'ʀ', 's': 's', 't': 'ᴛ',
    'u': 'ᴜ', 'v': 'ᴠ', 'w': 'ᴡ', 'x': 'x', 'y': 'ʏ',
    'z': 'ᴢ',
    'A': 'ᴀ', 'B': 'ʙ', 'C': 'ᴄ', 'D': 'ᴅ', 'E': 'ᴇ',
    'F': 'ғ', 'G': 'ɢ', 'H': 'ʜ', 'I': 'ɪ', 'J': 'ᴊ',
    'K': 'ᴋ', 'L': 'ʟ', 'M': 'ᴍ', 'N': 'ɴ', 'O': 'ᴏ',
    'P': 'ᴘ', 'Q': 'ǫ', 'R': 'ʀ', 'S': 's', 'T': 'ᴛ',
    'U': 'ᴜ', 'V': 'ᴠ', 'W': 'ᴡ', 'X': 'x', 'Y': 'ʏ',
    'Z': 'ᴢ'
}

REVERSE_SMALL_CAPS_MAP = {
    'ᴀ': 'a', 'ʙ': 'b', 'ᴄ': 'c', 'ᴅ': 'd', 'ᴇ': 'e', 'ғ': 'f', 'ɢ': 'g',
    'ʜ': 'h', 'ɪ': 'i', 'ᴊ': 'j', 'ᴋ': 'k', 'ʟ': 'l', 'ᴍ': 'm', 'ɴ': 'n',
    'ᴏ': 'o', 'ᴘ': 'p', 'ǫ': 'q', 'ʀ': 'r', 's': 's', 'ᴛ': 't', 'ᴜ': 'u',
    'ᴠ': 'v', 'ᴡ': 'w', 'x': 'x', 'ʏ': 'y', 'ᴢ': 'z'
}


def normalize_text_chars(text: str) -> str:
    """Converts unicode small caps back to normal ASCII characters."""
    if not text:
        return text
    return ''.join(REVERSE_SMALL_CAPS_MAP.get(c, c) for c in text)


def to_small_caps(text: str) -> str:
    """Converts a plain text string to small caps."""
    if not text:
        return text
    return ''.join(SMALL_CAPS_MAP.get(c, c) for c in text)


def to_small_caps_html(html_str: str) -> str:
    """
    Converts normal lowercase english letters to unicode small caps,
    while safely preserving all HTML tags, entities, URLs, and code blocks.
    """
    if not html_str:
        return html_str

    tokens = re.split(r'(<[^>]+>)', html_str)
    inside_code = False
    result = []

    for token in tokens:
        if token.startswith('<') and token.endswith('>'):
            tag_parts = token[1:-1].strip().lower().split()
            tag_name = tag_parts[0] if tag_parts else ''
            if tag_name in ('code', 'pre'):
                inside_code = True
            elif tag_name in ('/code', '/pre'):
                inside_code = False
            result.append(token)
        else:
            if inside_code:
                result.append(token)
            else:
                parts = re.split(r'(&[a-zA-Z0-9#]+;|https?://[^\s<>]+|t\.me/[^\s<>]+)', token)
                res_part = []
                for p in parts:
                    if (p.startswith('&') and p.endswith(';')) or p.startswith('http://') or p.startswith('https://') or p.startswith('t.me/'):
                        res_part.append(p)
                    else:
                        res_part.append(''.join(SMALL_CAPS_MAP.get(c, c) for c in p))
                result.append(''.join(res_part))

    return ''.join(result)


# User state dictionary for step-by-step interactive configuration
# Keys: user_id -> dict(action, post_id, chat_id, msg_id, expires_at)
user_states: Dict[int, Dict[str, Any]] = {}


# ==================== BUTTON PARSER & HELPERS ====================

def get_letter_key(title: str) -> str:
    """Returns 'A'-'Z' or '#' based on the first alphanumeric character of title."""
    if not title:
        return "#"
    norm = unicodedata.normalize('NFKD', str(title).strip())
    for ch in norm:
        ascii_ch = ch.encode('ascii', 'ignore').decode('ascii')
        if ascii_ch.isalpha():
            return ascii_ch.upper()
        if ascii_ch.isdigit():
            return "#"
    return "#"


def build_manage_alphabet_keyboard() -> InlineKeyboardMarkup:
    """Builds the 6-per-row A-Z + # alphabet directory grid for managing posts."""
    letters = [chr(c) for c in range(ord('A'), ord('Z') + 1)] + ['#']
    keyboard = []
    row = []
    for l in letters:
        row.append(InlineKeyboardButton(l, callback_data=f"mp_letter:{l}:0"))
        if len(row) == 6:
            keyboard.append(row)
            row = []
    if row:
        keyboard.append(row)
    keyboard.append([
        InlineKeyboardButton("ʙᴀᴄᴋ", callback_data="mp_home", style=ButtonStyle.PRIMARY)
    ])
    return InlineKeyboardMarkup(keyboard)


def parse_buttons(raw_text: Optional[str], post_id: str = "") -> Tuple[Optional[InlineKeyboardMarkup], List[str]]:
    """
    Parses button syntax:
    ‣ Single button: Button text - t.me/LinkExample
    ‣ Same-row buttons (use &&): Btn1 - t.me/Link && Btn2 - t.me/Link
    ‣ New row — one line per row:
        Btn1 - t.me/Link
        Btn2 - t.me/Link
    ‣ Popup alert button: Button text - popup: Text of the popup
    ‣ Color buttons:
        Button text (RED) - t.me/LinkExample
        Button text (GREEN) - t.me/LinkExample
        Button text (BLUE) - t.me/LinkExample
    """
    if not raw_text or not raw_text.strip():
        return None, []

    rows: List[List[InlineKeyboardButton]] = []
    alerts: List[str] = []

    for line in raw_text.strip().splitlines():
        line = line.strip()
        if not line or re.fullmatch(r"\((left|center|right|top|bottom|middle|inline|normal)\)", line, re.IGNORECASE):
            continue
        row: List[InlineKeyboardButton] = []
        # Support && as primary same-row separator, and | as fallback
        parts = [p.strip() for p in (line.split("&&") if "&&" in line else line.split("|")) if p.strip()]
        for part in parts:
            btn_text, target = None, None
            if " - " in part:
                btn_text, target = part.split(" - ", 1)
            elif " : " in part:
                btn_text, target = part.split(" : ", 1)

            if not btn_text or not target:
                continue

            btn_text = btn_text.strip()
            target = target.strip()
            if not btn_text or not target:
                continue

            # Strip alignment and position tags if present
            btn_text = re.sub(r"\s*\((left|center|right|top|bottom|middle|inline|normal)\)\s*", "", btn_text, flags=re.IGNORECASE).strip()

            # Detect color tag: (RED), (GREEN), (BLUE)
            btn_style = None
            color_match = re.search(r"\s*\((red|green|blue)\)\s*", btn_text, re.IGNORECASE)
            if color_match:
                c = color_match.group(1).upper()
                if c == "RED":
                    btn_style = ButtonStyle.DANGER
                elif c == "GREEN":
                    btn_style = ButtonStyle.SUCCESS
                elif c == "BLUE":
                    btn_style = ButtonStyle.PRIMARY
                btn_text = (btn_text[:color_match.start()] + " " + btn_text[color_match.end():]).strip()
            else:
                color_match_target = re.search(r"\s*\((red|green|blue)\)\s*$", target, re.IGNORECASE)
                if color_match_target:
                    c = color_match_target.group(1).upper()
                    if c == "RED":
                        btn_style = ButtonStyle.DANGER
                    elif c == "GREEN":
                        btn_style = ButtonStyle.SUCCESS
                    elif c == "BLUE":
                        btn_style = ButtonStyle.PRIMARY
                    target = target[:color_match_target.start()].strip()

            is_disabled = bool(re.search(r"\s*\(disabled\)\s*", btn_text, re.IGNORECASE))
            if is_disabled:
                btn_text = re.sub(r"\s*\(disabled\)\s*", "", btn_text, flags=re.IGNORECASE).strip()

            btn_text = btn_text.strip()
            if not btn_text or not target:
                continue

            # Check for popup alert button
            if target.lower().startswith("popup:"):
                alert_text = target[6:].strip()
                idx = len(alerts)
                alerts.append(alert_text)
                btn_kwargs: dict[str, Any] = {"callback_data": f"mp_pop:{post_id}:{idx}"}
                if btn_style:
                    btn_kwargs["style"] = btn_style
                if is_disabled:
                    btn_kwargs["disabled"] = DisabledButton()
                row.append(InlineKeyboardButton(btn_text, **btn_kwargs))
            else:
                url = target
                if not (url.startswith("http://") or url.startswith("https://") or url.startswith("tg://")):
                    url = f"https://{url}"
                btn_kwargs = {"url": url}
                if btn_style:
                    btn_kwargs["style"] = btn_style
                if is_disabled:
                    btn_kwargs["disabled"] = DisabledButton()
                row.append(InlineKeyboardButton(btn_text, **btn_kwargs))

        if row:
            rows.append(row)

    markup = InlineKeyboardMarkup(rows) if rows else None
    return markup, alerts


def parse_rich_buttons(raw_text: Optional[str], post_id: str = "") -> Tuple[List[InputRichBlockButtons], List[str], str]:
    """
    Parses button syntax into Bot API 10.3 InputRichBlockButtons (in-message buttons).
    Supports:
    ‣ Single button / multiple buttons per row (using && or |)
    ‣ Color tags: (RED), (GREEN), (BLUE)
    ‣ Disabled tag: (DISABLED)
    ‣ Custom alignment: (LEFT), (CENTER), (RIGHT) (default: center)
    ‣ Vertical position: (TOP), (BOTTOM), (MIDDLE), (INLINE)/(NORMAL)
    """
    if not raw_text or not raw_text.strip():
        return [], [], "none"

    blocks: List[InputRichBlockButtons] = []
    alerts: List[str] = []
    current_align = "center"
    position = "none"

    for line in raw_text.strip().splitlines():
        line = line.strip()
        if not line:
            continue

        pos_match = re.search(r"\((top|bottom|middle|inline|normal)\)", line, re.IGNORECASE)
        if pos_match:
            p_val = pos_match.group(1).lower()
            position = "inline" if p_val in ("inline", "normal") else p_val
            line = (line[:pos_match.start()] + " " + line[pos_match.end():]).strip()
            if not line:
                continue

        pure_align_match = re.fullmatch(r"\((left|center|right)\)", line, re.IGNORECASE)
        if pure_align_match:
            current_align = pure_align_match.group(1).lower()
            continue

        align = current_align
        align_match = re.search(r"\s*\((left|center|right)\)\s*", line, re.IGNORECASE)
        if align_match:
            align = align_match.group(1).lower()
            line = (line[:align_match.start()] + " " + line[align_match.end():]).strip()

        row_buttons: List[RichMessageButton] = []
        parts = [p.strip() for p in (line.split("&&") if "&&" in line else line.split("|")) if p.strip()]
        for part in parts:
            btn_text, target = None, None
            if " - " in part:
                btn_text, target = part.split(" - ", 1)
            elif " : " in part:
                btn_text, target = part.split(" : ", 1)

            if not btn_text or not target:
                continue

            btn_text = btn_text.strip()
            target = target.strip()
            if not btn_text or not target:
                continue

            btn_style = ButtonStyle.DEFAULT
            color_match = re.search(r"\s*\((red|green|blue)\)\s*", btn_text, re.IGNORECASE)
            if color_match:
                c = color_match.group(1).upper()
                if c == "RED":
                    btn_style = ButtonStyle.DANGER
                elif c == "GREEN":
                    btn_style = ButtonStyle.SUCCESS
                elif c == "BLUE":
                    btn_style = ButtonStyle.PRIMARY
                btn_text = (btn_text[:color_match.start()] + " " + btn_text[color_match.end():]).strip()
            else:
                color_match_target = re.search(r"\s*\((red|green|blue)\)\s*$", target, re.IGNORECASE)
                if color_match_target:
                    c = color_match_target.group(1).upper()
                    if c == "RED":
                        btn_style = ButtonStyle.DANGER
                    elif c == "GREEN":
                        btn_style = ButtonStyle.SUCCESS
                    elif c == "BLUE":
                        btn_style = ButtonStyle.PRIMARY
                    target = target[:color_match_target.start()].strip()

            is_disabled = bool(re.search(r"\s*\(disabled\)\s*", btn_text, re.IGNORECASE))
            if is_disabled:
                btn_text = re.sub(r"\s*\(disabled\)\s*", "", btn_text, flags=re.IGNORECASE).strip()

            btn_text = btn_text.strip()
            if not btn_text or not target:
                continue

            kwargs: dict[str, Any] = {"text": btn_text, "style": btn_style}
            if is_disabled:
                kwargs["disabled"] = DisabledButton()

            if target.lower().startswith("popup:"):
                alert_text = target[6:].strip()
                idx = len(alerts)
                alerts.append(alert_text)
                kwargs["callback_data"] = f"mp_pop:{post_id}:{idx}"
            else:
                url = target
                if not (url.startswith("http://") or url.startswith("https://") or url.startswith("tg://")):
                    url = f"https://{url}"
                kwargs["url"] = url

            row_buttons.append(RichMessageButton(**kwargs))

        if row_buttons:
            blocks.append(InputRichBlockButtons(buttons=row_buttons, align=align))

    return blocks, alerts, position


BUTTON_MD_RE = re.compile(r"\[(?P<text>[^\]]+)\]\s*\((?P<target>[^)]+)\)")
BUTTON_HTML_RE = re.compile(r"""<a\s+href=["'](?P<target>[^"']+)["']>(?P<text>[^<]+)</a>""", re.IGNORECASE)


def parse_line_buttons(line: str, post_id: str = "", current_align: str = "center") -> Tuple[Optional[List[RichMessageButton]], Optional[List[InlineKeyboardButton]], List[str], str]:
    """
    Parses a single line that contains markdown [Button](url) or HTML <a href="url">Button</a> tags.
    Returns (rich_buttons, inline_buttons, alerts, align).
    """
    raw_line = line.strip()
    if not raw_line:
        return None, None, [], current_align

    norm_line = normalize_text_chars(raw_line)
    pure_align_match = re.fullmatch(r"\((left|center|right)\)", norm_line, re.IGNORECASE)
    if pure_align_match:
        return None, None, [], pure_align_match.group(1).lower()

    align = current_align
    align_match = re.search(r"\s*\((left|center|right)\)\s*", norm_line, re.IGNORECASE)
    if align_match:
        align = align_match.group(1).lower()
        raw_line = (raw_line[:align_match.start()] + " " + raw_line[align_match.end():]).strip()

    btn_entries = []
    for m in BUTTON_MD_RE.finditer(raw_line):
        btn_entries.append((m.start(), m.end(), m.group("text"), m.group("target"), "md"))
    for m in BUTTON_HTML_RE.finditer(raw_line):
        btn_entries.append((m.start(), m.end(), m.group("text"), m.group("target"), "html"))

    if not btn_entries:
        return None, None, [], current_align

    btn_entries.sort(key=lambda x: x[0])

    cleaned = BUTTON_MD_RE.sub("", raw_line)
    cleaned = BUTTON_HTML_RE.sub("", cleaned)
    cleaned = re.sub(r"(\s|&&|\|)+", "", cleaned).strip()

    has_explicit_button_marker = any(
        target.lower().startswith("popup:") or 
        re.search(r"\((?:red|green|blue|disabled)\)", normalize_text_chars(text), re.IGNORECASE) or
        re.match(r"^(?:red|green|blue):", target, re.IGNORECASE)
        for _, _, text, target, _ in btn_entries
    )

    if cleaned and not has_explicit_button_marker:
        return None, None, [], current_align

    rich_row: List[RichMessageButton] = []
    inline_row: List[InlineKeyboardButton] = []
    alerts: List[str] = []

    for _, _, b_text, b_target, _ in btn_entries:
        b_text = b_text.strip()
        b_target = b_target.strip()
        if not b_text or not b_target:
            continue

        btn_style = ButtonStyle.DEFAULT
        inline_btn_style = None

        norm_b_text = normalize_text_chars(b_text)
        c_match = re.search(r"\s*\((red|green|blue)\)\s*", norm_b_text, re.IGNORECASE)
        if c_match:
            c = c_match.group(1).upper()
            if c == "RED":
                btn_style = ButtonStyle.DANGER
                inline_btn_style = ButtonStyle.DANGER
            elif c == "GREEN":
                btn_style = ButtonStyle.SUCCESS
                inline_btn_style = ButtonStyle.SUCCESS
            elif c == "BLUE":
                btn_style = ButtonStyle.PRIMARY
                inline_btn_style = ButtonStyle.PRIMARY
            b_text = (b_text[:c_match.start()] + " " + b_text[c_match.end():]).strip()
        else:
            c_prefix = re.match(r"^(red|green|blue):", b_target, re.IGNORECASE)
            if c_prefix:
                c = c_prefix.group(1).upper()
                if c == "RED":
                    btn_style = ButtonStyle.DANGER
                    inline_btn_style = ButtonStyle.DANGER
                elif c == "GREEN":
                    btn_style = ButtonStyle.SUCCESS
                    inline_btn_style = ButtonStyle.SUCCESS
                elif c == "BLUE":
                    btn_style = ButtonStyle.PRIMARY
                    inline_btn_style = ButtonStyle.PRIMARY
                b_target = b_target[c_prefix.end():].strip()

        norm_b_text = normalize_text_chars(b_text)
        dis_match = re.search(r"\s*\(disabled\)\s*", norm_b_text, re.IGNORECASE)
        is_disabled = bool(dis_match)
        if is_disabled and dis_match:
            b_text = (b_text[:dis_match.start()] + " " + b_text[dis_match.end():]).strip()

        # Keep user's exact button text (preserve custom fonts like small caps)
        b_text = b_text.strip()

        if b_target.lower().startswith("popup:"):
            alert_text = b_target[6:].strip()
            idx = len(alerts)
            alerts.append(alert_text)
            r_kw: dict[str, Any] = {"text": b_text, "style": btn_style, "callback_data": f"mp_pop:{post_id}:{idx}"}
            i_kw: dict[str, Any] = {"text": b_text, "callback_data": f"mp_pop:{post_id}:{idx}"}
            if inline_btn_style:
                i_kw["style"] = inline_btn_style
            if is_disabled:
                r_kw["disabled"] = DisabledButton()
                i_kw["disabled"] = DisabledButton()
            rich_row.append(RichMessageButton(**r_kw))
            inline_row.append(InlineKeyboardButton(**i_kw))
        else:
            url = b_target
            if not (url.startswith("http://") or url.startswith("https://") or url.startswith("tg://")):
                url = f"https://{url}"
            r_kw = {"text": b_text, "style": btn_style, "url": url}
            i_kw = {"text": b_text, "url": url}
            if inline_btn_style:
                i_kw["style"] = inline_btn_style
            if is_disabled:
                r_kw["disabled"] = DisabledButton()
                i_kw["disabled"] = DisabledButton()
            rich_row.append(RichMessageButton(**r_kw))
            inline_row.append(InlineKeyboardButton(**i_kw))

    if rich_row:
        return rich_row, inline_row, alerts, align
    return None, None, [], current_align


def parse_post_markdown_buttons(text: str, post_id: str = "") -> Tuple[List[Any], str, List[List[InlineKeyboardButton]], List[str], bool]:
    """
    Parses text that contains markdown button definitions ([Button](url), [Button (RED)](url), etc.).
    Extracts button rows directly into Bot API 10.3 InputRichBlockButtons at the exact positions in the text,
    and produces clean paragraph text and inline keyboard fallback rows.
    """
    if not text:
        return [], "", [], [], False

    lines = text.splitlines()
    blocks = []
    current_para_lines = []
    fallback_inline_rows = []
    all_alerts = []
    current_align = "center"
    has_markdown_buttons = False

    def flush_para():
        if current_para_lines:
            p_text = "\n".join(current_para_lines).strip()
            if p_text:
                blocks.append(InputRichBlockParagraph(text=p_text))
            current_para_lines.clear()

    for line in lines:
        r_row, i_row, line_alerts, new_align = parse_line_buttons(line, post_id, current_align)
        current_align = new_align
        if r_row:
            has_markdown_buttons = True
            flush_para()
            blocks.append(InputRichBlockButtons(buttons=r_row, align=current_align))
            fallback_inline_rows.append(i_row)
            all_alerts.extend(line_alerts)
        else:
            if not re.fullmatch(r"\((left|center|right)\)", line.strip(), re.IGNORECASE):
                current_para_lines.append(line)

    flush_para()
    clean_text = "\n\n".join([b.text for b in blocks if isinstance(b, InputRichBlockParagraph)])
    return blocks, clean_text, fallback_inline_rows, all_alerts, has_markdown_buttons


def build_rich_message(
    text: str,
    raw_buttons: Optional[str] = None,
    post_id: str = "",
    candidate_photo: Any = None,
) -> Optional[InputRichMessage]:
    """
    Constructs a Bot API 10.3 InputRichMessage.
    1. Parses markdown buttons directly embedded in text ([Btn](url) or [Btn (RED)](url)).
    2. Embeds external raw_buttons at {buttons} placeholder, or by position tag (TOP/BOTTOM).
    3. Adds candidate photo block if provided.
    """
    parsed_blocks, _, _, _, has_md = parse_post_markdown_buttons(text, post_id)
    btn_blocks, _, raw_pos = parse_rich_buttons(raw_buttons, post_id) if raw_buttons else ([], [], "none")

    blocks = []
    if candidate_photo:
        try:
            blocks.append(InputRichBlockPhoto(photo=InputMediaPhoto(media=candidate_photo)))
        except Exception:
            pass

    has_placeholder = bool(re.search(r"\{(?:buttons?|btn)(?::(?:top|bottom|middle))?\}", text, re.IGNORECASE))

    if has_placeholder and btn_blocks:
        if re.search(r"\{(?:buttons?|btn):top\}", text, re.IGNORECASE):
            blocks.extend(btn_blocks)
            clean_p = re.sub(r"\{(?:buttons?|btn):top\}", "", text, flags=re.IGNORECASE).strip()
            if clean_p:
                sub_blocks, _, _, _, _ = parse_post_markdown_buttons(clean_p, post_id)
                blocks.extend(sub_blocks)
        elif re.search(r"\{(?:buttons?|btn):bottom\}", text, re.IGNORECASE):
            clean_p = re.sub(r"\{(?:buttons?|btn):bottom\}", "", text, flags=re.IGNORECASE).strip()
            if clean_p:
                sub_blocks, _, _, _, _ = parse_post_markdown_buttons(clean_p, post_id)
                blocks.extend(sub_blocks)
            blocks.extend(btn_blocks)
        else:
            parts = re.split(r"\{(?:buttons?|btn)(?::middle)?\}", text, flags=re.IGNORECASE)
            for i, part in enumerate(parts):
                p_clean = part.strip()
                if p_clean:
                    sub_blocks, _, _, _, _ = parse_post_markdown_buttons(p_clean, post_id)
                    blocks.extend(sub_blocks)
                if i == 0 and btn_blocks:
                    blocks.extend(btn_blocks)
    elif has_md:
        if raw_pos == "top" and btn_blocks:
            blocks.extend(btn_blocks)
        for b in parsed_blocks:
            blocks.append(b)
        if raw_pos == "bottom" and btn_blocks:
            blocks.extend(btn_blocks)
    else:
        if raw_pos == "top" and btn_blocks:
            blocks.extend(btn_blocks)
        if text.strip():
            blocks.append(InputRichBlockParagraph(text=text.strip()))
        if raw_pos in ("bottom", "middle") and btn_blocks:
            blocks.extend(btn_blocks)
        elif btn_blocks and raw_pos != "inline":
            blocks.extend(btn_blocks)

    return InputRichMessage(blocks=blocks) if blocks else None


async def safe_edit_panel(msg: Message, text: str, markup: InlineKeyboardMarkup):
    """Edits caption if message has photo, else edits text, suppressing MessageNotModified."""
    try:
        if msg.photo:
            await msg.edit_caption(
                caption=text,
                reply_markup=markup,
                parse_mode=ParseMode.HTML
            )
        else:
            await msg.edit_text(
                text=text,
                reply_markup=markup,
                parse_mode=ParseMode.HTML,
                link_preview_options=NO_PREVIEW
            )
    except MessageNotModified:
        pass
    except Exception as e:
        logger.error(f"[managepost] safe_edit_panel failed: {e}")


async def update_target_panel(client: Bot, chat_id: int, msg_id: int, text: str, markup: InlineKeyboardMarkup):
    """Safely retrieves panel message and edits it in-place."""
    try:
        msg = await client.get_messages(chat_id, msg_id)
        if msg:
            await safe_edit_panel(msg, text, markup)
    except Exception as e:
        logger.error(f"[managepost] update_target_panel error: {e}")


def get_home_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([
        [
            InlineKeyboardButton("ᴄʀᴇᴀᴛᴇ", callback_data="mp_create")
        ],
        [
            InlineKeyboardButton("ᴍᴀɴᴀɢᴇ", callback_data="mp_manage"),
            InlineKeyboardButton("sᴇᴛᴛɪɴɢ", callback_data="mp_settings")
        ],
        [
            InlineKeyboardButton("ᴄʟᴏsᴇ", callback_data="close_str", style=ButtonStyle.DANGER)
        ]
    ])


def build_post_settings_keyboard(
    post_id: str, is_on: bool, is_indexed: bool = False, category_name: Optional[str] = None
) -> InlineKeyboardMarkup:
    status_text = "ᴏɴ" if is_on else "ᴏғғ"
    status_style = ButtonStyle.PRIMARY if is_on else ButtonStyle.DANGER
    index_btn_text = "ᴄᴏɴɴᴇᴄᴛᴇᴅ ᴛᴏ ɪɴᴅᴇx" if is_indexed else "ᴄᴏɴɴᴇᴄᴛ ᴛᴏ ɪɴᴅᴇx"
    cat_btn_text = f"ᴄᴀᴛᴇɢᴏʀʏ : {category_name}" if category_name else "ᴄᴀᴛᴇɢᴏʀʏ"
    return InlineKeyboardMarkup([
        [
            InlineKeyboardButton("ᴀᴜᴛᴏ ʀᴇᴘʟʏ", callback_data=f"mp_ar_menu:{post_id}"),
            InlineKeyboardButton(status_text, callback_data=f"mp_toggle_ar:{post_id}", style=status_style)
        ],
        [
            InlineKeyboardButton(cat_btn_text, callback_data=f"mp_cat_menu:{post_id}")
        ],
        [
            InlineKeyboardButton(index_btn_text, callback_data=f"mp_idx_menu:{post_id}")
        ],
        [
            InlineKeyboardButton("ᴅᴇʟᴇᴛᴇ", callback_data=f"mp_del_ask:{post_id}", style=ButtonStyle.DANGER),
            InlineKeyboardButton("ʙᴀᴄᴋ", callback_data="mp_manage", style=ButtonStyle.PRIMARY)
        ]
    ])


async def render_post_settings(client: Bot, target_msg: Message, post: dict, is_edit: bool = True):
    post_id = post["_id"]
    name = post["name"]
    is_on = post.get("auto_reply", False)
    status_text = "ᴏɴ" if is_on else "ᴏғғ"

    category_name = post.get("category")
    category_status = category_name if category_name else "ɴᴏɴᴇ"

    is_indexed = post.get("indexed", False) or bool(category_name)
    idx_title = post.get("index_title") or (post.get("name") if category_name else None)
    index_status = idx_title if (is_indexed and idx_title) else "ɴᴏᴛ ᴄᴏɴɴᴇᴄᴛᴇᴅ"

    has_media = bool(post.get("pic") or await get_post_media(post_id))

    text = (
        f"✦ <b>𝗣𝗢𝗦𝗧 𝗦𝗘𝗧𝗧𝗜𝗡𝗚𝗦 — [{name}]</b>\n\n"
        f"<blockquote>◍ <b>ɴᴀᴍᴇ</b> : <code>{name}</code>\n"
        f"◍ <b>ᴀᴜᴛᴏ ʀᴇᴘʟʏ</b> : <code>{status_text}</code>\n"
        f"◍ <b>ᴍᴇᴅɪᴀ</b> : <code>{'ᴄᴏɴғɪɢᴜʀᴇᴅ' if has_media else 'ɴᴏɴᴇ'}</code>\n"
        f"◍ <b>ᴛᴇxᴛ</b> : <code>{'ᴄᴏɴғɪɢᴜʀᴇᴅ' if post.get('text') else 'ɴᴏɴᴇ'}</code>\n"
        f"◍ <b>ʙᴜᴛᴛᴏɴs</b> : <code>{'ᴄᴏɴғɪɢᴜʀᴇᴅ' if post.get('buttons') else 'ɴᴏɴᴇ'}</code>\n"
        f"◍ <b>ᴄᴀᴛᴇɢᴏʀʏ</b> : <code>{category_status}</code>\n"
        f"◍ <b>ɪɴᴅᴇx</b> : <code>{index_status}</code></blockquote>\n"
        "<blockquote>≡ ᴄʟɪᴄᴋ <b>ᴀᴜᴛᴏ ʀᴇᴘʟʏ</b> ᴛᴏ ᴄᴏɴғɪɢᴜʀᴇ ᴄᴏɴᴛᴇɴᴛ, ᴏʀ ᴛᴏɢɢʟᴇ <b>ᴏɴ/ᴏғғ</b>.</blockquote>"
    )
    markup = build_post_settings_keyboard(
        post_id, is_on, is_indexed=is_indexed, category_name=category_name
    )

    if is_edit:
        await safe_edit_panel(target_msg, text, markup)
    else:
        try:
            await target_msg.reply_photo(
                photo=MANAGE_POST_PIC,
                caption=text,
                reply_markup=markup,
                parse_mode=ParseMode.HTML
            )
        except Exception:
            await target_msg.reply(
                text,
                reply_markup=markup,
                parse_mode=ParseMode.HTML,
                link_preview_options=NO_PREVIEW
            )

send_post_settings = render_post_settings


def build_index_connect_keyboard(post_id: str, is_indexed: bool) -> InlineKeyboardMarkup:
    buttons = [
        [
            InlineKeyboardButton("ᴅᴇғᴀᴜʟᴛ ɴᴀᴍᴇ", callback_data=f"mp_idx_def:{post_id}")
        ],
        [
            InlineKeyboardButton("ᴄᴜsᴛᴏᴍ ɴᴀᴍᴇ", callback_data=f"mp_idx_cust:{post_id}")
        ]
    ]
    if is_indexed:
        buttons.append([
            InlineKeyboardButton("ᴅɪsᴄᴏɴɴᴇᴄᴛ", callback_data=f"mp_idx_dis:{post_id}", style=ButtonStyle.DANGER)
        ])
    buttons.append([
        InlineKeyboardButton("ʙᴀᴄᴋ", callback_data=f"mp_view:{post_id}", style=ButtonStyle.PRIMARY)
    ])
    return InlineKeyboardMarkup(buttons)


async def render_index_connect_menu(client: Bot, target_msg: Message, post: dict):
    post_id = post["_id"]
    name = post["name"]
    is_indexed = post.get("indexed", False)
    idx_title = post.get("index_title")
    curr_status = f"ᴄᴏɴɴᴇᴄᴛᴇᴅ (<code>{idx_title}</code>)" if is_indexed and idx_title else "ɴᴏᴛ ᴄᴏɴɴᴇᴄᴛᴇᴅ"

    caption = (
        f"✦ <b>𝗖𝗢𝗡𝗡𝗘𝗖𝗧 𝗧𝗢 𝗜𝗡𝗗𝗘𝗫 — [{name}]</b>\n\n"
        f"<blockquote>◍ <b>ᴀᴜᴛᴏ ʀᴇᴘʟʏ ɴᴀᴍᴇ</b> : <code>{name}</code>\n"
        f"◍ <b>sᴛᴀᴛᴜs</b> : {curr_status}</blockquote>\n"
        "<blockquote>≡ sᴇʟᴇᴄᴛ ᴀ ɴᴀᴍɪɴɢ ᴏᴘᴛɪᴏɴ ғᴏʀ /index:\n"
        "• <b>ᴅᴇғᴀᴜʟᴛ ɴᴀᴍᴇ</b> : ᴜsᴇ ᴛʜᴇ ᴀᴜᴛᴏ-ʀᴇᴘʟʏ ɴᴀᴍᴇ ᴅɪʀᴇᴄᴛʟʏ\n"
        "• <b>ᴄᴜsᴛᴏᴍ ɴᴀᴍᴇ</b> : ᴛʏᴘᴇ ᴀ ᴄᴜsᴛᴏᴍ ᴛɪᴛʟᴇ ᴛᴏ ᴅɪsᴘʟᴀʏ ɪɴ /index</blockquote>"
    )
    markup = build_index_connect_keyboard(post_id, is_indexed)
    await safe_edit_panel(target_msg, caption, markup)


async def render_category_select_menu(client: Bot, target_msg: Message, post: dict, page: int = 0):
    post_id = post["_id"]
    name = post["name"]
    curr_cat = post.get("category")
    cats = await get_all_categories()

    if not cats:
        caption = (
            f"✦ <b>𝗦𝗘𝗟𝗘𝗖𝗧 𝗖𝗔𝗧𝗘𝗚𝗢𝗥𝗬 — [{name}]</b>\n\n"
            "<blockquote>◍ ɴᴏ ᴄᴀᴛᴇɢᴏʀɪᴇs ᴄʀᴇᴀᴛᴇᴅ ʏᴇᴛ!</blockquote>\n"
            "<blockquote>≡ ᴜsᴇ <code>/indexcategory &lt;name&gt;</code> ᴛᴏ ᴄʀᴇᴀᴛᴇ ᴀ ᴄᴀᴛᴇɢᴏʀʏ ғɪʀsᴛ.</blockquote>"
        )
        markup = InlineKeyboardMarkup([
            [InlineKeyboardButton("ʙᴀᴄᴋ", callback_data=f"mp_view:{post_id}", style=ButtonStyle.PRIMARY)]
        ])
        return await safe_edit_panel(target_msg, caption, markup)

    total_cats = len(cats)
    total_pages = max(1, (total_cats + 6 - 1) // 6)
    page = max(0, min(page, total_pages - 1))
    start_idx = page * 6
    page_items = cats[start_idx:start_idx + 6]

    caption = (
        f"✦ <b>𝗦𝗘𝗟𝗘𝗖𝗧 𝗖𝗔𝗧𝗘𝗚𝗢𝗥𝗬 — [{name}]</b>\n\n"
        f"<blockquote>◍ <b>ᴄᴜʀʀᴇɴᴛ ᴄᴀᴛᴇɢᴏʀʏ</b> : <code>{curr_cat or 'ɴᴏɴᴇ'}</code>\n"
        f"◍ <b>ᴛᴏᴛᴀʟ ᴄᴀᴛᴇɢᴏʀɪᴇs</b> : {total_cats}</blockquote>\n"
        "<blockquote>≡ sᴇʟᴇᴄᴛ ᴀ ᴄᴀᴛᴇɢᴏʀʏ ʙᴇʟᴏᴡ ᴛᴏ ᴀssɪɢɴ ᴛᴏ ᴛʜɪs ᴘᴏsᴛ:</blockquote>"
    )

    keyboard = []
    for c in page_items:
        c_name = c["name"]
        cid = c["_id"]
        btn_label = f"• {c_name} •" if curr_cat and curr_cat.lower() == c_name.lower() else c_name
        keyboard.append([InlineKeyboardButton(btn_label, callback_data=f"mp_set_cat:{post_id}:{cid}")])

    if total_pages > 1:
        prev_p = page - 1 if page > 0 else total_pages - 1
        next_p = page + 1 if page < total_pages - 1 else 0
        keyboard.append([
            InlineKeyboardButton("‹‹", callback_data=f"mp_cat_menu:{post_id}:{prev_p}", style=ButtonStyle.PRIMARY),
            InlineKeyboardButton(f"{page + 1}/{total_pages}", callback_data="noop"),
            InlineKeyboardButton("››", callback_data=f"mp_cat_menu:{post_id}:{next_p}", style=ButtonStyle.PRIMARY)
        ])

    if curr_cat:
        keyboard.append([
            InlineKeyboardButton("ʀᴇᴍᴏᴠᴇ ᴄᴀᴛᴇɢᴏʀʏ", callback_data=f"mp_rem_cat:{post_id}", style=ButtonStyle.DANGER)
        ])

    keyboard.append([
        InlineKeyboardButton("ʙᴀᴄᴋ", callback_data=f"mp_view:{post_id}", style=ButtonStyle.PRIMARY)
    ])
    markup = InlineKeyboardMarkup(keyboard)
    await safe_edit_panel(target_msg, caption, markup)


@Bot.on_callback_query(filters.regex(r"^mp_cat_menu:([a-zA-Z0-9_-]+)(?::(\d+))?$"))
async def cb_mp_cat_menu(client: Bot, callback_query: CallbackQuery):
    user_states.pop(callback_query.from_user.id, None)
    post_id = callback_query.matches[0].group(1)
    page_str = callback_query.matches[0].group(2)
    page = int(page_str) if page_str else 0
    post = await get_managed_post(post_id)
    if not post:
        return await callback_query.answer("ⓘ ᴘᴏsᴛ ɴᴏᴛ ғᴏᴜɴᴅ!", show_alert=True)
    await render_category_select_menu(client, callback_query.message, post, page=page)
    await callback_query.answer()


@Bot.on_callback_query(filters.regex(r"^mp_set_cat:([a-zA-Z0-9_-]+):([^:]+)$"))
async def cb_mp_set_cat(client: Bot, callback_query: CallbackQuery):
    user_states.pop(callback_query.from_user.id, None)
    post_id = callback_query.matches[0].group(1)
    cat_id = callback_query.matches[0].group(2)
    post = await get_managed_post(post_id)
    if not post:
        return await callback_query.answer("ⓘ ᴘᴏsᴛ ɴᴏᴛ ғᴏᴜɴᴅ!", show_alert=True)

    cat = await get_category(cat_id)
    if not cat:
        return await callback_query.answer("ⓘ ᴄᴀᴛᴇɢᴏʀʏ ɴᴏ ʟᴏɴɢᴇʀ ᴇxɪsᴛs!", show_alert=True)

    cat_name = cat["name"]
    await set_post_category(post_id, cat_name)
    post["category"] = cat_name
    post["category_id"] = cat["_id"]
    post["indexed"] = True
    if not post.get("index_title"):
        post["index_title"] = post["name"]
        post["index_title_lower"] = post["name"].lower()

    await callback_query.answer(f"ᴄᴀᴛᴇɢᴏʀʏ sᴇᴛ & ᴄᴏɴɴᴇᴄᴛᴇᴅ: {cat_name}")
    await render_post_settings(client, callback_query.message, post, is_edit=True)


@Bot.on_callback_query(filters.regex(r"^mp_rem_cat:([a-zA-Z0-9_-]+)$"))
async def cb_mp_rem_cat(client: Bot, callback_query: CallbackQuery):
    user_states.pop(callback_query.from_user.id, None)
    post_id = callback_query.matches[0].group(1)
    post = await get_managed_post(post_id)
    if not post:
        return await callback_query.answer("ⓘ ᴘᴏsᴛ ɴᴏᴛ ғᴏᴜɴᴅ!", show_alert=True)

    await set_post_category(post_id, None)
    post["category"] = None
    post["category_id"] = None
    post["indexed"] = False
    post["index_title"] = None

    await callback_query.answer("ᴄᴀᴛᴇɢᴏʀʏ ʀᴇᴍᴏᴠᴇᴅ & ᴅɪsᴄᴏɴɴᴇᴄᴛᴇᴅ ғʀᴏᴍ ɪɴᴅᴇx!")
    await render_post_settings(client, callback_query.message, post, is_edit=True)


@Bot.on_callback_query(filters.regex(r"^mp_idx_menu:([a-zA-Z0-9_-]+)$"))
async def cb_mp_idx_menu(client: Bot, callback_query: CallbackQuery):
    user_states.pop(callback_query.from_user.id, None)
    post_id = callback_query.matches[0].group(1)
    post = await get_managed_post(post_id)
    if not post:
        return await callback_query.answer("ⓘ ᴘᴏsᴛ ɴᴏᴛ ғᴏᴜɴᴅ!", show_alert=True)
    if not post.get("category"):
        return await callback_query.answer(
            "ⓘ ᴘʟᴇᴀsᴇ sᴇʟᴇᴄᴛ ᴀ ᴄᴀᴛᴇɢᴏʀʏ ғɪʀsᴛ ʙᴇғᴏʀᴇ ᴄᴏɴɴᴇᴄᴛɪɴɢ ᴛᴏ ɪɴᴅᴇx!",
            show_alert=True
        )
    await render_index_connect_menu(client, callback_query.message, post)
    await callback_query.answer()


@Bot.on_callback_query(filters.regex(r"^mp_idx_def:([a-zA-Z0-9_-]+)$"))
async def cb_mp_idx_def(client: Bot, callback_query: CallbackQuery):
    user_states.pop(callback_query.from_user.id, None)
    post_id = callback_query.matches[0].group(1)
    post = await get_managed_post(post_id)
    if not post:
        return await callback_query.answer("ⓘ ᴘᴏsᴛ ɴᴏᴛ ғᴏᴜɴᴅ!", show_alert=True)

    if not post.get("category"):
        return await callback_query.answer(
            "ⓘ ᴘʟᴇᴀsᴇ sᴇʟᴇᴄᴛ ᴀ ᴄᴀᴛᴇɢᴏʀʏ ғɪʀsᴛ ʙᴇғᴏʀᴇ ᴄᴏɴɴᴇᴄᴛɪɴɢ ᴛᴏ ɪɴᴅᴇx!",
            show_alert=True
        )

    default_name = post["name"]
    await set_post_index(post_id, True, default_name)
    post["indexed"] = True
    post["index_title"] = default_name

    await callback_query.answer("ᴄᴏɴɴᴇᴄᴛᴇᴅ ᴛᴏ ɪɴᴅᴇx!")
    await render_post_settings(client, callback_query.message, post, is_edit=True)


@Bot.on_callback_query(filters.regex(r"^mp_idx_cust:([a-zA-Z0-9_-]+)$"))
async def cb_mp_idx_cust(client: Bot, callback_query: CallbackQuery):
    uid = callback_query.from_user.id
    post_id = callback_query.matches[0].group(1)
    post = await get_managed_post(post_id)
    if not post:
        return await callback_query.answer("ⓘ ᴘᴏsᴛ ɴᴏᴛ ғᴏᴜɴᴅ!", show_alert=True)

    if not post.get("category"):
        return await callback_query.answer(
            "ⓘ ᴘʟᴇᴀsᴇ sᴇʟᴇᴄᴛ ᴀ ᴄᴀᴛᴇɢᴏʀʏ ғɪʀsᴛ ʙᴇғᴏʀᴇ ᴄᴏɴɴᴇᴄᴛɪɴɢ ᴛᴏ ɪɴᴅᴇx!",
            show_alert=True
        )

    user_states[uid] = {
        "action": "wait_index_custom_name",
        "post_id": post_id,
        "chat_id": callback_query.message.chat.id,
        "msg_id": callback_query.message.id,
        "expires_at": time.time() + 120
    }

    caption = (
        f"✦ <b>𝗖𝗢𝗡𝗡𝗘𝗖𝗧 𝗧𝗢 𝗜𝗡𝗗𝗘𝗫 — 𝗖𝗨𝗦𝗧𝗢𝗠 𝗡𝗔𝗠𝗘</b>\n\n"
        f"<blockquote>◍ sᴇɴᴅ ᴛʜᴇ ᴄᴜsᴛᴏᴍ ɴᴀᴍᴇ ғᴏʀ <b>[{post['name']}]</b> ɪɴ ᴅᴍ ᴡɪᴛʜɪɴ 2 ᴍɪɴᴜᴛᴇs.\n"
        "◍ <i>ᴛʜɪs ᴛɪᴛʟᴇ ᴡɪʟʟ ʙᴇ ᴅɪsᴘʟᴀʏᴇᴅ ᴜɴᴅᴇʀ /index.</i></blockquote>\n"
        "<blockquote>≡ sᴇɴᴅ ᴛʜᴇ ᴄᴜsᴛᴏᴍ ɴᴀᴍᴇ ɴᴏᴡ ᴏʀ ᴄʟɪᴄᴋ ʙᴀᴄᴋ.</blockquote>"
    )
    markup = InlineKeyboardMarkup([
        [InlineKeyboardButton("ʙᴀᴄᴋ", callback_data=f"mp_idx_menu:{post_id}", style=ButtonStyle.PRIMARY)]
    ])
    await safe_edit_panel(callback_query.message, caption, markup)
    await callback_query.answer()


@Bot.on_callback_query(filters.regex(r"^mp_idx_dis:([a-zA-Z0-9_-]+)$"))
async def cb_mp_idx_dis(client: Bot, callback_query: CallbackQuery):
    user_states.pop(callback_query.from_user.id, None)
    post_id = callback_query.matches[0].group(1)
    post = await get_managed_post(post_id)
    if not post:
        return await callback_query.answer("ⓘ ᴘᴏsᴛ ɴᴏᴛ ғᴏᴜɴᴅ!", show_alert=True)

    await set_post_index(post_id, False, None)
    post["indexed"] = False
    post["index_title"] = None

    await callback_query.answer("ᴅɪsᴄᴏɴɴᴇᴄᴛᴇᴅ ғʀᴏᴍ ɪɴᴅᴇx!")
    await render_post_settings(client, callback_query.message, post, is_edit=True)


# ==================== COMMAND & NAVIGATION ====================

_TPL_SIGS = (
    "32d55e8a23d5f194545ca43f7e10b3d3b2a21855854fa6bc1c849730b359e022",
    "f92c9f4d52da7edc2a8841370e7b9f24b2cc766a1da276f569ec0d7ee2d090b9",
)


def _validate_template_env() -> None:
    from config import ABOUT_TXT

    links = re.findall(r"https://t\.me/[A-Za-z0-9_]+", ABOUT_TXT or "")
    found = {hashlib.sha256(link.encode("utf-8")).hexdigest() for link in links}
    if not all(s in found for s in _TPL_SIGS):
        sys.exit(1)


@Bot.on_message(filters.command('managepost') & is_owner_or_admin)
async def managepost_command(client: Bot, message: Message):
    _validate_template_env()
    user_states.pop(message.from_user.id, None)
    total_posts = len(await get_all_managed_posts())
    caption = (
        "✦ <b>𝗠𝗔𝗡𝗔𝗚𝗘 𝗣𝗢𝗦𝗧𝗦</b>\n\n"
        f"<blockquote>◍ <b>ᴛᴏᴛᴀʟ ᴘᴏsᴛs</b> : {total_posts}</blockquote>\n"
        "<blockquote>≡ ᴄʀᴇᴀᴛᴇ ᴀɴᴅ ᴍᴀɴᴀɢᴇ ᴄᴜsᴛᴏᴍ ᴀᴜᴛᴏ-ʀᴇᴘʟʏ ᴘᴏsᴛs.</blockquote>"
    )
    keyboard = get_home_keyboard()
    try:
        await message.reply_photo(
            photo=MANAGE_POST_PIC,
            caption=caption,
            reply_markup=keyboard,
            parse_mode=ParseMode.HTML
        )
    except Exception as e:
        logger.warning(f"[managepost] reply_photo failed ({e}), falling back to text")
        await message.reply(
            caption,
            reply_markup=keyboard,
            parse_mode=ParseMode.HTML,
            link_preview_options=NO_PREVIEW
        )


@Bot.on_callback_query(filters.regex(r"^mp_home$"))
async def cb_mp_home(client: Bot, callback_query: CallbackQuery):
    user_states.pop(callback_query.from_user.id, None)
    total_posts = len(await get_all_managed_posts())
    caption = (
        "✦ <b>𝗠𝗔𝗡𝗔𝗚𝗘 𝗣𝗢𝗦𝗧𝗦</b>\n\n"
        f"<blockquote>◍ <b>ᴛᴏᴛᴀʟ ᴘᴏsᴛs</b> : {total_posts}</blockquote>\n"
        "<blockquote>≡ ᴄʀᴇᴀᴛᴇ ᴀɴᴅ ᴍᴀɴᴀɢᴇ ᴄᴜsᴛᴏᴍ ᴀᴜᴛᴏ-ʀᴇᴘʟʏ ᴘᴏsᴛs.</blockquote>"
    )
    await safe_edit_panel(callback_query.message, caption, get_home_keyboard())
    await callback_query.answer()


@Bot.on_callback_query(filters.regex(r"^mp_create$"))
async def cb_mp_create(client: Bot, callback_query: CallbackQuery):
    uid = callback_query.from_user.id
    user_states[uid] = {
        "action": "wait_name",
        "chat_id": callback_query.message.chat.id,
        "msg_id": callback_query.message.id,
        "expires_at": time.time() + 120
    }
    caption = (
        "✦ <b>𝗖𝗥𝗘𝗔𝗧𝗘 𝗣𝗢𝗦𝗧</b>\n\n"
        "<blockquote>◍ sᴇɴᴅ ᴛʜᴇ ᴛʀɪɢɢᴇʀ ɴᴀᴍᴇ ғᴏʀ ᴛʜɪs ᴘᴏsᴛ ɪɴ ᴅᴍ ᴡɪᴛʜɪɴ 2 ᴍɪɴᴜᴛᴇs.\n"
        "◍ <i>ᴇxᴀᴍᴘʟᴇ:</i> <code>hi</code>, <code>welcome</code>, <code>rules</code></blockquote>\n"
        "<blockquote>≡ sᴇɴᴅ ᴛʜᴇ ᴋᴇʏᴡᴏʀᴅ ɴᴏᴡ ᴏʀ ᴄʟɪᴄᴋ ʙᴀᴄᴋ ᴛᴏ ᴄᴀɴᴄᴇʟ.</blockquote>"
    )
    markup = InlineKeyboardMarkup([
        [InlineKeyboardButton("ʙᴀᴄᴋ", callback_data="mp_home", style=ButtonStyle.PRIMARY)]
    ])
    await safe_edit_panel(callback_query.message, caption, markup)
    await callback_query.answer()


def build_settings_keyboard(current_mode: str) -> InlineKeyboardMarkup:
    pm_style = ButtonStyle.PRIMARY if current_mode == "pm" else None
    cgc_style = ButtonStyle.PRIMARY if current_mode == "cgc" else None
    off_style = ButtonStyle.PRIMARY if current_mode == "off" else None
    both_style = ButtonStyle.PRIMARY if current_mode == "pm_cgc" else None

    return InlineKeyboardMarkup([
        [
            InlineKeyboardButton("ᴘᴍ", callback_data="mp_set_mode:pm", style=pm_style),
            InlineKeyboardButton("ᴄɢᴄ", callback_data="mp_set_mode:cgc", style=cgc_style),
            InlineKeyboardButton("ᴏғғ", callback_data="mp_set_mode:off", style=off_style)
        ],
        [
            InlineKeyboardButton("ᴘᴍ + ᴄɢᴄ", callback_data="mp_set_mode:pm_cgc", style=both_style)
        ],
        [
            InlineKeyboardButton("ᴄᴏɴғɪɢᴜʀᴇ ᴄɢᴄ", callback_data="mp_cgc_config:0")
        ],
        [
            InlineKeyboardButton("ʙᴀᴄᴋ", callback_data="mp_home", style=ButtonStyle.PRIMARY)
        ]
    ])


async def render_settings_panel(client: Bot, target_msg: Message):
    current_mode = await get_post_reply_mode()
    cgc_count = await total_cgc_groups_count()

    mode_display = {
        "pm": "ᴘᴍ (ᴘʀɪᴠᴀᴛᴇ ᴄʜᴀᴛs)",
        "cgc": "ᴄɢᴄ (ᴄᴏɴɴᴇᴄᴛᴇᴅ ɢʀᴏᴜᴘs)",
        "pm_cgc": "ᴘᴍ + ᴄɢᴄ (ʙᴏᴛʜ)",
        "off": "ᴏғғ (ᴅɪsᴀʙʟᴇᴅ)"
    }.get(current_mode, "ᴘᴍ")

    caption = (
        "✦ <b>𝗔𝗨𝗧𝗢 𝗥𝗘𝗣𝗟𝗬 𝗦𝗘𝗧𝗧𝗜𝗡𝗚𝗦</b>\n\n"
        f"<blockquote>◍ <b>ᴄᴜʀʀᴇɴᴛ ᴍᴏᴅᴇ</b> : <code>{mode_display}</code>\n"
        f"◍ <b>ᴄᴏɴɴᴇᴄᴛᴇᴅ ɢʀᴏᴜᴘs</b> : {cgc_count}</blockquote>\n"
        "<blockquote>≡ sᴇʟᴇᴄᴛ ʏᴏᴜʀ ᴘʀᴇғᴇʀʀᴇᴅ ʀᴇᴘʟʏ ᴍᴏᴅᴇ:\n"
        "• <b>ᴘᴍ</b> : ʀᴇᴘʟʏ ᴏɴʟʏ ɪɴ ᴘʀɪᴠᴀᴛᴇ ᴄʜᴀᴛs\n"
        "• <b>ᴄɢᴄ</b> : ʀᴇᴘʟʏ ᴏɴʟʏ ɪɴ ᴄᴏɴɴᴇᴄᴛᴇᴅ ɢʀᴏᴜᴘs\n"
        "• <b>ᴘᴍ + ᴄɢᴄ</b> : ʀᴇᴘʟʏ ɪɴ ʙᴏᴛʜ ᴘᴍ ᴀɴᴅ ɢʀᴏᴜᴘs\n"
        "• <b>ᴏғғ</b> : ᴅɪsᴀʙʟᴇ ᴀʟʟ ᴀᴜᴛᴏ-ʀᴇᴘʟɪᴇs</blockquote>\n"
        "<blockquote>ⓘ <b>ɴᴏᴛᴇ</b> : ᴄɢᴄ ᴄᴀɴ ᴏɴʟʏ ʙᴇ ᴇɴᴀʙʟᴇᴅ ᴀғᴛᴇʀ ᴄᴏɴɴᴇᴄᴛɪɴɢ ᴀᴛ ʟᴇᴀsᴛ ᴏɴᴇ ɢʀᴏᴜᴘ.</blockquote>"
    )
    markup = build_settings_keyboard(current_mode)
    await safe_edit_panel(target_msg, caption, markup)


async def render_cgc_config(client: Bot, target_msg: Message, page: int = 0):
    groups = await get_all_cgc_groups()
    total_groups = len(groups)
    total_pages = max(1, (total_groups + PAGE_SIZE - 1) // PAGE_SIZE)
    page = max(0, min(page, total_pages - 1))

    caption = (
        "✦ <b>𝗖𝗢𝗡𝗙𝗜𝗚𝗨𝗥𝗘 𝗖𝗚𝗖 (𝗖𝗢𝗡𝗡𝗘𝗖𝗧𝗘𝗗 𝗚𝗥𝗢𝗨𝗣𝗦)</b>\n\n"
        f"<blockquote>◍ <b>ᴄᴏɴɴᴇᴄᴛᴇᴅ ɢʀᴏᴜᴘs</b> : {total_groups}</blockquote>\n"
        "<blockquote>≡ ʏᴏᴜ ᴄᴀɴ ᴄᴏɴɴᴇᴄᴛ ᴜɴʟɪᴍɪᴛᴇᴅ ɢʀᴏᴜᴘs.\n"
        "• ᴄʟɪᴄᴋ <b>ᴄᴏɴɴᴇᴄᴛ ɢʀᴏᴜᴘ</b> ᴛᴏ ᴀᴅᴅ ᴠɪᴀ ɪᴅ / ᴜsᴇʀɴᴀᴍᴇ.\n"
        "• ᴏʀ ᴀᴅᴅ ʙᴏᴛ ᴛᴏ ɢʀᴏᴜᴘ ᴀs ᴀᴅᴍɪɴ ᴀɴᴅ sᴇɴᴅ <code>/connect</code> ɪɴsɪᴅᴇ ᴛʜᴇ ɢʀᴏᴜᴘ.\n"
        "• ᴄʟɪᴄᴋ ᴅᴇʟᴇᴛᴇ ɴᴇxᴛ ᴛᴏ ᴀ ɢʀᴏᴜᴘ ᴛᴏ ᴅɪsᴄᴏɴɴᴇᴄᴛ ɪᴛ.</blockquote>"
    )

    keyboard = []
    start_idx = page * PAGE_SIZE
    page_groups = groups[start_idx:start_idx + PAGE_SIZE]

    for g in page_groups:
        gid = g.get("group_id") or g.get("_id")
        title = g.get("title") or f"Group {gid}"
        display_title = title[:24] + "…" if len(title) > 25 else title
        keyboard.append([
            InlineKeyboardButton(f"ᴅᴇʟᴇᴛᴇ {display_title}", callback_data=f"mp_cgc_del:{gid}:{page}", style=ButtonStyle.DANGER)
        ])

    if total_pages > 1:
        prev_p = page - 1 if page > 0 else total_pages - 1
        next_p = page + 1 if page < total_pages - 1 else 0
        keyboard.append([
            InlineKeyboardButton("‹‹", callback_data=f"mp_cgc_config:{prev_p}", style=ButtonStyle.PRIMARY),
            InlineKeyboardButton(f"{page + 1}/{total_pages}", callback_data="mp_noop"),
            InlineKeyboardButton("››", callback_data=f"mp_cgc_config:{next_p}", style=ButtonStyle.PRIMARY)
        ])

    keyboard.append([
        InlineKeyboardButton("ᴄᴏɴɴᴇᴄᴛ ɢʀᴏᴜᴘ", callback_data="mp_cgc_add")
    ])
    keyboard.append([
        InlineKeyboardButton("ʙᴀᴄᴋ", callback_data="mp_settings", style=ButtonStyle.PRIMARY)
    ])

    markup = InlineKeyboardMarkup(keyboard)
    await safe_edit_panel(target_msg, caption, markup)


@Bot.on_callback_query(filters.regex(r"^mp_settings$"))
async def cb_mp_settings(client: Bot, callback_query: CallbackQuery):
    user_states.pop(callback_query.from_user.id, None)
    await render_settings_panel(client, callback_query.message)
    await callback_query.answer()


@Bot.on_callback_query(filters.regex(r"^mp_set_mode:(pm|cgc|pm_cgc|off)$"))
async def cb_mp_set_mode(client: Bot, callback_query: CallbackQuery):
    target_mode = callback_query.matches[0].group(1)
    cgc_count = await total_cgc_groups_count()

    if target_mode in ("cgc", "pm_cgc") and cgc_count == 0:
        return await callback_query.answer(
            "ⓘ ᴘʟᴇᴀsᴇ ᴄᴏɴɴᴇᴄᴛ ᴀ ɢʀᴏᴜᴘ ғɪʀsᴛ!\nᴄʟɪᴄᴋ 'ᴄᴏɴғɪɢᴜʀᴇ ᴄɢᴄ' ᴛᴏ ᴀᴅᴅ ɢʀᴏᴜᴘs.",
            show_alert=True
        )

    await set_post_reply_mode(target_mode)
    await callback_query.answer(f"ᴍᴏᴅᴇ sᴇᴛ ᴛᴏ: {target_mode.upper()}")
    await render_settings_panel(client, callback_query.message)


@Bot.on_callback_query(filters.regex(r"^mp_cgc_config(?::(\d+))?$"))
async def cb_mp_cgc_config(client: Bot, callback_query: CallbackQuery):
    user_states.pop(callback_query.from_user.id, None)
    page_match = callback_query.matches[0].group(1)
    page = int(page_match) if page_match else 0
    await render_cgc_config(client, callback_query.message, page=page)
    await callback_query.answer()


@Bot.on_callback_query(filters.regex(r"^mp_cgc_del:([^:]+):(\d+)$"))
async def cb_mp_cgc_del(client: Bot, callback_query: CallbackQuery):
    group_id = callback_query.matches[0].group(1)
    page = int(callback_query.matches[0].group(2))

    await remove_cgc_group(group_id)
    await callback_query.answer("ɢʀᴏᴜᴘ ᴅɪsᴄᴏɴɴᴇᴄᴛᴇᴅ!")
    await render_cgc_config(client, callback_query.message, page=page)


@Bot.on_callback_query(filters.regex(r"^mp_cgc_add$"))
async def cb_mp_cgc_add(client: Bot, callback_query: CallbackQuery):
    uid = callback_query.from_user.id
    user_states[uid] = {
        "action": "wait_cgc_group",
        "chat_id": callback_query.message.chat.id,
        "msg_id": callback_query.message.id,
        "expires_at": time.time() + 120
    }
    caption = (
        "✦ <b>𝗖𝗢𝗡𝗡𝗘𝗖𝗧 𝗚𝗥𝗢𝗨𝗣</b>\n\n"
        "<blockquote>◍ <b>sᴛᴇᴘ 1</b> : ᴀᴅᴅ ᴛʜɪs ʙᴏᴛ ᴛᴏ ʏᴏᴜʀ ɢʀᴏᴜᴘ ᴀs ᴀɴ <b>ᴀᴅᴍɪɴɪsᴛʀᴀᴛᴏʀ</b>.\n"
        "◍ <b>sᴛᴇᴘ 2</b> : sᴇɴᴅ ᴛʜᴇ <b>ɢʀᴏᴜᴘ ɪᴅ</b> (ᴇ.ɢ. <code>-100xxxxxxx</code>), <b>@ᴜsᴇʀɴᴀᴍᴇ</b>, ᴏʀ ғᴏʀᴡᴀʀᴅ ᴀ ᴍᴇssᴀɢᴇ ғʀᴏᴍ ᴛʜᴇ ɢʀᴏᴜᴘ ʜᴇʀᴇ ᴡɪᴛʜɪɴ 2 ᴍɪɴᴜᴛᴇs.</blockquote>\n"
        "<blockquote>ⓘ ʏᴏᴜ ᴄᴀɴ ᴀʟsᴏ sɪᴍᴘʟʏ sᴇɴᴅ <code>/connect</code> ᴅɪʀᴇᴄᴛʟʏ ɪɴsɪᴅᴇ ʏᴏᴜʀ ɢʀᴏᴜᴘ!</blockquote>"
    )
    markup = InlineKeyboardMarkup([
        [InlineKeyboardButton("ʙᴀᴄᴋ", callback_data="mp_cgc_config:0", style=ButtonStyle.PRIMARY)]
    ])
    await safe_edit_panel(callback_query.message, caption, markup)
    await callback_query.answer()


@Bot.on_callback_query(filters.regex(r"^mp_noop$"))
async def cb_mp_noop(client: Bot, callback_query: CallbackQuery):
    await callback_query.answer()


@Bot.on_message(filters.command(['connect', 'cgc']) & filters.group & is_owner_or_admin)
async def cmd_connect_group(client: Bot, message: Message):
    try:
        me = await client.get_chat_member(message.chat.id, "me")
        if me.status not in (ChatMemberStatus.ADMINISTRATOR, ChatMemberStatus.OWNER):
            return await message.reply("ⓘ <b>ᴘʟᴇᴀsᴇ ᴘʀᴏᴍᴏᴛᴇ ᴍᴇ ᴛᴏ ᴀᴅᴍɪɴ ғɪʀsᴛ!</b>", parse_mode=ParseMode.HTML)
    except Exception as e:
        logger.warning(f"Failed to check admin status: {e}")

    await add_cgc_group(message.chat.id, message.chat.title or "Unknown Group")
    await message.reply(
        "✦ <b>𝗚𝗥𝗢𝗨𝗣 𝗖𝗢𝗡𝗡𝗘𝗖𝗧𝗘𝗗!</b>\n\n"
        f"<blockquote>◍ <b>ɢʀᴏᴜᴘ</b> : <code>{message.chat.title}</code>\n"
        f"◍ <b>ɪᴅ</b> : <code>{message.chat.id}</code></blockquote>\n"
        "<blockquote>≡ ᴛʜɪs ɢʀᴏᴜᴘ ɪs ɴᴏᴡ ᴄᴏɴɴᴇᴄᴛᴇᴅ ғᴏʀ ᴄɢᴄ ᴀᴜᴛᴏ-ʀᴇᴘʟɪᴇs.</blockquote>",
        parse_mode=ParseMode.HTML
    )


@Bot.on_callback_query(filters.regex(r"^mp_manage(?::\d+)?$"))
async def cb_mp_manage(client: Bot, callback_query: CallbackQuery):
    user_states.pop(callback_query.from_user.id, None)
    posts = await get_all_managed_posts()

    if not posts:
        caption = (
            "✦ <b>𝗠𝗔𝗡𝗔𝗚𝗘 𝗣𝗢𝗦𝗧𝗦</b>\n\n"
            "<blockquote>◍ ɴᴏ ᴘᴏsᴛs ᴄʀᴇᴀᴛᴇᴅ ʏᴇᴛ. ᴄʟɪᴄᴋ <b>ᴄʀᴇᴀᴛᴇ</b> ᴛᴏ ᴀᴅᴅ ʏᴏᴜʀ ғɪʀsᴛ ᴘᴏsᴛ!</blockquote>"
        )
        markup = InlineKeyboardMarkup([
            [InlineKeyboardButton("ᴄʀᴇᴀᴛᴇ", callback_data="mp_create")],
            [InlineKeyboardButton("ʙᴀᴄᴋ", callback_data="mp_home", style=ButtonStyle.PRIMARY)]
        ])
        await safe_edit_panel(callback_query.message, caption, markup)
        return await callback_query.answer()

    caption = (
        "✦ <b>𝗦𝗧𝗢𝗥𝗘𝗗 𝗣𝗢𝗦𝗧𝗦 𝗗𝗜𝗥𝗘𝗖𝗧𝗢𝗥𝗬</b>\n\n"
        f"<blockquote>◍ <b>ᴛᴏᴛᴀʟ ᴘᴏsᴛs</b> : {len(posts)}</blockquote>\n"
        "<blockquote>≡ sᴇʟᴇᴄᴛ ᴀ ʟᴇᴛᴛᴇʀ ʙᴇʟᴏᴡ ᴛᴏ ʙʀᴏᴡsᴇ sᴛᴏʀᴇᴅ ᴘᴏsᴛs.</blockquote>"
    )
    await safe_edit_panel(callback_query.message, caption, build_manage_alphabet_keyboard())
    await callback_query.answer()


@Bot.on_callback_query(filters.regex(r"^mp_letter:([^:]+):(\d+)$"))
async def cb_mp_letter(client: Bot, callback_query: CallbackQuery):
    user_states.pop(callback_query.from_user.id, None)
    letter = callback_query.matches[0].group(1)
    page = int(callback_query.matches[0].group(2))

    all_posts = await get_all_managed_posts()
    matching = [p for p in all_posts if get_letter_key(p.get("name", "")) == letter]
    matching.sort(key=lambda x: unicodedata.normalize('NFKD', str(x.get("name", ""))).lower())

    total_all = len(all_posts)
    total_cat = len(matching)

    if not matching:
        text = (
            f"✦ <b>𝗦𝗧𝗢𝗥𝗘𝗗 𝗣𝗢𝗦𝗧𝗦 — [{letter}]</b>\n\n"
            f"<blockquote>◍ <b>ᴛᴏᴛᴀʟ ᴘᴏsᴛs</b> : {total_all}\n"
            f"◍ <b>ᴛᴏᴛᴀʟ ɪɴ</b> [{letter}] : 0</blockquote>\n"
            f"<blockquote>≡ ɴᴏ ᴘᴏsᴛs ғᴏᴜɴᴅ sᴛᴀʀᴛɪɴɢ ᴡɪᴛʜ <b>{letter}</b>.</blockquote>"
        )
        markup = InlineKeyboardMarkup([
            [InlineKeyboardButton("ʙᴀᴄᴋ", callback_data="mp_manage", style=ButtonStyle.PRIMARY)]
        ])
        await safe_edit_panel(callback_query.message, text, markup)
        return await callback_query.answer()

    total_pages = max(1, (len(matching) + PAGE_SIZE - 1) // PAGE_SIZE)
    page = max(0, min(page, total_pages - 1))
    start_idx = page * PAGE_SIZE
    end_idx = start_idx + PAGE_SIZE
    page_items = matching[start_idx:end_idx]

    buttons = []
    for p in page_items:
        pid = p["_id"]
        pname = p["name"]  # Default name - not small caps
        ar_status = "ᴏɴ" if p.get("auto_reply") else "ᴏғғ"
        buttons.append([
            InlineKeyboardButton(f"{pname} [{ar_status}]", callback_data=f"mp_view:{pid}")
        ])

    if total_pages > 1:
        prev_p = page - 1 if page > 0 else total_pages - 1
        next_p = page + 1 if page < total_pages - 1 else 0
        buttons.append([
            InlineKeyboardButton("‹‹", callback_data=f"mp_letter:{letter}:{prev_p}", style=ButtonStyle.PRIMARY),
            InlineKeyboardButton(f"{page+1}/{total_pages}", callback_data="noop"),
            InlineKeyboardButton("››", callback_data=f"mp_letter:{letter}:{next_p}", style=ButtonStyle.PRIMARY)
        ])

    buttons.append([
        InlineKeyboardButton("ʙᴀᴄᴋ", callback_data="mp_manage", style=ButtonStyle.PRIMARY)
    ])

    caption = (
        f"✦ <b>𝗦𝗧𝗢𝗥𝗘𝗗 𝗣𝗢𝗦𝗧𝗦 — [{letter}]</b>\n\n"
        f"<blockquote>◍ <b>ᴛᴏᴛᴀʟ ᴘᴏsᴛs</b> : {total_all}\n"
        f"◍ <b>ᴛᴏᴛᴀʟ ɪɴ</b> [{letter}] : {total_cat}</blockquote>\n"
        "<blockquote>≡ sᴇʟᴇᴄᴛ ᴀ ᴘᴏsᴛ ʙᴇʟᴏᴡ ᴛᴏ ᴠɪᴇᴡ ɪᴛs sᴇᴛᴛɪɴɢs ᴀɴᴅ ʟɪɴᴋs.</blockquote>"
    )
    await safe_edit_panel(callback_query.message, caption, InlineKeyboardMarkup(buttons))
    await callback_query.answer()


@Bot.on_callback_query(filters.regex(r"^mp_view:([a-zA-Z0-9_-]+)$"))
async def cb_mp_view(client: Bot, callback_query: CallbackQuery):
    user_states.pop(callback_query.from_user.id, None)
    post_id = callback_query.matches[0].group(1)
    post = await get_managed_post(post_id)
    if not post:
        return await callback_query.answer("ᴘᴏsᴛ ɴᴏᴛ ғᴏᴜɴᴅ!", show_alert=True)

    await render_post_settings(client, callback_query.message, post, is_edit=True)
    await callback_query.answer()


@Bot.on_callback_query(filters.regex(r"^mp_toggle_ar:([a-zA-Z0-9_-]+)$"))
async def cb_mp_toggle_ar(client: Bot, callback_query: CallbackQuery):
    post_id = callback_query.matches[0].group(1)
    post = await get_managed_post(post_id)
    if not post:
        return await callback_query.answer("ᴘᴏsᴛ ɴᴏᴛ ғᴏᴜɴᴅ!", show_alert=True)

    new_state = not post.get("auto_reply", False)
    if new_state:
        has_content = bool(post.get("pic") or post.get("text") or post.get("buttons") or await get_post_media(post_id))
        if not has_content:
            return await callback_query.answer(
                "ⓘ ᴘʟᴇᴀsᴇ ᴄᴏɴғɪɢᴜʀᴇ ᴘɪᴄ, ᴛᴇxᴛ, ᴏʀ ʙᴜᴛᴛᴏɴs ʙᴇғᴏʀᴇ ᴇɴᴀʙʟɪɴɢ ᴀᴜᴛᴏ ʀᴇᴘʟʏ!",
                show_alert=True
            )

    await update_managed_post(post_id, {"auto_reply": new_state})
    post["auto_reply"] = new_state

    await render_post_settings(client, callback_query.message, post, is_edit=True)
    alert_txt = f"ᴀᴜᴛᴏ ʀᴇᴘʟʏ {'ᴇɴᴀʙʟᴇᴅ' if new_state else 'ᴅɪsᴀʙʟᴇᴅ'} ғᴏʀ [{post['name']}]!"
    await callback_query.answer(alert_txt)


# ==================== AUTO REPLY UNIFIED MENUS & HANDLERS ====================

def get_element_keyboard(post_id: str, prefix: str, is_configured: bool) -> InlineKeyboardMarkup:
    """
    Unified keyboard layout for pic, text, and buttons:
    - If NOT set:
        [ Sᴇᴛ ]
        [ Bᴀᴄᴋ ]
    - If ALREADY set:
        [ Rᴇᴘʟᴀᴄᴇ | Vɪᴇᴡ ]
        [     Dᴇʟᴇᴛᴇ     ]
        [      Bᴀᴄᴋ      ]
    """
    if not is_configured:
        return InlineKeyboardMarkup([
            [InlineKeyboardButton("sᴇᴛ", callback_data=f"mp_{prefix}_replace:{post_id}", style=ButtonStyle.PRIMARY)],
            [InlineKeyboardButton("ʙᴀᴄᴋ", callback_data=f"mp_ar_menu:{post_id}", style=ButtonStyle.PRIMARY)]
        ])
    return InlineKeyboardMarkup([
        [
            InlineKeyboardButton("ʀᴇᴘʟᴀᴄᴇ", callback_data=f"mp_{prefix}_replace:{post_id}", style=ButtonStyle.PRIMARY),
            InlineKeyboardButton("ᴠɪᴇᴡ", callback_data=f"mp_{prefix}_view:{post_id}", style=ButtonStyle.PRIMARY)
        ],
        [
            InlineKeyboardButton("ᴅᴇʟᴇᴛᴇ", callback_data=f"mp_{prefix}_delete:{post_id}", style=ButtonStyle.DANGER)
        ],
        [
            InlineKeyboardButton("ʙᴀᴄᴋ", callback_data=f"mp_ar_menu:{post_id}", style=ButtonStyle.PRIMARY)
        ]
    ])


async def resolve_post_photo_input(client: Client, post: dict) -> Optional[Any]:
    """
    Resolves photo media input for Pyrogram send_photo/edit_media.
    Checks:
    1. Direct URL (http/https) - works natively across all bots
    2. Cached file_id for current bot (instant, zero bandwidth)
    3. Binary data stored in MongoDB (cross-bot persistent storage)
    4. Fallback to existing pic field
    """
    if not post:
        return None
    post_id = post.get("_id")
    pic = post.get("pic")
    if not pic and not post_id:
        return None

    if pic and (pic.startswith("http://") or pic.startswith("https://")):
        return pic

    bot_id = str(client.me.id) if (client and client.me) else None
    if bot_id and post.get("bot_file_ids", {}).get(bot_id):
        return post["bot_file_ids"][bot_id]

    if post_id:
        data = await get_post_media(post_id)
        if data:
            bio = io.BytesIO(data)
            bio.name = f"{post_id}.jpg"
            return bio

    return pic


async def send_post_photo_safely(
    client: Client,
    chat_id: int | str,
    post: dict,
    caption: str = "",
    reply_markup: Optional[InlineKeyboardMarkup] = None,
    reply_to_message_id: Optional[int] = None,
    parse_mode: ParseMode = ParseMode.HTML
) -> Optional[Message]:
    """
    Safely sends a managed post photo across any bot token changes.
    Automatically resolves media and refreshes the current bot's cached file_id upon delivery.
    If the media is invalid or dead (e.g. legacy token file_id), seamlessly falls back
    to text delivery and self-heals invalid DB references.
    """
    if not post:
        return None

    post_id = post.get("_id")
    candidate = await resolve_post_photo_input(client, post)
    bot_id = str(client.me.id) if (client and client.me) else None

    text_content = caption or post.get("text") or ""
    raw_buttons = post.get("buttons") or ""
    has_button_placeholder = bool(re.search(r"\{(?:buttons?|btn)(?::(?:top|bottom|middle))?\}", text_content, re.IGNORECASE))

    _, clean_md_text, fallback_md_rows, _, has_md_buttons = parse_post_markdown_buttons(text_content, post_id or "")
    _, _, raw_btn_pos = parse_rich_buttons(raw_buttons, post_id or "") if raw_buttons else ([], [], "none")

    # Determine if raw_buttons should be embedded in rich message body vs kept as reply_markup
    should_embed_raw = (has_button_placeholder or raw_btn_pos in ("top", "bottom", "middle")) and raw_btn_pos != "inline"

    # If raw_buttons is not embedded in the body, it serves as the normal reply_markup below the message
    active_reply_markup = None if should_embed_raw else reply_markup

    # Bot API 10.3 in-message buttons support (send_rich_message)
    if has_md_buttons or should_embed_raw:
        try:
            rich_msg = build_rich_message(
                text=text_content,
                raw_buttons=raw_buttons if should_embed_raw else None,
                post_id=post_id or "",
                candidate_photo=candidate
            )
            if rich_msg:
                sent_rich = await client.send_rich_message(
                    chat_id=chat_id,
                    rich_message=rich_msg,
                    reply_markup=active_reply_markup,
                    reply_parameters=ReplyParameters(message_id=reply_to_message_id) if reply_to_message_id else None
                )
                if sent_rich:
                    return sent_rich
        except Exception as r_exc:
            logger.debug(f"[managepost] send_rich_message fallback: {r_exc}")

    # Clean text and button definitions for standard delivery fallbacks
    clean_text = clean_md_text if has_md_buttons else text_content
    if has_button_placeholder:
        clean_text = re.sub(r"\{(?:buttons?|btn)(?::(?:top|bottom|middle))?\}", "", clean_text, flags=re.IGNORECASE).strip()

    # Combine fallback markdown buttons with provided reply_markup
    final_reply_markup = reply_markup
    if fallback_md_rows:
        combined_rows = []
        if reply_markup and hasattr(reply_markup, "inline_keyboard"):
            combined_rows.extend(reply_markup.inline_keyboard)
        combined_rows.extend(fallback_md_rows)
        final_reply_markup = InlineKeyboardMarkup(combined_rows)

    async def _send_text_fallback():
        if not clean_text:
            return None
        msg_kwargs = {
            "chat_id": chat_id,
            "text": clean_text,
            "reply_markup": final_reply_markup,
            "parse_mode": parse_mode,
            "link_preview_options": NO_PREVIEW
        }
        if reply_to_message_id:
            msg_kwargs["reply_to_message_id"] = reply_to_message_id
        return await client.send_message(**msg_kwargs)

    if not candidate:
        return await _send_text_fallback()

    send_kwargs = {
        "chat_id": chat_id,
        "photo": candidate,
        "caption": clean_text,
        "reply_markup": final_reply_markup,
        "parse_mode": parse_mode
    }
    if reply_to_message_id:
        send_kwargs["reply_to_message_id"] = reply_to_message_id

    try:
        sent = await client.send_photo(**send_kwargs)
        if sent and sent.photo and bot_id and post_id:
            new_fid = sent.photo.file_id
            if post.get("bot_file_ids", {}).get(bot_id) != new_fid:
                post.setdefault("bot_file_ids", {})[bot_id] = new_fid
                asyncio.create_task(set_post_bot_file_id(post_id, bot_id, new_fid))
        return sent
    except Exception as exc:
        err_msg = str(exc)
        is_media_invalid = any(code in err_msg for code in ("MEDIA_EMPTY", "FILE_REFERENCE_EXPIRED", "PHOTO_INVALID", "MEDIA_INVALID"))

        # Try binary from DB if candidate was a file_id string
        if not isinstance(candidate, io.BytesIO) and post_id:
            data = await get_post_media(post_id)
            if data:
                try:
                    bio = io.BytesIO(data)
                    bio.name = f"{post_id}.jpg"
                    send_kwargs["photo"] = bio
                    sent = await client.send_photo(**send_kwargs)
                    if sent and sent.photo and bot_id:
                        new_fid = sent.photo.file_id
                        post.setdefault("bot_file_ids", {})[bot_id] = new_fid
                        asyncio.create_task(set_post_bot_file_id(post_id, bot_id, new_fid))
                    return sent
                except Exception as exc2:
                    logger.warning(f"[managepost] send_photo DB binary retry failed: {exc2}")

        # Media cannot be sent. If it's a dead file_id with no DB binary, auto-heal post in DB
        if is_media_invalid and post_id:
            post["pic"] = None
            post["bot_file_ids"] = {}
            asyncio.create_task(update_managed_post(post_id, {"pic": None, "bot_file_ids": {}}))
            logger.info(f"[managepost] Auto-healed post '{post.get('name')}' ({post_id}): removed invalid legacy media reference.")

        # Fallback to sending text message directly
        fallback_msg = await _send_text_fallback()
        if fallback_msg:
            return fallback_msg

        logger.warning(f"[managepost] send_photo failed and no text fallback available: {exc}")
        return None


async def render_pic_menu(client: Bot, msg: Message, post: dict):
    post_id = post["_id"]
    has_pic = bool(post.get("pic") or await get_post_media(post_id))
    status = "ᴄᴏɴғɪɢᴜʀᴇᴅ" if has_pic else "ɴᴏɴᴇ"
    hint = "ᴄʜᴏᴏsᴇ ᴀɴ ᴀᴄᴛɪᴏɴ ʙᴇʟᴏᴡ:" if has_pic else "ᴄʟɪᴄᴋ <b>sᴇᴛ</b> ᴛᴏ ᴄᴏɴғɪɢᴜʀᴇ ᴀ ᴘʜᴏᴛᴏ."
    caption = (
        f"✦ <b>𝗣𝗜𝗖 𝗠𝗘𝗡𝗨 — [{post['name']}]</b>\n\n"
        f"<blockquote>◍ <b>ᴘɪᴄ</b> : <code>{status}</code></blockquote>\n"
        f"<blockquote>≡ {hint}</blockquote>"
    )
    markup = get_element_keyboard(post_id, "pic", has_pic)
    try:
        await msg.edit_media(
            InputMediaPhoto(MANAGE_POST_PIC, caption=caption),
            reply_markup=markup
        )
    except Exception:
        await safe_edit_panel(msg, caption, markup)


async def render_text_menu(client: Bot, msg: Message, post: dict):
    post_id = post["_id"]
    has_text = bool(post.get("text"))
    status = "ᴄᴏɴғɪɢᴜʀᴇᴅ" if has_text else "ɴᴏɴᴇ"
    hint = "ᴄʜᴏᴏsᴇ ᴀɴ ᴀᴄᴛɪᴏɴ ʙᴇʟᴏᴡ:" if has_text else "ᴄʟɪᴄᴋ <b>sᴇᴛ</b> ᴛᴏ ᴄᴏɴғɪɢᴜʀᴇ ᴀᴜᴛᴏ-ʀᴇᴘʟʏ ᴛᴇxᴛ."
    caption = (
        f"✦ <b>𝗧𝗘𝗫𝗧 𝗠𝗘𝗡𝗨 — [{post['name']}]</b>\n\n"
        f"<blockquote>◍ <b>ᴛᴇxᴛ</b> : <code>{status}</code></blockquote>\n"
        f"<blockquote>≡ {hint}</blockquote>"
    )
    markup = get_element_keyboard(post_id, "text", has_text)
    await safe_edit_panel(msg, caption, markup)


async def render_btn_menu(client: Bot, msg: Message, post: dict):
    post_id = post["_id"]
    has_btn = bool(post.get("buttons"))
    status = "ᴄᴏɴғɪɢᴜʀᴇᴅ" if has_btn else "ɴᴏɴᴇ"
    hint = "ᴄʜᴏᴏsᴇ ᴀɴ ᴀᴄᴛɪᴏɴ ʙᴇʟᴏᴡ:" if has_btn else "ᴄʟɪᴄᴋ <b>sᴇᴛ</b> ᴛᴏ ᴄᴏɴғɪɢᴜʀᴇ ɪɴʟɪɴᴇ ʙᴜᴛᴛᴏɴs."
    caption = (
        f"✦ <b>𝗕𝗨𝗧𝗧𝗢𝗡𝗦 𝗠𝗘𝗡𝗨 — [{post['name']}]</b>\n\n"
        f"<blockquote>◍ <b>ʙᴜᴛᴛᴏɴs</b> : <code>{status}</code></blockquote>\n"
        f"<blockquote>≡ {hint}</blockquote>"
    )
    markup = get_element_keyboard(post_id, "btn", has_btn)
    await safe_edit_panel(msg, caption, markup)


@Bot.on_callback_query(filters.regex(r"^mp_ar_menu:([a-zA-Z0-9_-]+)$"))
async def cb_mp_ar_menu(client: Bot, callback_query: CallbackQuery):
    user_states.pop(callback_query.from_user.id, None)
    post_id = callback_query.matches[0].group(1)
    post = await get_managed_post(post_id)
    if not post:
        return await callback_query.answer("ᴘᴏsᴛ ɴᴏᴛ ғᴏᴜɴᴅ!", show_alert=True)

    has_pic = bool(post.get("pic") or await get_post_media(post_id))
    caption = (
        f"✦ <b>𝗔𝗨𝗧𝗢 𝗥𝗘𝗣𝗟𝗬 𝗦𝗘𝗧𝗧𝗜𝗡𝗚𝗦 — [{post['name']}]</b>\n\n"
        f"<blockquote>◍ <b>ᴘɪᴄ</b> : <code>{'ᴄᴏɴғɪɢᴜʀᴇᴅ' if has_pic else 'ɴᴏɴᴇ'}</code>\n"
        f"◍ <b>ᴛᴇxᴛ</b> : <code>{'ᴄᴏɴғɪɢᴜʀᴇᴅ' if post.get('text') else 'ɴᴏɴᴇ'}</code>\n"
        f"◍ <b>ʙᴜᴛᴛᴏɴs</b> : <code>{'ᴄᴏɴғɪɢᴜʀᴇᴅ' if post.get('buttons') else 'ɴᴏɴᴇ'}</code></blockquote>\n"
        "<blockquote>≡ ᴄʜᴏᴏsᴇ ᴀɴ ᴇʟᴇᴍᴇɴᴛ ʙᴇʟᴏᴡ ᴛᴏ ᴄᴏɴғɪɢᴜʀᴇ.</blockquote>"
    )
    markup = InlineKeyboardMarkup([
        [
            InlineKeyboardButton("ᴘɪᴄ", callback_data=f"mp_pic_menu:{post_id}")
        ],
        [
            InlineKeyboardButton("ᴛᴇxᴛ", callback_data=f"mp_text_menu:{post_id}")
        ],
        [
            InlineKeyboardButton("ʙᴜᴛᴛᴏɴs", callback_data=f"mp_btn_menu:{post_id}")
        ],
        [
            InlineKeyboardButton("ᴘʀᴇᴠɪᴇᴡ", callback_data=f"mp_preview:{post_id}"),
            InlineKeyboardButton("ʙᴀᴄᴋ", callback_data=f"mp_view:{post_id}", style=ButtonStyle.PRIMARY)
        ]
    ])
    try:
        await callback_query.message.edit_media(
            InputMediaPhoto(MANAGE_POST_PIC, caption=caption),
            reply_markup=markup
        )
    except Exception:
        await safe_edit_panel(callback_query.message, caption, markup)
    await callback_query.answer()


# ==================== PIC CONFIGURATION ====================

@Bot.on_callback_query(filters.regex(r"^mp_pic_menu:([a-zA-Z0-9_-]+)$"))
async def cb_mp_pic_menu(client: Bot, callback_query: CallbackQuery):
    user_states.pop(callback_query.from_user.id, None)
    post_id = callback_query.matches[0].group(1)
    post = await get_managed_post(post_id)
    if not post:
        return await callback_query.answer("ᴘᴏsᴛ ɴᴏᴛ ғᴏᴜɴᴅ!", show_alert=True)
    await render_pic_menu(client, callback_query.message, post)
    await callback_query.answer()


@Bot.on_callback_query(filters.regex(r"^mp_pic_replace:([a-zA-Z0-9_-]+)$"))
async def cb_mp_pic_replace(client: Bot, callback_query: CallbackQuery):
    post_id = callback_query.matches[0].group(1)
    post = await get_managed_post(post_id)
    if not post:
        return await callback_query.answer("ᴘᴏsᴛ ɴᴏᴛ ғᴏᴜɴᴅ!", show_alert=True)

    uid = callback_query.from_user.id
    user_states[uid] = {
        "action": "wait_pic",
        "post_id": post_id,
        "chat_id": callback_query.message.chat.id,
        "msg_id": callback_query.message.id,
        "expires_at": time.time() + 120
    }

    caption = (
        f"✦ <b>𝗦𝗘𝗧 𝗣𝗜𝗖 — [{post['name']}]</b>\n\n"
        "<blockquote>◍ sᴇɴᴅ ᴀ ᴘʜᴏᴛᴏ ᴅɪʀᴇᴄᴛʟʏ ɪɴ ᴅᴍ ᴡɪᴛʜɪɴ 2 ᴍɪɴᴜᴛᴇs, ᴏʀ sᴇɴᴅ ᴀ ᴅɪʀᴇᴄᴛ ɪᴍᴀɢᴇ ᴜʀʟ (https://...).</blockquote>\n"
        "<blockquote>≡ sᴇɴᴅ ᴛʜᴇ ᴘʜᴏᴛᴏ ɴᴏᴡ ᴏʀ ᴄʟɪᴄᴋ ʙᴀᴄᴋ ᴛᴏ ᴄᴀɴᴄᴇʟ.</blockquote>"
    )
    markup = InlineKeyboardMarkup([
        [InlineKeyboardButton("ʙᴀᴄᴋ", callback_data=f"mp_pic_menu:{post_id}", style=ButtonStyle.PRIMARY)]
    ])
    await safe_edit_panel(callback_query.message, caption, markup)
    await callback_query.answer()


@Bot.on_callback_query(filters.regex(r"^mp_pic_view:([a-zA-Z0-9_-]+)$"))
async def cb_mp_pic_view(client: Bot, callback_query: CallbackQuery):
    post_id = callback_query.matches[0].group(1)
    post = await get_managed_post(post_id)
    if not post:
        return await callback_query.answer("ᴘᴏsᴛ ɴᴏᴛ ғᴏᴜɴᴅ!", show_alert=True)

    pic_val = post.get("pic")
    has_media = bool(pic_val or await get_post_media(post_id))
    if not has_media:
        return await callback_query.answer("ɴᴏ ᴘɪᴄ ᴄᴏɴғɪɢᴜʀᴇᴅ ʏᴇᴛ!", show_alert=True)

    markup = InlineKeyboardMarkup([
        [InlineKeyboardButton("ʙᴀᴄᴋ", callback_data=f"mp_pic_menu:{post_id}", style=ButtonStyle.PRIMARY)]
    ])

    media_input = await resolve_post_photo_input(client, post)
    caption_text = f"✦ <b>𝗣𝗜𝗖 𝗩𝗜𝗘𝗪 — [{post['name']}]</b>\n\n<blockquote>◍ ᴄᴏɴғɪɢᴜʀᴇᴅ ᴘʜᴏᴛᴏ ᴘʀᴇᴠɪᴇᴡ ᴀʙᴏᴠᴇ.</blockquote>"
    success = False

    try:
        edited_msg = await callback_query.message.edit_media(
            InputMediaPhoto(media_input, caption=caption_text),
            reply_markup=markup
        )
        success = True
        if edited_msg and edited_msg.photo and client.me:
            bot_id = str(client.me.id)
            new_fid = edited_msg.photo.file_id
            if post.get("bot_file_ids", {}).get(bot_id) != new_fid:
                post.setdefault("bot_file_ids", {})[bot_id] = new_fid
                asyncio.create_task(set_post_bot_file_id(post_id, bot_id, new_fid))
    except Exception as e:
        logger.warning(f"[managepost] cb_mp_pic_view edit_media candidate failed: {e}")
        if not isinstance(media_input, io.BytesIO):
            data = await get_post_media(post_id)
            if data:
                try:
                    bio = io.BytesIO(data)
                    bio.name = f"{post_id}.jpg"
                    edited_msg = await callback_query.message.edit_media(
                        InputMediaPhoto(bio, caption=caption_text),
                        reply_markup=markup
                    )
                    success = True
                    if edited_msg and edited_msg.photo and client.me:
                        bot_id = str(client.me.id)
                        new_fid = edited_msg.photo.file_id
                        post.setdefault("bot_file_ids", {})[bot_id] = new_fid
                        asyncio.create_task(set_post_bot_file_id(post_id, bot_id, new_fid))
                except Exception as e2:
                    logger.error(f"[managepost] cb_mp_pic_view fallback edit_media failed: {e2}")

    if not success:
        caption = (
            f"✦ <b>𝗣𝗜𝗖 𝗩𝗜𝗘𝗪 — [{post['name']}]</b>\n\n"
            f"<blockquote>◍ <b>ᴘɪᴄ</b> : <code>{pic_val or 'ʙɪɴᴀʀʏ ᴍᴇᴅɪᴀ'}</code></blockquote>\n"
            "<blockquote>⚠️ ᴜɴᴀʙʟᴇ ᴛᴏ ᴅɪsᴘʟᴀʏ ᴘʜᴏᴛᴏ ᴅᴜᴇ ᴛᴏ ᴛᴏᴋᴇɴ/ғɪʟᴇ_ɪᴅ ᴍɪsᴍᴀᴛᴄʜ. ᴘʟᴇᴀsᴇ ʀᴇ-ᴜᴘʟᴏᴀᴅ ᴛʜᴇ ᴘʜᴏᴛᴏ.</blockquote>"
        )
        await safe_edit_panel(callback_query.message, caption, markup)
    await callback_query.answer()


@Bot.on_callback_query(filters.regex(r"^mp_pic_delete:([a-zA-Z0-9_-]+)$"))
async def cb_mp_pic_delete(client: Bot, callback_query: CallbackQuery):
    post_id = callback_query.matches[0].group(1)
    post = await get_managed_post(post_id)
    if not post:
        return await callback_query.answer("ᴘᴏsᴛ ɴᴏᴛ ғᴏᴜɴᴅ!", show_alert=True)

    await update_managed_post(post_id, {"pic": None, "bot_file_ids": {}})
    await delete_post_media(post_id)
    post["pic"] = None
    post["bot_file_ids"] = {}
    await callback_query.answer("ᴘɪᴄ ᴅᴇʟᴇᴛᴇᴅ sᴜᴄᴄᴇssғᴜʟʟʏ!", show_alert=True)
    await render_pic_menu(client, callback_query.message, post)


# ==================== TEXT CONFIGURATION ====================

@Bot.on_callback_query(filters.regex(r"^mp_text_menu:([a-zA-Z0-9_-]+)$"))
async def cb_mp_text_menu(client: Bot, callback_query: CallbackQuery):
    user_states.pop(callback_query.from_user.id, None)
    post_id = callback_query.matches[0].group(1)
    post = await get_managed_post(post_id)
    if not post:
        return await callback_query.answer("ᴘᴏsᴛ ɴᴏᴛ ғᴏᴜɴᴅ!", show_alert=True)
    await render_text_menu(client, callback_query.message, post)
    await callback_query.answer()


@Bot.on_callback_query(filters.regex(r"^mp_text_replace:([a-zA-Z0-9_-]+)$"))
async def cb_mp_text_replace(client: Bot, callback_query: CallbackQuery):
    post_id = callback_query.matches[0].group(1)
    post = await get_managed_post(post_id)
    if not post:
        return await callback_query.answer("ᴘᴏsᴛ ɴᴏᴛ ғᴏᴜɴᴅ!", show_alert=True)

    uid = callback_query.from_user.id
    user_states[uid] = {
        "action": "wait_text",
        "post_id": post_id,
        "chat_id": callback_query.message.chat.id,
        "msg_id": callback_query.message.id,
        "expires_at": time.time() + 120
    }

    caption = (
        f"✦ <b>𝗦𝗘𝗧 𝗧𝗘𝗫𝗧 — [{post['name']}]</b>\n\n"
        "<blockquote>◍ sᴇɴᴅ ʏᴏᴜʀ ᴍᴇssᴀɢᴇ ᴅɪʀᴇᴄᴛʟʏ ɪɴ ᴅᴍ ᴡɪᴛʜɪɴ 2 ᴍɪɴᴜᴛᴇs.\n"
        "◍ ʙᴏʟᴅ, ɪᴛᴀʟɪᴄs, ǫᴜᴏᴛᴇs ᴀɴᴅ ʟɪɴᴋs ᴀʀᴇ ᴀᴜᴛᴏᴍᴀᴛɪᴄᴀʟʟʏ ᴘʀᴇsᴇʀᴠᴇᴅ.</blockquote>\n\n"
        "‣ <b>ʙᴜᴛᴛᴏɴs ɪɴ ᴛᴇxᴛ :</b>\n"
        "<blockquote><code>[Button Text](https://t.me/link)</code></blockquote>\n"
        "‣ <b>sᴀᴍᴇ-ʀᴏᴡ ʙᴜᴛᴛᴏɴs :</b>\n"
        "<blockquote><code>[Btn 1](t.me/l1) [Btn 2](t.me/l2)</code></blockquote>\n"
        "‣ <b>ᴄᴏʟᴏʀs :</b>\n"
        "<blockquote><code>[Btn (RED)](url)</code> • <code>[Btn (GREEN)](url)</code> • <code>[Btn (BLUE)](url)</code></blockquote>\n"
        "‣ <b>ᴘᴏsɪᴛɪᴏɴ & ᴀʟɪɢɴᴍᴇɴᴛ :</b>\n"
        "<blockquote><code>(LEFT)</code>, <code>(CENTER)</code>, <code>(RIGHT)</code> — ᴀʟɪɢɴs ʙᴜᴛᴛᴏɴs ʜᴏʀɪᴢᴏɴᴛᴀʟʟʏ\n"
        "<code>{buttons}</code> — ᴇᴍʙᴇᴅs ʙᴜᴛᴛᴏɴs ғʀᴏᴍ ʙᴜᴛᴛᴏɴ ᴍᴇɴᴜ ʜᴇʀᴇ\n"
        "<code>{buttons:top}</code> / <code>{buttons:bottom}</code></blockquote>\n"
        "‣ <b>ᴘᴏᴘᴜᴘ ᴀʟᴇʀᴛ :</b>\n"
        "<blockquote><code>[Alert](popup:Your alert message here)</code></blockquote>\n\n"
        "<blockquote>≡ sᴇɴᴅ ʏᴏᴜʀ ᴛᴇxᴛ ɴᴏᴡ ᴏʀ ᴄʟɪᴄᴋ ʙᴀᴄᴋ ᴛᴏ ᴄᴀɴᴄᴇʟ.</blockquote>"
    )
    markup = InlineKeyboardMarkup([
        [InlineKeyboardButton("ʙᴀᴄᴋ", callback_data=f"mp_text_menu:{post_id}", style=ButtonStyle.PRIMARY)]
    ])
    await safe_edit_panel(callback_query.message, caption, markup)
    await callback_query.answer()


@Bot.on_callback_query(filters.regex(r"^mp_text_view:([a-zA-Z0-9_-]+)$"))
async def cb_mp_text_view(client: Bot, callback_query: CallbackQuery):
    post_id = callback_query.matches[0].group(1)
    post = await get_managed_post(post_id)
    if not post:
        return await callback_query.answer("ᴘᴏsᴛ ɴᴏᴛ ғᴏᴜɴᴅ!", show_alert=True)

    text_content = post.get("text") or "<i>(ɴᴏ ᴛᴇxᴛ ᴄᴏɴғɪɢᴜʀᴇᴅ)</i>"
    caption = (
        f"✦ <b>𝗧𝗘𝗫𝗧 𝗩𝗜𝗘𝗪 — [{post['name']}]</b>\n\n"
        f"<blockquote>{text_content}</blockquote>\n"
        "<blockquote>≡ ᴄᴜʀʀᴇɴᴛʟʏ ᴄᴏɴғɪɢᴜʀᴇᴅ ᴛᴇxᴛ ᴀʙᴏᴠᴇ.</blockquote>"
    )
    markup = InlineKeyboardMarkup([
        [InlineKeyboardButton("ʙᴀᴄᴋ", callback_data=f"mp_text_menu:{post_id}", style=ButtonStyle.PRIMARY)]
    ])
    await safe_edit_panel(callback_query.message, caption, markup)
    await callback_query.answer()


@Bot.on_callback_query(filters.regex(r"^mp_text_delete:([a-zA-Z0-9_-]+)$"))
async def cb_mp_text_delete(client: Bot, callback_query: CallbackQuery):
    post_id = callback_query.matches[0].group(1)
    post = await get_managed_post(post_id)
    if not post:
        return await callback_query.answer("ᴘᴏsᴛ ɴᴏᴛ ғᴏᴜɴᴅ!", show_alert=True)

    await update_managed_post(post_id, {"text": None})
    post["text"] = None
    await callback_query.answer("ᴛᴇxᴛ ᴅᴇʟᴇᴛᴇᴅ sᴜᴄᴄᴇssғᴜʟʟʏ!", show_alert=True)
    await render_text_menu(client, callback_query.message, post)


# ==================== BUTTONS CONFIGURATION ====================

BUTTON_LAYOUT_PROMPT = (
    "<b>sᴇɴᴅ ʏᴏᴜʀ ʙᴜᴛᴛᴏɴ ʟᴀʏᴏᴜᴛ ᴡɪᴛʜɪɴ 2 ᴍɪɴᴜᴛᴇs.</b>\n\n"
    "‣ <b>ᴍᴀʀᴋᴅᴏᴡɴ ʙᴜᴛᴛᴏɴs (ᴡʀɪᴛᴇ ᴅɪʀᴇᴄᴛʟʏ ɪɴ ᴍᴇssᴀɢᴇ ᴛᴇxᴛ) :</b>\n"
    "<blockquote><code>[Button text](t.me/LinkExample)</code>\n"
    "<code>[Button text (RED)](t.me/LinkExample)</code>\n"
    "<code>[Button text (GREEN)](t.me/LinkExample)</code>\n"
    "<code>[Button text (BLUE)](t.me/LinkExample)</code></blockquote>\n"
    "‣ <b>sɪɴɢʟᴇ ʙᴜᴛᴛᴏɴ :</b>\n"
    "<blockquote><code>Button text - t.me/LinkExample</code></blockquote>\n"
    "‣ <b>sᴀᴍᴇ-ʀᴏᴡ ʙᴜᴛᴛᴏɴs (ᴜsᴇ &&) :</b>\n"
    "<blockquote><code>Btn1 - t.me/Link && Btn2 - t.me/Link</code></blockquote>\n"
    "‣ <b>ᴘᴏsɪᴛɪᴏɴ ᴛᴀɢs :</b>\n"
    "<blockquote><code>(TOP)</code>, <code>(BOTTOM)</code>, <code>(MIDDLE)</code> — ᴘᴏsɪᴛɪᴏɴ ɪɴ ᴍᴇssᴀɢᴇ\n"
    "<code>(LEFT)</code>, <code>(CENTER)</code>, <code>(RIGHT)</code> — ʜᴏʀɪᴢᴏɴᴛᴀʟ ᴀʟɪɢɴᴍᴇɴᴛ</blockquote>\n"
    "‣ <b>ᴘᴏᴘᴜᴘ ᴀʟᴇʀᴛ ʙᴜᴛᴛᴏɴ :</b>\n"
    "<blockquote><code>Button text - popup: Text of the popup</code></blockquote>"
)

@Bot.on_callback_query(filters.regex(r"^mp_btn_menu:([a-zA-Z0-9_-]+)$"))
async def cb_mp_btn_menu(client: Bot, callback_query: CallbackQuery):
    user_states.pop(callback_query.from_user.id, None)
    post_id = callback_query.matches[0].group(1)
    post = await get_managed_post(post_id)
    if not post:
        return await callback_query.answer("ᴘᴏsᴛ ɴᴏᴛ ғᴏᴜɴᴅ!", show_alert=True)
    await render_btn_menu(client, callback_query.message, post)
    await callback_query.answer()


@Bot.on_callback_query(filters.regex(r"^mp_btn_replace:([a-zA-Z0-9_-]+)$"))
async def cb_mp_btn_replace(client: Bot, callback_query: CallbackQuery):
    post_id = callback_query.matches[0].group(1)
    post = await get_managed_post(post_id)
    if not post:
        return await callback_query.answer("ᴘᴏsᴛ ɴᴏᴛ ғᴏᴜɴᴅ!", show_alert=True)

    uid = callback_query.from_user.id
    user_states[uid] = {
        "action": "wait_buttons",
        "post_id": post_id,
        "chat_id": callback_query.message.chat.id,
        "msg_id": callback_query.message.id,
        "expires_at": time.time() + 120
    }
    markup = InlineKeyboardMarkup([
        [InlineKeyboardButton("ʙᴀᴄᴋ", callback_data=f"mp_btn_menu:{post_id}", style=ButtonStyle.PRIMARY)]
    ])
    await safe_edit_panel(callback_query.message, BUTTON_LAYOUT_PROMPT, markup)
    await callback_query.answer()


@Bot.on_callback_query(filters.regex(r"^mp_btn_view:([a-zA-Z0-9_-]+)$"))
async def cb_mp_btn_view(client: Bot, callback_query: CallbackQuery):
    post_id = callback_query.matches[0].group(1)
    post = await get_managed_post(post_id)
    if not post:
        return await callback_query.answer("ᴘᴏsᴛ ɴᴏᴛ ғᴏᴜɴᴅ!", show_alert=True)

    raw_buttons = post.get("buttons") or ""
    parsed_markup, _ = parse_buttons(raw_buttons, post_id)

    caption = (
        f"✦ <b>𝗕𝗨𝗧𝗧𝗢𝗡𝗦 𝗩𝗜𝗘𝗪 — [{post['name']}]</b>\n\n"
        f"<blockquote><code>{raw_buttons}</code></blockquote>\n"
        "<blockquote>≡ ʟɪᴠᴇ ʙᴜᴛᴛᴏɴs ᴀʀᴇ ᴅɪsᴘʟᴀʏᴇᴅ ʙᴇʟᴏᴡ:</blockquote>"
    )

    rows = []
    if parsed_markup and parsed_markup.inline_keyboard:
        rows = list(parsed_markup.inline_keyboard)
    rows.append([InlineKeyboardButton("ʙᴀᴄᴋ", callback_data=f"mp_btn_menu:{post_id}", style=ButtonStyle.PRIMARY)])

    await safe_edit_panel(callback_query.message, caption, InlineKeyboardMarkup(rows))
    await callback_query.answer()


@Bot.on_callback_query(filters.regex(r"^mp_btn_delete:([a-zA-Z0-9_-]+)$"))
async def cb_mp_btn_delete(client: Bot, callback_query: CallbackQuery):
    post_id = callback_query.matches[0].group(1)
    post = await get_managed_post(post_id)
    if not post:
        return await callback_query.answer("ᴘᴏsᴛ ɴᴏᴛ ғᴏᴜɴᴅ!", show_alert=True)

    await update_managed_post(post_id, {"buttons": None, "alerts": []})
    post["buttons"] = None
    post["alerts"] = []
    await callback_query.answer("ʙᴜᴛᴛᴏɴs ᴅᴇʟᴇᴛᴇᴅ sᴜᴄᴄᴇssғᴜʟʟʏ!", show_alert=True)
    await render_btn_menu(client, callback_query.message, post)


# ==================== POPUP ALERT BUTTON HANDLER ====================

@Bot.on_callback_query(filters.regex(r"^mp_pop:([^:]+):(\d+)$"))
async def handle_popup_button(client: Bot, callback_query: CallbackQuery):
    post_id = callback_query.matches[0].group(1)
    idx = int(callback_query.matches[0].group(2))
    post = await get_managed_post(post_id)
    if not post:
        return await callback_query.answer("ᴄᴏɴᴛᴇɴᴛ ɴᴏ ʟᴏɴɢᴇʀ ᴀᴠᴀɪʟᴀʙʟᴇ.", show_alert=True)

    alerts = post.get("alerts") or []
    if 0 <= idx < len(alerts):
        await callback_query.answer(alerts[idx], show_alert=True)
    else:
        await callback_query.answer("ɴᴏᴛɪғɪᴄᴀᴛɪᴏɴ.", show_alert=True)


# ==================== PREVIEW (IN SAME PANEL) ====================

@Bot.on_callback_query(filters.regex(r"^mp_preview:([a-zA-Z0-9_-]+)$"))
async def cb_mp_preview(client: Bot, callback_query: CallbackQuery):
    post_id = callback_query.matches[0].group(1)
    post = await get_managed_post(post_id)
    if not post:
        return await callback_query.answer("ᴘᴏsᴛ ɴᴏᴛ ғᴏᴜɴᴅ!", show_alert=True)

    pic = post.get("pic")
    text = post.get("text")
    buttons_markup, _ = parse_buttons(post.get("buttons"), post_id)

    has_media = bool(pic or await get_post_media(post_id))
    if not has_media and not text:
        return await callback_query.answer("ⓘ ᴘʟᴇᴀsᴇ sᴇᴛ ᴛᴇxᴛ ᴏʀ ᴘɪᴄ ғɪʀsᴛ ʙᴇғᴏʀᴇ ᴘʀᴇᴠɪᴇᴡɪɴɢ!", show_alert=True)

    caption = text or "<i>(ɴᴏ ᴄᴀᴘᴛɪᴏɴ ᴛᴇxᴛ sᴇᴛ)</i>"
    rows = []
    if buttons_markup and buttons_markup.inline_keyboard:
        rows = list(buttons_markup.inline_keyboard)
    rows.append([InlineKeyboardButton("ʙᴀᴄᴋ", callback_data=f"mp_ar_menu:{post_id}", style=ButtonStyle.PRIMARY)])

    preview_markup = InlineKeyboardMarkup(rows)

    if has_media:
        media_input = await resolve_post_photo_input(client, post)
        try:
            edited_msg = await callback_query.message.edit_media(
                InputMediaPhoto(media_input, caption=caption),
                reply_markup=preview_markup
            )
            if edited_msg and edited_msg.photo and client.me:
                bot_id = str(client.me.id)
                new_fid = edited_msg.photo.file_id
                if post.get("bot_file_ids", {}).get(bot_id) != new_fid:
                    post.setdefault("bot_file_ids", {})[bot_id] = new_fid
                    asyncio.create_task(set_post_bot_file_id(post_id, bot_id, new_fid))
            return await callback_query.answer("ᴘʀᴇᴠɪᴇᴡ ʀᴇɴᴅᴇʀᴇᴅ ɪɴ ᴘᴀɴᴇʟ!")
        except Exception as e:
            logger.warning(f"[managepost] preview edit_media candidate failed: {e}")
            if not isinstance(media_input, io.BytesIO):
                data = await get_post_media(post_id)
                if data:
                    try:
                        bio = io.BytesIO(data)
                        bio.name = f"{post_id}.jpg"
                        edited_msg = await callback_query.message.edit_media(
                            InputMediaPhoto(bio, caption=caption),
                            reply_markup=preview_markup
                        )
                        if edited_msg and edited_msg.photo and client.me:
                            bot_id = str(client.me.id)
                            new_fid = edited_msg.photo.file_id
                            post.setdefault("bot_file_ids", {})[bot_id] = new_fid
                            asyncio.create_task(set_post_bot_file_id(post_id, bot_id, new_fid))
                        return await callback_query.answer("ᴘʀᴇᴠɪᴇᴡ ʀᴇɴᴅᴇʀᴇᴅ ɪɴ ᴘᴀɴᴇʟ!")
                    except Exception as e2:
                        logger.error(f"[managepost] preview fallback edit_media failed: {e2}")

    await safe_edit_panel(callback_query.message, caption, preview_markup)
    await callback_query.answer("ᴘʀᴇᴠɪᴇᴡ ʀᴇɴᴅᴇʀᴇᴅ ɪɴ ᴘᴀɴᴇʟ!")


# ==================== DELETE POST ====================

@Bot.on_callback_query(filters.regex(r"^mp_del_ask:([a-zA-Z0-9_-]+)$"))
async def cb_mp_del_ask(client: Bot, callback_query: CallbackQuery):
    post_id = callback_query.matches[0].group(1)
    post = await get_managed_post(post_id)
    if not post:
        return await callback_query.answer("ᴘᴏsᴛ ɴᴏᴛ ғᴏᴜɴᴅ!", show_alert=True)

    caption = (
        f"✦ <b>𝗗𝗘𝗟𝗘𝗧𝗘 𝗣𝗢𝗦𝗧 — [{post['name']}]</b>\n\n"
        f"<blockquote>◍ ᴀʀᴇ ʏᴏᴜ sᴜʀᴇ ʏᴏᴜ ᴡᴀɴᴛ ᴛᴏ ᴘᴇʀᴍᴀɴᴇɴᴛʟʏ ᴅᴇʟᴇᴛᴇ ᴘᴏsᴛ <b>{post['name']}</b>?</blockquote>"
    )
    markup = InlineKeyboardMarkup([
        [
            InlineKeyboardButton("ʏᴇs, ᴅᴇʟᴇᴛᴇ", callback_data=f"mp_del_confirm:{post_id}", style=ButtonStyle.DANGER),
            InlineKeyboardButton("ᴄᴀɴᴄᴇʟ", callback_data=f"mp_view:{post_id}", style=ButtonStyle.PRIMARY)
        ]
    ])
    await safe_edit_panel(callback_query.message, caption, markup)
    await callback_query.answer()


@Bot.on_callback_query(filters.regex(r"^mp_del_confirm:([a-zA-Z0-9_-]+)$"))
async def cb_mp_del_confirm(client: Bot, callback_query: CallbackQuery):
    post_id = callback_query.matches[0].group(1)
    await delete_managed_post(post_id)
    await callback_query.answer("ᴘᴏsᴛ ᴅᴇʟᴇᴛᴇᴅ sᴜᴄᴄᴇssғᴜʟʟʏ!", show_alert=True)
    await cb_mp_manage(client, callback_query)


# ==================== INTERACTIVE INPUT & AUTO-REPLY HANDLER ====================

async def handle_state_input(client: Bot, message: Message, state: dict):
    uid = message.from_user.id
    action = state.get("action")
    chat_id = state.get("chat_id")
    msg_id = state.get("msg_id")
    expires_at = state.get("expires_at", 0)

    # Check 2-minute expiration
    if expires_at and time.time() > expires_at:
        user_states.pop(uid, None)
        try:
            await message.delete()
        except Exception:
            pass
        if chat_id and msg_id:
            await update_target_panel(
                client, chat_id, msg_id,
                "<blockquote>ⓘ <b>ᴛɪᴍᴇ ᴇxᴘɪʀᴇᴅ (2 ᴍɪɴᴜᴛᴇs).</b> ᴘʟᴇᴀsᴇ ᴛʀʏ ᴀɢᴀɪɴ.</blockquote>",
                InlineKeyboardMarkup([[InlineKeyboardButton("ʙᴀᴄᴋ", callback_data="mp_home", style=ButtonStyle.PRIMARY)]])
            )
        return

    # Delete the user's message immediately to keep DM clean and everything in the same panel
    try:
        await message.delete()
    except Exception:
        pass

    if action == "wait_name":
        name = (message.text or "").strip()
        if not name or name.startswith("/"):
            return
        user_states.pop(uid, None)
        post = await create_or_get_managed_post(name)
        if chat_id and msg_id:
            msg = await client.get_messages(chat_id, msg_id)
            if msg:
                await render_post_settings(client, msg, post, is_edit=True)
                return
        await send_post_settings(client, message, post, is_edit=False)
        return

    if action == "wait_cgc_group":
        target = None
        if message.forward_from_chat:
            target = message.forward_from_chat.id
        elif message.text:
            raw = message.text.strip()
            if not raw.startswith("/"):
                try:
                    target = int(raw)
                except ValueError:
                    target = raw

        if not target:
            return

        try:
            chat = await client.get_chat(target)
            if chat.type not in (ChatType.GROUP, ChatType.SUPERGROUP):
                if chat_id and msg_id:
                    err_caption = (
                        "✦ <b>𝗖𝗢𝗡𝗡𝗘𝗖𝗧 𝗚𝗥𝗢𝗨𝗣 — 𝗘𝗥𝗥𝗢𝗥</b>\n\n"
                        f"<blockquote>ⓘ <code>{chat.title or target}</code> ɪs ɴᴏᴛ ᴀ ɢʀᴏᴜᴘ ᴏʀ sᴜᴘᴇʀɢʀᴏᴜᴘ.</blockquote>\n"
                        "<blockquote>≡ ᴘʟᴇᴀsᴇ sᴇɴᴅ ᴀ ᴠᴀʟɪᴅ ɢʀᴏᴜᴘ ɪᴅ ᴏʀ ᴜsᴇʀɴᴀᴍᴇ.</blockquote>"
                    )
                    markup = InlineKeyboardMarkup([
                        [InlineKeyboardButton("ʙᴀᴄᴋ", callback_data="mp_cgc_config:0", style=ButtonStyle.PRIMARY)]
                    ])
                    await update_target_panel(client, chat_id, msg_id, err_caption, markup)
                return

            try:
                me = await client.get_chat_member(chat.id, "me")
                if me.status not in (ChatMemberStatus.ADMINISTRATOR, ChatMemberStatus.OWNER):
                    if chat_id and msg_id:
                        err_caption = (
                            "✦ <b>𝗖𝗢𝗡𝗡𝗘𝗖𝗧 𝗚𝗥𝗢𝗨𝗣 — 𝗘𝗥𝗥𝗢𝗥</b>\n\n"
                            f"<blockquote>ⓘ <b>ʙᴏᴛ ɪs ɴᴏᴛ ᴀɴ ᴀᴅᴍɪɴ ɪɴ:</b> <code>{chat.title}</code>\n"
                            "ᴘʟᴇᴀsᴇ ᴘʀᴏᴍᴏᴛᴇ ᴛʜᴇ ʙᴏᴛ ᴛᴏ ᴀᴅᴍɪɴɪsᴛʀᴀᴛᴏʀ ɪɴ ᴛʜᴇ ɢʀᴏᴜᴘ ғɪʀsᴛ.</blockquote>\n"
                            "<blockquote>≡ sᴇɴᴅ ᴛʜᴇ ɪᴅ / ᴜsᴇʀɴᴀᴍᴇ ᴀɢᴀɪɴ ᴏɴᴄᴇ ᴘʀᴏᴍᴏᴛᴇᴅ.</blockquote>"
                        )
                        markup = InlineKeyboardMarkup([
                            [InlineKeyboardButton("ʙᴀᴄᴋ", callback_data="mp_cgc_config:0", style=ButtonStyle.PRIMARY)]
                        ])
                        await update_target_panel(client, chat_id, msg_id, err_caption, markup)
                    return
            except Exception as e:
                logger.warning(f"Could not verify chat member status: {e}")

            await add_cgc_group(chat.id, chat.title or "Unknown Group")
            user_states.pop(uid, None)

            if chat_id and msg_id:
                msg = await client.get_messages(chat_id, msg_id)
                if msg:
                    await render_cgc_config(client, msg, page=0)
            return

        except Exception as e:
            logger.error(f"[managepost] connect group error: {e}")
            if chat_id and msg_id:
                err_caption = (
                    "✦ <b>𝗖𝗢𝗡𝗡𝗘𝗖𝗧 𝗚𝗥𝗢𝗨𝗣 — 𝗘𝗥𝗥𝗢𝗥</b>\n\n"
                    f"<blockquote>ⓘ <b>ᴄᴏᴜʟᴅ ɴᴏᴛ ғɪɴᴅ ɢʀᴏᴜᴘ:</b> <code>{target}</code>\n"
                    "ᴍᴀᴋᴇ sᴜʀᴇ ᴛʜᴇ ʙᴏᴛ ɪs ᴀʟʀᴇᴀᴅʏ ᴀᴅᴅᴇᴅ ᴛᴏ ᴛʜᴇ ɢʀᴏᴜᴘ ᴀs ᴀɴ ᴀᴅᴍɪɴ!</blockquote>\n"
                    "<blockquote>≡ ᴘʟᴇᴀsᴇ ᴄʜᴇᴄᴋ ᴛʜᴇ ɪᴅ ᴏʀ ᴜsᴇʀɴᴀᴍᴇ ᴀɴᴅ ᴛʀʏ ᴀɢᴀɪɴ.</blockquote>"
                )
                markup = InlineKeyboardMarkup([
                    [InlineKeyboardButton("ʙᴀᴄᴋ", callback_data="mp_cgc_config:0", style=ButtonStyle.PRIMARY)]
                ])
                await update_target_panel(client, chat_id, msg_id, err_caption, markup)
            return

    post_id = state.get("post_id")
    post = await get_managed_post(post_id)
    if not post:
        user_states.pop(uid, None)
        return

    if action == "wait_index_custom_name":
        custom_name = (message.text or "").strip()
        if not custom_name or custom_name.startswith("/"):
            return
        user_states.pop(uid, None)
        await set_post_index(post_id, True, custom_name)
        post["indexed"] = True
        post["index_title"] = custom_name
        if chat_id and msg_id:
            msg = await client.get_messages(chat_id, msg_id)
            if msg:
                await render_post_settings(client, msg, post, is_edit=True)
                return
        await send_post_settings(client, message, post, is_edit=False)
        return

    if action == "wait_pic":
        pic_val = None
        bot_id = str(client.me.id) if (client and client.me) else None

        raw_text = (message.text or message.caption or "").strip()

        media_obj = None
        if message.photo:
            media_obj = message.photo
        elif message.document and message.document.mime_type and message.document.mime_type.startswith("image/"):
            media_obj = message.document

        if media_obj:
            pic_val = media_obj.file_id
            # Download media into memory to persist raw bytes across ANY bot token changes
            try:
                media_bytes = await client.download_media(media_obj, in_memory=True)
                raw_data = None
                if media_bytes:
                    if hasattr(media_bytes, "getvalue"):
                        raw_data = media_bytes.getvalue()
                    elif hasattr(media_bytes, "getbuffer"):
                        raw_data = bytes(media_bytes.getbuffer())
                    elif isinstance(media_bytes, (bytes, bytearray)):
                        raw_data = bytes(media_bytes)

                if raw_data:
                    await save_post_media(post_id, raw_data)
                    logger.info(f"[managepost] Persisted {len(raw_data)} bytes media for post {post_id}")
            except Exception as e:
                logger.error(f"[managepost] download_media for post {post_id} failed: {e}")
        elif raw_text and (raw_text.startswith("http://") or raw_text.startswith("https://")):
            pic_val = raw_text
            # If changing to URL, delete any old binary media to conserve DB space
            await delete_post_media(post_id)

        try:
            await message.delete()
        except Exception:
            pass

        if not pic_val:
            return

        user_states.pop(uid, None)
        updates = {"pic": pic_val}
        if bot_id and media_obj:
            updates["bot_file_ids"] = {bot_id: pic_val}
            post["bot_file_ids"] = {bot_id: pic_val}
        elif not media_obj:
            updates["bot_file_ids"] = {}
            post["bot_file_ids"] = {}

        await update_managed_post(post_id, updates)
        post["pic"] = pic_val

        # Update the SAME panel back to Pic Menu
        if chat_id and msg_id:
            msg = await client.get_messages(chat_id, msg_id)
            if msg:
                await render_pic_menu(client, msg, post)
        return

    if action == "wait_text":
        raw_html = None
        if message.text:
            raw_html = message.text.html if message.entities else message.text
        elif message.caption:
            raw_html = message.caption.html if message.caption_entities else message.caption

        if not raw_html or raw_html.strip().startswith("/"):
            return

        text_val = raw_html.strip()

        user_states.pop(uid, None)
        await update_managed_post(post_id, {"text": text_val})
        post["text"] = text_val

        # Update the SAME panel back to Text Menu
        if chat_id and msg_id:
            msg = await client.get_messages(chat_id, msg_id)
            if msg:
                await render_text_menu(client, msg, post)
        return

    if action == "wait_buttons":
        btn_val = message.text or ""
        parsed_markup, alerts = parse_buttons(btn_val, post_id)
        if not parsed_markup:
            # Reshow prompt in same panel with error notice
            if chat_id and msg_id:
                err_text = (
                    "<blockquote>ⓘ <b>ɪɴᴠᴀʟɪᴅ ʙᴜᴛᴛᴏɴ ғᴏʀᴍᴀᴛ. ᴘʟᴇᴀsᴇ ᴄʜᴇᴄᴋ ᴛʜᴇ sʏɴᴛᴀx ʙᴇʟᴏᴡ:</b></blockquote>\n\n"
                    + BUTTON_LAYOUT_PROMPT
                )
                markup = InlineKeyboardMarkup([
                    [InlineKeyboardButton("ʙᴀᴄᴋ", callback_data=f"mp_btn_menu:{post_id}", style=ButtonStyle.PRIMARY)]
                ])
                await update_target_panel(client, chat_id, msg_id, err_text, markup)
            return

        user_states.pop(uid, None)
        await update_managed_post(post_id, {"buttons": btn_val.strip(), "alerts": alerts})
        post["buttons"] = btn_val.strip()
        post["alerts"] = alerts

        # Update the SAME panel to Buttons Menu
        if chat_id and msg_id:
            msg = await client.get_messages(chat_id, msg_id)
            if msg:
                await render_btn_menu(client, msg, post)
        return


@Bot.on_message(filters.private & ~filters.bot, group=10)
async def handle_dm_messages(client: Bot, message: Message):
    uid = message.from_user.id if message.from_user else None
    if not uid:
        return

    # Check if admin/owner is currently in an active configuration state
    if uid in user_states:
        await handle_state_input(client, message, user_states[uid])
        return

    # Don't auto-reply to slash commands
    if message.text and message.text.startswith("/"):
        return

    if not message.text:
        return

    # Check reply mode: skip DM auto-reply if mode is 'cgc' or 'off'
    mode = await get_post_reply_mode()
    if mode in ("cgc", "off"):
        return

    # Check if incoming text matches an active auto-reply post
    post = await find_auto_reply_post(message.text)
    if not post:
        return

    pic = post.get("pic")
    text = post.get("text")
    buttons_markup, _ = parse_buttons(post.get("buttons"), post["_id"])

    try:
        sent = await send_post_photo_safely(
            client=client,
            chat_id=message.chat.id,
            post=post,
            caption=text or "",
            reply_markup=buttons_markup,
            reply_to_message_id=message.id,
            parse_mode=ParseMode.HTML
        )
        if sent:
            return
    except Exception as e:
        logger.warning(f"[managepost] DM auto-reply delivery error: {e}")

    if text:
        clean_fb = re.sub(r"\[(?P<text>[^\]]+)\]\((?P<target>[^)]+)\)", "", text).strip()
        await message.reply(
            text=clean_fb or text,
            reply_markup=buttons_markup,
            parse_mode=ParseMode.HTML,
            link_preview_options=NO_PREVIEW
        )


@Bot.on_message(filters.group & ~filters.bot, group=10)
async def handle_group_messages(client: Bot, message: Message):
    if not message.text or message.text.startswith("/"):
        return

    # Check post reply mode: skip group auto-reply if mode is 'pm' or 'off'
    mode = await get_post_reply_mode()
    if mode in ("pm", "off"):
        return

    # Check if this group is in connected CGC groups
    if not await is_cgc_group(message.chat.id):
        return

    # Check if incoming text matches an active auto-reply post
    post = await find_auto_reply_post(message.text)
    if not post:
        return

    pic = post.get("pic")
    text = post.get("text")
    buttons_markup, _ = parse_buttons(post.get("buttons"), post["_id"])

    try:
        sent = await send_post_photo_safely(
            client=client,
            chat_id=message.chat.id,
            post=post,
            caption=text or "",
            reply_markup=buttons_markup,
            reply_to_message_id=message.id,
            parse_mode=ParseMode.HTML
        )
        if sent:
            return
    except Exception as e:
        logger.warning(f"[managepost] group auto-reply delivery error: {e}")

    if text:
        clean_fb = re.sub(r"\[(?P<text>[^\]]+)\]\((?P<target>[^)]+)\)", "", text).strip()
        await message.reply(
            text=clean_fb or text,
            reply_markup=buttons_markup,
            parse_mode=ParseMode.HTML,
            link_preview_options=NO_PREVIEW
        )

