# © 𝟸𝟶𝟸𝟼 Rᴇxʏ (@NyxRexy)
# Licensed under the REXY V14-Pro Proprietary License.
# Unauthorized use, redistribution, or commercial deployment is prohibited.

from __future__ import annotations

import logging
import unicodedata
from typing import Optional, List, Dict, Any

from pyrogram import Client, filters
from pyrogram.enums import ParseMode, ButtonStyle
from pyrogram.errors import FloodWait, RPCError
from pyrogram.types import (
    InlineKeyboardMarkup,
    InlineKeyboardButton,
    Message,
    CallbackQuery,
    LinkPreviewOptions
)

from bot import Bot
from database.database import (
    get_all_indexed_posts,
    get_managed_post,
    total_indexed_posts_count
)
from plugins.managepost import (
    parse_buttons,
    get_letter_key,
    safe_edit_panel,
    NO_PREVIEW,
    MANAGE_POST_PIC,
    PAGE_SIZE
)

logger = logging.getLogger(__name__)

INDEX_PIC = "https://iili.io/nwKpjn4.jpg"


def build_index_alphabet_keyboard() -> InlineKeyboardMarkup:
    """Builds the 6-per-row A-Z + # alphabet directory grid for indexed posts."""
    letters = [chr(c) for c in range(ord('A'), ord('Z') + 1)] + ['#']
    keyboard = []
    row = []
    for l in letters:
        row.append(InlineKeyboardButton(l, callback_data=f"idx_letter:{l}:0"))
        if len(row) == 6:
            keyboard.append(row)
            row = []
    if row:
        keyboard.append(row)
    keyboard.append([
        InlineKeyboardButton("Cʟᴏsᴇ", callback_data="close_str", style=ButtonStyle.DANGER)
    ])
    return InlineKeyboardMarkup(keyboard)


@Bot.on_message(filters.command('index'))
async def index_command(client: Bot, message: Message):
    """
    Public index command accessible to all users.
    Displays indexed posts organized by alphabet.
    """
    total_posts = await total_indexed_posts_count()
    caption = (
        "✦ <b>𝗜𝗡𝗗𝗘𝗫 𝗗𝗜𝗥𝗘𝗖𝗧𝗢𝗥𝗬</b>\n\n"
        f"<blockquote>◍ <b>ᴛᴏᴛᴀʟ ᴘᴏsᴛs</b> : {total_posts}</blockquote>\n"
        "<blockquote>≡ sᴇʟᴇᴄᴛ ᴀ ʟᴇᴛᴛᴇʀ ʙᴇʟᴏᴡ ᴛᴏ ʙʀᴏᴡsᴇ ɪɴᴅᴇxᴇᴅ ᴘᴏsᴛs.</blockquote>"
    )
    keyboard = build_index_alphabet_keyboard()
    try:
        await message.reply_photo(
            photo=INDEX_PIC,
            caption=caption,
            reply_markup=keyboard,
            parse_mode=ParseMode.HTML
        )
    except Exception as e:
        logger.warning(f"[index] reply_photo failed ({e}), falling back to text")
        await message.reply(
            caption,
            reply_markup=keyboard,
            parse_mode=ParseMode.HTML,
            link_preview_options=NO_PREVIEW
        )


@Bot.on_callback_query(filters.regex(r"^idx_alpha$"))
async def cb_idx_alpha(client: Bot, callback_query: CallbackQuery):
    total_posts = await total_indexed_posts_count()
    caption = (
        "✦ <b>𝗜𝗡𝗗𝗘𝗫 𝗗𝗜𝗥𝗘𝗖𝗧𝗢𝗥𝗬</b>\n\n"
        f"<blockquote>◍ <b>ᴛᴏᴛᴀʟ ᴘᴏsᴛs</b> : {total_posts}</blockquote>\n"
        "<blockquote>≡ sᴇʟᴇᴄᴛ ᴀ ʟᴇᴛᴛᴇʀ ʙᴇʟᴏᴡ ᴛᴏ ʙʀᴏᴡsᴇ ɪɴᴅᴇxᴇᴅ ᴘᴏsᴛs.</blockquote>"
    )
    await safe_edit_panel(callback_query.message, caption, build_index_alphabet_keyboard())
    await callback_query.answer()


@Bot.on_callback_query(filters.regex(r"^idx_letter:([^:]+):(\d+)$"))
async def cb_idx_letter(client: Bot, callback_query: CallbackQuery):
    letter = callback_query.matches[0].group(1)
    page = int(callback_query.matches[0].group(2))

    all_posts = await get_all_indexed_posts()
    matching = [
        p for p in all_posts
        if get_letter_key(p.get("index_title") or p.get("name") or "") == letter
    ]
    matching.sort(
        key=lambda x: unicodedata.normalize('NFKD', str(x.get("index_title") or x.get("name") or "")).lower()
    )

    total_all = len(all_posts)
    total_cat = len(matching)

    if not matching:
        caption = (
            f"✦ <b>𝗜𝗡𝗗𝗘𝗫 𝗗𝗜𝗥𝗘𝗖𝗧𝗢𝗥𝗬 — [{letter}]</b>\n\n"
            f"<blockquote>◍ <b>ᴛᴏᴛᴀʟ ᴘᴏsᴛs</b> : {total_all}\n"
            f"◍ <b>ᴛᴏᴛᴀʟ ɪɴ</b> [{letter}] : 0</blockquote>\n"
            f"<blockquote>≡ ɴᴏ ᴘᴏsᴛs ғᴏᴜɴᴅ sᴛᴀʀᴛɪɴɢ ᴡɪᴛʜ <b>{letter}</b>.</blockquote>"
        )
        markup = InlineKeyboardMarkup([
            [InlineKeyboardButton("ʙᴀᴄᴋ", callback_data="idx_alpha", style=ButtonStyle.PRIMARY)]
        ])
        await safe_edit_panel(callback_query.message, caption, markup)
        return await callback_query.answer()

    total_pages = max(1, (len(matching) + PAGE_SIZE - 1) // PAGE_SIZE)
    page = max(0, min(page, total_pages - 1))
    start_idx = page * PAGE_SIZE
    page_items = matching[start_idx:start_idx + PAGE_SIZE]

    buttons = []
    for p in page_items:
        title = p.get("index_title") or p.get("name")
        pid = p["_id"]
        buttons.append([
            InlineKeyboardButton(str(title), callback_data=f"idx_send:{pid}:{letter}:{page}")
        ])

    if total_pages > 1:
        prev_p = page - 1 if page > 0 else total_pages - 1
        next_p = page + 1 if page < total_pages - 1 else 0
        buttons.append([
            InlineKeyboardButton("‹‹", callback_data=f"idx_letter:{letter}:{prev_p}", style=ButtonStyle.PRIMARY),
            InlineKeyboardButton(f"{page + 1}/{total_pages}", callback_data="idx_noop"),
            InlineKeyboardButton("››", callback_data=f"idx_letter:{letter}:{next_p}", style=ButtonStyle.PRIMARY)
        ])

    buttons.append([
        InlineKeyboardButton("ʙᴀᴄᴋ", callback_data="idx_alpha", style=ButtonStyle.PRIMARY)
    ])

    caption = (
        f"✦ <b>𝗜𝗡𝗗𝗘𝗫 𝗗𝗜𝗥𝗘𝗖𝗧𝗢𝗥𝗬 — [{letter}]</b>\n\n"
        f"<blockquote>◍ <b>ᴛᴏᴛᴀʟ ᴘᴏsᴛs</b> : {total_all}\n"
        f"◍ <b>ᴛᴏᴛᴀʟ ɪɴ</b> [{letter}] : {total_cat}</blockquote>\n"
        "<blockquote>≡ sᴇʟᴇᴄᴛ ᴀ ᴘᴏsᴛ ʙᴇʟᴏᴡ ᴛᴏ ʀᴇᴄᴇɪᴠᴇ ɪᴛs ᴄᴏɴᴛᴇɴᴛ.</blockquote>"
    )
    await safe_edit_panel(callback_query.message, caption, InlineKeyboardMarkup(buttons))
    await callback_query.answer()


@Bot.on_callback_query(filters.regex(r"^idx_noop$"))
async def cb_idx_noop(client: Bot, callback_query: CallbackQuery):
    await callback_query.answer()


@Bot.on_callback_query(filters.regex(r"^idx_send:([a-zA-Z0-9_-]+):([^:]+):(\d+)$"))
async def cb_idx_send(client: Bot, callback_query: CallbackQuery):
    post_id = callback_query.matches[0].group(1)
    post = await get_managed_post(post_id)
    if not post or not post.get("indexed"):
        return await callback_query.answer("ⓘ ᴘᴏsᴛ ɴᴏ ʟᴏɴɢᴇʀ ᴀᴠᴀɪʟᴀʙʟᴇ!", show_alert=True)

    pic = post.get("pic")
    text = post.get("text")
    buttons_markup, _ = parse_buttons(post.get("buttons"), post["_id"])

    if not pic and not text:
        return await callback_query.answer("ⓘ ᴛʜɪs ᴘᴏsᴛ ʜᴀs ɴᴏ ᴄᴏɴᴛᴇɴᴛ ᴄᴏɴғɪɢᴜʀᴇᴅ ʏᴇᴛ!", show_alert=True)

    chat_id = callback_query.message.chat.id
    try:
        from plugins.autodel import autodel_svc, convert_time
        autodel_enabled, autodel_timer = await autodel_svc.get_settings()
    except Exception:
        autodel_enabled, autodel_timer = False, 0

    sent_msg = None
    try:
        if pic:
            try:
                sent_msg = await client.send_photo(
                    chat_id=chat_id,
                    photo=pic,
                    caption=text or "",
                    reply_markup=buttons_markup,
                    parse_mode=ParseMode.HTML
                )
            except Exception as e:
                logger.error(f"[index] send_photo failed: {e}")
                if text:
                    sent_msg = await client.send_message(
                        chat_id=chat_id,
                        text=text,
                        reply_markup=buttons_markup,
                        parse_mode=ParseMode.HTML,
                        link_preview_options=NO_PREVIEW
                    )
        elif text:
            sent_msg = await client.send_message(
                chat_id=chat_id,
                text=text,
                reply_markup=buttons_markup,
                parse_mode=ParseMode.HTML,
                link_preview_options=NO_PREVIEW
            )

        if sent_msg:
            if autodel_enabled and autodel_timer > 0:
                from database.database import SHADOWEDTOMB
                notice_msg = None
                try:
                    notice_text = (
                        "<blockquote>⧗ Dᴜᴇ ᴛᴏ Cᴏᴘʏʀɪɢʜᴛ ɪssᴜᴇs....</blockquote>\n"
                        f"<blockquote>›› ᴛʜɪs ᴘᴏsᴛ ᴡɪʟʟ ʙᴇ ᴅᴇʟᴇᴛᴇᴅ ᴡɪᴛʜɪɴ {convert_time(autodel_timer)}.</blockquote>"
                    )
                    notice_msg = await client.send_message(
                        chat_id=chat_id,
                        text=notice_text,
                        parse_mode=ParseMode.HTML,
                        link_preview_options=NO_PREVIEW
                    )
                except Exception as n_err:
                    logger.debug(f"[index] failed to send notice message: {n_err}")

                msg_ids = [sent_msg.id]
                if notice_msg:
                    msg_ids.append(notice_msg.id)

                await SHADOWEDTOMB.schedule_auto_delete(
                    chat_id=chat_id,
                    message_ids=msg_ids,
                    delay=autodel_timer,
                    client=client
                )
                return await callback_query.answer(f"sᴇɴᴛ! (ᴀᴜᴛᴏ-ᴅᴇʟᴇᴛᴇs ɪɴ {convert_time(autodel_timer)})")
            return await callback_query.answer("sᴇɴᴛ!")
    except FloodWait as fw:
        logger.warning(f"[index] FloodWait of {fw.value}s encountered")
        await callback_query.answer(f"ⓘ ᴘʟᴇᴀsᴇ ᴡᴀɪᴛ {fw.value}s (ᴛᴇʟᴇɢʀᴀᴍ ʀᴀᴛᴇ ʟɪᴍɪᴛ).", show_alert=True)
    except Exception as e:
        logger.error(f"[index] send message error: {e}")
        await callback_query.answer(f"ⓘ ғᴀɪʟᴇᴅ ᴛᴏ sᴇɴᴅ: {e}", show_alert=True)
