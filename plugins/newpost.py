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
            "✦ <b>𝗨𝗦𝗔𝗚𝗘 𝗜𝗡𝗙𝗢𝗥𝗠𝗔𝗧𝗜𝗢𝗡</b>\n\n"
            "◍ <b>Cᴏᴍᴍᴀɴᴅ</b> : <code>/addch &lt;channel_id&gt;</code>\n\n"
            "<blockquote>◍ <b>Exᴀᴍᴘʟᴇs</b> :\n"
            "›› <code>/addch -1001234567890</code>\n"
            "›› <code>/addch @username</code></blockquote>",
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
            parse_mode=ParseMode.HTML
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

    return await message.reply(text, reply_markup=markup, parse_mode=ParseMode.HTML)

# ==================== 2. REMOVE CHANNEL (/delch, /delchat) ====================

@Bot.on_message((filters.command('delchat') | filters.command('delch')) & is_owner_or_admin)
async def del_channel(client: Bot, message: Message):
    if len(message.command) < 2:
        return await message.reply(
            "✦ <b>𝗨𝗦𝗔𝗚𝗘 𝗜𝗡𝗙𝗢𝗥𝗠𝗔𝗧𝗜𝗢𝗡</b>\n\n"
            "◍ <b>Cᴏᴍᴍᴀɴᴅ</b> : <code>/delch &lt;channel_id&gt;</code>\n\n"
            "<blockquote>◍ <b>Exᴀᴍᴘʟᴇs</b> :\n"
            "›› <code>/delch -1001234567890</code>\n"
            "›› <code>/delch @username</code></blockquote>",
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
                reply_markup=close_btn(),
                parse_mode=ParseMode.HTML
            )
        await send_channel_page(client, message, channels, page=0, status_msg=status_msg)
    except Exception as e:
        await status_msg.delete()
        await message.reply(
            f"<blockquote>✦ <b>Eʀʀᴏʀ:</b> <code>{_esc(e)}</code></blockquote>",
            reply_markup=close_btn(),
            parse_mode=ParseMode.HTML
        )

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
                reply_markup=close_btn(),
                parse_mode=ParseMode.HTML
            )
        await send_request_page(client, message, channels, page=0, status_msg=status_msg)
    except Exception as e:
        await status_msg.delete()
        await message.reply(
            f"<blockquote>✦ <b>Eʀʀᴏʀ:</b> <code>{_esc(e)}</code></blockquote>",
            reply_markup=close_btn(),
            parse_mode=ParseMode.HTML
        )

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
                reply_markup=close_btn(),
                parse_mode=ParseMode.HTML
            )
        await send_links_page(client, message, channels, page=0, status_msg=status_msg)
    except Exception as e:
        await status_msg.delete()
        await message.reply(
            f"<blockquote>✦ <b>Eʀʀᴏʀ:</b> <code>{_esc(e)}</code></blockquote>",
            reply_markup=close_btn(),
            parse_mode=ParseMode.HTML
        )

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
            "✦ <b>𝗨𝗦𝗔𝗚𝗘 𝗜𝗡𝗙𝗢𝗥𝗠𝗔𝗧𝗜𝗢𝗡</b>\n\n"
            "◍ <b>Cᴏᴍᴍᴀɴᴅ</b> : <code>/bulklink &lt;id1&gt; &lt;id2&gt; ...</code>\n\n"
            "<blockquote>◍ <b>Exᴀᴍᴘʟᴇs</b> :\n"
            "›› <code>/bulklink -1001234567890 -1009876543210</code>\n"
            "›› <code>/bulklink -1001234567890</code></blockquote>",
            reply_markup=close_btn(),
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

    await message.reply(reply_text, reply_markup=close_btn(), parse_mode=ParseMode.HTML)

# ==================== 7. GENLINK CUSTOM DESTINATION (/genlink) ====================

@Bot.on_message(filters.command('genlink') & filters.private & is_owner_or_admin)
async def generate_link_command(client: Bot, message: Message):
    if len(message.command) < 2:
        return await message.reply(
            "✦ <b>𝗨𝗦𝗔𝗚𝗘 𝗜𝗡𝗙𝗢𝗥𝗠𝗔𝗧𝗜𝗢𝗡</b>\n\n"
            "◍ <b>Cᴏᴍᴍᴀɴᴅ</b> : <code>/genlink &lt;destination_url&gt;</code>\n\n"
            "<blockquote>◍ <b>Exᴀᴍᴘʟᴇs</b> :\n"
            "›› <code>/genlink https://t.me/ShadowedTomb</code>\n"
            "›› <code>/genlink https://example.com/file</code></blockquote>",
            reply_markup=close_btn(),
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
        await message.reply(reply_text, reply_markup=close_btn(), parse_mode=ParseMode.HTML)
    except Exception as e:
        await message.reply(
            f"<blockquote>✦ <b>Eʀʀᴏʀ sᴛᴏʀɪɴɢ ʟɪɴᴋ:</b> <code>{_esc(e)}</code></blockquote>",
            reply_markup=close_btn(),
            parse_mode=ParseMode.HTML
        )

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
                reply_markup=close_btn(),
                parse_mode=ParseMode.HTML
            )
        await send_channel_ids_page(client, message, channels, page=0, status_msg=status_msg)
    except Exception as e:
        await status_msg.delete()
        await message.reply(
            f"<blockquote>✦ <b>Eʀʀᴏʀ:</b> <code>{_esc(e)}</code></blockquote>",
            reply_markup=close_btn(),
            parse_mode=ParseMode.HTML
        )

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
