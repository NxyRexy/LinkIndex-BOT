# © 𝟸𝟶𝟸𝟼 Rᴇxʏ (@NyxRexy)
# Licensed under the REXY V14-Pro Proprietary License.
# Unauthorized use, redistribution, or commercial deployment is prohibited.

from __future__ import annotations

import asyncio
import base64
import html
import time
from datetime import datetime, timedelta
from typing import Optional, List, Dict, Tuple, Any

from pyrogram import Client, filters
from pyrogram.enums import ButtonStyle, ParseMode
from pyrogram.errors import (
    FloodWait,
    RPCError,
    UserNotParticipant,
    ChatAdminRequired,
    MessageNotModified
)
from pyrogram.types import (
    InlineKeyboardMarkup,
    InlineKeyboardButton,
    Message,
    CallbackQuery
)

from bot import Bot
from config import OWNER_ID, DATABASE_CHANNEL
from database.database import (
    save_channel,
    delete_channel,
    get_channels,
    save_encoded_link,
    save_encoded_link2,
    channels_collection
)
from helper_func import is_owner_or_admin, encode, decode

PAGE_SIZE = 6

# Cache for chat information with TTL to eliminate redundant Telegram RPC calls
_chat_info_cache: Dict[int, Tuple[Any, float]] = {}
_CACHE_TTL = 300  # 5 minutes

def _esc(val: Any) -> str:
    """Escapes HTML entities safely."""
    return html.escape(str(val)) if val is not None else ""

async def revoke_invite_after_5_minutes(client: Bot, channel_id: int, link: str, is_request: bool = False):
    """Revoke invite link after 5 minutes asynchronously."""
    await asyncio.sleep(300)
    try:
        await client.revoke_chat_invite_link(channel_id, link)
    except Exception as e:
        print(f"Failed to revoke invite for channel {channel_id}: {e}")

async def get_chat_info_cached(client: Client, channel_id: int) -> Optional[Any]:
    """Retrieve chat info utilizing memory caching with 5-minute TTL."""
    now = time.time()
    if channel_id in _chat_info_cache:
        cached_info, ts = _chat_info_cache[channel_id]
        if now - ts < _CACHE_TTL:
            return cached_info

    try:
        chat = await client.get_chat(channel_id)
        _chat_info_cache[channel_id] = (chat, now)
        return chat
    except Exception as e:
        # Fallback to expired cache if available
        if channel_id in _chat_info_cache:
            return _chat_info_cache[channel_id][0]
        return None

# ==================== 1. ADD CHANNEL (/addch, /addchat) ====================

@Bot.on_message((filters.command('addchat') | filters.command('addch')) & is_owner_or_admin)
async def set_channel(client: Bot, message: Message):
    if len(message.command) < 2:
        return await message.reply(
            "<blockquote>✦ <b>Iɴᴠᴀʟɪᴅ Sʏɴᴛᴀx</b>\n"
            "◍ <b>ᴜsᴀɢᴇ:</b> <code>/addch &lt;channel_id&gt;</code></blockquote>",
            parse_mode=ParseMode.HTML
        )

    try:
        channel_id = int(message.command[1])
    except ValueError:
        return await message.reply(
            "<blockquote>✦ <b>Iɴᴠᴀʟɪᴅ Cʜᴀᴛ ID</b>\n"
            "◍ Cʜᴀᴛ ID ᴍᴜsᴛ ʙᴇ ᴀ ᴠᴀʟɪᴅ ɪɴᴛᴇɢᴇʀ.</blockquote>",
            parse_mode=ParseMode.HTML
        )

    try:
        chat = await client.get_chat(channel_id)

        # Check permissions
        if chat.permissions:
            has_permission = False
            if hasattr(chat.permissions, 'can_post_messages') and chat.permissions.can_post_messages:
                has_permission = True
            elif hasattr(chat.permissions, 'can_edit_messages') and chat.permissions.can_edit_messages:
                has_permission = True
            elif chat.type.name in ['GROUP', 'SUPERGROUP']:
                try:
                    bot_member = await client.get_chat_member(chat.id, (await client.get_me()).id)
                    if bot_member.status.name in ['ADMINISTRATOR', 'CREATOR']:
                        has_permission = True
                except Exception:
                    pass

            if not has_permission:
                return await message.reply(
                    f"<blockquote>✦ <b>Pᴇʀᴍɪssɪᴏɴ Dᴇɴɪᴇᴅ</b>\n"
                    f"◍ I ᴀᴍ ɪɴ <b>{_esc(chat.title)}</b>, ʙᴜᴛ I ʟᴀᴄᴋ ᴘᴏsᴛɪɴɢ/ᴇᴅɪᴛɪɴɢ ᴘᴇʀᴍɪssɪᴏɴs.</blockquote>",
                    parse_mode=ParseMode.HTML
                )

        await save_channel(channel_id)
        base64_invite = await save_encoded_link(channel_id)
        normal_link = f"https://t.me/{client.username}?start={base64_invite}"
        base64_request = encode(str(channel_id))
        await save_encoded_link2(channel_id, base64_request)
        request_link = f"https://t.me/{client.username}?start=req_{base64_request}"

        text = (
            f"<blockquote>✦ <b>Cʜᴀɴɴᴇʟ Aᴅᴅᴇᴅ Sᴜᴄᴄᴇssғᴜʟʟʏ</b>\n\n"
            f"◍ <b>ᴛɪᴛʟᴇ:</b> {_esc(chat.title)}\n"
            f"◍ <b>ɪᴅ:</b> <code>{channel_id}</code>\n"
            f"◍ <b>ᴛʏᴘᴇ:</b> {chat.type.name}</blockquote>\n\n"
            f"<b>🔗 Nᴏʀᴍᴀʟ Lɪɴᴋ:</b>\n<code>{normal_link}</code>\n\n"
            f"<b>🔗 Rᴇǫᴜᴇsᴛ Lɪɴᴋ:</b>\n<code>{request_link}</code>"
        )
        markup = InlineKeyboardMarkup([
            [InlineKeyboardButton("• Cʟᴏsᴇ •", callback_data="close_str", style=ButtonStyle.DANGER)]
        ])
        return await message.reply(text, reply_markup=markup, parse_mode=ParseMode.HTML)

    except UserNotParticipant:
        return await message.reply(
            "<blockquote>✦ <b>Nᴏᴛ A Mᴇᴍʙᴇʀ</b>\n"
            "◍ I ᴀᴍ ɴᴏᴛ ᴀ ᴍᴇᴍʙᴇʀ ᴏғ ᴛʜɪs ᴄʜᴀɴɴᴇʟ. Pʟᴇᴀsᴇ ᴀᴅᴅ ᴍᴇ ᴀs ᴀᴅᴍɪɴ ғɪʀsᴛ.</blockquote>",
            parse_mode=ParseMode.HTML
        )
    except FloodWait as e:
        await asyncio.sleep(e.value)
        return await set_channel(client, message)
    except RPCError as e:
        return await message.reply(f"<blockquote>✦ <b>RPC Eʀʀᴏʀ:</b> <code>{_esc(e)}</code></blockquote>", parse_mode=ParseMode.HTML)
    except Exception as e:
        return await message.reply(f"<blockquote>✦ <b>Uɴᴇxᴘᴇᴄᴛᴇᴅ Eʀʀᴏʀ:</b> <code>{_esc(e)}</code></blockquote>", parse_mode=ParseMode.HTML)

# ==================== 2. REMOVE CHANNEL (/delch, /delchat) ====================

@Bot.on_message((filters.command('delchat') | filters.command('delch')) & is_owner_or_admin)
async def del_channel(client: Bot, message: Message):
    if len(message.command) < 2:
        return await message.reply(
            "<blockquote>✦ <b>Iɴᴠᴀʟɪᴅ Sʏɴᴛᴀx</b>\n"
            "◍ <b>ᴜsᴀɢᴇ:</b> <code>/delch &lt;channel_id&gt;</code></blockquote>",
            parse_mode=ParseMode.HTML
        )

    try:
        channel_id = int(message.command[1])
    except ValueError:
        return await message.reply(
            "<blockquote>✦ <b>Iɴᴠᴀʟɪᴅ Cʜᴀᴛ ID</b>\n"
            "◍ Cʜᴀᴛ ID ᴍᴜsᴛ ʙᴇ ᴀ ᴠᴀʟɪᴅ ɪɴᴛᴇɢᴇʀ.</blockquote>",
            parse_mode=ParseMode.HTML
        )

    await delete_channel(channel_id)
    _chat_info_cache.pop(channel_id, None)

    markup = InlineKeyboardMarkup([
        [InlineKeyboardButton("• Cʟᴏsᴇ •", callback_data="close_str", style=ButtonStyle.DANGER)]
    ])
    return await message.reply(
        f"<blockquote>✦ <b>Cʜᴀɴɴᴇʟ Rᴇᴍᴏᴠᴇᴅ</b>\n\n"
        f"◍ Cʜᴀᴛ <code>{channel_id}</code> ʜᴀs ʙᴇᴇɴ ʀᴇᴍᴏᴠᴇᴅ sᴜᴄᴄᴇssғᴜʟʟʏ.</blockquote>",
        reply_markup=markup,
        parse_mode=ParseMode.HTML
    )

# ==================== 3. CHANNELS BUTTON PAGINATION (/ch_links) ====================

@Bot.on_message(filters.command('ch_links') & is_owner_or_admin)
async def channel_post(client: Bot, message: Message):
    status_msg = await message.reply("<b><i>Lᴏᴀᴅɪɴɢ ᴄʜᴀɴɴᴇʟs...</i></b>", parse_mode=ParseMode.HTML)
    try:
        channels = await get_channels()
        if not channels:
            await status_msg.delete()
            return await message.reply(
                "<blockquote>✦ <b>Nᴏ Cʜᴀɴɴᴇʟs Fᴏᴜɴᴅ</b>\n"
                "◍ Nᴏ ᴄʜᴀɴɴᴇʟs ᴀʀᴇ ᴀᴠᴀɪʟᴀʙʟᴇ. Usᴇ <code>/addch &lt;id&gt;</code> ᴛᴏ ᴀᴅᴅ.</blockquote>",
                parse_mode=ParseMode.HTML
            )
        await send_channel_page(client, message, channels, page=0, status_msg=status_msg)
    except Exception as e:
        await status_msg.delete()
        await message.reply(f"<blockquote>✦ <b>Eʀʀᴏʀ:</b> <code>{_esc(e)}</code></blockquote>", parse_mode=ParseMode.HTML)

async def send_channel_page(client: Bot, message: Message, channels: list[int], page: int, status_msg: Optional[Message] = None, edit: bool = False):
    if status_msg:
        try:
            await status_msg.delete()
        except Exception:
            pass

    total_pages = max(1, (len(channels) + PAGE_SIZE - 1) // PAGE_SIZE)
    page = max(0, min(page, total_pages - 1))
    start_idx = page * PAGE_SIZE
    end_idx = start_idx + PAGE_SIZE

    chat_tasks = [get_chat_info_cached(client, cid) for cid in channels[start_idx:end_idx]]
    chat_infos = await asyncio.gather(*chat_tasks, return_exceptions=True)

    buttons = []
    row = []
    for i, chat_info in enumerate(chat_infos):
        channel_id = channels[start_idx + i]
        title = chat_info.title if chat_info and not isinstance(chat_info, Exception) else f"Channel {channel_id}"

        try:
            base64_invite = await save_encoded_link(channel_id)
            button_link = f"https://t.me/{client.username}?start={base64_invite}"
            row.append(InlineKeyboardButton(f"📢 {title}", url=button_link))
            if len(row) == 2:
                buttons.append(row)
                row = []
        except Exception as e:
            print(f"Error making link button for channel {channel_id}: {e}")

    if row:
        buttons.append(row)

    nav_row = []
    if page > 0:
        nav_row.append(InlineKeyboardButton("◀ Pʀᴇᴠ", callback_data=f"channelpage_{page-1}"))
    nav_row.append(InlineKeyboardButton(f"{page+1}/{total_pages}", callback_data="noop"))
    if page < total_pages - 1:
        nav_row.append(InlineKeyboardButton("Nᴇxᴛ ▶", callback_data=f"channelpage_{page+1}"))

    buttons.append(nav_row)
    buttons.append([InlineKeyboardButton("• Cʟᴏsᴇ •", callback_data="close_str", style=ButtonStyle.DANGER)])

    caption = (
        f"<blockquote>✦ <b>Aᴄᴛɪᴠᴇ Cʜᴀɴɴᴇʟs [Nᴏʀᴍᴀʟ Lɪɴᴋs]</b>\n"
        f"◍ Sᴇʟᴇᴄᴛ ᴀɴʏ ᴄʜᴀɴɴᴇʟ ʙᴇʟᴏᴡ ᴛᴏ ᴠɪᴇᴡ ɪᴛs ᴀᴄᴄᴇss ʟɪɴᴋ.</blockquote>"
    )

    markup = InlineKeyboardMarkup(buttons)
    if edit:
        try:
            await message.edit_text(caption, reply_markup=markup, parse_mode=ParseMode.HTML)
        except MessageNotModified:
            pass
    else:
        await message.reply(caption, reply_markup=markup, parse_mode=ParseMode.HTML)

@Bot.on_callback_query(filters.regex(r"^channelpage_(\d+)$"))
async def paginate_channels(client: Bot, callback_query: CallbackQuery):
    page = int(callback_query.data.split("_")[1])
    channels = await get_channels()
    await send_channel_page(client, callback_query.message, channels, page, edit=True)

# ==================== 4. REQUEST LINK BUTTON PAGINATION (/reqlink) ====================

@Bot.on_message(filters.command('reqlink') & is_owner_or_admin)
async def req_post(client: Bot, message: Message):
    status_msg = await message.reply("<b><i>Lᴏᴀᴅɪɴɢ ʀᴇǫᴜᴇsᴛ ʟɪɴᴋs...</i></b>", parse_mode=ParseMode.HTML)
    try:
        channels = await get_channels()
        if not channels:
            await status_msg.delete()
            return await message.reply(
                "<blockquote>✦ <b>Nᴏ Cʜᴀɴɴᴇʟs Fᴏᴜɴᴅ</b>\n"
                "◍ Nᴏ ᴄʜᴀɴɴᴇʟs ᴀʀᴇ ᴀᴠᴀɪʟᴀʙʟᴇ. Usᴇ <code>/addch &lt;id&gt;</code> ᴛᴏ ᴀᴅᴅ.</blockquote>",
                parse_mode=ParseMode.HTML
            )
        await send_request_page(client, message, channels, page=0, status_msg=status_msg)
    except Exception as e:
        await status_msg.delete()
        await message.reply(f"<blockquote>✦ <b>Eʀʀᴏʀ:</b> <code>{_esc(e)}</code></blockquote>", parse_mode=ParseMode.HTML)

async def send_request_page(client: Bot, message: Message, channels: list[int], page: int, status_msg: Optional[Message] = None, edit: bool = False):
    if status_msg:
        try:
            await status_msg.delete()
        except Exception:
            pass

    total_pages = max(1, (len(channels) + PAGE_SIZE - 1) // PAGE_SIZE)
    page = max(0, min(page, total_pages - 1))
    start_idx = page * PAGE_SIZE
    end_idx = start_idx + PAGE_SIZE

    chat_tasks = [get_chat_info_cached(client, cid) for cid in channels[start_idx:end_idx]]
    chat_infos = await asyncio.gather(*chat_tasks, return_exceptions=True)

    buttons = []
    row = []
    for i, chat_info in enumerate(chat_infos):
        channel_id = channels[start_idx + i]
        title = chat_info.title if chat_info and not isinstance(chat_info, Exception) else f"Channel {channel_id}"

        try:
            base64_request = encode(str(channel_id))
            await save_encoded_link2(channel_id, base64_request)
            button_link = f"https://t.me/{client.username}?start=req_{base64_request}"
            row.append(InlineKeyboardButton(f"🔒 {title}", url=button_link))
            if len(row) == 2:
                buttons.append(row)
                row = []
        except Exception as e:
            print(f"Error generating request link button for {channel_id}: {e}")

    if row:
        buttons.append(row)

    nav_row = []
    if page > 0:
        nav_row.append(InlineKeyboardButton("◀ Pʀᴇᴠ", callback_data=f"reqpage_{page-1}"))
    nav_row.append(InlineKeyboardButton(f"{page+1}/{total_pages}", callback_data="noop"))
    if page < total_pages - 1:
        nav_row.append(InlineKeyboardButton("Nᴇxᴛ ▶", callback_data=f"reqpage_{page+1}"))

    buttons.append(nav_row)
    buttons.append([InlineKeyboardButton("• Cʟᴏsᴇ •", callback_data="close_str", style=ButtonStyle.DANGER)])

    caption = (
        f"<blockquote>✦ <b>Aᴄᴛɪᴠᴇ Cʜᴀɴɴᴇʟs [Rᴇǫᴜᴇsᴛ Lɪɴᴋs]</b>\n"
        f"◍ Sᴇʟᴇᴄᴛ ᴀɴʏ ᴄʜᴀɴɴᴇʟ ʙᴇʟᴏᴡ ᴛᴏ ʀᴇǫᴜᴇsᴛ ᴊᴏɪɴ ᴀᴄᴄᴇss.</blockquote>"
    )

    markup = InlineKeyboardMarkup(buttons)
    if edit:
        try:
            await message.edit_text(caption, reply_markup=markup, parse_mode=ParseMode.HTML)
        except MessageNotModified:
            pass
    else:
        await message.reply(caption, reply_markup=markup, parse_mode=ParseMode.HTML)

@Bot.on_callback_query(filters.regex(r"^reqpage_(\d+)$"))
async def paginate_requests(client: Bot, callback_query: CallbackQuery):
    page = int(callback_query.data.split("_")[1])
    channels = await get_channels()
    await send_request_page(client, callback_query.message, channels, page, edit=True)

# ==================== 5. TEXT LINKS OVERVIEW (/links) ====================

@Bot.on_message(filters.command('links') & is_owner_or_admin)
async def show_links(client: Bot, message: Message):
    status_msg = await message.reply("<b><i>Fᴇᴛᴄʜɪɴɢ ʟɪɴᴋs...</i></b>", parse_mode=ParseMode.HTML)
    try:
        channels = await get_channels()
        if not channels:
            await status_msg.delete()
            return await message.reply(
                "<blockquote>✦ <b>Nᴏ Cʜᴀɴɴᴇʟs Fᴏᴜɴᴅ</b>\n"
                "◍ Nᴏ ᴄʜᴀɴɴᴇʟs ᴀʀᴇ ᴀᴠᴀɪʟᴀʙʟᴇ. Usᴇ <code>/addch &lt;id&gt;</code> ᴛᴏ ᴀᴅᴅ.</blockquote>",
                parse_mode=ParseMode.HTML
            )
        await send_links_page(client, message, channels, page=0, status_msg=status_msg)
    except Exception as e:
        await status_msg.delete()
        await message.reply(f"<blockquote>✦ <b>Eʀʀᴏʀ:</b> <code>{_esc(e)}</code></blockquote>", parse_mode=ParseMode.HTML)

async def send_links_page(client: Bot, message: Message, channels: list[int], page: int, status_msg: Optional[Message] = None, edit: bool = False):
    if status_msg:
        try:
            await status_msg.delete()
        except Exception:
            pass

    total_pages = max(1, (len(channels) + PAGE_SIZE - 1) // PAGE_SIZE)
    page = max(0, min(page, total_pages - 1))
    start_idx = page * PAGE_SIZE
    end_idx = start_idx + PAGE_SIZE

    tasks = []
    for cid in channels[start_idx:end_idx]:
        tasks.append(asyncio.gather(
            get_chat_info_cached(client, cid),
            save_encoded_link(cid),
            asyncio.create_task(asyncio.to_thread(encode, str(cid))),
            return_exceptions=True
        ))

    results = await asyncio.gather(*tasks, return_exceptions=True)

    links_text = "<blockquote>✦ <b>Aʟʟ Cʜᴀɴɴᴇʟ Lɪɴᴋs Oᴠᴇʀᴠɪᴇᴡ</b></blockquote>\n\n"
    for i, result in enumerate(results):
        idx = start_idx + i + 1
        cid = channels[start_idx + i]

        if isinstance(result, Exception) or not result or any(isinstance(r, Exception) for r in result):
            links_text += f"<b>{idx}. Cʜᴀɴɴᴇʟ <code>{cid}</code></b> (Eʀʀᴏʀ)\n\n"
            continue

        try:
            chat_info, base64_invite, base64_request = result
            title = _esc(chat_info.title) if chat_info and not isinstance(chat_info, Exception) else f"Channel {cid}"

            await save_encoded_link2(cid, base64_request)
            normal_link = f"https://t.me/{client.username}?start={base64_invite}"
            request_link = f"https://t.me/{client.username}?start=req_{base64_request}"

            links_text += (
                f"<b>{idx}. {title}</b>\n"
                f"├ <b>ɪᴅ:</b> <code>{cid}</code>\n"
                f"├ <b>ɴᴏʀᴍᴀʟ:</b> <code>{normal_link}</code>\n"
                f"└ <b>ʀᴇǫᴜᴇsᴛ:</b> <code>{request_link}</code>\n\n"
            )
        except Exception as e:
            links_text += f"<b>{idx}. Cʜᴀɴɴᴇʟ <code>{cid}</code></b> (Eʀʀᴏʀ: {_esc(e)})\n\n"

    nav_row = []
    if page > 0:
        nav_row.append(InlineKeyboardButton("◀ Pʀᴇᴠ", callback_data=f"linkspage_{page-1}"))
    nav_row.append(InlineKeyboardButton(f"{page+1}/{total_pages}", callback_data="noop"))
    if page < total_pages - 1:
        nav_row.append(InlineKeyboardButton("Nᴇxᴛ ▶", callback_data=f"linkspage_{page+1}"))

    buttons = []
    if nav_row:
        buttons.append(nav_row)
    buttons.append([InlineKeyboardButton("• Cʟᴏsᴇ •", callback_data="close_str", style=ButtonStyle.DANGER)])

    markup = InlineKeyboardMarkup(buttons)
    if edit:
        try:
            await message.edit_text(links_text, reply_markup=markup, parse_mode=ParseMode.HTML)
        except MessageNotModified:
            pass
    else:
        await message.reply(links_text, reply_markup=markup, parse_mode=ParseMode.HTML)

@Bot.on_callback_query(filters.regex(r"^linkspage_(\d+)$"))
async def paginate_links(client: Bot, callback_query: CallbackQuery):
    page = int(callback_query.data.split("_")[1])
    channels = await get_channels()
    await send_links_page(client, callback_query.message, channels, page, edit=True)

# ==================== 6. BULK LINK GENERATION (/bulklink) ====================

@Bot.on_message(filters.command('bulklink') & is_owner_or_admin)
async def bulk_link(client: Bot, message: Message):
    if len(message.command) < 2:
        return await message.reply(
            "<blockquote>✦ <b>Iɴᴠᴀʟɪᴅ Sʏɴᴛᴀx</b>\n"
            "◍ <b>ᴜsᴀɢᴇ:</b> <code>/bulklink &lt;id1&gt; &lt;id2&gt; ...</code></blockquote>",
            parse_mode=ParseMode.HTML
        )

    ids = message.command[1:]
    reply_text = "<blockquote>✦ <b>Bᴜʟᴋ Lɪɴᴋ Gᴇɴᴇʀᴀᴛɪᴏɴ Rᴇsᴜʟᴛ</b></blockquote>\n\n"

    for idx, id_str in enumerate(ids, start=1):
        try:
            channel_id = int(id_str)
            chat = await get_chat_info_cached(client, channel_id)
            title = _esc(chat.title) if chat else f"Channel {channel_id}"

            base64_invite = await save_encoded_link(channel_id)
            normal_link = f"https://t.me/{client.username}?start={base64_invite}"

            base64_request = encode(str(channel_id))
            await save_encoded_link2(channel_id, base64_request)
            request_link = f"https://t.me/{client.username}?start=req_{base64_request}"

            reply_text += (
                f"<b>{idx}. {title}</b>\n"
                f"├ <b>ɪᴅ:</b> <code>{channel_id}</code>\n"
                f"├ <b>ɴᴏʀᴍᴀʟ:</b> <code>{normal_link}</code>\n"
                f"└ <b>ʀᴇǫᴜᴇsᴛ:</b> <code>{request_link}</code>\n\n"
            )
        except Exception as e:
            reply_text += f"<b>{idx}. Cʜᴀɴɴᴇʟ <code>{_esc(id_str)}</code></b> (Eʀʀᴏʀ: {_esc(e)})\n\n"

    markup = InlineKeyboardMarkup([
        [InlineKeyboardButton("• Cʟᴏsᴇ •", callback_data="close_str", style=ButtonStyle.DANGER)]
    ])
    await message.reply(reply_text, reply_markup=markup, parse_mode=ParseMode.HTML)

# ==================== 7. GENLINK CUSTOM DESTINATION (/genlink) ====================

@Bot.on_message(filters.command('genlink') & filters.private & is_owner_or_admin)
async def generate_link_command(client: Bot, message: Message):
    if len(message.command) < 2:
        return await message.reply(
            "<blockquote>✦ <b>Iɴᴠᴀʟɪᴅ Sʏɴᴛᴀx</b>\n"
            "◍ <b>ᴜsᴀɢᴇ:</b> <code>/genlink &lt;destination_url&gt;</code></blockquote>",
            parse_mode=ParseMode.HTML
        )

    link = message.command[1].strip()
    try:
        sent_msg = await client.send_message(DATABASE_CHANNEL, f"#LINK\n{link}")
        link_id = sent_msg.id

        base64_invite = await save_encoded_link(link_id)
        base64_request = encode(str(link_id))
        await save_encoded_link2(link_id, base64_request)

        await channels_collection.update_one(
            {"channel_id": link_id},
            {"$set": {"original_link": link, "status": "active"}},
            upsert=True
        )

        normal_link = f"https://t.me/{client.username}?start={base64_invite}"
        request_link = f"https://t.me/{client.username}?start=req_{base64_request}"

        reply_text = (
            f"<blockquote>✦ <b>Cᴜsᴛᴏᴍ Lɪɴᴋ Eɴᴄᴏᴅᴇᴅ Sᴜᴄᴄᴇssғᴜʟʟʏ</b>\n\n"
            f"◍ <b>ɪᴅ:</b> <code>{link_id}</code>\n"
            f"◍ <b>ᴛᴀʀɢᴇᴛ:</b> <code>{_esc(link)}</code></blockquote>\n\n"
            f"<b>🔗 Nᴏʀᴍᴀʟ Lɪɴᴋ:</b>\n<code>{normal_link}</code>\n\n"
            f"<b>🔗 Rᴇǫᴜᴇsᴛ Lɪɴᴋ:</b>\n<code>{request_link}</code>"
        )
        markup = InlineKeyboardMarkup([
            [InlineKeyboardButton("• Cʟᴏsᴇ •", callback_data="close_str", style=ButtonStyle.DANGER)]
        ])
        await message.reply(reply_text, reply_markup=markup, parse_mode=ParseMode.HTML)
    except Exception as e:
        await message.reply(f"<blockquote>✦ <b>Eʀʀᴏʀ sᴛᴏʀɪɴɢ ʟɪɴᴋ:</b> <code>{_esc(e)}</code></blockquote>", parse_mode=ParseMode.HTML)

# ==================== 8. CONNECTED CHANNELS LIST (/channels) ====================

@Bot.on_message(filters.command('channels') & is_owner_or_admin)
async def show_channel_ids(client: Bot, message: Message):
    status_msg = await message.reply("<b><i>Fᴇᴛᴄʜɪɴɢ ᴄᴏɴɴᴇᴄᴛᴇᴅ ᴄʜᴀɴɴᴇʟs...</i></b>", parse_mode=ParseMode.HTML)
    try:
        channels = await get_channels()
        if not channels:
            await status_msg.delete()
            return await message.reply(
                "<blockquote>✦ <b>Nᴏ Cʜᴀɴɴᴇʟs Fᴏᴜɴᴅ</b>\n"
                "◍ Nᴏ ᴄʜᴀɴɴᴇʟs ᴀʀᴇ ᴀᴠᴀɪʟᴀʙʟᴇ. Usᴇ <code>/addch &lt;id&gt;</code> ᴛᴏ ᴀᴅᴅ.</blockquote>",
                parse_mode=ParseMode.HTML
            )
        await send_channel_ids_page(client, message, channels, page=0, status_msg=status_msg)
    except Exception as e:
        await status_msg.delete()
        await message.reply(f"<blockquote>✦ <b>Eʀʀᴏʀ:</b> <code>{_esc(e)}</code></blockquote>", parse_mode=ParseMode.HTML)

async def send_channel_ids_page(client: Bot, message: Message, channels: list[int], page: int, status_msg: Optional[Message] = None, edit: bool = False):
    if status_msg:
        try:
            await status_msg.delete()
        except Exception:
            pass

    PAGE_SIZE_CH = 8
    total_pages = max(1, (len(channels) + PAGE_SIZE_CH - 1) // PAGE_SIZE_CH)
    page = max(0, min(page, total_pages - 1))
    start_idx = page * PAGE_SIZE_CH
    end_idx = start_idx + PAGE_SIZE_CH

    chat_tasks = [get_chat_info_cached(client, cid) for cid in channels[start_idx:end_idx]]
    chat_infos = await asyncio.gather(*chat_tasks, return_exceptions=True)

    text = (
        f"<blockquote>✦ <b>Cᴏɴɴᴇᴄᴛᴇᴅ Cʜᴀɴɴᴇʟs Rᴇɢɪsᴛʀʏ</b>\n"
        f"◍ Tᴏᴛᴀʟ Cʜᴀɴɴᴇʟs: <b>{len(channels)}</b></blockquote>\n\n"
    )

    for i, chat_info in enumerate(chat_infos):
        idx = start_idx + i + 1
        cid = channels[start_idx + i]

        if isinstance(chat_info, Exception) or chat_info is None:
            text += f"<b>{idx}. Cʜᴀɴɴᴇʟ <code>{cid}</code></b> (Eʀʀᴏʀ)\n"
            continue

        text += f"<b>{idx}. {_esc(chat_info.title)}</b>\n   └ <code>{cid}</code>\n"

    nav_row = []
    if page > 0:
        nav_row.append(InlineKeyboardButton("◀ Pʀᴇᴠ", callback_data=f"channelids_{page-1}"))
    nav_row.append(InlineKeyboardButton(f"{page+1}/{total_pages}", callback_data="noop"))
    if page < total_pages - 1:
        nav_row.append(InlineKeyboardButton("Nᴇxᴛ ▶", callback_data=f"channelids_{page+1}"))

    buttons = []
    if nav_row:
        buttons.append(nav_row)
    buttons.append([InlineKeyboardButton("• Cʟᴏsᴇ •", callback_data="close_str", style=ButtonStyle.DANGER)])

    markup = InlineKeyboardMarkup(buttons)
    if edit:
        try:
            await message.edit_text(text, reply_markup=markup, parse_mode=ParseMode.HTML)
        except MessageNotModified:
            pass
    else:
        await message.reply(text, reply_markup=markup, parse_mode=ParseMode.HTML)

@Bot.on_callback_query(filters.regex(r"^channelids_(\d+)$"))
async def paginate_channel_ids(client: Bot, callback_query: CallbackQuery):
    page = int(callback_query.data.split("_")[1])
    channels = await get_channels()
    await send_channel_ids_page(client, callback_query.message, channels, page, edit=True)

@Bot.on_callback_query(filters.regex(r"^noop$"))
async def handle_noop(client: Bot, callback_query: CallbackQuery):
    await callback_query.answer()
