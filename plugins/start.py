
import asyncio
import base64
import time
from asyncio import Lock, sleep
from collections import defaultdict
from typing import Optional, Tuple
from pyrogram import Client, filters
from pyrogram.enums import ParseMode, ChatMemberStatus, ChatAction
from pyrogram.types import Message, InlineKeyboardMarkup, InlineKeyboardButton, CallbackQuery, InputMediaPhoto
from pyrogram.errors import FloodWait, UserNotParticipant, UserIsBlocked, InputUserDeactivated
import os
import random 

from bot import Bot
from datetime import datetime, timedelta
from config import *
from database.database import *
from plugins.newpost import revoke_invite_after_5_minutes
from helper_func import *

# Performance caches
channel_locks = defaultdict(asyncio.Lock)
chat_data_cache = {}
user_last_refresh = {}
channel_cache = {}
cached_file_ids = {}

LINK_PIC = "https://i.ibb.co/399FsSc9/photo-2026-08-14-12-55-56-7673871930948059164.jpg"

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
    
    if invite_link and created_at and (current_time - created_at).total_seconds() < 240:
        return invite_link, is_request_link

    async with channel_locks[channel_id]:
        cached = channel_cache.get(channel_id, {})
        invite_link = cached.get("current_invite_link")
        is_request_link = cached.get("is_request_link", is_request)
        created_at = cached.get("invite_link_created_at")
        
        if invite_link and created_at and (current_time - created_at).total_seconds() < 240:
            return invite_link, is_request_link

        if not invite_link:
            old_link_info = await get_current_invite_link(channel_id)
            if old_link_info:
                link_created_time = await get_link_creation_time(channel_id)
                if link_created_time and (current_time - link_created_time).total_seconds() < 240:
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
        
        asyncio.create_task(save_invite_link(channel_id, new_link, is_request))
        return new_link, is_request

@Bot.on_message(filters.command('start') & filters.private)
async def start_command(client: Bot, message: Message):
    user_id = message.from_user.id

    # Non-blocking user recording
    asyncio.create_task(add_user(user_id))

    text = message.text
    if len(text) > 7:
        try:
            base64_string = text.split(" ", 1)[1]
            is_request = base64_string.startswith("req_")
            encoded_val = base64_string[4:] if is_request else base64_string
            
            # Fast decode channel_id
            channel_id = resolve_channel_id_fast(encoded_val)
            
            # Fast fetch/cache channel data
            channel_data = await get_channel_data_optimized(channel_id, encoded_val, is_request)
            if not channel_data and not channel_id:
                return await message.reply_text(
                    "<b><blockquote expandable>Invalid or expired invite link.</b>",
                    parse_mode=ParseMode.HTML
                )
            
            if channel_data:
                channel_id = channel_data.get("channel_id", channel_id)

            if not channel_id:
                return await message.reply_text(
                    "<b><blockquote expandable>Invalid or expired invite link.</b>",
                    parse_mode=ParseMode.HTML
                )

            user_name = message.from_user.first_name if message.from_user and message.from_user.first_name else "User"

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
                sent_msg = await send_photo_cached(client, message, LINK_PIC, caption, button)
                if sent_msg:
                    user_last_refresh[(user_id, sent_msg.id)] = datetime.now()
                return

            # Get or create invite link (instant if cached)
            invite_link, is_request_link = await get_or_create_invite_link(client, channel_id, is_request)

            button_text = "• ʀᴇǫᴜᴇsᴛ ᴛᴏ ᴊᴏɪɴ •" if is_request_link else "• ᴊᴏɪɴ ᴄʜᴀɴɴᴇʟ •"
            button = InlineKeyboardMarkup(
                [
                    [InlineKeyboardButton(button_text, url=invite_link)],
                    [InlineKeyboardButton("↻ ʀᴇʟᴏᴀᴅ", callback_data=f"refresh_{channel_id}_{1 if is_request_link else 0}")]
                ]
            )

            caption = (
                f"<blockquote>✦ <b>Hᴇʟʟᴏ</b>, {user_name} ››</blockquote>\n\n"
                f"◍ <b>Hᴇʀᴇ ɪs ʏᴏᴜʀ ʟɪɴᴋ ғᴏʀ</b>\n"
                f"「 {chat_title} 」\n\n"
                f"<blockquote><b>⧗ ʟɪɴᴋ ᴇxᴘɪʀᴇs ɪɴ 9 ᴍɪɴ..</b> ↻ ᴄʟɪᴄᴋ ʀᴇʟᴏᴀᴅ ɪғ ɪᴛ ᴇxᴘɪʀᴇs.</blockquote>"
            )

            sent_msg = await send_photo_cached(client, message, LINK_PIC, caption, button)
            if sent_msg:
                user_last_refresh[(user_id, sent_msg.id)] = datetime.now()

            asyncio.create_task(revoke_invite_after_5_minutes(client, channel_id, invite_link, is_request_link))

        except Exception as e:
            await message.reply_text(
                "<b><blockquote expandable>Invalid or expired invite link.</b>",
                parse_mode=ParseMode.HTML
            )
            print(f"Decoding error: {e}")
    else:
        inline_buttons = InlineKeyboardMarkup(
            [
                [InlineKeyboardButton("• ᴀʙᴏᴜᴛ", callback_data="about"),
                 InlineKeyboardButton("• ᴄʜᴀɴɴᴇʟs", callback_data="channels")],
                [InlineKeyboardButton("• Close •", callback_data="close")]
            ]
        )
        
        await send_photo_cached(client, message, START_PIC, START_MSG, inline_buttons)


#=====================================================================================##
# Don't Remove Credit @CodeFlix_Bots, @rohit_1888
# Ask Doubt on telegram @CodeflixSupport

async def get_link_creation_time(channel_id):
    """Get the creation time of the current invite link for a channel."""
    try:
        from database.database import channels_collection
        channel = await channels_collection.find_one({"channel_id": channel_id, "status": "active"})
        if channel and "invite_link_created_at" in channel:
            return channel["invite_link_created_at"]
        return None
    except Exception as e:
        print(f"Error fetching link creation time for channel {channel_id}: {e}")
        return None

async def not_joined(client: Client, message: Message):
    user_id = message.from_user.id
    buttons = []
    count = 0

    try:
        all_channels = await db.show_channels()  # Should return list of (chat_id, mode) tuples
        for total, chat_id in enumerate(all_channels, start=1):
            mode = await db.get_channel_mode(chat_id)  # fetch mode 

            await message.reply_chat_action(ChatAction.TYPING)

            if not await is_sub(client, user_id, chat_id):
                try:
                    if chat_id in chat_data_cache:
                        data = chat_data_cache[chat_id]
                    else:
                        data = await client.get_chat(chat_id)
                        chat_data_cache[chat_id] = data

                    name = data.title

                    if mode == "on" and not data.username:
                        invite = await client.create_chat_invite_link(
                            chat_id=chat_id,
                            creates_join_request=True,
                            expire_date=datetime.utcnow() + timedelta(seconds=FSUB_LINK_EXPIRY) if FSUB_LINK_EXPIRY else None
                            )
                        link = invite.invite_link
                    else:
                        if data.username:
                            link = f"https://t.me/{data.username}"
                        else:
                            invite = await client.create_chat_invite_link(
                                chat_id=chat_id,
                                expire_date=datetime.utcnow() + timedelta(seconds=FSUB_LINK_EXPIRY) if FSUB_LINK_EXPIRY else None)
                            link = invite.invite_link

                    buttons.append([InlineKeyboardButton(text=name, url=link)])
                    count += 1
                except Exception as e:
                    print(f"Error with chat {chat_id}: {e}")
                    return

        # Retry Button
        try:
            buttons.append([
                InlineKeyboardButton(
                    text='♻️ Tʀʏ Aɢᴀɪɴ',
                    url=f"https://t.me/{client.username}?start={message.command[1]}"
                )
            ])
        except IndexError:
            pass

        await message.reply_photo(
            photo=FORCE_PIC,
            caption=FORCE_MSG.format(
                first=message.from_user.first_name,
                last=message.from_user.last_name,
                username=None if not message.from_user.username else '@' + message.from_user.username,
                mention=message.from_user.mention,
                id=message.from_user.id
            ),
            reply_markup=InlineKeyboardMarkup(buttons),
        )

    except Exception as e:
        print(f"Final Error: {e}")

@Bot.on_callback_query(filters.regex("close"))
async def close_callback(client: Bot, callback_query):
    await callback_query.answer()
    await callback_query.message.delete()

WAIT_MSG = "<b>Processing...</b>"

@Bot.on_message(filters.command('status') & filters.private & is_owner_or_admin)
async def info(client: Bot, message: Message):   
    reply_markup = InlineKeyboardMarkup([[InlineKeyboardButton("• Close •", callback_data="close")]])
    
    start_time = time.time()
    temp_msg = await message.reply("<b><i>Processing...</i></b>", quote=True, parse_mode=ParseMode.HTML)
    end_time = time.time()
    
    ping_time = (end_time - start_time) * 1000
    
    users = await full_userbase()
    now = datetime.now()
    delta = now - client.uptime
    bottime = get_readable_time(delta.seconds)
    
    await temp_msg.edit(
        f"<b>Users: {len(users)}\n\nUptime: {bottime}\n\nPing: {ping_time:.2f} ms</b>",
        reply_markup=reply_markup,
        parse_mode=ParseMode.HTML
    )

@Bot.on_callback_query()
async def cb_handler(client: Bot, query: CallbackQuery):
    data = query.data  
    chat_id = query.message.chat.id
    
    if data == "close":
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
                "https://envs.sh/Wdj.jpg",
                ABOUT_TXT
            ),
            reply_markup=InlineKeyboardMarkup([
                [InlineKeyboardButton('• ʙᴀᴄᴋ', callback_data='start'), InlineKeyboardButton('ᴄʟᴏsᴇ •', callback_data='close')]
            ]),
        )

    elif data == "channels":
        user = await client.get_users(OWNER_ID)
        user_link = f"https://t.me/{user.username}" if user.username else f"tg://openmessage?user_id={OWNER_ID}" 
        ownername = f"<a href={user_link}>{user.first_name}</a>" if user.first_name else f"<a href={user_link}>no name !</a>"
        await query.edit_message_media(
            InputMediaPhoto("https://envs.sh/Wdj.jpg", 
                            CHANNELS_TXT
            ),
            reply_markup=InlineKeyboardMarkup([
                [InlineKeyboardButton('• ʙᴀᴄᴋ', callback_data='start'), InlineKeyboardButton('home•', callback_data='setting')]
            ]),
        )
    elif data in ["start", "home"]:
        inline_buttons = InlineKeyboardMarkup(
            [
                [InlineKeyboardButton("• ᴀʙᴏᴜᴛ", callback_data="about"),
                 InlineKeyboardButton("• ᴄʜᴀɴɴᴇʟs", callback_data="channels")],
                [InlineKeyboardButton("• Close •", callback_data="close")]
            ]
        )
        try:
            await query.edit_message_media(
                InputMediaPhoto(
                    START_PIC,
                    START_MSG
                ),
                reply_markup=inline_buttons
            )
        except Exception as e:
            print(f"Error sending start/home photo: {e}")
            await query.edit_message_text(
                START_MSG,
                reply_markup=inline_buttons,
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
            return await query.answer("Invalid request!", show_alert=True)

        now = datetime.now()
        cooldown_key = (user_id, msg_id) if msg_id else (user_id, channel_id)
        if cooldown_key in user_last_refresh:
            elapsed = (now - user_last_refresh[cooldown_key]).total_seconds()
            if elapsed < 300:
                remaining = int(300 - elapsed)
                mins, secs = divmod(remaining, 60)
                time_str = f"{mins}m {secs}s" if mins > 0 else f"{secs}s"
                return await query.answer(
                    f"⚠️ You can refresh once every 5 minutes!\nPlease wait {time_str}.",
                    show_alert=True
                )

        user_last_refresh[cooldown_key] = now
        
        try:
            async with channel_locks[channel_id]:
                cached = channel_cache.get(channel_id, {})
                old_link = cached.get("current_invite_link")
                if not old_link:
                    old_link_info = await get_current_invite_link(channel_id)
                    if old_link_info:
                        old_link = old_link_info["invite_link"]
                
                if old_link:
                    try:
                        await client.revoke_chat_invite_link(channel_id, old_link)
                    except Exception as e:
                        print(f"Failed to revoke old link during refresh: {e}")
                
                invite = await client.create_chat_invite_link(
                    chat_id=channel_id,
                    expire_date=now + timedelta(minutes=10),
                    creates_join_request=is_request
                )
                invite_link = invite.invite_link
                
                if channel_id not in channel_cache:
                    channel_cache[channel_id] = {}
                channel_cache[channel_id]["current_invite_link"] = invite_link
                channel_cache[channel_id]["is_request_link"] = is_request
                channel_cache[channel_id]["invite_link_created_at"] = now
                
                asyncio.create_task(save_invite_link(channel_id, invite_link, is_request))
            
            button_text = "• ʀᴇǫᴜᴇsᴛ ᴛᴏ ᴊᴏɪɴ •" if is_request else "• ᴊᴏɪɴ ᴄʜᴀɴɴᴇʟ •"
            buttons = InlineKeyboardMarkup(
                [
                    [InlineKeyboardButton(button_text, url=invite_link)],
                    [InlineKeyboardButton("↻ ʀᴇʟᴏᴀᴅ", callback_data=f"refresh_{channel_id}_{1 if is_request else 0}")]
                ]
            )
            await query.edit_message_reply_markup(reply_markup=buttons)
            await query.answer("✅ Link refreshed successfully!", show_alert=True)
            asyncio.create_task(revoke_invite_after_5_minutes(client, channel_id, invite_link, is_request))
        except Exception as e:
            print(f"Error refreshing link: {e}")
            await query.answer(f"Failed to refresh link: {e}", show_alert=True)

def delete_after_delay(msg, delay):
    async def inner():
        await asyncio.sleep(delay)
        try:
            await msg.delete()
        except:
            pass
    return inner()
