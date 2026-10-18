from __future__ import annotations

import asyncio
import json
import logging
import os
import sys
import time
from pathlib import Path
from typing import Optional

from pyrogram import Client, filters
from pyrogram.enums import ParseMode
from pyrogram.types import Message

try:
    from plugins.admin import _admin_or_sudo_filter, _on_cooldown
except ImportError:
    from plugins.adminframework.admin import _admin_or_sudo_filter, _on_cooldown

logger = logging.getLogger(__name__)

RESTART_NOTICE_FILE = ".restart_notice.json"


@Client.on_message(filters.command(["restart", "reboot"]) & _admin_or_sudo_filter())
async def restart_command(client: Client, message: Message) -> None:
    """Restarts the bot process cleanly and reports live duration on reboot."""
    user = message.from_user
    uid = user.id if user else 0

    if _on_cooldown(uid, "restart", cooldown=5.0):
        await message.reply_text("<b><blockquote>⧗ Pʟᴇᴀsᴇ ᴡᴀɪᴛ ʙᴇғᴏʀᴇ ʀᴇsᴛᴀʀᴛɪɴɢ ᴀɢᴀɪɴ...</blockquote></b>", parse_mode=ParseMode.HTML)
        return

    msg = await message.reply_text(
        "<b><blockquote>⧗ 𝗥𝗘𝗦𝗧𝗔𝗥𝗧𝗜𝗡𝗚…</b></blockquote>\n"
        "<blockquote>◍ <i>Pʟᴇᴀsᴇ ᴡᴀɪᴛ ᴀ ғᴇᴡ sᴇᴄᴏɴᴅs ᴡʜɪʟᴇ ᴄᴏʀᴇ sᴇʀᴠɪᴄᴇs ʀᴇʟᴏᴀᴅ.</i></blockquote>",
        parse_mode=ParseMode.HTML,
        quote=True,
    )

    try:
        data = {
            "chat_id": message.chat.id,
            "message_id": msg.id,
            "time": time.time(),
        }
        with open(RESTART_NOTICE_FILE, "w", encoding="utf-8") as f:
            json.dump(data, f)
    except Exception as exc:
        logger.warning(f"[tools] Could not write restart notice file: {exc}")

    async def _execute_restart():
        await asyncio.sleep(0.5)

        # Release aiohttp port binding before replacing process
        try:
            from bot import Bot
            bot_instance = getattr(Bot, "current", None)
            if bot_instance and getattr(bot_instance, "_web_runner", None):
                await bot_instance._web_runner.cleanup()
        except Exception as cleanup_err:
            logger.debug(f"[tools] Pre-restart web cleanup: {cleanup_err}")

        python_bin = sys.executable
        os.execl(python_bin, python_bin, *sys.argv)

    asyncio.create_task(_execute_restart())


@Client.on_message(filters.command(["ping"]) & _admin_or_sudo_filter())
async def ping_command(_: Client, message: Message) -> None:
    """Measures Telegram API latency."""
    start = time.monotonic()
    reply = await message.reply_text("<b><blockquote>ᴘᴏɴɢ…</blockquote></b>", parse_mode=ParseMode.HTML)
    delta_ms = (time.monotonic() - start) * 1000.0
    await reply.edit_text(
        f"<b><blockquote>✦ 𝗣𝗢𝗡𝗚 : <code>{delta_ms:.2f}ms</code></b></blockquote>",
        parse_mode=ParseMode.HTML,
    )


__all__ = [
    "restart_command",
    "ping_command",
]
