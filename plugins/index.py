# © 𝟸𝟶𝟸𝟼 Rᴇxʏ (@NyxRexy)
# Licensed under the REXY V14-Pro Proprietary License.
# Unauthorized use, redistribution, or commercial deployment is prohibited.

from __future__ import annotations

import asyncio
import html
import logging
import time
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
from config import OWNER_ID
from helper_func import is_owner_or_admin
from database.database import (
    get_all_indexed_posts,
    get_managed_post,
    total_indexed_posts_count,
    create_category,
    get_all_categories,
    get_category,
    rename_category,
    delete_category,
    total_categories_count,
    is_admin,
    invalidate_indexed_posts_cache
)
from plugins.managepost import (
    parse_buttons,
    get_letter_key,
    safe_edit_panel,
    NO_PREVIEW,
    MANAGE_POST_PIC,
    PAGE_SIZE,
    send_post_photo_safely
)

logger = logging.getLogger(__name__)

INDEX_PIC = "https://iili.io/nwKpjn4.jpg"

# Rate limiting for sending messages via buttons (once every 6 seconds per user)
_user_send_cooldowns: Dict[int, float] = {}
RATE_LIMIT_COOLDOWN_SEC = 6.0
VALID_ALPHABET_KEYS = set([chr(c) for c in range(ord('A'), ord('Z') + 1)] + ['#'])

# Concurrency locks per user to eliminate race conditions on delivery
_user_send_locks: Dict[int, asyncio.Lock] = {}
_locks_cleanup_ts: float = 0.0

# Reusable red close button keyboard
RED_CLOSE_KEYBOARD = InlineKeyboardMarkup([
    [InlineKeyboardButton("Cʟᴏsᴇ", callback_data="close_str", style=ButtonStyle.DANGER)]
])


def _get_user_send_lock(user_id: int) -> asyncio.Lock:
    """Retrieves or creates a per-user asyncio Lock, periodically pruning idle locks."""
    global _locks_cleanup_ts
    now = time.time()
    if now - _locks_cleanup_ts > 300.0:
        _locks_cleanup_ts = now
        idle_uids = [uid for uid, lock in _user_send_locks.items() if not lock.locked()]
        for uid in idle_uids:
            _user_send_locks.pop(uid, None)
    if user_id not in _user_send_locks:
        _user_send_locks[user_id] = asyncio.Lock()
    return _user_send_locks[user_id]


def _record_send_cooldown(user_id: int, now: float) -> None:
    """Records a successful post send timestamp with periodic expired-entry eviction."""
    _user_send_cooldowns[user_id] = now
    if len(_user_send_cooldowns) > 10000:
        cutoff = now - RATE_LIMIT_COOLDOWN_SEC
        expired = [uid for uid, ts in _user_send_cooldowns.items() if ts <= cutoff]
        for uid in expired:
            _user_send_cooldowns.pop(uid, None)


# ==============================================================================
# KEYBOARD BUILDERS
# ==============================================================================

CATEGORY_PAGE_SIZE = 6

def build_categories_keyboard(categories: List[dict], page: int = 0) -> InlineKeyboardMarkup:
    """Builds keyboard showing available categories stacked vertically (6 per page) with Close and pagination buttons."""
    total_cats = len(categories)
    total_pages = max(1, (total_cats + CATEGORY_PAGE_SIZE - 1) // CATEGORY_PAGE_SIZE)
    page = max(0, min(page, total_pages - 1))
    start_idx = page * CATEGORY_PAGE_SIZE
    page_items = categories[start_idx:start_idx + CATEGORY_PAGE_SIZE]

    keyboard = []
    for cat in page_items:
        cid = cat["_id"]
        cname = str(cat["name"])
        if len(cname) > 55:
            cname = cname[:52] + "..."
        keyboard.append([InlineKeyboardButton(cname, callback_data=f"idx_cat:{cid}")])

    if total_pages > 1:
        prev_p = page - 1 if page > 0 else total_pages - 1
        next_p = page + 1 if page < total_pages - 1 else 0
        keyboard.append([
            InlineKeyboardButton("‹‹", callback_data=f"idx_cats:{prev_p}", style=ButtonStyle.PRIMARY),
            InlineKeyboardButton(f"{page + 1}/{total_pages}", callback_data="idx_noop"),
            InlineKeyboardButton("››", callback_data=f"idx_cats:{next_p}", style=ButtonStyle.PRIMARY)
        ])

    keyboard.append([
        InlineKeyboardButton("sᴇᴀʀᴄʜ", callback_data="idx_search_prompt", style=ButtonStyle.PRIMARY),
        InlineKeyboardButton("Cʟᴏsᴇ", callback_data="close_str", style=ButtonStyle.DANGER)
    ])
    return InlineKeyboardMarkup(keyboard)


def build_index_alphabet_keyboard(cat_id: str) -> InlineKeyboardMarkup:
    """Builds the 6-per-row A-Z + # alphabet directory grid for a specific category."""
    letters = [chr(c) for c in range(ord('A'), ord('Z') + 1)] + ['#']
    keyboard = []
    row = []
    for l in letters:
        row.append(InlineKeyboardButton(l, callback_data=f"idx_let:{cat_id}:{l}:0"))
        if len(row) == 6:
            keyboard.append(row)
            row = []
    if row:
        keyboard.append(row)
    keyboard.append([
        InlineKeyboardButton("ʙᴀᴄᴋ", callback_data="idx_cats", style=ButtonStyle.PRIMARY),
        InlineKeyboardButton("Cʟᴏsᴇ", callback_data="close_str", style=ButtonStyle.DANGER)
    ])
    return InlineKeyboardMarkup(keyboard)


# ==============================================================================
# CATEGORY MANAGEMENT COMMANDS (ADMIN / OWNER)
# ==============================================================================

@Bot.on_message(filters.command(['indexcategory', 'addcategory', 'newcategory']) & is_owner_or_admin)
async def add_category_command(client: Bot, message: Message):
    """Creates a new category for indexing."""
    parts = message.text.split(None, 1)
    if len(parts) < 2 or not parts[1].strip():
        return await message.reply(
            "✦ <b>𝗜𝗡𝗗𝗘𝗫 𝗖𝗔𝗧𝗘𝗚𝗢𝗥𝗬 — 𝗨𝗦𝗔𝗚𝗘</b>\n\n"
            "<blockquote>◍ <b>ᴄᴏᴍᴍᴀɴᴅ</b> : <code>/indexcategory &lt;category_name&gt;</code>\n"
            "◍ <b>ᴇxᴀᴍᴘʟᴇ</b> : <code>/indexcategory Anime</code></blockquote>\n"
            "<blockquote>≡ ᴄʀᴇᴀᴛᴇs ᴀ ɴᴇᴡ ᴄᴀᴛᴇɢᴏʀʏ ғᴏʀ ɪɴᴅᴇxɪɴɢ ᴘᴏsᴛs.</blockquote>",
            reply_markup=RED_CLOSE_KEYBOARD,
            parse_mode=ParseMode.HTML,
            link_preview_options=NO_PREVIEW
        )

    cat_name = parts[1].strip()
    safe_name = html.escape(cat_name)
    ok = await create_category(cat_name)
    if not ok:
        return await message.reply(
            f"<blockquote>ⓘ <b>ᴄᴀᴛᴇɢᴏʀʏ ᴀʟʀᴇᴀᴅʏ ᴇxɪsᴛs ᴏʀ ɪɴᴠᴀʟɪᴅ:</b> <code>{safe_name}</code></blockquote>",
            reply_markup=RED_CLOSE_KEYBOARD,
            parse_mode=ParseMode.HTML,
            link_preview_options=NO_PREVIEW
        )

    invalidate_indexed_posts_cache()
    await message.reply(
        "✦ <b>𝗜𝗡𝗗𝗘𝗫 𝗖𝗔𝗧𝗘𝗚𝗢𝗥𝗬 𝗖𝗥𝗘𝗔𝗧𝗘𝗗</b>\n\n"
        f"<blockquote>◍ <b>ɴᴀᴍᴇ</b> : <code>{safe_name}</code>\n"
        "◍ <b>sᴛᴀᴛᴜs</b> : sᴜᴄᴄᴇssғᴜʟʟʏ ᴄʀᴇᴀᴛᴇᴅ!</blockquote>\n"
        "<blockquote>≡ ʏᴏᴜ ᴄᴀɴ ɴᴏᴡ ᴀssɪɢɴ ᴛʜɪs ᴄᴀᴛᴇɢᴏʀʏ ᴛᴏ ᴘᴏsᴛs ɪɴ /managepost.</blockquote>",
        reply_markup=RED_CLOSE_KEYBOARD,
        parse_mode=ParseMode.HTML,
        link_preview_options=NO_PREVIEW
    )


@Bot.on_message(filters.command(['renamecategory']) & is_owner_or_admin)
async def rename_category_command(client: Bot, message: Message):
    """Renames an existing category and updates all linked posts."""
    parts = message.text.split(None, 1)
    if len(parts) < 2 or not parts[1].strip():
        return await message.reply(
            "✦ <b>𝗥𝗘𝗡𝗔𝗠𝗘 𝗖𝗔𝗧𝗘𝗚𝗢𝗥𝗬 — 𝗨𝗦𝗔𝗚𝗘</b>\n\n"
            "<blockquote>◍ <b>ᴜsᴀɢᴇ</b> : <code>/renamecategory &lt;old_name&gt; | &lt;new_name&gt;</code>\n"
            "◍ <b>ᴏʀ</b> : <code>/renamecategory &lt;old_name&gt; -&gt; &lt;new_name&gt;</code>\n"
            "◍ <b>ᴇxᴀᴍᴘʟᴇ</b> : <code>/renamecategory Anime | Japanese Anime</code></blockquote>\n"
            "<blockquote>≡ ʀᴇɴᴀᴍᴇs ᴛʜᴇ ᴄᴀᴛᴇɢᴏʀʏ ᴀɴᴅ ᴜᴘᴅᴀᴛᴇs ᴀʟʟ ʟɪɴᴋᴇᴅ ᴘᴏsᴛs.</blockquote>",
            reply_markup=RED_CLOSE_KEYBOARD,
            parse_mode=ParseMode.HTML,
            link_preview_options=NO_PREVIEW
        )

    raw_args = parts[1].strip()
    if "|" in raw_args:
        old_name, new_name = [x.strip() for x in raw_args.split("|", 1)]
    elif "->" in raw_args:
        old_name, new_name = [x.strip() for x in raw_args.split("->", 1)]
    elif "," in raw_args:
        old_name, new_name = [x.strip() for x in raw_args.split(",", 1)]
    else:
        split_parts = raw_args.split()
        if len(split_parts) == 2:
            old_name, new_name = split_parts[0], split_parts[1]
        else:
            return await message.reply(
                "<blockquote>ⓘ <b>ɪɴᴠᴀʟɪᴅ ғᴏʀᴍᴀᴛ.</b> ᴜsᴇ: <code>/renamecategory &lt;old_name&gt; | &lt;new_name&gt;</code></blockquote>",
                reply_markup=RED_CLOSE_KEYBOARD,
                parse_mode=ParseMode.HTML,
                link_preview_options=NO_PREVIEW
            )

    safe_old = html.escape(old_name)
    safe_new = html.escape(new_name)
    ok, count = await rename_category(old_name, new_name)
    if not ok:
        return await message.reply(
            f"<blockquote>ⓘ <b>ғᴀɪʟᴇᴅ ᴛᴏ ʀᴇɴᴀᴍᴇ:</b> ᴇɪᴛʜᴇʀ <code>{safe_old}</code> ᴅᴏᴇs ɴᴏᴛ ᴇxɪsᴛ ᴏʀ <code>{safe_new}</code> ᴀʟʀᴇᴀᴅʏ ᴇxɪsᴛs.</blockquote>",
            reply_markup=RED_CLOSE_KEYBOARD,
            parse_mode=ParseMode.HTML,
            link_preview_options=NO_PREVIEW
        )

    invalidate_indexed_posts_cache()
    await message.reply(
        "✦ <b>𝗜𝗡𝗗𝗘𝗫 𝗖𝗔𝗧𝗘𝗚𝗢𝗥𝗬 𝗥𝗘𝗡𝗔𝗠𝗘𝗗</b>\n\n"
        f"<blockquote>◍ <b>ᴏʟᴅ ɴᴀᴍᴇ</b> : <code>{safe_old}</code>\n"
        f"◍ <b>ɴᴇᴡ ɴᴀᴍᴇ</b> : <code>{safe_new}</code>\n"
        f"◍ <b>ᴜᴘᴅᴀᴛᴇᴅ ᴘᴏsᴛs</b> : {count}</blockquote>\n"
        "<blockquote>≡ ᴄᴀᴛᴇɢᴏʀʏ ᴀɴᴅ ᴀssᴏᴄɪᴀᴛᴇᴅ ᴘᴏsᴛs ᴜᴘᴅᴀᴛᴇᴅ sᴜᴄᴄᴇssғᴜʟʟʏ!</blockquote>",
        reply_markup=RED_CLOSE_KEYBOARD,
        parse_mode=ParseMode.HTML,
        link_preview_options=NO_PREVIEW
    )


async def render_delete_category_menu(target_msg: Message, page: int = 0, is_edit: bool = False):
    """Renders the interactive category deletion list with 6 categories per page."""
    categories = await get_all_categories()
    if not categories:
        caption = (
            "✦ <b>𝗗𝗘𝗟𝗘𝗧𝗘 𝗖𝗔𝗧𝗘𝗚𝗢𝗥𝗬</b>\n\n"
            "<blockquote>◍ ɴᴏ ᴄᴀᴛᴇɢᴏʀɪᴇs ᴀᴠᴀɪʟᴀʙʟᴇ ᴛᴏ ᴅᴇʟᴇᴛᴇ.</blockquote>"
        )
        if is_edit:
            return await target_msg.edit_text(caption, reply_markup=RED_CLOSE_KEYBOARD, parse_mode=ParseMode.HTML, link_preview_options=NO_PREVIEW)
        else:
            return await target_msg.reply(caption, reply_markup=RED_CLOSE_KEYBOARD, parse_mode=ParseMode.HTML, link_preview_options=NO_PREVIEW)

    total_cats = len(categories)
    total_pages = max(1, (total_cats + CATEGORY_PAGE_SIZE - 1) // CATEGORY_PAGE_SIZE)
    page = max(0, min(page, total_pages - 1))
    start_idx = page * CATEGORY_PAGE_SIZE
    page_items = categories[start_idx:start_idx + CATEGORY_PAGE_SIZE]

    caption = (
        "✦ <b>𝗗𝗘𝗟𝗘𝗧𝗘 𝗖𝗔𝗧𝗘𝗚𝗢𝗥𝗬</b>\n\n"
        f"<blockquote>◍ <b>ᴛᴏᴛᴀʟ ᴄᴀᴛᴇɢᴏʀɪᴇs</b> : {total_cats}</blockquote>\n"
        "<blockquote>≡ sᴇʟᴇᴄᴛ ᴀ ᴄᴀᴛᴇɢᴏʀʏ ʙᴇʟᴏᴡ ᴛᴏ ᴅᴇʟᴇᴛᴇ:</blockquote>"
    )

    keyboard = []
    for cat in page_items:
        cid = cat["_id"]
        cname = str(cat["name"])
        if len(cname) > 55:
            cname = cname[:52] + "..."
        keyboard.append([InlineKeyboardButton(cname, callback_data=f"delcat_ask:{cid}:{page}")])

    if total_pages > 1:
        prev_p = page - 1 if page > 0 else total_pages - 1
        next_p = page + 1 if page < total_pages - 1 else 0
        keyboard.append([
            InlineKeyboardButton("‹‹", callback_data=f"delcat_page:{prev_p}", style=ButtonStyle.PRIMARY),
            InlineKeyboardButton(f"{page + 1}/{total_pages}", callback_data="idx_noop"),
            InlineKeyboardButton("››", callback_data=f"delcat_page:{next_p}", style=ButtonStyle.PRIMARY)
        ])

    keyboard.append([
        InlineKeyboardButton("Cʟᴏsᴇ", callback_data="close_str", style=ButtonStyle.DANGER)
    ])
    markup = InlineKeyboardMarkup(keyboard)

    if is_edit:
        await target_msg.edit_text(caption, reply_markup=markup, parse_mode=ParseMode.HTML, link_preview_options=NO_PREVIEW)
    else:
        await target_msg.reply(caption, reply_markup=markup, parse_mode=ParseMode.HTML, link_preview_options=NO_PREVIEW)


@Bot.on_message(filters.command(['delcategory', 'delcategoty', 'remcategory']) & is_owner_or_admin)
async def delete_category_command(client: Bot, message: Message):
    """Shows interactive category deletion menu or confirms specific category deletion."""
    parts = message.text.split(None, 1)
    if len(parts) < 2 or not parts[1].strip():
        return await render_delete_category_menu(message, page=0, is_edit=False)

    cat_name = parts[1].strip()
    cat = await get_category(cat_name)
    if not cat:
        safe_input = html.escape(cat_name)
        return await message.reply(
            f"<blockquote>ⓘ <b>ᴄᴀᴛᴇɢᴏʀʏ ɴᴏᴛ ғᴏᴜɴᴅ:</b> <code>{safe_input}</code></blockquote>",
            reply_markup=RED_CLOSE_KEYBOARD,
            parse_mode=ParseMode.HTML,
            link_preview_options=NO_PREVIEW
        )

    cat_id = cat["_id"]
    safe_name = html.escape(cat["name"])
    linked_posts = await total_indexed_posts_count(category_id=cat_id)

    caption = (
        "✦ <b>𝗗𝗘𝗟𝗘𝗧𝗘 𝗖𝗔𝗧𝗘𝗚𝗢𝗥𝗬 — 𝗖𝗢𝗡𝗙𝗜𝗥𝗠𝗔𝗧𝗜𝗢𝗡</b>\n\n"
        f"<blockquote>◍ <b>ᴄᴀᴛᴇɢᴏʀʏ</b> : <code>{safe_name}</code>\n"
        f"◍ <b>ʟɪɴᴋᴇᴅ ᴘᴏsᴛs</b> : {linked_posts}</blockquote>\n"
        f"<blockquote>ⓘ <b>ᴄᴀᴜᴛɪᴏɴ</b> : ᴅᴇʟᴇᴛɪɴɢ ᴛʜɪs ᴄᴀᴛᴇɢᴏʀʏ ᴡɪʟʟ ᴜɴʟɪɴᴋ ᴀʟʟ <b>{linked_posts}</b> ᴘᴏsᴛ(s) ᴀɴᴅ ᴅɪsᴄᴏɴɴᴇᴄᴛ ᴛʜᴇᴍ ғʀᴏᴍ /index!\n"
        "ᴛʜɪs ᴀᴄᴛɪᴏɴ ᴄᴀɴɴᴏᴛ ʙᴇ ᴜɴᴅᴏɴᴇ.</blockquote>\n"
        "<blockquote>≡ ᴀʀᴇ ʏᴏᴜ ᴀʙsᴏʟᴜᴛᴇʟʏ sᴜʀᴇ ʏᴏᴜ ᴡᴀɴᴛ ᴛᴏ ᴘᴇʀᴍᴀɴᴇɴᴛʟʏ ᴅᴇʟᴇᴛᴇ ᴛʜɪs ᴄᴀᴛᴇɢᴏʀʏ?</blockquote>"
    )
    markup = InlineKeyboardMarkup([
        [
            InlineKeyboardButton("ʏᴇs, ᴅᴇʟᴇᴛᴇ", callback_data=f"delcat_yes:{cat_id}:0", style=ButtonStyle.DANGER),
            InlineKeyboardButton("ᴄᴀɴᴄᴇʟ", callback_data="delcat_no", style=ButtonStyle.PRIMARY)
        ]
    ])
    await message.reply(
        caption,
        reply_markup=markup,
        parse_mode=ParseMode.HTML,
        link_preview_options=NO_PREVIEW
    )


@Bot.on_callback_query(filters.regex(r"^delcat_page:(\d+)$"))
async def cb_delcat_page(client: Bot, callback_query: CallbackQuery):
    """Paginates the delete category menu."""
    user_id = callback_query.from_user.id if callback_query.from_user else 0
    if user_id != OWNER_ID and not await is_admin(user_id):
        return await callback_query.answer("ⓘ ʏᴏᴜ ᴅᴏ ɴᴏᴛ ʜᴀᴠᴇ ᴘᴇʀᴍɪssɪᴏɴ!", show_alert=True)

    page = max(0, int(callback_query.matches[0].group(1)))
    await render_delete_category_menu(callback_query.message, page=page, is_edit=True)
    await callback_query.answer()


@Bot.on_callback_query(filters.regex(r"^delcat_ask:([^:]+)(?::(\d+))?$"))
async def cb_delcat_ask(client: Bot, callback_query: CallbackQuery):
    """Opens confirmation prompt for deleting a selected category button."""
    user_id = callback_query.from_user.id if callback_query.from_user else 0
    if user_id != OWNER_ID and not await is_admin(user_id):
        return await callback_query.answer("ⓘ ʏᴏᴜ ᴅᴏ ɴᴏᴛ ʜᴀᴠᴇ ᴘᴇʀᴍɪssɪᴏɴ!", show_alert=True)

    cat_id = callback_query.matches[0].group(1)
    page_str = callback_query.matches[0].group(2)
    page = max(0, int(page_str)) if page_str else 0

    cat = await get_category(cat_id)
    if not cat:
        await callback_query.answer("ⓘ ᴄᴀᴛᴇɢᴏʀʏ ɴᴏ ʟᴏɴɢᴇʀ ᴇxɪsᴛs!", show_alert=True)
        return await render_delete_category_menu(callback_query.message, page=page, is_edit=True)

    safe_name = html.escape(cat["name"])
    linked_posts = await total_indexed_posts_count(category_id=cat_id)

    caption = (
        "✦ <b>𝗗𝗘𝗟𝗘𝗧𝗘 𝗖𝗔𝗧𝗘𝗚𝗢𝗥𝗬 — 𝗖𝗢𝗡𝗙𝗜𝗥𝗠𝗔𝗧𝗜𝗢𝗡</b>\n\n"
        f"<blockquote>◍ <b>ᴄᴀᴛᴇɢᴏʀʏ</b> : <code>{safe_name}</code>\n"
        f"◍ <b>ʟɪɴᴋᴇᴅ ᴘᴏsᴛs</b> : {linked_posts}</blockquote>\n"
        f"<blockquote>ⓘ <b>ᴄᴀᴜᴛɪᴏɴ</b> : ᴅᴇʟᴇᴛɪɴɢ ᴛʜɪs ᴄᴀᴛᴇɢᴏʀʏ ᴡɪʟʟ ᴜɴʟɪɴᴋ ᴀʟʟ <b>{linked_posts}</b> ᴘᴏsᴛ(s) ᴀɴᴅ ᴅɪsᴄᴏɴɴᴇᴄᴛ ᴛʜᴇᴍ ғʀᴏᴍ /index!\n"
        "ᴛʜɪs ᴀᴄᴛɪᴏɴ ᴄᴀɴɴᴏᴛ ʙᴇ ᴜɴᴅᴏɴᴇ.</blockquote>\n"
        "<blockquote>≡ ᴀʀᴇ ʏᴏᴜ ᴀʙsᴏʟᴜᴛᴇʟʏ sᴜʀᴇ ʏᴏᴜ ᴡᴀɴᴛ ᴛᴏ ᴘᴇʀᴍᴀɴᴇɴᴛʟʏ ᴅᴇʟᴇᴛᴇ ᴛʜɪs ᴄᴀᴛᴇɢᴏʀʏ?</blockquote>"
    )
    markup = InlineKeyboardMarkup([
        [
            InlineKeyboardButton("ʏᴇs, ᴅᴇʟᴇᴛᴇ", callback_data=f"delcat_yes:{cat_id}:{page}", style=ButtonStyle.DANGER),
            InlineKeyboardButton("ᴄᴀɴᴄᴇʟ", callback_data=f"delcat_page:{page}", style=ButtonStyle.PRIMARY)
        ]
    ])
    await callback_query.message.edit_text(
        caption,
        reply_markup=markup,
        parse_mode=ParseMode.HTML,
        link_preview_options=NO_PREVIEW
    )
    await callback_query.answer()


@Bot.on_callback_query(filters.regex(r"^delcat_yes:([^:]+)(?::(\d+))?$"))
async def cb_delcat_yes(client: Bot, callback_query: CallbackQuery):
    """Executes the category deletion after explicit confirmation."""
    user_id = callback_query.from_user.id if callback_query.from_user else 0
    if user_id != OWNER_ID and not await is_admin(user_id):
        return await callback_query.answer("ⓘ ʏᴏᴜ ᴅᴏ ɴᴏᴛ ʜᴀᴠᴇ ᴘᴇʀᴍɪssɪᴏɴ ᴛᴏ ᴅᴏ ᴛʜɪs!", show_alert=True)

    cat_id = callback_query.matches[0].group(1)
    page_str = callback_query.matches[0].group(2)
    page = max(0, int(page_str)) if page_str else 0

    cat = await get_category(cat_id)
    cat_name = cat["name"] if cat else cat_id
    safe_name = html.escape(cat_name)

    ok, count = await delete_category(cat_id)
    if not ok:
        await callback_query.message.edit_text(
            f"<blockquote>ⓘ <b>ᴄᴀᴛᴇɢᴏʀʏ ɴᴏ ʟᴏɴɢᴇʀ ᴇxɪsᴛs:</b> <code>{safe_name}</code></blockquote>",
            reply_markup=RED_CLOSE_KEYBOARD,
            parse_mode=ParseMode.HTML,
            link_preview_options=NO_PREVIEW
        )
        return await callback_query.answer("ᴄᴀᴛᴇɢᴏʀʏ ɴᴏᴛ ғᴏᴜɴᴅ!", show_alert=True)

    invalidate_indexed_posts_cache()
    caption = (
        "✦ <b>𝗜𝗡𝗗𝗘𝗫 𝗖𝗔𝗧𝗘𝗚𝗢𝗥𝗬 𝗗𝗘𝗟𝗘𝗧𝗘𝗗</b>\n\n"
        f"<blockquote>◍ <b>ɴᴀᴍᴇ</b> : <code>{safe_name}</code>\n"
        f"◍ <b>ᴜɴʟɪɴᴋᴇᴅ ᴘᴏsᴛs</b> : {count}\n"
        "◍ <b>sᴛᴀᴛᴜs</b> : sᴜᴄᴄᴇssғᴜʟʟʏ ʀᴇᴍᴏᴠᴇᴅ!</blockquote>\n"
        "<blockquote>≡ ʟɪɴᴋᴇᴅ ᴘᴏsᴛs ᴡᴇʀᴇ ᴅɪsᴄᴏɴɴᴇᴄᴛᴇᴅ ғʀᴏᴍ ɪɴᴅᴇx.</blockquote>"
    )
    markup = InlineKeyboardMarkup([
        [
            InlineKeyboardButton("ʙᴀᴄᴋ ᴛᴏ ʟɪsᴛ", callback_data=f"delcat_page:{page}", style=ButtonStyle.PRIMARY),
            InlineKeyboardButton("Cʟᴏsᴇ", callback_data="close_str", style=ButtonStyle.DANGER)
        ]
    ])
    await callback_query.message.edit_text(
        caption,
        reply_markup=markup,
        parse_mode=ParseMode.HTML,
        link_preview_options=NO_PREVIEW
    )
    await callback_query.answer("ᴄᴀᴛᴇɢᴏʀʏ ᴅᴇʟᴇᴛᴇᴅ sᴜᴄᴄᴇssғᴜʟʟʏ!", show_alert=True)


@Bot.on_callback_query(filters.regex(r"^delcat_no$"))
async def cb_delcat_no(client: Bot, callback_query: CallbackQuery):
    """Cancels the category deletion request."""
    user_id = callback_query.from_user.id if callback_query.from_user else 0
    if user_id != OWNER_ID and not await is_admin(user_id):
        return await callback_query.answer("ⓘ ʏᴏᴜ ᴅᴏ ɴᴏᴛ ʜᴀᴠᴇ ᴘᴇʀᴍɪssɪᴏɴ!", show_alert=True)

    await callback_query.message.edit_text(
        "<blockquote>◍ <b>ᴅᴇʟᴇᴛɪᴏɴ ᴄᴀɴᴄᴇʟʟᴇᴅ.</b> ɴᴏ ᴄʜᴀɴɢᴇs ᴡᴇʀᴇ ᴍᴀᴅᴇ.</blockquote>",
        reply_markup=RED_CLOSE_KEYBOARD,
        parse_mode=ParseMode.HTML,
        link_preview_options=NO_PREVIEW
    )
    await callback_query.answer("ᴅᴇʟᴇᴛɪᴏɴ ᴄᴀɴᴄᴇʟʟᴇᴅ.")


# ==============================================================================
# PUBLIC INDEX COMMAND & CALLBACKS
# ==============================================================================

async def send_index_panel(client: Client, chat_id: int | str) -> Optional[Message]:
    """Renders and sends the public index categories panel."""
    categories = await get_all_categories()
    total_posts = await total_indexed_posts_count()

    if not categories:
        caption = (
            "✦ <b>𝗜𝗡𝗗𝗘𝗫 𝗗𝗜𝗥𝗘𝗖𝗧𝗢𝗥𝗬</b>\n\n"
            f"<blockquote>◍ <b>ᴛᴏᴛᴀʟ ᴘᴏsᴛs</b> : {total_posts}\n"
            "◍ <b>sᴛᴀᴛᴜs</b> : ɴᴏ ᴄᴀᴛᴇɢᴏʀɪᴇs ᴀᴠᴀɪʟᴀʙʟᴇ ʏᴇᴛ.</blockquote>\n"
            "<blockquote>≡ ᴀᴅᴍɪɴs ᴄᴀɴ ᴄʀᴇᴀᴛᴇ ᴄᴀᴛᴇɢᴏʀɪᴇs ᴜsɪɴɢ /indexcategory.</blockquote>"
        )
        markup = InlineKeyboardMarkup([
            [InlineKeyboardButton("Cʟᴏsᴇ", callback_data="close_str", style=ButtonStyle.DANGER)]
        ])
    else:
        caption = (
            "✦ <b>𝗜𝗡𝗗𝗘𝗫 𝗗𝗜𝗥𝗘𝗖𝗧𝗢𝗥𝗬</b>\n\n"
            f"<blockquote>◍ <b>ᴛᴏᴛᴀʟ ᴄᴀᴛᴇɢᴏʀɪᴇs</b> : {len(categories)}\n"
            f"◍ <b>ᴛᴏᴛᴀʟ ᴘᴏsᴛs</b> : {total_posts}</blockquote>\n"
            "<blockquote>≡ sᴇʟᴇᴄᴛ ᴀ ᴄᴀᴛᴇɢᴏʀʏ ʙᴇʟᴏᴡ ᴛᴏ ʙʀᴏᴡsᴇ ɪɴᴅᴇxᴇᴅ ᴘᴏsᴛs.</blockquote>"
        )
        markup = build_categories_keyboard(categories)

    try:
        return await client.send_photo(
            chat_id=chat_id,
            photo=INDEX_PIC,
            caption=caption,
            reply_markup=markup,
            parse_mode=ParseMode.HTML
        )
    except Exception as e:
        logger.warning(f"[index] send_photo failed ({e}), falling back to text")
        return await client.send_message(
            chat_id=chat_id,
            text=caption,
            reply_markup=markup,
            parse_mode=ParseMode.HTML,
            link_preview_options=NO_PREVIEW
        )


@Bot.on_message(filters.command('index'))
async def index_command(client: Bot, message: Message):
    """
    Public index command accessible to all users.
    Enforces force-subscription gating before granting directory access.
    """
    user_id = message.from_user.id if message.from_user else None
    if user_id:
        from plugins.fsub import fsub_svc
        decision = await fsub_svc.check_access(client, user_id)
        if decision.outcome.name != "ALLOW":
            return await fsub_svc.render_not_joined(
                client,
                message,
                decision=decision,
                action_data={"command": "index"}
            )

    await send_index_panel(client, message.chat.id)


@Bot.on_callback_query(filters.regex(r"^(?:idx_cats(?::(\d+))?|idx_alpha)$"))
async def cb_idx_cats(client: Bot, callback_query: CallbackQuery):
    """Returns to the categories view with pagination support."""
    match = callback_query.matches[0]
    user_id = callback_query.from_user.id if callback_query.from_user else None
    if user_id:
        from plugins.fsub import fsub_svc
        decision = await fsub_svc.check_access(client, user_id)
        if decision.outcome.name != "ALLOW":
            await callback_query.answer("ⓘ ʏᴏᴜ ᴍᴜsᴛ sᴜʙsᴄʀɪʙᴇ ᴛᴏ ᴏᴜʀ ᴄʜᴀɴɴᴇʟs ғɪʀsᴛ!", show_alert=True)
            return await fsub_svc.render_not_joined(
                client,
                callback_query.message,
                user_id=user_id,
                decision=decision,
                action_data={"command": "index"}
            )

    page_str = match.group(1) if match.groups() else None
    page = max(0, int(page_str)) if page_str else 0

    categories = await get_all_categories()
    total_posts = await total_indexed_posts_count()

    if not categories:
        caption = (
            "✦ <b>𝗜𝗡𝗗𝗘𝗫 𝗗𝗜𝗥𝗘𝗖𝗧𝗢𝗥𝗬</b>\n\n"
            f"<blockquote>◍ <b>ᴛᴏᴛᴀʟ ᴘᴏsᴛs</b> : {total_posts}\n"
            "◍ <b>sᴛᴀᴛᴜs</b> : ɴᴏ ᴄᴀᴛᴇɢᴏʀɪᴇs ᴀᴠᴀɪʟᴀʙʟᴇ ʏᴇᴛ.</blockquote>\n"
            "<blockquote>≡ ᴀᴅᴍɪɴs ᴄᴀɴ ᴄʀᴇᴀᴛᴇ ᴄᴀᴛᴇɢᴏʀɪᴇs ᴜsɪɴɢ /indexcategory.</blockquote>"
        )
        markup = InlineKeyboardMarkup([
            [InlineKeyboardButton("Cʟᴏsᴇ", callback_data="close_str", style=ButtonStyle.DANGER)]
        ])
    else:
        caption = (
            "✦ <b>𝗜𝗡𝗗𝗘𝗫 𝗗𝗜𝗥𝗘𝗖𝗧𝗢𝗥𝗬</b>\n\n"
            f"<blockquote>◍ <b>ᴛᴏᴛᴀʟ ᴄᴀᴛᴇɢᴏʀɪᴇs</b> : {len(categories)}\n"
            f"◍ <b>ᴛᴏᴛᴀʟ ᴘᴏsᴛs</b> : {total_posts}</blockquote>\n"
            "<blockquote>≡ sᴇʟᴇᴄᴛ ᴀ ᴄᴀᴛᴇɢᴏʀʏ ʙᴇʟᴏᴡ ᴛᴏ ʙʀᴏᴡsᴇ ɪɴᴅᴇxᴇᴅ ᴘᴏsᴛs.</blockquote>"
        )
        markup = build_categories_keyboard(categories, page=page)

    await safe_edit_panel(callback_query.message, caption, markup)
    await callback_query.answer()


@Bot.on_callback_query(filters.regex(r"^idx_cat:([^:]+)$"))
async def cb_idx_cat(client: Bot, callback_query: CallbackQuery):
    """Opens the alphabet grid for a specific category with existence validation."""
    cat_id = callback_query.matches[0].group(1)
    user_id = callback_query.from_user.id if callback_query.from_user else None
    if user_id:
        from plugins.fsub import fsub_svc
        decision = await fsub_svc.check_access(client, user_id)
        if decision.outcome.name != "ALLOW":
            await callback_query.answer("ⓘ ʏᴏᴜ ᴍᴜsᴛ sᴜʙsᴄʀɪʙᴇ ᴛᴏ ᴏᴜʀ ᴄʜᴀɴɴᴇʟs ғɪʀsᴛ!", show_alert=True)
            return await fsub_svc.render_not_joined(
                client,
                callback_query.message,
                user_id=user_id,
                decision=decision,
                action_data={"command": "index"}
            )

    cat = await get_category(cat_id)
    if not cat:
        await callback_query.answer("ⓘ ᴛʜɪs ᴄᴀᴛᴇɢᴏʀʏ ɴᴏ ʟᴏɴɢᴇʀ ᴇxɪsᴛs!", show_alert=True)
        return await cb_idx_cats(client, callback_query)

    cat_name = cat["name"]
    safe_name = html.escape(cat_name)
    total_posts = await total_indexed_posts_count(category_id=cat_id)

    caption = (
        f"✦ <b>𝗜𝗡𝗗𝗘𝗫 𝗗𝗜𝗥𝗘𝗖𝗧𝗢𝗥𝗬 — [{safe_name}]</b>\n\n"
        f"<blockquote>◍ <b>ᴄᴀᴛᴇɢᴏʀʏ</b> : {safe_name}\n"
        f"◍ <b>ᴛᴏᴛᴀʟ ᴘᴏsᴛs</b> : {total_posts}</blockquote>\n"
        "<blockquote>≡ sᴇʟᴇᴄᴛ ᴀ ʟᴇᴛᴛᴇʀ ʙᴇʟᴏᴡ ᴛᴏ ʙʀᴏᴡsᴇ ɪɴᴅᴇxᴇᴅ ᴘᴏsᴛs.</blockquote>"
    )
    markup = build_index_alphabet_keyboard(cat_id)
    await safe_edit_panel(callback_query.message, caption, markup)
    await callback_query.answer()


@Bot.on_callback_query(filters.regex(r"^idx_let:([^:]+):([^:]+):(\d+)$"))
async def cb_idx_letter(client: Bot, callback_query: CallbackQuery):
    """Displays posts under a specific letter in a specific category with key and existence validation."""
    cat_id = callback_query.matches[0].group(1)
    letter = callback_query.matches[0].group(2).upper()
    try:
        page = max(0, int(callback_query.matches[0].group(3)))
    except (ValueError, TypeError):
        page = 0

    user_id = callback_query.from_user.id if callback_query.from_user else None
    if user_id:
        from plugins.fsub import fsub_svc
        decision = await fsub_svc.check_access(client, user_id)
        if decision.outcome.name != "ALLOW":
            await callback_query.answer("ⓘ ʏᴏᴜ ᴍᴜsᴛ sᴜʙsᴄʀɪʙᴇ ᴛᴏ ᴏᴜʀ ᴄʜᴀɴɴᴇʟs ғɪʀsᴛ!", show_alert=True)
            return await fsub_svc.render_not_joined(
                client,
                callback_query.message,
                user_id=user_id,
                decision=decision,
                action_data={"command": "index"}
            )

    if letter not in VALID_ALPHABET_KEYS:
        return await callback_query.answer("ⓘ ɪɴᴠᴀʟɪᴅ ᴀʟᴘʜᴀʙᴇᴛ ᴋᴇʏ!", show_alert=True)

    cat = await get_category(cat_id)
    if not cat:
        await callback_query.answer("ⓘ ᴛʜɪs ᴄᴀᴛᴇɢᴏʀʏ ɴᴏ ʟᴏɴɢᴇʀ ᴇxɪsᴛs!", show_alert=True)
        return await cb_idx_cats(client, callback_query)

    cat_name = cat["name"]
    safe_name = html.escape(cat_name)
    safe_letter = html.escape(letter)

    all_posts = await get_all_indexed_posts(category_id=cat_id)
    matching = [
        p for p in all_posts
        if get_letter_key(p.get("index_title") or p.get("name") or "") == letter
    ]
    matching.sort(
        key=lambda x: unicodedata.normalize('NFKD', str(x.get("index_title") or x.get("name") or "")).lower()
    )

    total_cat = len(matching)

    if not matching:
        caption = (
            f"✦ <b>𝗜𝗡𝗗𝗘𝗫 𝗗𝗜𝗥𝗘𝗖𝗧𝗢𝗥𝗬 — [{safe_name}]</b>\n\n"
            f"<blockquote>◍ <b>ᴄᴀᴛᴇɢᴏʀʏ</b> : {safe_name}\n"
            f"◍ <b>ᴛᴏᴛᴀʟ ɪɴ</b> [{safe_letter}] : 0</blockquote>\n"
            f"<blockquote>≡ ɴᴏ ᴘᴏsᴛs ғᴏᴜɴᴅ sᴛᴀʀᴛɪɴɢ ᴡɪᴛʜ <b>{safe_letter}</b>.</blockquote>"
        )
        markup = InlineKeyboardMarkup([
            [InlineKeyboardButton("ʙᴀᴄᴋ", callback_data=f"idx_cat:{cat_id}", style=ButtonStyle.PRIMARY)]
        ])
        await safe_edit_panel(callback_query.message, caption, markup)
        return await callback_query.answer()

    total_pages = max(1, (len(matching) + PAGE_SIZE - 1) // PAGE_SIZE)
    page = max(0, min(page, total_pages - 1))
    start_idx = page * PAGE_SIZE
    page_items = matching[start_idx:start_idx + PAGE_SIZE]

    # Compact callback data: idx_send:{pid} ensures <= 32 bytes (safely below Telegram's 64-byte limit)
    buttons = []
    for p in page_items:
        title = str(p.get("index_title") or p.get("name") or "Untitled")
        pid = p["_id"]
        btn_label = title[:52] + "..." if len(title) > 55 else title
        buttons.append([
            InlineKeyboardButton(btn_label, callback_data=f"idx_send:{pid}")
        ])

    if total_pages > 1:
        prev_p = page - 1 if page > 0 else total_pages - 1
        next_p = page + 1 if page < total_pages - 1 else 0
        buttons.append([
            InlineKeyboardButton("‹‹", callback_data=f"idx_let:{cat_id}:{letter}:{prev_p}", style=ButtonStyle.PRIMARY),
            InlineKeyboardButton(f"{page + 1}/{total_pages}", callback_data="idx_noop"),
            InlineKeyboardButton("››", callback_data=f"idx_let:{cat_id}:{letter}:{next_p}", style=ButtonStyle.PRIMARY)
        ])

    buttons.append([
        InlineKeyboardButton("ʙᴀᴄᴋ", callback_data=f"idx_cat:{cat_id}", style=ButtonStyle.PRIMARY)
    ])

    caption = (
        f"✦ <b>𝗜𝗡𝗗𝗘𝗫 𝗗𝗜𝗥𝗘𝗖𝗧𝗢𝗥𝗬 — [{safe_name}]</b>\n\n"
        f"<blockquote>◍ <b>ᴄᴀᴛᴇɢᴏʀʏ</b> : {safe_name}\n"
        f"◍ <b>ᴛᴏᴛᴀʟ ɪɴ</b> [{safe_letter}] : {total_cat}</blockquote>\n"
        "<blockquote>≡ sᴇʟᴇᴄᴛ ᴀ ᴘᴏsᴛ ʙᴇʟᴏᴡ ᴛᴏ ʀᴇᴄᴇɪᴠᴇ ɪᴛs ᴄᴏɴᴛᴇɴᴛ.</blockquote>"
    )
    await safe_edit_panel(callback_query.message, caption, InlineKeyboardMarkup(buttons))
    await callback_query.answer()


@Bot.on_callback_query(filters.regex(r"^idx_noop$"))
async def cb_idx_noop(client: Bot, callback_query: CallbackQuery):
    await callback_query.answer()


@Bot.on_callback_query(filters.regex(r"^idx_send:([a-zA-Z0-9_-]+)(?::.*)?$"))
async def cb_idx_send(client: Bot, callback_query: CallbackQuery):
    """Sends the requested indexed post to the user and manages auto-delete with atomic rate limiting."""
    user_id = callback_query.from_user.id if callback_query.from_user else 0
    if user_id:
        from plugins.fsub import fsub_svc
        decision = await fsub_svc.check_access(client, user_id)
        if decision.outcome.name != "ALLOW":
            await callback_query.answer("ⓘ ʏᴏᴜ ᴍᴜsᴛ sᴜʙsᴄʀɪʙᴇ ᴛᴏ ᴏᴜʀ ᴄʜᴀɴɴᴇʟs ғɪʀsᴛ!", show_alert=True)
            return await fsub_svc.render_not_joined(
                client,
                callback_query.message,
                user_id=user_id,
                decision=decision,
                action_data={"command": "index"}
            )

    post_id = callback_query.matches[0].group(1)
    if not post_id:
        return await callback_query.answer("ⓘ ɪɴᴠᴀʟɪᴅ ᴘᴏsᴛ ɪᴅ!", show_alert=True)

    # 1. Atomic Per-User Concurrency & Cooldown Check
    async with _get_user_send_lock(user_id):
        now = time.time()
        last_sent = _user_send_cooldowns.get(user_id, 0.0)
        elapsed = now - last_sent
        if elapsed < RATE_LIMIT_COOLDOWN_SEC:
            remaining = int(RATE_LIMIT_COOLDOWN_SEC - elapsed) + 1
            return await callback_query.answer(
                f"ⓘ ᴘʟᴇᴀsᴇ ᴡᴀɪᴛ {remaining}s ʙᴇғᴏʀᴇ ʀᴇǫᴜᴇsᴛɪɴɢ ᴀɢᴀɪɴ!",
                show_alert=True
            )
        # Atomically reserve lease timestamp
        _user_send_cooldowns[user_id] = now
        reservation_ts = now

    post = await get_managed_post(post_id)
    if not post:
        # Roll back exact reservation if post does not exist
        if _user_send_cooldowns.get(user_id) == reservation_ts:
            _user_send_cooldowns.pop(user_id, None)
        return await callback_query.answer("ⓘ ᴘᴏsᴛ ɴᴏ ʟᴏɴɢᴇʀ ᴀᴠᴀɪʟᴀʙʟᴇ!", show_alert=True)

    pic = post.get("pic")
    text = post.get("text")
    buttons_markup, _ = parse_buttons(post.get("buttons"), post["_id"])

    chat_id = callback_query.message.chat.id
    try:
        from plugins.autodel import autodel_svc, convert_time
        autodel_enabled, autodel_timer = await autodel_svc.get_settings()
    except Exception:
        autodel_enabled, autodel_timer = False, 0

    sent_msg = None
    try:
        # Delegate media resolution directly to send_post_photo_safely to avoid redundant MongoDB binary fetches
        sent_msg = await send_post_photo_safely(
            client=client,
            chat_id=chat_id,
            post=post,
            caption=text or "",
            reply_markup=buttons_markup,
            parse_mode=ParseMode.HTML
        )
        if not sent_msg and text:
            sent_msg = await client.send_message(
                chat_id=chat_id,
                text=text,
                reply_markup=buttons_markup,
                parse_mode=ParseMode.HTML,
                link_preview_options=NO_PREVIEW
            )

        if sent_msg:
            # Commit the permanent cooldown timestamp
            _record_send_cooldown(user_id, time.time())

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
        else:
            # Roll back provisional reservation lease on delivery failure
            if _user_send_cooldowns.get(user_id) == reservation_ts:
                _user_send_cooldowns.pop(user_id, None)
            return await callback_query.answer("ⓘ ғᴀɪʟᴇᴅ ᴛᴏ ᴅᴇʟɪᴠᴇʀ ᴘᴏsᴛ. ᴘʟᴇᴀsᴇ ᴛʀʏ ᴀɢᴀɪɴ.", show_alert=True)
    except FloodWait as fw:
        if _user_send_cooldowns.get(user_id) == reservation_ts:
            _user_send_cooldowns.pop(user_id, None)
        logger.warning(f"[index] FloodWait of {fw.value}s encountered")
        await callback_query.answer(f"ⓘ ᴘʟᴇᴀsᴇ ᴡᴀɪᴛ {fw.value}s (ᴛᴇʟᴇɢʀᴀᴍ ʀᴀᴛᴇ ʟɪᴍɪᴛ).", show_alert=True)
    except Exception as e:
        if _user_send_cooldowns.get(user_id) == reservation_ts:
            _user_send_cooldowns.pop(user_id, None)
        logger.error(f"[index] send message error: {e}", exc_info=True)
        await callback_query.answer("ⓘ ғᴀɪʟᴇᴅ ᴛᴏ sᴇɴᴅ ᴘᴏsᴛ. ᴘʟᴇᴀsᴇ ᴛʀʏ ᴀɢᴀɪɴ ʟᴀᴛᴇʀ.", show_alert=True)
