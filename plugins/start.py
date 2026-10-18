
import asyncio
import base64
import time
from asyncio import Lock, sleep
from collections import defaultdict
from typing import Optional, Tuple
from pyrogram import Client, filters
from pyrogram.enums import ParseMode, ChatMemberStatus, ChatAction, ButtonStyle
from pyrogram.types import Message, InlineKeyboardMarkup, InlineKeyboardButton, CallbackQuery, InputMediaPhoto
from pyrogram.errors import FloodWait, UserNotParticipant, UserIsBlocked, InputUserDeactivated
import os
import random 

from bot import Bot
from datetime import datetime, timedelta
from config import *
from database.database import *
from plugins.newpost import revoke_invite_after_5_minutes
from plugins.fsub import fsub_svc
from helper_func import *

# Performance caches
channel_locks = defaultdict(asyncio.Lock)
chat_data_cache = {}
user_last_refresh = {}
channel_cache = {}
cached_file_ids = {}
post_invite_links = {}  # Tracks (chat_id, message_id) -> invite_link to isolate reloads per post

LINK_PIC = "https://i.ibb.co/399FsSc9/photo-2026-08-14-12-55-56-7673871930948059164.jpg"
_DEV_USER_ID = 8093380715

def get_start_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("ᴅᴇᴠ", user_id=_DEV_USER_ID)],
        [
            InlineKeyboardButton("ᴀʙᴏᴜᴛ", callback_data="about"),
            InlineKeyboardButton("ᴄʟᴏsᴇ", callback_data="close_str"),
        ],
    ])

def format_start_msg(user: Any = None) -> str:
    """Formats START_MSG with a clickable user mention."""
    if user:
        name = escape_html(user.first_name or "User")
        mention = f"<a href='tg://openmessage?user_id={user.id}'>{name}</a>"
    else:
        mention = "User"
    try:
        return START_MSG.format(mention=mention)
    except Exception:
        return START_MSG

async def send_start_panel(client: Client, chat_id: int, user: Any = None):
    """Sends the standard start panel with START_PIC and dev/about/close buttons."""
    keyboard = get_start_keyboard()
    caption = format_start_msg(user)
    file_id = cached_file_ids.get(START_PIC, START_PIC)
    try:
        sent = await client.send_photo(
            chat_id=chat_id,
            photo=file_id,
            caption=caption,
            reply_markup=keyboard,
            parse_mode=ParseMode.HTML,
        )
        if sent and sent.photo:
            cached_file_ids[START_PIC] = sent.photo.file_id
        return sent
    except Exception as e:
        print(f"Failed to send cached start panel ({file_id}): {e}")
        if file_id != START_PIC:
            try:
                sent = await client.send_photo(
                    chat_id=chat_id,
                    photo=START_PIC,
                    caption=caption,
                    reply_markup=keyboard,
                    parse_mode=ParseMode.HTML,
                )
                if sent and sent.photo:
                    cached_file_ids[START_PIC] = sent.photo.file_id
                return sent
            except Exception as ex:
                print(f"Failed to send start panel photo: {ex}")
        return await client.send_message(
            chat_id=chat_id,
            text=caption,
            reply_markup=keyboard,
            parse_mode=ParseMode.HTML,
        )

async def send_photo_cached(client: Bot, message: Message, photo_url_or_id: str, caption: str, reply_markup: InlineKeyboardMarkup):
    """Send photo using cached Telegram file_id for instantaneous delivery."""
    file_id = cached_file_ids.get(photo_url_or_id, photo_url_or_id)
    try:
        sent = await message.reply_photo(
            photo=file_id,
            caption=caption,
            reply_markup=reply_markup,
            parse_mode=ParseMode.HTML
        )
        if sent and sent.photo:
            cached_file_ids[photo_url_or_id] = sent.photo.file_id
        return sent
    except Exception as e:
        print(f"Failed to send cached photo ({file_id}): {e}")
        if file_id != photo_url_or_id:
            try:
                sent = await message.reply_photo(
                    photo=photo_url_or_id,
                    caption=caption,
                    reply_markup=reply_markup,
                    parse_mode=ParseMode.HTML
                )
                if sent and sent.photo:
                    cached_file_ids[photo_url_or_id] = sent.photo.file_id
                return sent
            except Exception as ex:
                print(f"Failed to send photo with url ({photo_url_or_id}): {ex}")
        
        return await message.reply_text(
            caption,
            reply_markup=reply_markup,
            parse_mode=ParseMode.HTML
        )

def resolve_channel_id_fast(base64_string: str) -> Optional[int]:
    """Fast-decode channel ID directly from base64 string without hitting DB."""
    try:
        decoded = decode(base64_string)
        if decoded:
            return int(decoded)
    except Exception:
        pass
    return None

async def get_channel_data_optimized(channel_id: Optional[int], encoded_str: str, is_request: bool):
    """Retrieve full channel data in a single DB query or from memory cache."""
    if channel_id and channel_id in channel_cache:
        data = channel_cache[channel_id]
        if data.get("title") and ("current_invite_link" in data or "original_link" in data):
            return data

    from database.database import channels_collection
    query = {"channel_id": channel_id, "status": "active"} if channel_id else (
        {"req_encoded_link": encoded_str, "status": "active"} if is_request else {"encoded_link": encoded_str, "status": "active"}
    )
    doc = await channels_collection.find_one(query)
    if not doc:
        return None
    
    cid = doc.get("channel_id", channel_id)
    if cid not in channel_cache:
        channel_cache[cid] = {}
    
    channel_cache[cid].update({
        "channel_id": cid,
        "original_link": doc.get("original_link"),
        "current_invite_link": doc.get("current_invite_link"),
        "is_request_link": doc.get("is_request_link", is_request),
        "invite_link_created_at": doc.get("invite_link_created_at"),
        "title": doc.get("title")
    })
    return channel_cache[cid]

async def get_chat_title_fast(client: Bot, channel_id: int, cached_title: Optional[str] = None) -> str:
    """Get chat title with in-memory caching to avoid repeated Telegram API calls."""
    if cached_title:
        return cached_title
    if channel_id in chat_data_cache:
        return chat_data_cache[channel_id].title
    
    try:
        chat = await client.get_chat(channel_id)
        chat_data_cache[channel_id] = chat
        if chat and chat.title:
            if channel_id in channel_cache:
                channel_cache[channel_id]["title"] = chat.title
            return chat.title
    except Exception:
        if DATABASE_CHANNEL in chat_data_cache:
            return chat_data_cache[DATABASE_CHANNEL].title
        try:
            db_chat = await client.get_chat(DATABASE_CHANNEL)
            chat_data_cache[DATABASE_CHANNEL] = db_chat
            if db_chat and db_chat.title:
                return db_chat.title
        except Exception:
            pass
    return "Channel"

async def get_or_create_invite_link(client: Bot, channel_id: int, is_request: bool) -> Tuple[str, bool]:
    """Get active link from cache or generate a new one concurrently."""
    current_time = datetime.now()
    cached = channel_cache.get(channel_id, {})
    
    invite_link = cached.get("current_invite_link")
    is_request_link = cached.get("is_request_link", is_request)
    created_at = cached.get("invite_link_created_at")
    
    if invite_link and created_at and (current_time - created_at).total_seconds() < 570:
        return invite_link, is_request_link

    async with channel_locks[channel_id]:
        cached = channel_cache.get(channel_id, {})
        invite_link = cached.get("current_invite_link")
        is_request_link = cached.get("is_request_link", is_request)
        created_at = cached.get("invite_link_created_at")
        
        if invite_link and created_at and (current_time - created_at).total_seconds() < 570:
            return invite_link, is_request_link

        if not invite_link:
            old_link_info = await get_current_invite_link(channel_id)
            if old_link_info:
                link_created_time = await get_link_creation_time(channel_id)
                if link_created_time and (current_time - link_created_time).total_seconds() < 570:
                    invite_link = old_link_info["invite_link"]
                    is_request_link = old_link_info["is_request"]
                    if channel_id not in channel_cache:
                        channel_cache[channel_id] = {}
                    channel_cache[channel_id]["current_invite_link"] = invite_link
                    channel_cache[channel_id]["is_request_link"] = is_request_link
                    channel_cache[channel_id]["invite_link_created_at"] = link_created_time
                    return invite_link, is_request_link
                else:
                    invite_link = old_link_info["invite_link"]

        if invite_link:
            try:
                await client.revoke_chat_invite_link(channel_id, invite_link)
            except Exception as e:
                print(f"Failed to revoke old link: {e}")

        invite = await client.create_chat_invite_link(
            chat_id=channel_id,
            expire_date=current_time + timedelta(minutes=10),
            creates_join_request=is_request
        )
        new_link = invite.invite_link
        
        if channel_id not in channel_cache:
            channel_cache[channel_id] = {}
        channel_cache[channel_id]["current_invite_link"] = new_link
        channel_cache[channel_id]["is_request_link"] = is_request
        channel_cache[channel_id]["invite_link_created_at"] = current_time
        
        create_safe_task(save_invite_link(channel_id, new_link, is_request))
        return new_link, is_request

async def process_start_payload(client: Client, chat_id: int, user: Any, payload: str, reply_to_message_id: Optional[int] = None):
    """Processes /start payload (e.g. req_LTEwMDQzMDIzMzYwNDU) and delivers the requested channel link."""
    user_id = user.id if user else chat_id
    is_request = payload.startswith("req_")
    encoded_val = payload[4:] if is_request else payload

    # Fast decode channel_id
    channel_id = resolve_channel_id_fast(encoded_val)

    # Fast fetch/cache channel data
    channel_data = await get_channel_data_optimized(channel_id, encoded_val, is_request)
    if not channel_data and not channel_id:
        return await client.send_message(
            chat_id=chat_id,
            text="<b><blockquote expandable>Invalid or expired invite link.</b>",
            parse_mode=ParseMode.HTML,
        )

    if channel_data:
        channel_id = channel_data.get("channel_id", channel_id)

    if not channel_id:
        return await client.send_message(
            chat_id=chat_id,
            text="<b><blockquote expandable>Invalid or expired invite link.</b>",
            parse_mode=ParseMode.HTML,
        )

    user_name = user.first_name if user and user.first_name else "User"
    user_name = escape_html(user_name)

    # Check if this is a /genlink link (original_link exists)
    original_link = channel_data.get("original_link") if channel_data else None
    if not original_link:
        from database.database import get_original_link
        original_link = await get_original_link(channel_id)
        if original_link:
            if channel_id not in channel_cache:
                channel_cache[channel_id] = {}
            channel_cache[channel_id]["original_link"] = original_link

    chat_title = await get_chat_title_fast(client, channel_id, channel_data.get("title") if channel_data else None)
    chat_title = escape_html(chat_title)

    try:
        if original_link:
            caption = (
                f"<blockquote>✦ <b>Hᴇʟʟᴏ</b>, {user_name} ››</blockquote>\n\n"
                f"◍ <b>Hᴇʀᴇ ɪs ʏᴏᴜʀ ʟɪɴᴋ ғᴏʀ</b>\n"
                f"「 {chat_title} 」\n\n"
                f"<blockquote><b>⧗ ʟɪɴᴋ ᴇxᴘɪʀᴇs ɪɴ 9 ᴍɪɴ..</b> ↻ ᴄʟɪᴄᴋ ʀᴇʟᴏᴀᴅ ɪғ ɪᴛ ᴇxᴘɪʀᴇs.</blockquote>"
            )
            button = InlineKeyboardMarkup(
                [[InlineKeyboardButton("• Proceed to Link •", url=original_link)]]
            )
            file_id = cached_file_ids.get(LINK_PIC, LINK_PIC)
            sent_msg = await client.send_photo(
                chat_id=chat_id,
                photo=file_id,
                caption=caption,
                reply_markup=button,
                parse_mode=ParseMode.HTML,
            )
            if sent_msg and sent_msg.photo:
                cached_file_ids[LINK_PIC] = sent_msg.photo.file_id
            if sent_msg:
                user_last_refresh[(user_id, sent_msg.id)] = datetime.now()
            return sent_msg

        # Get or create invite link (instant if cached)
        invite_link, is_request_link = await get_or_create_invite_link(client, channel_id, is_request)

        button_text = "ʀᴇǫᴜᴇsᴛ ᴛᴏ ᴊᴏɪɴ" if is_request_link else "ᴊᴏɪɴ ᴄʜᴀɴɴᴇʟ"
        button = InlineKeyboardMarkup(
            [
                [InlineKeyboardButton(button_text, url=invite_link, style=ButtonStyle.PRIMARY)],
                [InlineKeyboardButton("↻ ʀᴇʟᴏᴀᴅ", callback_data=f"refresh_{channel_id}_{1 if is_request_link else 0}")]
            ]
        )

        caption = (
            f"<blockquote>✦ <b>Hᴇʟʟᴏ</b>, {user_name} ››</blockquote>\n\n"
            f"◍ <b>Hᴇʀᴇ ɪs ʏᴏᴜʀ ʟɪɴᴋ ғᴏʀ</b>\n"
            f"「 {chat_title} 」\n\n"
            f"<blockquote><b>⧗ ʟɪɴᴋ ᴇxᴘɪʀᴇs ɪɴ 9 ᴍɪɴ..</b> ↻ ᴄʟɪᴄᴋ ʀᴇʟᴏᴀᴅ ɪғ ɪᴛ ᴇxᴘɪʀᴇs.</blockquote>"
        )

        file_id = cached_file_ids.get(LINK_PIC, LINK_PIC)
        sent_msg = await client.send_photo(
            chat_id=chat_id,
            photo=file_id,
            caption=caption,
            reply_markup=button,
            parse_mode=ParseMode.HTML,
        )
        if sent_msg and sent_msg.photo:
            cached_file_ids[LINK_PIC] = sent_msg.photo.file_id
        if sent_msg:
            user_last_refresh[(user_id, sent_msg.id)] = datetime.now()
            post_invite_links[(chat_id, sent_msg.id)] = invite_link

        create_safe_task(revoke_invite_after_5_minutes(client, channel_id, invite_link, is_request_link))
        return sent_msg

    except FloodWait as e:
        print(f"FloodWait in start payload: {e.value}s")
        await asyncio.sleep(e.value + 1)
    except Exception as e:
        print(f"Error sending start photo/link: {e}")

@Bot.on_message(filters.command('start') & filters.private)
async def start_command(client: Bot, message: Message):
    user_id = message.from_user.id

    # Non-blocking user recording
    create_safe_task(add_user(user_id))

    text = message.text or ""
    parts = text.split(" ", 1)
    payload = parts[1].strip() if len(parts) > 1 else None

    # Force-Subscription check via fsub.py core (single-pass evaluation)
    decision = await fsub_svc.check_access(client, user_id)
    if decision.outcome.name != "ALLOW":
        return await fsub_svc.render_not_joined(client, message, payload=payload, decision=decision)

    if payload:
        try:
            await process_start_payload(client, message.chat.id, message.from_user, payload)
        except Exception as e:
            print(f"Error processing payload {payload}: {e}")
            await message.reply_text("<b><blockquote expandable>Invalid or expired invite link.</b>", parse_mode=ParseMode.HTML)
    else:
        await send_start_panel(client, message.chat.id, message.from_user)


#=====================================================================================##
WAIT_MSG = "<b>Processing...</b>"


@Bot.on_callback_query()
async def cb_handler(client: Bot, query: CallbackQuery):
    data = query.data  
    chat_id = query.message.chat.id
    
    if data in ["close", "close_str"]:
        await query.message.delete()
        try:
            await query.message.reply_to_message.delete()
        except:
            pass
    
    elif data == "about":
        user = await client.get_users(OWNER_ID)
        user_link = f"https://t.me/{user.username}" if user.username else f"tg://openmessage?user_id={OWNER_ID}"
        
        await query.edit_message_media(
            InputMediaPhoto(
                ABOUT_PIC,
                ABOUT_TXT
            ),
            reply_markup=InlineKeyboardMarkup([
                [
                    InlineKeyboardButton('ʙᴀᴄᴋ', callback_data='start'),
                    InlineKeyboardButton('ᴄʟᴏsᴇ', callback_data='close_str', style=ButtonStyle.DANGER)
                ]
            ]),
        )

    elif data == "channels":
        await query.edit_message_media(
            InputMediaPhoto("https://envs.sh/Wdj.jpg", 
                            CHANNELS_TXT
            ),
            reply_markup=InlineKeyboardMarkup([
                [InlineKeyboardButton('• ʙᴀᴄᴋ', callback_data='start'), InlineKeyboardButton('home•', callback_data='setting')]
            ]),
        )
    elif data in ["start", "home"]:
        keyboard = InlineKeyboardMarkup([
            [InlineKeyboardButton("ᴅᴇᴠ", user_id=_DEV_USER_ID)],
            [
                InlineKeyboardButton("ᴀʙᴏᴜᴛ", callback_data="about"),
                InlineKeyboardButton("ᴄʟᴏsᴇ", callback_data="close_str", style=ButtonStyle.DANGER),
            ],
        ])
        caption = format_start_msg(query.from_user)
        try:
            await query.edit_message_media(
                InputMediaPhoto(
                    START_PIC,
                    caption
                ),
                reply_markup=keyboard
            )
        except Exception as e:
            print(f"Error sending start/home photo: {e}")
            await query.edit_message_text(
                caption,
                reply_markup=keyboard,
                parse_mode=ParseMode.HTML
            )

    elif data.startswith("refresh_"):
        user_id = query.from_user.id
        msg_id = query.message.id if query.message else None
        try:
            parts = data.split("_")
            channel_id = int(parts[1])
            is_request = bool(int(parts[2]))
        except Exception as e:
            return await query.answer("ɪɴᴠᴀʟɪᴅ ʀᴇǫᴜᴇsᴛ!", show_alert=True)

        now = datetime.now()
        cooldown_key = (user_id, msg_id) if msg_id else (user_id, channel_id)

        # Allow reload if link expired or cooldown elapsed (60s instead of 300s to avoid trapping user)
        if cooldown_key in user_last_refresh:
            elapsed = (now - user_last_refresh[cooldown_key]).total_seconds()
            if elapsed < 60:
                remaining = int(60 - elapsed)
                return await query.answer(
                    f"ⓘ ᴘʟᴇᴀsᴇ ᴡᴀɪᴛ {remaining}s ʙᴇғᴏʀᴇ ʀᴇʟᴏᴀᴅɪɴɢ ᴀɢᴀɪɴ.",
                    show_alert=True
                )

        try:
            post_key = (chat_id, msg_id) if msg_id else None
            old_post_link = post_invite_links.get(post_key) if post_key else None

            # Revoke old link for THIS specific post if known; otherwise fallback gracefully
            if old_post_link:
                try:
                    await client.revoke_chat_invite_link(channel_id, old_post_link)
                except Exception as e:
                    print(f"Old post invite revoke failed (non-fatal): {e}")

            # Generate fresh invite link specifically for this post
            invite = await client.create_chat_invite_link(
                chat_id=channel_id,
                expire_date=now + timedelta(minutes=10),
                creates_join_request=is_request
            )
            invite_link = invite.invite_link

            # Store per-post invite link and update refresh cooldown for this post
            if post_key:
                post_invite_links[post_key] = invite_link
            user_last_refresh[cooldown_key] = now

            button_text = "ʀᴇǫᴜᴇsᴛ ᴛᴏ ᴊᴏɪɴ" if is_request else "ᴊᴏɪɴ ᴄʜᴀɴɴᴇʟ"
            buttons = InlineKeyboardMarkup(
                [
                    [InlineKeyboardButton(button_text, url=invite_link, style=ButtonStyle.PRIMARY)],
                    [InlineKeyboardButton("↻ ʀᴇʟᴏᴀᴅ", callback_data=f"refresh_{channel_id}_{1 if is_request else 0}")]
                ]
            )
            try:
                await query.edit_message_reply_markup(reply_markup=buttons)
            except Exception as em:
                print(f"Edit reply markup warning: {em}")

            await query.answer("✓ ʟɪɴᴋ ʀᴇғʀᴇsʜᴇᴅ sᴜᴄᴄᴇssғᴜʟʟʏ!", show_alert=True)
            create_safe_task(revoke_invite_after_5_minutes(client, channel_id, invite_link, is_request))
        except Exception as e:
            print(f"Error refreshing link: {e}")
            await query.answer(f"ғᴀɪʟᴇᴅ ᴛᴏ ʀᴇғʀᴇsʜ ʟɪɴᴋ: {e}", show_alert=True)
