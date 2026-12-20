import asyncio
import logging
import time

from pyrogram import Client, filters
from pyrogram.enums import ButtonStyle, ParseMode
from pyrogram.errors import FloodWait, MessageNotModified, UserDeactivated, UserIsBlocked
from pyrogram.types import (
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
)

from database.database import SHADOWEDTOMB
from plugins.admin import _admin_or_sudo_filter, admin_svc, safe_delete_message

logger = logging.getLogger(__name__)

IMG_HEADER = "https://iili.io/nwff9x1.jpg"
IMG_COMPLETED = "https://iili.io/nwffwmB.jpg"
IMG_CANCELLED = "https://iili.io/nwff47R.jpg"

SEND_DELAY = 0.06
UPDATE_INTERVAL = 3.0


def _progress_bar(done: int, total: int, length: int = 10) -> str:
    if total <= 0:
        return "░" * length
    filled = int((done / total) * length)
    return "█" * filled + "░" * (length - filled)


def _format_duration(seconds: float) -> str:
    secs = max(0, int(seconds))
    mins, secs = divmod(secs, 60)
    hrs, mins = divmod(mins, 60)
    if hrs:
        return f"{hrs}h {mins}m {secs}s"
    if mins:
        return f"{mins}m {secs}s"
    return f"{secs}s"


def _cancel_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("ᴄᴀɴᴄᴇʟ", callback_data="bc:cancel", style=ButtonStyle.DANGER)]
    ])


def _close_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("ᴄʟᴏsᴇ", callback_data="bc:close", style=ButtonStyle.DANGER)]
    ])


async def _update_status(msg: Message, text: str, markup: InlineKeyboardMarkup) -> None:
    try:
        if msg.photo:
            await msg.edit_caption(caption=text, reply_markup=markup, parse_mode=ParseMode.HTML)
        else:
            await msg.edit_text(text, reply_markup=markup, parse_mode=ParseMode.HTML)
    except MessageNotModified:
        pass
    except Exception:
        pass


class BroadcastService:
    """Broadcast coordinator with live progress, cancel support, and FloodWait handling."""

    def __init__(self) -> None:
        self._running = False
        self._cancel = False

    def request_cancel(self) -> bool:
        if not self._running:
            return False
        self._cancel = True
        return True

    async def shutdown_all(self) -> None:
        self._cancel = True

    async def _send_with_retry(self, source_msg: Message, user_id: int) -> str:
        for attempt in range(2):
            try:
                await source_msg.copy(user_id)
                return "sent"
            except FloodWait as e:
                if attempt == 0:
                    await asyncio.sleep(e.value + 1)
                    continue
                return "failed"
            except UserIsBlocked:
                return "blocked"
            except UserDeactivated:
                return "deactivated"
            except Exception:
                return "failed"
        return "failed"

    async def run(self, status_msg: Message, source_msg: Message) -> None:
        if self._running:
            return await _update_status(
                status_msg,
                "<blockquote>⚠ A broadcast is already running.</blockquote>",
                _close_kb(),
            )

        self._running = True
        self._cancel = False
        start_ts = time.monotonic()

        total = await SHADOWEDTOMB.col.count_documents({"ban_status.is_banned": {"$ne": True}})
        done = sent = blocked = deactivated = failed = 0
        last_update = 0.0

        try:
            cursor = SHADOWEDTOMB.col.find(
                {"ban_status.is_banned": {"$ne": True}},
                {"_id": 1},
            )
            async for doc in cursor:
                if self._cancel:
                    break

                outcome = await self._send_with_retry(source_msg, doc["_id"])
                if outcome == "sent":
                    sent += 1
                elif outcome == "blocked":
                    blocked += 1
                elif outcome == "deactivated":
                    deactivated += 1
                else:
                    failed += 1

                done += 1
                now = time.monotonic()
                if now - last_update >= UPDATE_INTERVAL:
                    last_update = now
                    pct = int((done / total) * 100) if total else 100
                    elapsed = now - start_ts
                    rate = done / elapsed if elapsed > 0 else 0
                    eta = _format_duration((total - done) / rate) if rate > 0 else "—"
                    bar = _progress_bar(done, total)
                    text = (
                        "✦ <b>𝗕𝗥𝗢𝗔𝗗𝗖𝗔𝗦𝗧 𝗜𝗡 𝗣𝗥𝗢𝗚𝗥𝗘𝗦𝗦</b>\n\n"
                        f"<blockquote><code>[{bar}] {pct}%</code>\n"
                        f"<b>ᴘʀᴏɢʀᴇss</b> : <code>{done}/{total}</code>\n"
                        f"<b>sᴇɴᴛ</b> : <code>{sent}</code> | <b>ʙʟᴏᴄᴋᴇᴅ</b> : <code>{blocked}</code>\n"
                        f"<b>ᴅᴇʟᴇᴛᴇᴅ</b> : <code>{deactivated}</code> | <b>ғᴀɪʟᴇᴅ</b> : <code>{failed}</code>\n"
                        f"<b>ᴇᴛᴀ</b> : <code>{eta}</code></blockquote>"
                    )
                    await _update_status(status_msg, text, _cancel_kb())

                await asyncio.sleep(SEND_DELAY)

            elapsed = _format_duration(time.monotonic() - start_ts)
            title = "𝗕𝗥𝗢𝗔𝗗𝗖𝗔𝗦𝗧 𝗖𝗔𝗡𝗖𝗘𝗟𝗟𝗘𝗗" if self._cancel else "𝗕𝗥𝗢𝗔𝗗𝗖𝗔𝗦𝗧 𝗖𝗢𝗠𝗣𝗟𝗘𝗧𝗘𝗗"
            bar = _progress_bar(done, total)
            summary = (
                f"✦ <b>{title}</b>\n\n"
                f"<blockquote><code>[{bar}]</code>\n"
                f"<b>ᴛᴏᴛᴀʟ</b> : <code>{total}</code>\n"
                f"<b>ᴘʀᴏᴄᴇssᴇᴅ</b> : <code>{done}</code>\n"
                f"<b>sᴇɴᴛ</b> : <code>{sent}</code>\n"
                f"<b>ʙʟᴏᴄᴋᴇᴅ</b> : <code>{blocked}</code>\n"
                f"<b>ᴅᴇᴀᴄᴛɪᴠᴀᴛᴇᴅ</b> : <code>{deactivated}</code>\n"
                f"<b>ғᴀɪʟᴇᴅ</b> : <code>{failed}</code>\n"
                f"<b>ᴅᴜʀᴀᴛɪᴏɴ</b> : <code>{elapsed}</code></blockquote>"
            )
            await _update_status(status_msg, summary, _close_kb())
        finally:
            self._running = False
            self._cancel = False


broadcast_svc = BroadcastService()


@Client.on_message(filters.command("broadcast") & _admin_or_sudo_filter())
async def broadcast_cmd(_, message: Message):
    if not message.reply_to_message:
        return await message.reply(
            "<blockquote><b>ᴜsᴀɢᴇ</b> : Reply to a message with <code>/broadcast</code></blockquote>",
            parse_mode=ParseMode.HTML,
        )

    init_text = "<blockquote><i>Starting broadcast…</i></blockquote>"
    try:
        status = await message.reply_photo(
            photo=IMG_HEADER,
            caption=init_text,
            reply_markup=_cancel_kb(),
            parse_mode=ParseMode.HTML,
        )
    except Exception:
        status = await message.reply(
            init_text,
            reply_markup=_cancel_kb(),
            parse_mode=ParseMode.HTML,
        )

    await broadcast_svc.run(status, message.reply_to_message)


@Client.on_callback_query(filters.regex(r"^bc:cancel$"))
async def broadcast_cancel_cb(_, cq: CallbackQuery):
    if not await admin_svc.is_admin(cq.from_user.id):
        return await cq.answer("Admin access required.", show_alert=True)

    if broadcast_svc.request_cancel():
        await cq.answer("Cancelling broadcast…", show_alert=True)
    else:
        await cq.answer("No active broadcast.", show_alert=True)


@Client.on_callback_query(filters.regex(r"^bc:close$"))
async def broadcast_close_cb(_, cq: CallbackQuery):
    await safe_delete_message(cq)
    try:
        await cq.answer()
    except Exception:
        pass


__all__ = ["broadcast_svc"]
