from __future__ import annotations

import asyncio
import collections
import html
import io
import json
import logging
import os
import re
import sys
import time
import traceback
from pathlib import Path
from typing import Optional

from pyrogram import Client, filters
from pyrogram.enums import ParseMode, ButtonStyle
from pyrogram.types import Message, CallbackQuery, InlineKeyboardMarkup, InlineKeyboardButton

from config import OWNER_ID, LOG_FILE_NAME

try:
    from plugins.admin import _admin_or_sudo_filter, _on_cooldown
except ImportError:
    from plugins.adminframework.admin import _admin_or_sudo_filter, _on_cooldown

logger = logging.getLogger(__name__)

RESTART_NOTICE_FILE = ".restart_notice.json"

RED_CLOSE_KEYBOARD = InlineKeyboardMarkup([
    [InlineKeyboardButton("Cʟᴏsᴇ", callback_data="close_str", style=ButtonStyle.DANGER)]
])

LOGS_KEYBOARD = InlineKeyboardMarkup([
    [InlineKeyboardButton("📥 ᴅᴏᴡɴʟᴏᴀᴅ ʟᴏɢ ғɪʟᴇ", callback_data="tools_dl_logs")],
    [InlineKeyboardButton("Cʟᴏsᴇ", callback_data="close_str", style=ButtonStyle.DANGER)]
])


@Client.on_message(filters.command(["restart", "reboot"]) & _admin_or_sudo_filter())
async def restart_command(client: Client, message: Message) -> None:
    """Restarts the bot process cleanly and reports live duration on reboot."""
    user = message.from_user
    uid = user.id if user else 0

    if _on_cooldown(uid, "restart"):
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
    """Measures Telegram API latency with red close button."""
    start = time.monotonic()
    reply = await message.reply_text("<b><blockquote>ᴘᴏɴɢ…</blockquote></b>", parse_mode=ParseMode.HTML)
    delta_ms = (time.monotonic() - start) * 1000.0
    await reply.edit_text(
        f"<b><blockquote>✦ 𝗣𝗢𝗡𝗚 : <code>{delta_ms:.2f}ms</code></b></blockquote>",
        reply_markup=RED_CLOSE_KEYBOARD,
        parse_mode=ParseMode.HTML,
    )


@Client.on_message(filters.command(["clearcache", "flushcache"]) & _admin_or_sudo_filter())
async def clear_cache_command(_: Client, message: Message) -> None:
    """Manually invalidates in-memory caches across all repositories."""
    from database.database import (
        invalidate_auto_reply_cache,
        invalidate_indexed_posts_cache,
        invalidate_categories_cache,
        invalidate_cgc_cache,
        invalidate_reply_mode_cache,
    )

    invalidate_auto_reply_cache()
    invalidate_indexed_posts_cache()
    invalidate_categories_cache()
    invalidate_cgc_cache()
    invalidate_reply_mode_cache()

    try:
        from plugins.index import _user_send_cooldowns
        _user_send_cooldowns.clear()
    except Exception:
        pass

    caption = (
        "✦ <b>𝗖𝗔𝗖𝗛𝗘 𝗙𝗟𝗨𝗦𝗛𝗘𝗗</b>\n\n"
        "<blockquote>◍ <b>ɪɴᴅᴇx ᴄᴀᴄʜᴇ</b> : ᴄʟᴇᴀʀᴇᴅ\n"
        "◍ <b>ᴄᴀᴛᴇɢᴏʀʏ ᴄᴀᴄʜᴇ</b> : ᴄʟᴇᴀʀᴇᴅ\n"
        "◍ <b>ᴀᴜᴛᴏ-ʀᴇᴘʟʏ ᴄᴀᴄʜᴇ</b> : ᴄʟᴇᴀʀᴇᴅ\n"
        "◍ <b>ᴄɢᴄ ᴄᴀᴄʜᴇ</b> : ᴄʟᴇᴀʀᴇᴅ\n"
        "◍ <b>ʀᴇᴘʟʏ ᴍᴏᴅᴇ ᴄᴀᴄʜᴇ</b> : ᴄʟᴇᴀʀᴇᴅ</blockquote>\n"
        "<blockquote>≡ ᴀʟʟ ɪɴ-ᴍᴇᴍᴏʀʏ ᴄᴀᴄʜᴇs ʜᴀᴠᴇ ʙᴇᴇɴ sᴜᴄᴄᴇssғᴜʟʟʏ ɪɴᴠᴀʟɪᴅᴀᴛᴇᴅ!</blockquote>"
    )
    await message.reply_text(
        caption,
        reply_markup=RED_CLOSE_KEYBOARD,
        parse_mode=ParseMode.HTML,
    )


@Client.on_message(filters.command(["logs", "log"]) & _admin_or_sudo_filter())
async def logs_command(client: Client, message: Message) -> None:
    """Displays the latest 30-50 lines of logs or sends the full log document."""
    log_path = Path(LOG_FILE_NAME)
    if not log_path.exists():
        return await message.reply_text(
            "✦ <b>𝗦𝗬𝗦𝗧𝗘𝗠 𝗟𝗢𝗚𝗦</b>\n\n"
            f"<blockquote>◍ <b>sᴛᴀᴛᴜs</b> : ɴᴏ ʟᴏɢ ғɪʟᴇ ғᴏᴜɴᴅ (<code>{LOG_FILE_NAME}</code>).</blockquote>",
            reply_markup=RED_CLOSE_KEYBOARD,
            parse_mode=ParseMode.HTML,
        )

    parts = message.text.split(None, 1)
    if len(parts) > 1:
        arg = parts[1].strip().lower()
        if arg in ("doc", "file", "all", "download"):
            try:
                return await message.reply_document(
                    document=str(log_path),
                    caption=f"✦ <b>𝗦𝗬𝗦𝗧𝗘𝗠 𝗟𝗢𝗚 𝗙𝗜𝗟𝗘</b> — <code>{LOG_FILE_NAME}</code>",
                    reply_markup=RED_CLOSE_KEYBOARD,
                    parse_mode=ParseMode.HTML,
                    quote=True,
                )
            except Exception as e:
                return await message.reply_text(
                    f"<blockquote>ⓘ <b>ғᴀɪʟᴇᴅ ᴛᴏ sᴇɴᴅ ʟᴏɢ:</b> <code>{html.escape(str(e))}</code></blockquote>",
                    reply_markup=RED_CLOSE_KEYBOARD,
                    parse_mode=ParseMode.HTML,
                )

    line_count = 35
    if len(parts) > 1 and parts[1].strip().isdigit():
        line_count = max(10, min(100, int(parts[1].strip())))

    try:
        with open(log_path, "r", encoding="utf-8", errors="replace") as f:
            last_lines = collections.deque(f, maxlen=line_count)
        log_text = "".join(last_lines).strip()
    except Exception as e:
        return await message.reply_text(
            f"<blockquote>ⓘ <b>ғᴀɪʟᴇᴅ ᴛᴏ ʀᴇᴀᴅ ʟᴏɢ:</b> <code>{html.escape(str(e))}</code></blockquote>",
            reply_markup=RED_CLOSE_KEYBOARD,
            parse_mode=ParseMode.HTML,
        )

    if not log_text:
        log_text = "[Log file is empty]"

    # If log_text is too long for a single message, trim it from head
    if len(log_text) > 3000:
        log_text = "..." + log_text[-2990:]

    caption = (
        f"✦ <b>𝗦𝗬𝗦𝗧𝗘𝗠 𝗟𝗢𝗚𝗦 — 𝗟𝗔𝗦𝗧 {len(last_lines)} 𝗟𝗜𝗡𝗘𝗦</b>\n\n"
        f"<pre><code class=\"language-log\">{html.escape(log_text)}</code></pre>"
    )
    await message.reply_text(
        caption,
        reply_markup=LOGS_KEYBOARD,
        parse_mode=ParseMode.HTML,
        quote=True,
    )


@Client.on_callback_query(filters.regex(r"^tools_dl_logs$") & _admin_or_sudo_filter())
async def cb_download_logs(client: Client, query: CallbackQuery) -> None:
    """Sends the full log file directly to the user as a document."""
    log_path = Path(LOG_FILE_NAME)
    if not log_path.exists():
        return await query.answer("Log file not found.", show_alert=True)

    await query.answer("Sending log file...")
    try:
        await client.send_document(
            chat_id=query.message.chat.id,
            document=str(log_path),
            caption=f"✦ <b>𝗦𝗬𝗦𝗧𝗘𝗠 𝗟𝗢𝗚 𝗙𝗜𝗟𝗘</b> — <code>{LOG_FILE_NAME}</code>",
            reply_markup=RED_CLOSE_KEYBOARD,
            parse_mode=ParseMode.HTML,
        )
    except Exception as e:
        logger.error(f"[tools] Failed to send log document: {e}")
        await query.message.reply_text(
            f"<blockquote>ⓘ <b>ғᴀɪʟᴇᴅ ᴛᴏ sᴇɴᴅ ʟᴏɢ:</b> <code>{html.escape(str(e))}</code></blockquote>",
            reply_markup=RED_CLOSE_KEYBOARD,
            parse_mode=ParseMode.HTML,
        )


@Client.on_message(filters.command(["clearlogs", "cleanlogs", "purgelogs"]) & _admin_or_sudo_filter())
async def clear_logs_command(_: Client, message: Message) -> None:
    """Purges/truncates the bot log file."""
    log_path = Path(LOG_FILE_NAME)
    if not log_path.exists():
        return await message.reply_text(
            "✦ <b>𝗖𝗟𝗘𝗔𝗥 𝗟𝗢𝗚𝗦</b>\n\n"
            f"<blockquote>◍ <b>sᴛᴀᴛᴜs</b> : ɴᴏ ʟᴏɢ ғɪʟᴇ ғᴏᴜɴᴅ (<code>{LOG_FILE_NAME}</code>).</blockquote>",
            reply_markup=RED_CLOSE_KEYBOARD,
            parse_mode=ParseMode.HTML,
        )

    try:
        with open(log_path, "w", encoding="utf-8") as f:
            f.truncate(0)
        await message.reply_text(
            "✦ <b>𝗟𝗢𝗚𝗦 𝗣𝗨𝗥𝗚𝗘𝗗</b>\n\n"
            f"<blockquote>◍ <b>ғɪʟᴇ</b> : <code>{LOG_FILE_NAME}</code>\n"
            "◍ <b>sᴛᴀᴛᴜs</b> : ᴛʀᴜɴᴄᴀᴛᴇᴅ sᴜᴄᴄᴇssғᴜʟʟʏ.</blockquote>",
            reply_markup=RED_CLOSE_KEYBOARD,
            parse_mode=ParseMode.HTML,
            quote=True,
        )
    except Exception as e:
        await message.reply_text(
            f"<blockquote>ⓘ <b>ғᴀɪʟᴇᴅ ᴛᴏ ᴄʟᴇᴀʀ ʟᴏɢ:</b> <code>{html.escape(str(e))}</code></blockquote>",
            reply_markup=RED_CLOSE_KEYBOARD,
            parse_mode=ParseMode.HTML,
        )


@Client.on_message(filters.command(["eval", "py", "run"]) & filters.user(OWNER_ID))
async def eval_command(client: Client, message: Message) -> None:
    """Executes Python code asynchronously (Strictly Owner-Only)."""
    parts = message.text.split(None, 1)
    if len(parts) < 2 or not parts[1].strip():
        return await message.reply_text(
            "✦ <b>𝗣𝗬𝗧𝗛𝗢𝗡 𝗘𝗩𝗔𝗟 — 𝗨𝗦𝗔𝗚𝗘</b>\n\n"
            "<blockquote>◍ <b>ᴄᴏᴍᴍᴀɴᴅ</b> : <code>/eval &lt;python_code&gt;</code>\n"
            "◍ <b>ᴇxᴀᴍᴘʟᴇ</b> : <code>/eval await client.get_me()</code></blockquote>\n"
            "<blockquote>≡ ᴇxᴇᴄᴜᴛᴇs ᴘʏᴛʜᴏɴ ᴄᴏᴅᴇ ᴀsʏɴᴄʜʀᴏɴᴏᴜsʟʏ (ᴏᴡɴᴇʀ ᴏɴʟʏ).</blockquote>",
            reply_markup=RED_CLOSE_KEYBOARD,
            parse_mode=ParseMode.HTML,
        )

    code = parts[1].strip()
    if code.startswith("```"):
        lines = code.split("\n")
        if lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].startswith("```"):
            lines = lines[:-1]
        code = "\n".join(lines).strip()

    status_msg = await message.reply_text(
        "<b><blockquote>⧗ 𝗘𝗩𝗔𝗟𝗨𝗔𝗧𝗜𝗡𝗚…</blockquote></b>",
        parse_mode=ParseMode.HTML,
        quote=True,
    )

    from database.database import SHADOWEDTOMB

    old_stdout = sys.stdout
    old_stderr = sys.stderr
    redirected_output = io.StringIO()
    redirected_error = io.StringIO()
    sys.stdout = redirected_output
    sys.stderr = redirected_error

    env = {
        "client": client,
        "message": message,
        "msg": message,
        "c": client,
        "m": message,
        "db": SHADOWEDTOMB,
        "SHADOWEDTOMB": SHADOWEDTOMB,
        "asyncio": asyncio,
        "time": time,
        "os": os,
        "sys": sys,
    }

    start_time = time.monotonic()
    exc = None
    ret = None

    indent_code = "\n".join(f"    {line}" for line in code.split("\n"))
    func_def = f"async def __eval_fn(client, message, msg, c, m, db, SHADOWEDTOMB, asyncio, time, os, sys):\n{indent_code}"

    try:
        try:
            exec(func_def, env)
            ret = await env["__eval_fn"](client, message, message, client, message, SHADOWEDTOMB, SHADOWEDTOMB, asyncio, time, os, sys)
        except SyntaxError:
            lines = code.split("\n")
            if len(lines) == 1 and not lines[0].strip().startswith(("return ", "import ", "from ", "def ", "class ", "for ", "while ", "if ", "try:", "with ")):
                func_def_ret = f"async def __eval_fn(client, message, msg, c, m, db, SHADOWEDTOMB, asyncio, time, os, sys):\n    return {lines[0]}"
                exec(func_def_ret, env)
                ret = await env["__eval_fn"](client, message, message, client, message, SHADOWEDTOMB, SHADOWEDTOMB, asyncio, time, os, sys)
            else:
                raise
    except Exception:
        exc = traceback.format_exc()
    finally:
        sys.stdout = old_stdout
        sys.stderr = old_stderr

    delta = (time.monotonic() - start_time) * 1000.0

    stdout_val = redirected_output.getvalue()
    stderr_val = redirected_error.getvalue()

    output = ""
    if exc:
        output = exc
    else:
        if stdout_val:
            output += stdout_val
        if stderr_val:
            output += f"\n[stderr]\n{stderr_val}"
        if ret is not None:
            output += f"\n{ret}"
        if not output.strip():
            output = "[Executed successfully with no output]"

    output = output.strip()
    cmd_display = code if len(code) <= 80 else code[:77] + "..."

    if len(output) <= 3000:
        caption = (
            "✦ <b>𝗣𝗬𝗧𝗛𝗢𝗡 𝗘𝗩𝗔𝗟 — 𝗢𝗨𝗧𝗣𝗨𝗧</b>\n\n"
            f"<blockquote>◍ <b>ᴄᴏᴅᴇ</b> : <code>{html.escape(cmd_display)}</code>\n"
            f"◍ <b>ᴛɪᴍᴇ</b> : <code>{delta:.2f}ms</code></blockquote>\n\n"
            f"<pre><code class=\"language-python\">{html.escape(output)}</code></pre>"
        )
        await status_msg.edit_text(
            caption,
            reply_markup=RED_CLOSE_KEYBOARD,
            parse_mode=ParseMode.HTML,
        )
    else:
        buf = io.BytesIO(output.encode("utf-8"))
        buf.name = "eval_output.txt"
        caption = (
            "✦ <b>𝗣𝗬𝗧𝗛𝗢𝗡 𝗘𝗩𝗔𝗟 — 𝗢𝗨𝗧𝗣𝗨𝗧 (𝗙𝗜𝗟𝗘)</b>\n\n"
            f"<blockquote>◍ <b>ᴄᴏᴅᴇ</b> : <code>{html.escape(cmd_display)}</code>\n"
            f"◍ <b>ᴛɪᴍᴇ</b> : <code>{delta:.2f}ms</code></blockquote>"
        )
        await status_msg.delete()
        await message.reply_document(
            document=buf,
            caption=caption,
            reply_markup=RED_CLOSE_KEYBOARD,
            parse_mode=ParseMode.HTML,
            quote=True,
        )


@Client.on_message(filters.command(["sh", "shell", "terminal"]) & filters.user(OWNER_ID))
async def shell_command(client: Client, message: Message) -> None:
    """Executes a shell command directly on the host (Strictly Owner-Only)."""
    parts = message.text.split(None, 1)
    if len(parts) < 2 or not parts[1].strip():
        return await message.reply_text(
            "✦ <b>𝗧𝗘𝗥𝗠𝗜𝗡𝗔𝗟 — 𝗨𝗦𝗔𝗚𝗘</b>\n\n"
            "<blockquote>◍ <b>ᴄᴏᴍᴍᴀɴᴅ</b> : <code>/sh &lt;terminal_command&gt;</code>\n"
            "◍ <b>ᴇxᴀᴍᴘʟᴇ</b> : <code>/sh git status</code></blockquote>\n"
            "<blockquote>≡ ᴇxᴇᴄᴜᴛᴇs ᴀ sʜᴇʟʟ ᴄᴏᴍᴍᴀɴᴅ ᴏɴ ᴛʜᴇ ʜᴏsᴛ sʏsᴛᴇᴍ.</blockquote>",
            reply_markup=RED_CLOSE_KEYBOARD,
            parse_mode=ParseMode.HTML,
        )

    cmd = parts[1].strip()
    status_msg = await message.reply_text(
        "<b><blockquote>⧗ 𝗘𝗫𝗘𝗖𝗨𝗧𝗜𝗡𝗚…</b></blockquote>",
        parse_mode=ParseMode.HTML,
        quote=True,
    )

    start_time = time.monotonic()
    try:
        proc = await asyncio.create_subprocess_shell(
            cmd,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        try:
            stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=60.0)
        except asyncio.TimeoutError:
            try:
                proc.kill()
            except Exception:
                pass
            return await status_msg.edit_text(
                "✦ <b>𝗧𝗘𝗥𝗠𝗜𝗡𝗔𝗟 — 𝗧𝗜𝗠𝗘𝗢𝗨𝗧</b>\n\n"
                f"<blockquote>◍ <b>ᴄᴏᴍᴍᴀɴᴅ</b> : <code>{html.escape(cmd)}</code>\n"
                "◍ <b>sᴛᴀᴛᴜs</b> : ᴇxᴇᴄᴜᴛɪᴏɴ ᴛɪᴍᴇᴅ ᴏᴜᴛ ᴀғᴛᴇʀ 60s.</blockquote>",
                reply_markup=RED_CLOSE_KEYBOARD,
                parse_mode=ParseMode.HTML,
            )

        delta = (time.monotonic() - start_time) * 1000.0
        out_text = (stdout.decode("utf-8", errors="replace") + stderr.decode("utf-8", errors="replace")).strip()
        if not out_text:
            out_text = "[No output / Finished with no errors]"

        cmd_display = cmd if len(cmd) <= 80 else cmd[:77] + "..."
        if len(out_text) <= 3000:
            caption = (
                "✦ <b>𝗧𝗘𝗥𝗠𝗜𝗡𝗔𝗟 — 𝗢𝗨𝗧𝗣𝗨𝗧</b>\n\n"
                f"<blockquote>◍ <b>ᴄᴏᴍᴍᴀɴᴅ</b> : <code>{html.escape(cmd_display)}</code>\n"
                f"◍ <b>ᴇxɪᴛ ᴄᴏᴅᴇ</b> : <code>{proc.returncode}</code> | <b>ᴛɪᴍᴇ</b> : <code>{delta:.2f}ms</code></blockquote>\n\n"
                f"<pre><code class=\"language-bash\">{html.escape(out_text)}</code></pre>"
            )
            await status_msg.edit_text(
                caption,
                reply_markup=RED_CLOSE_KEYBOARD,
                parse_mode=ParseMode.HTML,
            )
        else:
            buf = io.BytesIO(out_text.encode("utf-8"))
            buf.name = "output.txt"
            caption = (
                "✦ <b>𝗧𝗘𝗥𝗠𝗜𝗡𝗔𝗟 — 𝗢𝗨𝗧𝗣𝗨𝗧 (𝗙𝗜𝗟𝗘)</b>\n\n"
                f"<blockquote>◍ <b>ᴄᴏᴍᴍᴀɴᴅ</b> : <code>{html.escape(cmd_display)}</code>\n"
                f"◍ <b>ᴇxɪᴛ ᴄᴏᴅᴇ</b> : <code>{proc.returncode}</code> | <b>ᴛɪᴍᴇ</b> : <code>{delta:.2f}ms</code></blockquote>"
            )
            await status_msg.delete()
            await message.reply_document(
                document=buf,
                caption=caption,
                reply_markup=RED_CLOSE_KEYBOARD,
                parse_mode=ParseMode.HTML,
                quote=True,
            )
    except Exception as e:
        logger.error(f"[tools] Shell execution failed: {e}")
        await status_msg.edit_text(
            f"<blockquote>ⓘ <b>ᴇxᴇᴄᴜᴛɪᴏɴ ᴇʀʀᴏʀ:</b> <code>{html.escape(str(e))}</code></blockquote>",
            reply_markup=RED_CLOSE_KEYBOARD,
            parse_mode=ParseMode.HTML,
        )


__all__ = [
    "restart_command",
    "ping_command",
    "clear_cache_command",
    "logs_command",
    "cb_download_logs",
    "clear_logs_command",
    "eval_command",
    "shell_command",
]
