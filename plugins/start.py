
import asyncio
import base64
import time
from asyncio import Lock, sleep
from collections import defaultdict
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

# Create a lock dictionary for each channel to prevent concurrent link generation
channel_locks = defaultdict(asyncio.Lock)
chat_data_cache = {}
user_last_refresh = {}

LINK_PIC = "https://i.ibb.co/399FsSc9/photo-2026-08-14-12-55-56-7673871930948059164.jpg"

@Bot.on_message(filters.command('start') & filters.private)
async def start_command(client: Bot, message: Message):
    user_id = message.from_user.id

    await add_user(user_id)

    text = message.text
    if len(text) > 7:
        try:
            base64_string = text.split(" ", 1)[1]
            is_request = base64_string.startswith("req_")
            
            if is_request:
                base64_string = base64_string[4:]
                channel_id = await get_channel_by_encoded_link2(base64_string)
            else:
                channel_id = await get_channel_by_encoded_link(base64_string)
            
            if not channel_id:
                return await message.reply_text(
                    "<b><blockquote expandable>Invalid or expired invite link.</b>",
                    parse_mode=ParseMode.HTML
                )

            user_name = message.from_user.first_name if message.from_user and message.from_user.first_name else "User"

            # Get channel title
            chat_title = "Channel"
            try:
                if channel_id in chat_data_cache:
                    chat_title = chat_data_cache[channel_id].title
                else:
                    chat = await client.get_chat(channel_id)
                    chat_data_cache[channel_id] = chat
                    if chat and chat.title:
                        chat_title = chat.title
            except Exception as e:
                try:
                    if DATABASE_CHANNEL in chat_data_cache:
                        chat_title = chat_data_cache[DATABASE_CHANNEL].title
                    else:
                        db_chat = await client.get_chat(DATABASE_CHANNEL)
                        chat_data_cache[DATABASE_CHANNEL] = db_chat
                        if db_chat and db_chat.title:
                            chat_title = db_chat.title
                except Exception:
                    pass

            # Check if this is a /genlink link (original_link exists)
            from database.database import get_original_link
            original_link = await get_original_link(channel_id)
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
                try:
                    return await message.reply_photo(
                        photo=LINK_PIC,
                        caption=caption,
                        reply_markup=button,
                        parse_mode=ParseMode.HTML
                    )
                except Exception as e:
                    print(f"Error sending direct link photo: {e}")
                    return await message.reply_text(
                        caption,
                        reply_markup=button,
                        parse_mode=ParseMode.HTML
                    )

            # Use a lock for this channel to prevent concurrent link generation
            async with channel_locks[channel_id]:
                # Check if we already have a valid link
                old_link_info = await get_current_invite_link(channel_id)
                current_time = datetime.now()
                
                # If we have an existing link and it's not expired yet (assuming 5 minutes validity)
                if old_link_info:
                    link_created_time = await get_link_creation_time(channel_id)
                    if link_created_time and (current_time - link_created_time).total_seconds() < 240:  # 4 minutes
                        # Use existing link
                        invite_link = old_link_info["invite_link"]
                        is_request_link = old_link_info["is_request"]
                    else:
                        # Revoke old link and create new one
                        try:
                            await client.revoke_chat_invite_link(channel_id, old_link_info["invite_link"])
                            print(f"Revoked old {'request' if old_link_info['is_request'] else 'invite'} link for channel {channel_id}")
                        except Exception as e:
                            print(f"Failed to revoke old link for channel {channel_id}: {e}")
                        
                        # Create new link
                        invite = await client.create_chat_invite_link(
                            chat_id=channel_id,
                            expire_date=current_time + timedelta(minutes=10),
                            creates_join_request=is_request
                        )
                        invite_link = invite.invite_link
                        is_request_link = is_request
                        await save_invite_link(channel_id, invite_link, is_request_link)
                else:
                    # Create new link
                    invite = await client.create_chat_invite_link(
                        chat_id=channel_id,
                        expire_date=current_time + timedelta(minutes=10),
                        creates_join_request=is_request
                    )
                    invite_link = invite.invite_link
                    is_request_link = is_request
                    await save_invite_link(channel_id, invite_link, is_request_link)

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

            try:
                await message.reply_photo(
                    photo=LINK_PIC,
                    caption=caption,
                    reply_markup=button,
                    parse_mode=ParseMode.HTML
                )
            except Exception as e:
                print(f"Error sending link photo: {e}")
                await message.reply_text(
                    caption,
                    reply_markup=button,
                    parse_mode=ParseMode.HTML
                )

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
        
        # Show waiting emoji and instantly delete it
        wait_msg = await message.reply_text("⏳")
        await asyncio.sleep(0.1)
        await wait_msg.delete()
        
        try:
            await message.reply_photo(
                photo=START_PIC,
                caption=START_MSG,
                reply_markup=inline_buttons,
                parse_mode=ParseMode.HTML
            )
        except Exception as e:
            print(f"Error sending start picture: {e}")
            await message.reply_text(
                START_MSG,
                reply_markup=inline_buttons,
                parse_mode=ParseMode.HTML
            )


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

# Create a global dictionary to store chat data
chat_data_cache = {}

async def not_joined(client: Client, message: Message):
    #temp = await message.reply("<b><i>ᴡᴀɪᴛ ᴀ sᴇᴄ..</i></b>")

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
                    # Cache chat info
                    if chat_id in chat_data_cache:
                        data = chat_data_cache[chat_id]
                    else:
                        data = await client.get_chat(chat_id)
                        chat_data_cache[chat_id] = data

                    name = data.title

                    # Generate proper invite link based on the mode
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
                    #await temp.edit(f"<b>{'! ' * count}</b>")

                except Exception as e:
                    print(f"Error with chat {chat_id}: {e}")
                    return #await temp.edit(
                        #f"<b><i>! Eʀʀᴏʀ, Cᴏɴᴛᴀᴄᴛ ᴅᴇᴠᴇʟᴏᴘᴇʀ ᴛᴏ sᴏʟᴠᴇ ᴛʜᴇ ɪssᴜᴇs @rohit_1888</i></b>\n"
                        #f"<blockquote expandable><b>Rᴇᴀsᴏɴ:</b> {e}</blockquote>"
                    #)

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
        try:
            parts = data.split("_")
            channel_id = int(parts[1])
            is_request = bool(int(parts[2]))
        except Exception as e:
            return await query.answer("Invalid request!", show_alert=True)

        now = datetime.now()
        cooldown_key = (user_id, channel_id)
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
                old_link_info = await get_current_invite_link(channel_id)
                if old_link_info:
                    try:
                        await client.revoke_chat_invite_link(channel_id, old_link_info["invite_link"])
                    except Exception as e:
                        print(f"Failed to revoke old link during refresh: {e}")
                
                invite = await client.create_chat_invite_link(
                    chat_id=channel_id,
                    expire_date=now + timedelta(minutes=10),
                    creates_join_request=is_request
                )
                invite_link = invite.invite_link
                await save_invite_link(channel_id, invite_link, is_request)
            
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
