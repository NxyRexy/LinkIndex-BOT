from __future__ import annotations

import logging
import platform
import shutil
import time
from typing import Optional

from pyrogram import Client, filters
from pyrogram.enums import ButtonStyle, ParseMode
from pyrogram.errors import MessageNotModified
from pyrogram.types import (
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    LinkPreviewOptions,
    Message,
)

from config import Config
from database.database import SHADOWEDTOMB as db
from plugins.admin import _admin_or_sudo_filter, _on_cooldown, admin_svc, safe_delete_message

logger = logging.getLogger(__name__)

try:
    import psutil  # type: ignore
except Exception:
    psutil = None

STATS_PIC = "https://iili.io/nwKbUg9.jpg"
STARTED_AT = time.monotonic()
STARTED_WALL = getattr(Config, "BOT_UPTIME", time.time())
REFRESH_COOLDOWN = 2.0


def _fmt_bytes(num: float) -> str:
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if num < 1024.0 or unit == "TB":
            return f"{num:.1f} {unit}"
        num /= 1024.0
    return f"{num:.1f} TB"


def _fmt_uptime(seconds: float) -> str:
    secs = max(0, int(seconds))
    days, secs = divmod(secs, 86400)
    hrs, secs = divmod(secs, 3600)
    mins, secs = divmod(secs, 60)
    parts = []
    if days:
        parts.append(f"{days}d")
    if hrs or days:
        parts.append(f"{hrs}h")
    if mins or hrs or days:
        parts.append(f"{mins}m")
    parts.append(f"{secs}s")
    return " ".join(parts)


def _health_badge(cpu: Optional[float], ram: Optional[float], disk: Optional[float], db_ok: bool) -> str:
    if not db_ok:
        return "🔴 Critical"
    for val in (cpu, ram, disk):
        if val is not None and val >= 95.0:
            return "🔴 Critical"
    for val in (cpu, ram, disk):
        if val is not None and val >= 85.0:
            return "🟡 Warning"
    return "🟢 Healthy"


def _stats_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([
        [
            InlineKeyboardButton("ʀᴇғʀᴇsʜ", callback_data="stats_refresh", style=ButtonStyle.PRIMARY),
            InlineKeyboardButton("ᴄʟᴏsᴇ", callback_data="stats_close", style=ButtonStyle.DANGER),
        ]
    ])


async def _measure_db() -> tuple[bool, str, Optional[int]]:
    t0 = time.monotonic()
    try:
        users = await db.total_users_count()
        ms = (time.monotonic() - t0) * 1000.0
        return True, f"{ms:.0f} ms", users
    except Exception as e:
        logger.warning(f"[stats] DB probe failed: {e}")
        return False, "Error", None


async def _measure_telegram(client: Client) -> str:
    t0 = time.monotonic()
    try:
        await client.get_me()
        ms = (time.monotonic() - t0) * 1000.0
        return f"{ms:.0f} ms"
    except Exception as e:
        logger.warning(f"[stats] Telegram probe failed: {e}")
        return "Error"


async def build_stats_text(client: Client) -> str:
    uptime = _fmt_uptime(time.monotonic() - STARTED_AT)
    db_ok, db_ping, total_users = await _measure_db()
    tg_ping = await _measure_telegram(client)

    cpu_pct: Optional[float] = None
    ram_pct: Optional[float] = None
    ram_line = "N/A"
    proc_ram_line = "N/A"

    if psutil is not None:
        try:
            cpu_pct = psutil.cpu_percent(interval=None)
            vm = psutil.virtual_memory()
            ram_pct = vm.percent
            ram_line = f"{_fmt_bytes(vm.used)} / {_fmt_bytes(vm.total)} ({vm.percent:.1f}%)"
            proc = psutil.Process()
            proc_ram_line = _fmt_bytes(proc.memory_info().rss)
        except Exception as e:
            logger.debug(f"[stats] psutil error: {e}")

    disk_pct: Optional[float] = None
    disk_line = "N/A"
    try:
        usage = shutil.disk_usage(".")
        disk_pct = (usage.used / usage.total) * 100.0 if usage.total else 0.0
        disk_line = f"{_fmt_bytes(usage.used)} / {_fmt_bytes(usage.total)} ({disk_pct:.1f}%)"
    except Exception:
        pass

    health = _health_badge(cpu_pct, ram_pct, disk_pct, db_ok)
    cpu_str = f"{cpu_pct:.1f}%" if cpu_pct is not None else "N/A"
    users_str = f"{total_users:,}" if total_users is not None else "N/A"
    os_str = f"{platform.system()} {platform.release()}"
    py_str = platform.python_version()

    return (
        f"✦ <b>𝗦𝗬𝗦𝗧𝗘𝗠 𝗦𝗧𝗔𝗧𝗦 — {health}</b>\n\n"
        "<blockquote>"
        f"<b>ᴜᴘᴛɪᴍᴇ</b> : <code>{uptime}</code>\n"
        f"<b>ᴜsᴇʀs</b> : <code>{users_str}</code>\n"
        f"<b>ᴅʙ ᴘɪɴɢ</b> : <code>{db_ping}</code>\n"
        f"<b>ᴛɢ ᴘɪɴɢ</b> : <code>{tg_ping}</code>"
        "</blockquote>\n\n"
        "<blockquote>"
        f"<b>ᴄᴘᴜ</b> : <code>{cpu_str}</code>\n"
        f"<b>ʀᴀᴍ</b> : <code>{ram_line}</code>\n"
        f"<b>ʙᴏᴛ ʀᴀᴍ</b> : <code>{proc_ram_line}</code>\n"
        f"<b>ᴅɪsᴋ</b> : <code>{disk_line}</code>"
        "</blockquote>\n\n"
        "<blockquote>"
        f"<b>ᴏs</b> : <code>{os_str}</code>\n"
        f"<b>ᴘʏᴛʜᴏɴ</b> : <code>{py_str}</code>"
        "</blockquote>"
    )


@Client.on_message(filters.command(["stats", "system", "systerm"]) & _admin_or_sudo_filter())
async def stats_cmd(client: Client, message: Message):
    if _on_cooldown(message.from_user.id, "stats"):
        return

    text = await build_stats_text(client)
    markup = _stats_keyboard()
    try:
        if STATS_PIC:
            return await message.reply_photo(
                photo=STATS_PIC,
                caption=text,
                reply_markup=markup,
                parse_mode=ParseMode.HTML,
            )
    except Exception:
        pass
    await message.reply(text, reply_markup=markup, parse_mode=ParseMode.HTML, link_preview_options=LinkPreviewOptions(is_disabled=True))


@Client.on_callback_query(filters.regex(r"^stats(?:_refresh|_close|:r|:c)$"))
async def stats_cb(client: Client, cq: CallbackQuery):
    if not await admin_svc.is_admin(cq.from_user.id):
        return await cq.answer("Admin access required.", show_alert=True)

    data = cq.data or ""
    if data in ("stats_close", "stats:c"):
        await safe_delete_message(cq)
        try:
            await cq.answer()
        except Exception:
            pass
        return

    if _on_cooldown(cq.from_user.id, "stats_refresh", cooldown=REFRESH_COOLDOWN):
        return await cq.answer("Please wait a moment before refreshing.", show_alert=False)

    text = await build_stats_text(client)
    markup = _stats_keyboard()
    try:
        if cq.message.photo:
            await cq.message.edit_caption(caption=text, reply_markup=markup, parse_mode=ParseMode.HTML)
        else:
            await cq.message.edit_text(text, reply_markup=markup, parse_mode=ParseMode.HTML)
    except MessageNotModified:
        pass
    except Exception as e:
        logger.debug(f"[stats] edit failed: {e}")

    try:
        await cq.answer("Refreshed.")
    except Exception:
        pass


async def init(client: Client) -> None:
    if psutil is not None:
        try:
            psutil.cpu_percent(interval=None)
        except Exception:
            pass
    logger.info("[stats] Stats plugin initialized.")


async def shutdown() -> None:
    logger.info("[stats] Stats plugin stopped.")


__all__ = ["init", "shutdown", "build_stats_text"]
