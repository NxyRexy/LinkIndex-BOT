# © 𝟸𝟶𝟸𝟼 Rᴇxʏ (@NyxRexy)
# Licensed under the REXY V14-Pro Proprietary License.
# Unauthorized use, redistribution, or commercial deployment is prohibited.

from __future__ import annotations

import asyncio
import base64
import html
import logging
import time
import unicodedata
from datetime import datetime, timedelta
from typing import Optional, List, Dict, Tuple, Any

logger = logging.getLogger(__name__)

from pyrogram import Client, filters
from pyrogram.enums import ButtonStyle, ParseMode, ChatType, ChatMemberStatus
from pyrogram.errors import (
    FloodWait,
    RPCError,
    UserNotParticipant,
    ChatAdminRequired,
    ChannelPrivate,
    ChannelInvalid,
    ChatIdInvalid,
    PeerIdInvalid,
    UsernameNotOccupied,
    UsernameInvalid,
    RightForbidden,
    ChatWriteForbidden,
    MessageNotModified
)
from pyrogram.types import (
    InlineKeyboardMarkup,
    InlineKeyboardButton,
    CopyTextButton,
    Message,
    CallbackQuery,
    LinkPreviewOptions
)

NO_PREVIEW = LinkPreviewOptions(is_disabled=True)

from bot import Bot
from config import OWNER_ID, DATABASE_CHANNEL
from database.database import (
    save_channel,
    delete_channel,
    get_channels,
    save_encoded_link,
    save_encoded_link2,
    channels_collection,
    is_admin
)
from helper_func import is_owner_or_admin, encode, decode

PAGE_SIZE = 6

# Cache for chat information with TTL to eliminate redundant Telegram RPC calls
_chat_info_cache: Dict[int, Tuple[Any, float]] = {}
_CACHE_TTL = 300  # 5 minutes

def _esc(val: Any) -> str:
    """Escapes HTML entities safely."""
    return html.escape(str(val)) if val is not None else ""

def _get_chat_url(chat: Any = None, channel_id: Optional[int] = None) -> Optional[str]:
    """Returns a direct Telegram link for a chat or channel."""
    username = getattr(chat, "username", None)
    if username:
        return f"https://t.me/{username}"
    invite_link = getattr(chat, "invite_link", None)
    if invite_link:
        return invite_link
    cid = getattr(chat, "id", channel_id)
    if cid:
        clean_id = str(cid).replace("-100", "").lstrip("-")
        return f"https://t.me/c/{clean_id}/1"
    return None

def format_error_card(
    header: str,
    reason: str,
    name: Optional[str] = None,
    cid: Any = None,
    target: Optional[str] = None,
    url: Optional[str] = None
) -> str:
    """Formats an error card matching the user's standardized design."""
    lines = [f"✦ <b>{header}</b>\n"]
    if name:
        name_display = f"<a href='{url}'>{_esc(name)}</a>" if url else _esc(name)
        lines.append(f"( <b>NAME</b> : {name_display} )")
    if cid is not None:
        lines.append(f"( <b>ID</b> : <code>{_esc(cid)}</code> )")
    elif target is not None:
        lines.append(f"( <b>TARGET</b> : <code>{_esc(target)}</code> )")

    lines.append(f"\n<blockquote>›› {reason}</blockquote>")
    return "\n".join(lines)

def close_btn() -> InlineKeyboardMarkup:
    """Returns a standardized red close button."""
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("Cʟᴏsᴇ", callback_data="close_str", style=ButtonStyle.DANGER)]
    ])

async def revoke_invite_after_delay(client: Bot, channel_id: int, link: str, is_request: bool = False, delay: Optional[int] = None):
    """Revoke invite link asynchronously after dynamic configured delay."""
    if delay is None or delay <= 0:
        try:
            from plugins.autodel import autodel_svc
            delay = await autodel_svc.get_link_expiry()
        except Exception:
            delay = 600
    await asyncio.sleep(delay)
    try:
        await client.revoke_chat_invite_link(channel_id, link)
    except Exception as e:
        logger.debug(f"Failed to revoke invite for channel {channel_id}: {e}")

# Backward-compatible alias
revoke_invite_after_5_minutes = revoke_invite_after_delay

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

# ==================== 1. ADD CHANNEL (/addchnl) ====================

@Bot.on_message(filters.command(['addchnl', 'addch', 'addchat']) & is_owner_or_admin)
async def set_channel(client: Bot, message: Message):
    if len(message.command) < 2:
        return await message.reply(
            "✦ <b>𝗨𝗦𝗔𝗚𝗘 𝗜𝗡𝗙𝗢𝗥𝗠𝗔𝗧𝗜𝗢𝗡</b>\n\n"
            "◍ <b>Cᴏᴍᴍᴀɴᴅ</b> : <code>/addchnl &lt;channel_id&gt;</code>\n\n"
            "<blockquote>◍ <b>Exᴀᴍᴘʟᴇs</b> :\n"
            "›› <code>/addchnl -1001234567890</code>\n"
            "›› <code>/addchnl @username</code></blockquote>",
            reply_markup=close_btn(),
            parse_mode=ParseMode.HTML
        )

    raw_arg = message.command[1].strip()

    # Normalize URLs if user provided a Telegram link
    if "t.me/" in raw_arg:
        clean_part = raw_arg.split("t.me/")[-1].split("/")[0].split("?")[0]
        if clean_part.startswith("+") or clean_part.startswith("joinchat"):
            return await message.reply(
                format_error_card(
                    header="𝗜𝗡𝗩𝗔𝗟𝗜𝗗 𝗜𝗗𝗘𝗡𝗧𝗜𝗙𝗜𝗘𝗥",
                    target=raw_arg,
                    reason="Pʀɪᴠᴀᴛᴇ ɪɴᴠɪᴛᴇ ʟɪɴᴋs ᴄᴀɴɴᴏᴛ ʙᴇ ᴜsᴇᴅ ᴛᴏ ᴀᴅᴅ ᴄʜᴀɴɴᴇʟs. Pʟᴇᴀsᴇ ᴘʀᴏᴠɪᴅᴇ ᴀ ɴᴜᴍᴇʀɪᴄ ID ᴏʀ @ᴜsᴇʀɴᴀᴍᴇ."
                ),
                reply_markup=close_btn(),
                parse_mode=ParseMode.HTML
            )
        raw_arg = clean_part

    try:
        chat_identifier = int(raw_arg)
    except ValueError:
        raw_arg = raw_arg.lstrip("@")
        chat_identifier = f"@{raw_arg}"

    is_numeric = isinstance(chat_identifier, int)

    # Step 1: Resolve Chat
    try:
        chat = await client.get_chat(chat_identifier)
    except ChannelPrivate:
        return await message.reply(
            format_error_card(
                header="𝗖𝗛𝗔𝗡𝗡𝗘𝗟 𝗣𝗥𝗜𝗩𝗔𝗧𝗘",
                cid=chat_identifier if is_numeric else None,
                target=str(chat_identifier) if not is_numeric else None,
                reason="Tʜɪs ᴄʜᴀɴɴᴇʟ ɪs ᴘʀɪᴠᴀᴛᴇ ᴀɴᴅ I ᴅᴏ ɴᴏᴛ ʜᴀᴠᴇ ᴀᴄᴄᴇss ᴛᴏ ɪᴛ. Pʟᴇᴀsᴇ ᴀᴅᴅ ᴍᴇ ᴀs ᴀɴ Aᴅᴍɪɴ ғɪʀsᴛ, ᴛʜᴇɴ ᴜsᴇ ɪᴛs -100... ID."
            ),
            reply_markup=close_btn(),
            parse_mode=ParseMode.HTML
        )
    except ChatAdminRequired:
        return await message.reply(
            format_error_card(
                header="𝗔𝗗𝗠𝗜𝗡 𝗥𝗘𝗤𝗨𝗜𝗥𝗘𝗗",
                cid=chat_identifier if is_numeric else None,
                target=str(chat_identifier) if not is_numeric else None,
                reason="I ᴅᴏ ɴᴏᴛ ʜᴀᴠᴇ ᴘᴇʀᴍɪssɪᴏɴ ᴛᴏ ᴀᴄᴄᴇss ᴛʜɪs ᴄʜᴀɴɴᴇʟ's ɪɴғᴏʀᴍᴀᴛɪᴏɴ. Pʟᴇᴀsᴇ ᴀᴅᴅ ᴍᴇ ᴀs ᴀɴ Aᴅᴍɪɴ ғɪʀsᴛ."
            ),
            reply_markup=close_btn(),
            parse_mode=ParseMode.HTML
        )
    except ChatIdInvalid:
        return await message.reply(
            format_error_card(
                header="𝗜𝗡𝗩𝗔𝗟𝗜𝗗 𝗖𝗛𝗔𝗧 𝗜𝗗",
                cid=chat_identifier if is_numeric else None,
                target=str(chat_identifier) if not is_numeric else None,
                reason="Tʜɪs ᴄʜᴀᴛ ID ɪs ɪɴᴠᴀʟɪᴅ ᴏʀ ɴᴏᴛ ʀᴇᴄᴏɢɴɪᴢᴇᴅ ʙʏ Tᴇʟᴇɢʀᴀᴍ."
            ),
            reply_markup=close_btn(),
            parse_mode=ParseMode.HTML
        )
    except UsernameNotOccupied:
        return await message.reply(
            format_error_card(
                header="𝗖𝗛𝗔𝗡𝗡𝗘𝗟 𝗡𝗢𝗧 𝗙𝗢𝗨𝗡𝗗",
                target=str(chat_identifier),
                reason="Tʜᴇ ᴜsᴇʀɴᴀᴍᴇ ᴅᴏᴇs ɴᴏᴛ ᴇxɪsᴛ ᴏɴ Tᴇʟᴇɢʀᴀᴍ. Pʟᴇᴀsᴇ ᴠᴇʀɪғʏ ᴛʜᴇ sᴘᴇʟʟɪɴɢ ᴀɴᴅ ᴛʀʏ ᴀɢᴀɪɴ."
            ),
            reply_markup=close_btn(),
            parse_mode=ParseMode.HTML
        )
    except UsernameInvalid:
        return await message.reply(
            format_error_card(
                header="𝗜𝗡𝗩𝗔𝗟𝗜𝗗 𝗨𝗦𝗘𝗥𝗡𝗔𝗠𝗘",
                target=str(chat_identifier),
                reason="Tʜᴇ ᴘʀᴏᴠɪᴅᴇᴅ ᴜsᴇʀɴᴀᴍᴇ ғᴏʀᴍᴀᴛ ɪs ɪɴᴠᴀʟɪᴅ. Pʟᴇᴀsᴇ ᴘʀᴏᴠɪᴅᴇ ᴀ ᴠᴀʟɪᴅ @username ᴏʀ -100... ID."
            ),
            reply_markup=close_btn(),
            parse_mode=ParseMode.HTML
        )
    except (ChannelInvalid, PeerIdInvalid):
        return await message.reply(
            format_error_card(
                header="𝗜𝗡𝗩𝗔𝗟𝗜𝗗 𝗖𝗛𝗔𝗡𝗡𝗘𝗟 𝗜𝗗",
                cid=chat_identifier if is_numeric else None,
                target=str(chat_identifier) if not is_numeric else None,
                reason="Tᴇʟᴇɢʀᴀᴍ ᴄᴏᴜʟᴅ ɴᴏᴛ ʀᴇᴄᴏɢɴɪᴢᴇ ᴛʜɪs ᴄʜᴀɴɴᴇʟ ID ᴏʀ ᴜsᴇʀɴᴀᴍᴇ."
            ),
            reply_markup=close_btn(),
            parse_mode=ParseMode.HTML
        )
    except FloodWait as e:
        await asyncio.sleep(e.value)
        return await set_channel(client, message)
    except RPCError as e:
        err_msg = str(e).split(" (caused by")[0]
        if err_msg.startswith("Telegram says: "):
            err_msg = err_msg.replace("Telegram says: ", "")
        return await message.reply(
            format_error_card(
                header="𝗧𝗘𝗟𝗘𝗚𝗥𝗔𝗠 𝗥𝗣𝗖 𝗘𝗥𝗥𝗢𝗥",
                cid=chat_identifier if is_numeric else None,
                target=str(chat_identifier) if not is_numeric else None,
                reason=err_msg
            ),
            reply_markup=close_btn(),
            parse_mode=ParseMode.HTML
        )
    except Exception as e:
        return await message.reply(
            format_error_card(
                header="𝗨𝗡𝗘𝗫𝗣𝗘𝗖𝗧𝗘𝗗 𝗘𝗥𝗥𝗢𝗥",
                cid=chat_identifier if is_numeric else None,
                target=str(chat_identifier) if not is_numeric else None,
                reason=str(e)
            ),
            reply_markup=close_btn(),
            parse_mode=ParseMode.HTML
        )

    channel_id = chat.id

    # Step 2: Validate Chat Type
    if chat.type not in (ChatType.CHANNEL, ChatType.SUPERGROUP, ChatType.GROUP):
        return await message.reply(
            format_error_card(
                header="𝗜𝗡𝗩𝗔𝗟𝗜𝗗 𝗖𝗛𝗔𝗧 𝗧𝗬𝗣𝗘",
                name=chat.title,
                cid=channel_id,
                reason=f"Tʜɪs ᴄʜᴀᴛ ɪs ᴀ {chat.type.name}. Oɴʟʏ Cʜᴀɴɴᴇʟs ᴀɴᴅ Sᴜᴘᴇʀɢʀᴏᴜᴘs ᴄᴀɴ ʙᴇ ᴀᴅᴅᴇᴅ.",
                url=_get_chat_url(chat, channel_id)
            ),
            reply_markup=close_btn(),
            parse_mode=ParseMode.HTML
        )

    # Check if channel already exists before creating
    existing_channel = await channels_collection.find_one({"channel_id": channel_id, "status": "active"})
    if existing_channel:
        return await message.reply(
            format_error_card(
                header="𝗔𝗟𝗥𝗘𝗔𝗗𝗬 𝗘𝗫𝗜𝗦𝗧𝗦",
                name=chat.title,
                cid=channel_id,
                reason="ɪs ᴀʟʀᴇᴀᴅʏ ᴀᴅᴅᴇᴅ ᴛᴏ ᴛʜᴇ ᴅᴀᴛᴀʙᴀsᴇ.",
                url=_get_chat_url(chat, channel_id)
            ),
            reply_markup=close_btn(),
            parse_mode=ParseMode.HTML,
            link_preview_options=NO_PREVIEW
        )

    # Step 3: Check Bot Membership & Admin Status
    try:
        bot_member = await client.get_chat_member(chat.id, "me")
    except UserNotParticipant:
        return await message.reply(
            format_error_card(
                header="𝗡𝗢𝗧 𝗔 𝗠𝗘𝗠𝗕𝗘𝗥",
                name=chat.title,
                cid=channel_id,
                reason="I ᴀᴍ ɴᴏᴛ ᴀ ᴍᴇᴍʙᴇʀ ᴏғ ᴛʜɪs ᴄʜᴀɴɴᴇʟ. Pʟᴇᴀsᴇ ᴀᴅᴅ ᴍᴇ ᴛᴏ ᴛʜᴇ ᴄʜᴀɴɴᴇʟ ᴀs ᴀɴ Aᴅᴍɪɴɪsᴛʀᴀᴛᴏʀ ғɪʀsᴛ.",
                url=_get_chat_url(chat, channel_id)
            ),
            reply_markup=close_btn(),
            parse_mode=ParseMode.HTML
        )
    except ChatAdminRequired:
        return await message.reply(
            format_error_card(
                header="𝗔𝗗𝗠𝗜𝗡 𝗥𝗘𝗤𝗨𝗜𝗥𝗘𝗗",
                name=chat.title,
                cid=channel_id,
                reason="I ᴅᴏ ɴᴏᴛ ʜᴀᴠᴇ ᴀᴅᴍɪɴɪsᴛʀᴀᴛᴏʀ ᴀᴄᴄᴇss ɪɴ ᴛʜɪs ᴄʜᴀɴɴᴇʟ. Pʟᴇᴀsᴇ ᴘʀᴏᴍᴏᴛᴇ ᴍᴇ ᴛᴏ Aᴅᴍɪɴɪsᴛʀᴀᴛᴏʀ ᴡɪᴛʜ ɪɴᴠɪᴛᴇ ʟɪɴᴋ ᴘᴇʀᴍɪssɪᴏɴs.",
                url=_get_chat_url(chat, channel_id)
            ),
            reply_markup=close_btn(),
            parse_mode=ParseMode.HTML
        )
    except FloodWait as e:
        await asyncio.sleep(e.value)
        return await set_channel(client, message)
    except RPCError as e:
        return await message.reply(
            format_error_card(
                header="𝗠𝗘𝗠𝗕𝗘𝗥𝗦𝗛𝗜𝗣 𝗖𝗛𝗘𝗖𝗞 𝗙𝗔𝗜𝗟𝗘𝗗",
                name=chat.title,
                cid=channel_id,
                reason=str(e),
                url=_get_chat_url(chat, channel_id)
            ),
            reply_markup=close_btn(),
            parse_mode=ParseMode.HTML
        )

    # Bot must be an administrator or owner
    if bot_member.status not in (ChatMemberStatus.ADMINISTRATOR, ChatMemberStatus.OWNER):
        return await message.reply(
            format_error_card(
                header="𝗔𝗗𝗠𝗜𝗡 𝗥𝗘𝗤𝗨𝗜𝗥𝗘𝗗",
                name=chat.title,
                cid=channel_id,
                reason=f"I ᴀᴍ ɪɴ ᴛʜɪs ᴄʜᴀɴɴᴇʟ, ʙᴜᴛ I ᴀᴍ ɴᴏᴛ ᴀɴ Aᴅᴍɪɴɪsᴛʀᴀᴛᴏʀ (sᴛᴀᴛᴜs: {bot_member.status.name}). Pʟᴇᴀsᴇ ᴘʀᴏᴍᴏᴛᴇ ᴍᴇ ғɪʀsᴛ.",
                url=_get_chat_url(chat, channel_id)
            ),
            reply_markup=close_btn(),
            parse_mode=ParseMode.HTML
        )

    # Step 4: Check Invite Links Privilege
    if bot_member.status == ChatMemberStatus.ADMINISTRATOR:
        privileges = getattr(bot_member, "privileges", None)
        can_invite = getattr(privileges, "can_invite_users", False) if privileges else False
        if not can_invite:
            return await message.reply(
                format_error_card(
                    header="𝗣𝗘𝗥𝗠𝗜𝗦𝗦𝗜𝗢𝗡 𝗠𝗜𝗦𝗦𝗜𝗡𝗚",
                    name=chat.title,
                    cid=channel_id,
                    reason="I ᴀᴍ ᴀɴ Aᴅᴍɪɴ, ʙᴜᴛ I ʟᴀᴄᴋ ᴛʜᴇ \"Iɴᴠɪᴛᴇ Usᴇʀs ᴠɪᴀ Lɪɴᴋ\" ᴘᴇʀᴍɪssɪᴏɴ. Pʟᴇᴀsᴇ ᴇɴᴀʙʟᴇ ɪᴛ ɪɴ ᴍʏ ᴀᴅᴍɪɴ ʀɪɢʜᴛs.",
                    url=_get_chat_url(chat, channel_id)
                ),
                reply_markup=close_btn(),
                parse_mode=ParseMode.HTML
            )

    # Step 5: Live API Verification (Dry-Run Invite Creation)
    try:
        test_invite = await client.create_chat_invite_link(
            chat_id=chat.id,
            expire_date=datetime.now() + timedelta(minutes=5),
            creates_join_request=False
        )
        try:
            await client.revoke_chat_invite_link(chat.id, test_invite.invite_link)
        except Exception:
            pass
    except (ChatAdminRequired, RightForbidden, ChatWriteForbidden):
        return await message.reply(
            format_error_card(
                header="𝗖𝗔𝗡𝗡𝗢𝗧 𝗖𝗥𝗘𝗔𝗧𝗘 𝗜𝗡𝗩𝗜𝗧𝗘 𝗟𝗜𝗡𝗞𝗦",
                name=chat.title,
                cid=channel_id,
                reason="Tᴇʟᴇɢʀᴀᴍ ʀᴇᴊᴇᴄᴛᴇᴅ ɪɴᴠɪᴛᴇ ʟɪɴᴋ ᴄʀᴇᴀᴛɪᴏɴ. Pʟᴇᴀsᴇ ᴇɴsᴜʀᴇ I ʜᴀᴠᴇ ᴛʜᴇ \"Iɴᴠɪᴛᴇ Usᴇʀs ᴠɪᴀ Lɪɴᴋ\" ᴀᴅᴍɪɴɪsᴛʀᴀᴛᴏʀ ᴘʀɪᴠɪʟᴇɢᴇ.",
                url=_get_chat_url(chat, channel_id)
            ),
            reply_markup=close_btn(),
            parse_mode=ParseMode.HTML
        )
    except FloodWait as e:
        await asyncio.sleep(e.value)
    except RPCError as e:
        return await message.reply(
            format_error_card(
                header="𝗜𝗡𝗩𝗜𝗧𝗘 𝗟𝗜𝗡𝗞 𝗧𝗘𝗦𝗧 𝗙𝗔𝗜𝗟𝗘𝗗",
                name=chat.title,
                cid=channel_id,
                reason=str(e),
                url=_get_chat_url(chat, channel_id)
            ),
            reply_markup=close_btn(),
            parse_mode=ParseMode.HTML
        )

    # Step 6: Persist & Generate Tracking Links
    channel_id = chat.id
    await save_channel(channel_id)
    base64_invite = await save_encoded_link(channel_id)
    normal_link = f"https://t.me/{client.username}?start={base64_invite}"
    base64_request = encode(str(channel_id))
    await save_encoded_link2(channel_id, base64_request)
    request_link = f"https://t.me/{client.username}?start=req_{base64_request}"

    try:
        await channels_collection.update_one(
            {"channel_id": channel_id},
            {"$set": {"title": chat.title, "chat_type": getattr(chat.type, "name", str(chat.type))}},
            upsert=True
        )
    except Exception:
        pass

    _chat_info_cache[channel_id] = (chat, time.time())
    title_link = _get_chat_url(chat, channel_id) or "https://t.me"

    text = (
        "✦ <b>𝗔𝗗𝗗𝗘𝗗 𝗦𝗨𝗖𝗖𝗘𝗦𝗦𝗙𝗨𝗟𝗟𝗬</b>\n\n"
        f"<blockquote>◍ <b>ᴛɪᴛʟᴇ</b> : <a href='{title_link}'>{_esc(chat.title)}</a>\n"
        f"◍ <b>ɪᴅ</b> : <code>{channel_id}</code>\n"
        f"◍ <b>ᴛʏᴘᴇ</b> : {chat.type.name}</blockquote>\n\n"
        "≡ <b>Nᴏʀᴍᴀʟ Lɪɴᴋ :</b>\n"
        f"<blockquote>{normal_link}</blockquote>\n\n"
        "≡ <b>Rᴇǫᴜᴇsᴛ Lɪɴᴋ :</b>\n"
        f"<blockquote>{request_link}</blockquote>"
    )

    markup = InlineKeyboardMarkup([
        [
            InlineKeyboardButton("Nᴏʀᴍᴀʟ Lɪɴᴋ", copy_text=CopyTextButton(text=normal_link))
        ],
        [
            InlineKeyboardButton("Rᴇǫᴜᴇsᴛ Lɪɴᴋ", copy_text=CopyTextButton(text=request_link))
        ],
        [
            InlineKeyboardButton("Cʟᴏsᴇ", callback_data="close_str", style=ButtonStyle.DANGER)
        ]
    ])

    return await message.reply(text, reply_markup=markup, parse_mode=ParseMode.HTML, link_preview_options=NO_PREVIEW)

# ==================== 2. REMOVE CHANNEL (/remchnl) ====================

@Bot.on_message(filters.command(['remchnl', 'remch', 'delchnl', 'delch', 'delchat']) & is_owner_or_admin)
async def del_channel(client: Bot, message: Message):
    if len(message.command) < 2:
        return await message.reply(
            "✦ <b>𝗨𝗦𝗔𝗚𝗘 𝗜𝗡𝗙𝗢𝗥𝗠𝗔𝗧𝗜𝗢𝗡</b>\n\n"
            "◍ <b>Cᴏᴍᴍᴀɴᴅ</b> : <code>/remchnl &lt;channel_id&gt;</code>\n\n"
            "<blockquote>◍ <b>Exᴀᴍᴘʟᴇs</b> :\n"
            "›› <code>/remchnl -1001234567890</code>\n"
            "›› <code>/remchnl @username</code></blockquote>",
            reply_markup=close_btn(),
            parse_mode=ParseMode.HTML
        )

    raw_arg = message.command[1].strip()
    if "t.me/" in raw_arg:
        raw_arg = raw_arg.split("t.me/")[-1].split("/")[0].split("?")[0]

    try:
        channel_id = int(raw_arg)
    except ValueError:
        try:
            raw_arg = raw_arg.lstrip("@")
            chat_identifier = f"@{raw_arg}"
            chat = await client.get_chat(chat_identifier)
            channel_id = chat.id
        except Exception:
            return await message.reply(
                format_error_card(
                    header="𝗜𝗡𝗩𝗔𝗟𝗜𝗗 𝗖𝗛𝗔𝗧 𝗜𝗗",
                    target=raw_arg,
                    reason="Pʟᴇᴀsᴇ ᴘʀᴏᴠɪᴅᴇ ᴀ ᴠᴀʟɪᴅ ɪɴᴛᴇɢᴇʀ ɪᴅ ᴏʀ @username."
                ),
                reply_markup=close_btn(),
                parse_mode=ParseMode.HTML
            )

    deleted = await delete_channel(channel_id)
    _chat_info_cache.pop(channel_id, None)

    if deleted:
        return await message.reply(
            format_error_card(
                header="𝗖𝗛𝗔𝗡𝗡𝗘𝗟 𝗥𝗘𝗠𝗢𝗩𝗘𝗗",
                cid=channel_id,
                reason="ʜᴀs ʙᴇᴇɴ ʀᴇᴍᴏᴠᴇᴅ sᴜᴄᴄᴇssғᴜʟʟʏ ғʀᴏᴍ ᴛʜᴇ ᴅᴀᴛᴀʙᴀsᴇ."
            ),
            reply_markup=close_btn(),
            parse_mode=ParseMode.HTML
        )
    else:
        return await message.reply(
            format_error_card(
                header="𝗖𝗛𝗔𝗡𝗡𝗘𝗟 𝗡𝗢𝗧 𝗙𝗢𝗨𝗡𝗗",
                cid=channel_id,
                reason=f"Cʜᴀᴛ <code>{channel_id}</code> ᴡᴀs ɴᴏᴛ ғᴏᴜɴᴅ ɪɴ ᴛʜᴇ ᴅᴀᴛᴀʙᴀsᴇ."
            ),
            reply_markup=close_btn(),
            parse_mode=ParseMode.HTML
        )

# ==================== 3. STORED CHANNELS DIRECTORY (/storedlinks) ====================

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

def build_alphabet_keyboard() -> InlineKeyboardMarkup:
    """Builds the 6-per-row A-Z + # alphabet directory grid."""
    letters = [chr(c) for c in range(ord('A'), ord('Z') + 1)] + ['#']
    keyboard = []
    row = []
    for l in letters:
        row.append(InlineKeyboardButton(l, callback_data=f"stored_letter:{l}:0"))
        if len(row) == 6:
            keyboard.append(row)
            row = []
    if row:
        keyboard.append(row)
    keyboard.append([InlineKeyboardButton("Cʟᴏsᴇ", callback_data="close_str", style=ButtonStyle.DANGER)])
    return InlineKeyboardMarkup(keyboard)

async def get_all_stored_channels(client: Bot) -> list[dict]:
    """Returns all active channels with up-to-date titles, caching titles to DB."""
    docs = await channels_collection.find({"status": "active"}).to_list(None)
    result = []
    need_save = []
    for doc in docs:
        cid = doc.get("channel_id")
        if not cid:
            continue
        title = doc.get("title")
        if not title:
            chat = await get_chat_info_cached(client, cid)
            if chat and hasattr(chat, "title"):
                title = chat.title
                need_save.append((cid, title, getattr(chat, "type", None)))
            else:
                title = f"Channel {cid}"
        doc["title"] = title
        result.append(doc)

    if need_save:
        async def _save():
            for c_id, t, ctype in need_save:
                up = {"title": t}
                if ctype:
                    up["chat_type"] = getattr(ctype, "name", str(ctype))
                await channels_collection.update_one({"channel_id": c_id}, {"$set": up})
        asyncio.create_task(_save())

    return result

STORED_LINKS_PIC = "https://iili.io/nwKm44I.jpg"

async def edit_panel_message(message: Message, text: str, reply_markup: InlineKeyboardMarkup):
    """Edits caption if message has photo, else edits text, suppressing MessageNotModified."""
    try:
        if message.photo:
            await message.edit_caption(
                caption=text,
                reply_markup=reply_markup,
                parse_mode=ParseMode.HTML
            )
        else:
            await message.edit_text(
                text=text,
                reply_markup=reply_markup,
                parse_mode=ParseMode.HTML,
                link_preview_options=NO_PREVIEW
            )
    except MessageNotModified:
        pass
    except Exception as e:
        logger.error(f"[storedlinks] edit_panel_message failed: {e}")

@Bot.on_message(filters.command('storedlinks') & is_owner_or_admin)
async def stored_links_command(client: Bot, message: Message):
    total_channels = await channels_collection.count_documents({"status": "active"})
    caption = (
        "✦ <b>𝗦𝗧𝗢𝗥𝗘𝗗 𝗖𝗛𝗔𝗡𝗡𝗘𝗟𝗦 𝗗𝗜𝗥𝗘𝗖𝗧𝗢𝗥𝗬</b>\n\n"
        f"<blockquote>◍ <b>ᴛᴏᴛᴀʟ ᴄʜᴀɴɴᴇʟs</b> : {total_channels}</blockquote>\n"
        "<blockquote>≡ Sᴇʟᴇᴄᴛ ᴀ ʟᴇᴛᴛᴇʀ ʙᴇʟᴏᴡ ᴛᴏ ʙʀᴏᴡsᴇ sᴛᴏʀᴇᴅ ᴄʜᴀɴɴᴇʟs.</blockquote>"
    )
    keyboard = build_alphabet_keyboard()
    try:
        await message.reply_photo(
            photo=STORED_LINKS_PIC,
            caption=caption,
            reply_markup=keyboard,
            parse_mode=ParseMode.HTML
        )
    except Exception as e:
        logger.warning(f"[storedlinks] reply_photo failed ({e}), falling back to text")
        await message.reply(
            caption,
            reply_markup=keyboard,
            parse_mode=ParseMode.HTML,
            link_preview_options=NO_PREVIEW
        )

@Bot.on_callback_query(filters.regex(r"^stored_alpha$"))
async def back_to_alphabet(client: Bot, callback_query: CallbackQuery):
    total_channels = await channels_collection.count_documents({"status": "active"})
    caption = (
        "✦ <b>𝗦𝗧𝗢𝗥𝗘𝗗 𝗖𝗛𝗔𝗡𝗡𝗘𝗟𝗦 𝗗𝗜𝗥𝗘𝗖𝗧𝗢𝗥𝗬</b>\n\n"
        f"<blockquote>◍ <b>ᴛᴏᴛᴀʟ ᴄʜᴀɴɴᴇʟs</b> : {total_channels}</blockquote>\n"
        "<blockquote>≡ Sᴇʟᴇᴄᴛ ᴀ ʟᴇᴛᴛᴇʀ ʙᴇʟᴏᴡ ᴛᴏ ʙʀᴏᴡsᴇ sᴛᴏʀᴇᴅ ᴄʜᴀɴɴᴇʟs.</blockquote>"
    )
    await edit_panel_message(callback_query.message, caption, build_alphabet_keyboard())
    await callback_query.answer()

@Bot.on_callback_query(filters.regex(r"^stored_letter:([^:]+):(\d+)$"))
async def show_letter_channels(client: Bot, callback_query: CallbackQuery):
    letter = callback_query.matches[0].group(1)
    page = int(callback_query.matches[0].group(2))

    all_channels = await get_all_stored_channels(client)
    matching = [c for c in all_channels if get_letter_key(c.get("title", "")) == letter]
    matching.sort(key=lambda x: unicodedata.normalize('NFKD', str(x.get("title", ""))).lower())

    total_all = len(all_channels)
    total_cat = len(matching)

    if not matching:
        text = (
            f"✦ <b>𝗦𝗧𝗢𝗥𝗘𝗗 𝗖𝗛𝗔𝗡𝗡𝗘𝗟𝗦 — [{letter}]</b>\n\n"
            f"<blockquote>◍ <b>ᴛᴏᴛᴀʟ ᴄʜᴀɴɴᴇʟs</b> : {total_all}\n"
            f"◍ <b>ᴛᴏᴛᴀʟ ɪɴ</b> [{letter}] : 0</blockquote>\n"
            f"<blockquote>≡ Nᴏ ᴄʜᴀɴɴᴇʟs ғᴏᴜɴᴅ sᴛᴀʀᴛɪɴɢ ᴡɪᴛʜ <b>{letter}</b>.</blockquote>"
        )
        markup = InlineKeyboardMarkup([
            [InlineKeyboardButton("Bᴀᴄᴋ", callback_data="stored_alpha", style=ButtonStyle.PRIMARY)]
        ])
        await edit_panel_message(callback_query.message, text, markup)
        return await callback_query.answer()

    total_pages = max(1, (len(matching) + PAGE_SIZE - 1) // PAGE_SIZE)
    page = max(0, min(page, total_pages - 1))
    start_idx = page * PAGE_SIZE
    end_idx = start_idx + PAGE_SIZE
    page_items = matching[start_idx:end_idx]

    buttons = []
    for item in page_items:
        cid = item["channel_id"]
        title = item.get("title", f"Channel {cid}")
        buttons.append([
            InlineKeyboardButton(str(title), callback_data=f"stored_ch:{cid}:{letter}:{page}")
        ])

    if total_pages > 1:
        prev_page = page - 1 if page > 0 else total_pages - 1
        next_page = page + 1 if page < total_pages - 1 else 0
        buttons.append([
            InlineKeyboardButton("‹‹", callback_data=f"stored_letter:{letter}:{prev_page}", style=ButtonStyle.PRIMARY),
            InlineKeyboardButton(f"{page+1}/{total_pages}", callback_data="noop"),
            InlineKeyboardButton("››", callback_data=f"stored_letter:{letter}:{next_page}", style=ButtonStyle.PRIMARY)
        ])

    buttons.append([
        InlineKeyboardButton("Bᴀᴄᴋ", callback_data="stored_alpha", style=ButtonStyle.PRIMARY)
    ])

    text = (
        f"✦ <b>𝗦𝗧𝗢𝗥𝗘𝗗 𝗖𝗛𝗔𝗡𝗡𝗘𝗟𝗦 — [{letter}]</b>\n\n"
        f"<blockquote>◍ <b>ᴛᴏᴛᴀʟ ᴄʜᴀɴɴᴇʟs</b> : {total_all}\n"
        f"◍ <b>ᴛᴏᴛᴀʟ ɪɴ</b> [{letter}] : {total_cat}</blockquote>\n"
        "<blockquote>≡ Sᴇʟᴇᴄᴛ ᴀ ᴄʜᴀɴɴᴇʟ ʙᴇʟᴏᴡ ᴛᴏ ᴠɪᴇᴡ ɪᴛs ɪɴғᴏʀᴍᴀᴛɪᴏɴ ᴀɴᴅ ʟɪɴᴋs.</blockquote>"
    )

    await edit_panel_message(callback_query.message, text, InlineKeyboardMarkup(buttons))
    await callback_query.answer()

@Bot.on_callback_query(filters.regex(r"^stored_ch:(-?\d+):([^:]+):(\d+)$"))
async def show_channel_details(client: Bot, callback_query: CallbackQuery):
    cid = int(callback_query.matches[0].group(1))
    letter = callback_query.matches[0].group(2)
    page = int(callback_query.matches[0].group(3))

    channel_doc = await channels_collection.find_one({"channel_id": cid, "status": "active"})
    chat = await get_chat_info_cached(client, cid)

    title = chat.title if chat and hasattr(chat, "title") else (channel_doc.get("title") if channel_doc else f"Channel {cid}")
    chat_type_str = chat.type.name if chat and hasattr(chat, "type") else (channel_doc.get("chat_type", "CHANNEL") if channel_doc else "CHANNEL")
    title_link = _get_chat_url(chat, cid) or "https://t.me"

    base64_invite = channel_doc.get("encoded_link") if channel_doc else None
    if not base64_invite:
        base64_invite = await save_encoded_link(cid)
    normal_link = f"https://t.me/{client.username}?start={base64_invite}"

    base64_request = channel_doc.get("req_encoded_link") if channel_doc else None
    if not base64_request:
        base64_request = encode(str(cid))
        await save_encoded_link2(cid, base64_request)
    request_link = f"https://t.me/{client.username}?start=req_{base64_request}"

    text = (
        "✦ <b>𝗖𝗛𝗔𝗡𝗡𝗘𝗟 𝗗𝗘𝗧𝗔𝗜𝗟𝗦</b>\n\n"
        f"<blockquote>◍ <b>ᴛɪᴛʟᴇ</b> : <a href='{title_link}'>{_esc(title)}</a>\n"
        f"◍ <b>ɪᴅ</b> : <code>{cid}</code>\n"
        f"◍ <b>ᴛʏᴘᴇ</b> : {chat_type_str}</blockquote>\n\n"
        "≡ <b>Nᴏʀᴍᴀʟ Lɪɴᴋ :</b>\n"
        f"<blockquote>{normal_link}</blockquote>\n\n"
        "≡ <b>Rᴇǫᴜᴇsᴛ Lɪɴᴋ :</b>\n"
        f"<blockquote>{request_link}</blockquote>"
    )

    markup = InlineKeyboardMarkup([
        [
            InlineKeyboardButton("Nᴏʀᴍᴀʟ Lɪɴᴋ", copy_text=CopyTextButton(text=normal_link))
        ],
        [
            InlineKeyboardButton("Rᴇǫᴜᴇsᴛ Lɪɴᴋ", copy_text=CopyTextButton(text=request_link))
        ],
        [
            InlineKeyboardButton("Bᴀᴄᴋ", callback_data=f"stored_letter:{letter}:{page}", style=ButtonStyle.PRIMARY),
            InlineKeyboardButton("Dᴇʟᴇᴛᴇ", callback_data=f"stored_del_ask:{cid}:{letter}:{page}", style=ButtonStyle.DANGER)
        ]
    ])

    await edit_panel_message(callback_query.message, text, markup)
    await callback_query.answer()


@Bot.on_callback_query(filters.regex(r"^stored_del_ask:(-?\d+):([^:]+):(\d+)$"))
async def ask_delete_channel_callback(client: Bot, callback_query: CallbackQuery):
    user_id = callback_query.from_user.id if callback_query.from_user else 0
    if user_id != OWNER_ID and not await is_admin(user_id):
        return await callback_query.answer("Oɴʟʏ ʙᴏᴛ ᴏᴡɴᴇʀ ᴀɴᴅ ᴀᴅᴍɪɴs ᴄᴀɴ ᴜsᴇ ᴛʜɪs!", show_alert=True)

    cid = int(callback_query.matches[0].group(1))
    letter = callback_query.matches[0].group(2)
    page = int(callback_query.matches[0].group(3))

    channel_doc = await channels_collection.find_one({"channel_id": cid})
    title = channel_doc.get("title") if channel_doc else f"Channel {cid}"

    confirm_text = (
        "✦ <b>𝗖𝗢𝗡𝗙𝗜𝗥𝗠 𝗗𝗘𝗟𝗘𝗧𝗜𝗢𝗡</b>\n\n"
        f"<blockquote>◍ <b>ᴛɪᴛʟᴇ</b> : {_esc(title)}\n"
        f"◍ <b>ɪᴅ</b> : <code>{cid}</code></blockquote>\n\n"
        "<blockquote>ⓘ <b>Aʀᴇ ʏᴏᴜ sᴜʀᴇ ʏᴏᴜ ᴡᴀɴᴛ ᴛᴏ ʀᴇᴍᴏᴠᴇ ᴛʜɪs ᴄʜᴀɴɴᴇʟ ғʀᴏᴍ ᴛʜᴇ ᴅᴀᴛᴀʙᴀsᴇ?</b></blockquote>"
    )
    confirm_markup = InlineKeyboardMarkup([
        [
            InlineKeyboardButton("Yᴇs, Dᴇʟᴇᴛᴇ", callback_data=f"stored_del_cf:{cid}:{letter}:{page}", style=ButtonStyle.DANGER),
            InlineKeyboardButton("Nᴏ, Cᴀɴᴄᴇʟ", callback_data=f"stored_ch:{cid}:{letter}:{page}", style=ButtonStyle.PRIMARY)
        ]
    ])
    await edit_panel_message(callback_query.message, confirm_text, confirm_markup)
    await callback_query.answer()


@Bot.on_callback_query(filters.regex(r"^stored_del_cf:(-?\d+):([^:]+):(\d+)$"))
async def confirm_delete_channel_callback(client: Bot, callback_query: CallbackQuery):
    user_id = callback_query.from_user.id if callback_query.from_user else 0
    if user_id != OWNER_ID and not await is_admin(user_id):
        return await callback_query.answer("Oɴʟʏ ʙᴏᴛ ᴏᴡɴᴇʀ ᴀɴᴅ ᴀᴅᴍɪɴs ᴄᴀɴ ᴜsᴇ ᴛʜɪs!", show_alert=True)

    cid = int(callback_query.matches[0].group(1))
    letter = callback_query.matches[0].group(2)
    page = int(callback_query.matches[0].group(3))

    deleted = await delete_channel(cid)
    _chat_info_cache.pop(cid, None)

    if deleted:
        await callback_query.answer("Cʜᴀɴɴᴇʟ ʀᴇᴍᴏᴠᴇᴅ sᴜᴄᴄᴇssғᴜʟʟʏ!", show_alert=True)
    else:
        await callback_query.answer("Cʜᴀɴɴᴇʟ ᴡᴀs ɴᴏᴛ ғᴏᴜɴᴅ ᴏʀ ᴀʟʀᴇᴀᴅʏ ʀᴇᴍᴏᴠᴇᴅ.", show_alert=True)

    # Refresh channel list for current letter
    all_channels = await get_all_stored_channels(client)
    matching = [c for c in all_channels if get_letter_key(c.get("title", "")) == letter]
    matching.sort(key=lambda x: unicodedata.normalize('NFKD', str(x.get("title", ""))).lower())

    total_all = len(all_channels)
    total_cat = len(matching)

    if not matching:
        text = (
            f"✦ <b>𝗦𝗧𝗢𝗥𝗘𝗗 𝗖𝗛𝗔𝗡𝗡𝗘𝗟𝗦 — [{letter}]</b>\n\n"
            f"<blockquote>◍ <b>ᴛᴏᴛᴀʟ ᴄʜᴀɴɴᴇʟs</b> : {total_all}\n"
            f"◍ <b>ᴛᴏᴛᴀʟ ɪɴ</b> [{letter}] : 0</blockquote>\n"
            f"<blockquote>≡ Nᴏ ᴄʜᴀɴɴᴇʟs ғᴏᴜɴᴅ sᴛᴀʀᴛɪɴɢ ᴡɪᴛʜ <b>{letter}</b>.</blockquote>"
        )
        markup = InlineKeyboardMarkup([
            [InlineKeyboardButton("Bᴀᴄᴋ", callback_data="stored_alpha", style=ButtonStyle.PRIMARY)]
        ])
        await edit_panel_message(callback_query.message, text, markup)
        return

    total_pages = max(1, (len(matching) + PAGE_SIZE - 1) // PAGE_SIZE)
    page = max(0, min(page, total_pages - 1))
    start_idx = page * PAGE_SIZE
    end_idx = start_idx + PAGE_SIZE
    page_items = matching[start_idx:end_idx]

    buttons = []
    for item in page_items:
        ch_id = item["channel_id"]
        ch_title = item.get("title", f"Channel {ch_id}")
        buttons.append([
            InlineKeyboardButton(str(ch_title), callback_data=f"stored_ch:{ch_id}:{letter}:{page}")
        ])

    if total_pages > 1:
        prev_page = page - 1 if page > 0 else total_pages - 1
        next_page = page + 1 if page < total_pages - 1 else 0
        buttons.append([
            InlineKeyboardButton("‹‹", callback_data=f"stored_letter:{letter}:{prev_page}", style=ButtonStyle.PRIMARY),
            InlineKeyboardButton(f"{page+1}/{total_pages}", callback_data="noop"),
            InlineKeyboardButton("››", callback_data=f"stored_letter:{letter}:{next_page}", style=ButtonStyle.PRIMARY)
        ])

    buttons.append([
        InlineKeyboardButton("Bᴀᴄᴋ", callback_data="stored_alpha", style=ButtonStyle.PRIMARY)
    ])

    text = (
        f"✦ <b>𝗦𝗧𝗢𝗥𝗘𝗗 𝗖𝗛𝗔𝗡𝗡𝗘𝗟𝗦 — [{letter}]</b>\n\n"
        f"<blockquote>◍ <b>ᴛᴏᴛᴀʟ ᴄʜᴀɴɴᴇʟs</b> : {total_all}\n"
        f"◍ <b>ᴛᴏᴛᴀʟ ɪɴ</b> [{letter}] : {total_cat}</blockquote>\n"
        "<blockquote>≡ Sᴇʟᴇᴄᴛ ᴀ ᴄʜᴀɴɴᴇʟ ʙᴇʟᴏᴡ ᴛᴏ ᴠɪᴇᴡ ɪᴛs ɪɴғᴏʀᴍᴀᴛɪᴏɴ ᴀɴᴅ ʟɪɴᴋs.</blockquote>"
    )

    await edit_panel_message(callback_query.message, text, InlineKeyboardMarkup(buttons))


@Bot.on_callback_query(filters.regex(r"^noop$"))
async def handle_noop(client: Bot, callback_query: CallbackQuery):
    await callback_query.answer()
