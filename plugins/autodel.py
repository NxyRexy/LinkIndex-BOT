from __future__ import annotations

import asyncio
import html
import logging
import re
import time
from collections import defaultdict
from typing import Optional, Tuple

from pyrogram import Client, filters
from pyrogram.enums import ButtonStyle, ParseMode
from pyrogram.errors import FloodWait, MessageDeleteForbidden, MessageIdInvalid
from pyrogram.types import (
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    LinkPreviewOptions,
    Message,
)

from database.database import SHADOWEDTOMB
from plugins.admin import (
    _admin_or_sudo_filter,
    _on_cooldown,
    admin_svc,
    safe_delete_message,
    safe_edit,
)

logger = logging.getLogger(__name__)

AUTODEL_PIC = "https://iili.io/nwf9Hmu.jpg"
MIN_TIMER_SECONDS = 10
MAX_TIMER_SECONDS = 2592000  # 30 days
CACHE_TTL = 30.0
POLL_INTERVAL = 10.0
DELETE_CHUNK_SIZE = 100

_worker_task: Optional[asyncio.Task] = None
_worker_running = False

# Active interactive prompts: (chat_id, user_id) -> {"mode": "timer"|"linkexpiry", "panel": Message, "task": Task}
_pending_inputs: dict[tuple[int, int], asyncio.Future[Message]] = {}
_active_prompts: dict[int, asyncio.Task] = {}


# ═══════════════════════════════════════════════════════════
#  TIME PARSING & FORMATTING
# ═══════════════════════════════════════════════════════════

def convert_time(duration_seconds: int) -> str:
    """Formats seconds into a readable small-caps duration string."""
    if duration_seconds <= 0:
        return "0 Sᴇᴄᴏɴᴅ"

    periods = [
        ("Yᴇᴀʀ", 31536000),
        ("Mᴏɴᴛʜ", 2592000),
        ("Dᴀʏ", 86400),
        ("Hᴏᴜʀ", 3600),
        ("Mɪɴᴜᴛᴇ", 60),
        ("Sᴇᴄᴏɴᴅ", 1),
    ]

    parts: list[str] = []
    rem = duration_seconds
    for name, secs in periods:
        if rem >= secs:
            n, rem = divmod(rem, secs)
            parts.append(f"{n} {name}{'s' if n > 1 else ''}")

    if not parts:
        return "0 Sᴇᴄᴏɴᴅ"
    if len(parts) == 1:
        return parts[0]
    return ", ".join(parts[:-1]) + " ᴀɴᴅ " + parts[-1]


def parse_timer(text: str) -> Optional[int]:
    """Parses duration inputs like 300, 10s, 60min, 1h, 1day, 1w, 1mo, 1y."""
    text = text.strip().lower()
    if text.isdigit():
        return int(text)

    match = re.match(r"^(\d+)\s*([a-z]+)$", text)
    if not match:
        return None

    val = int(match.group(1))
    unit = match.group(2)

    if unit in ("s", "sec", "secs", "second", "seconds"):
        return val
    if unit in ("m", "min", "mins", "minute", "minutes"):
        return val * 60
    if unit in ("h", "hr", "hrs", "hour", "hours"):
        return val * 3600
    if unit in ("d", "day", "days"):
        return val * 86400
    if unit in ("w", "wk", "wks", "week", "weeks"):
        return val * 604800
    if unit in ("mo", "mon", "month", "months"):
        return val * 2592000
    if unit in ("y", "yr", "year", "years"):
        return val * 31536000
    return None


# ═══════════════════════════════════════════════════════════
#  SERVICE LAYER (SETTINGS + TTL CACHE)
# ═══════════════════════════════════════════════════════════

class AutoDeleteService:
    """MongoDB-backed auto-delete & link-expiry settings service with TTL cache."""

    def __init__(self, ttl: float = CACHE_TTL) -> None:
        self._ttl = ttl
        self._status: Optional[bool] = None
        self._timer: Optional[int] = None
        self._link_expiry: Optional[int] = None
        self._ts: float = 0.0
        self._lock = asyncio.Lock()

    async def get_settings(self) -> Tuple[bool, int]:
        now = time.monotonic()
        async with self._lock:
            if self._status is not None and self._timer is not None and (now - self._ts < self._ttl):
                return self._status, self._timer

        status, timer = await asyncio.gather(
            SHADOWEDTOMB.get_auto_delete(),
            SHADOWEDTOMB.get_del_timer(),
        )
        async with self._lock:
            self._status = status
            self._timer = timer
            self._ts = time.monotonic()
        return status, timer

    async def get_link_expiry(self) -> int:
        now = time.monotonic()
        async with self._lock:
            if self._link_expiry is not None and (now - self._ts < self._ttl):
                return self._link_expiry

        try:
            exp = await SHADOWEDTOMB.get_link_expiry()
        except Exception as e:
            logger.error(f"[autodel] get_link_expiry failed: {e}")
            exp = 600

        async with self._lock:
            self._link_expiry = exp
        return exp

    def invalidate(self) -> None:
        self._status = None
        self._timer = None
        self._link_expiry = None
        self._ts = 0.0

    async def set_enabled(self, enabled: bool) -> bool:
        await SHADOWEDTOMB.set_auto_delete(enabled)
        async with self._lock:
            self._status = enabled
            self._ts = time.monotonic()
        return enabled

    async def toggle(self) -> bool:
        status, _ = await self.get_settings()
        new_status = not status
        await self.set_enabled(new_status)
        return new_status

    async def set_timer(self, timer_seconds: int) -> None:
        if not (MIN_TIMER_SECONDS <= timer_seconds <= MAX_TIMER_SECONDS):
            raise ValueError(
                f"Timer must be between {MIN_TIMER_SECONDS}s and {convert_time(MAX_TIMER_SECONDS)}"
            )
        await SHADOWEDTOMB.set_del_timer(timer_seconds)
        async with self._lock:
            self._timer = timer_seconds
            self._ts = time.monotonic()

    async def set_link_expiry(self, expiry_seconds: int) -> None:
        if not (MIN_TIMER_SECONDS <= expiry_seconds <= MAX_TIMER_SECONDS):
            raise ValueError(
                f"Expiry must be between {MIN_TIMER_SECONDS}s and {convert_time(MAX_TIMER_SECONDS)}"
            )
        await SHADOWEDTOMB.set_link_expiry(expiry_seconds)
        async with self._lock:
            self._link_expiry = expiry_seconds
            self._ts = time.monotonic()


autodel_svc = AutoDeleteService()


# ═══════════════════════════════════════════════════════════
#  UI BUILDERS
# ═══════════════════════════════════════════════════════════

def format_autodel_text(enabled: bool, timer_sec: int, link_exp_sec: int = 600) -> str:
    mode_text = "<b>Eɴᴀʙʟᴇᴅ ✓</b>" if enabled else "<b>Dɪsᴀʙʟᴇᴅ ✗</b>"
    return (
        "<b><blockquote>✦ 𝗔𝗨𝗧𝗢 𝗗𝗘𝗟𝗘𝗧𝗘 𝗦𝗘𝗧𝗧𝗜𝗡𝗚𝗦</blockquote></b>\n"
        f"<blockquote>›› ᴀᴜᴛᴏ ᴅᴇʟᴇᴛᴇ ᴍᴏᴅᴇ : {mode_text}\n"
        f"›› ᴅᴇʟᴇᴛᴇ ᴛɪᴍᴇʀ : <b>{convert_time(timer_sec)}</b>\n"
        f"›› ʟɪɴᴋ ᴇxᴘɪʀʏ : <b>{convert_time(link_exp_sec)}</b></blockquote>\n"
        "────────────────────\n"
        "<b><blockquote>≡ ᴄʟɪᴄᴋ ʙᴇʟᴏᴡ ʙᴜᴛᴛᴏɴs ᴛᴏ ᴄʜᴀɴɢᴇ sᴇᴛᴛɪɴɢs</blockquote></b>"
    )


def build_autodel_markup(enabled: bool) -> InlineKeyboardMarkup:
    btn_text = "Dɪsᴀʙʟᴇ" if enabled else "Eɴᴀʙʟᴇ"
    toggle_style = ButtonStyle.PRIMARY if enabled else ButtonStyle.DANGER
    return InlineKeyboardMarkup([
        [
            InlineKeyboardButton(btn_text, callback_data="autodel:toggle", style=toggle_style),
            InlineKeyboardButton("Sᴇᴛ Dᴇʟ Tɪᴍᴇʀ", callback_data="autodel:timer"),
        ],
        [
            InlineKeyboardButton("Sᴇᴛ Lɪɴᴋ Exᴘɪʀʏ", callback_data="autodel:linkexpiry"),
            InlineKeyboardButton("Rᴇғʀᴇsʜ", callback_data="autodel:refresh"),
        ],
        [
            InlineKeyboardButton("Cʟᴏsᴇ", callback_data="autodel:close", style=ButtonStyle.DANGER),
        ],
    ])


def build_cancel_markup() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("Cᴀɴᴄᴇʟ", callback_data="autodel:cancelprompt", style=ButtonStyle.DANGER)]
    ])


# ═══════════════════════════════════════════════════════════
#  DURABLE BACKGROUND DELETION WORKER
# ═══════════════════════════════════════════════════════════

async def _delete_messages_chunk(client: Client, chat_id: int, msg_ids: list[int]) -> tuple[int, int]:
    """Deletes a chunk of message IDs with FloodWait retry."""
    for attempt in range(2):
        try:
            await client.delete_messages(chat_id, msg_ids)
            return len(msg_ids), 0
        except FloodWait as e:
            if attempt == 0:
                await asyncio.sleep(e.value + 1)
                continue
            return 0, len(msg_ids)
        except (MessageIdInvalid, MessageDeleteForbidden):
            return 0, len(msg_ids)
        except Exception:
            # Fall back to single-message deletion inside chunk
            deleted = failed = 0
            for mid in msg_ids:
                try:
                    await client.delete_messages(chat_id, mid)
                    deleted += 1
                except FloodWait as e:
                    await asyncio.sleep(e.value + 1)
                    try:
                        await client.delete_messages(chat_id, mid)
                        deleted += 1
                    except Exception:
                        failed += 1
                except Exception:
                    failed += 1
            return deleted, failed
    return 0, len(msg_ids)


async def _process_chat_jobs(client: Client, chat_id: int, jobs: list[dict]) -> tuple[int, int]:
    deleted_total = failed_total = 0
    done_ids = []
    tokens = {}

    for job in jobs:
        doc_id = job["_id"]
        tokens[doc_id] = job.get("claim_token")
        msg_ids = list(job.get("message_ids") or [])
        if not msg_ids:
            done_ids.append(doc_id)
            continue

        remaining: list[int] = []
        for i in range(0, len(msg_ids), DELETE_CHUNK_SIZE):
            chunk = msg_ids[i:i + DELETE_CHUNK_SIZE]
            ok, bad = await _delete_messages_chunk(client, chat_id, chunk)
            deleted_total += ok
            failed_total += bad

        if remaining:
            try:
                await SHADOWEDTOMB.update_deletion_job_progress(
                    doc_id, remaining, claim_token=tokens[doc_id]
                )
            except Exception as e:
                logger.warning(f"[autodel] Failed updating progress for job {doc_id}: {e}")
        else:
            done_ids.append(doc_id)

    if done_ids:
        by_token: dict[Optional[str], list] = defaultdict(list)
        for doc_id in done_ids:
            by_token[tokens.get(doc_id)].append(doc_id)
        for tok, ids in by_token.items():
            try:
                await SHADOWEDTOMB.acknowledge_deletions(ids, claim_token=tok)
            except Exception as e:
                logger.warning(f"[autodel] Failed acknowledging jobs in {chat_id}: {e}")

    return deleted_total, failed_total


async def _autodel_worker(client: Client) -> None:
    global _worker_running
    _worker_running = True
    logger.info("[autodel] Background deletion worker started.")

    while _worker_running:
        try:
            due_jobs = await SHADOWEDTOMB.claim_due_deletions(limit=50, lease_seconds=600)
            if due_jobs:
                grouped: dict[int, list[dict]] = defaultdict(list)
                for job in due_jobs:
                    cid = job.get("chat_id")
                    if cid:
                        grouped[cid].append(job)

                results = await asyncio.gather(
                    *(_process_chat_jobs(client, cid, jobs) for cid, jobs in grouped.items()),
                    return_exceptions=True,
                )
                deleted = sum(r[0] for r in results if isinstance(r, tuple))
                failed = sum(r[1] for r in results if isinstance(r, tuple))
                logger.info(
                    f"[autodel] Processed {len(due_jobs)} job(s) across {len(grouped)} chat(s) "
                    f"| Deleted: {deleted} | Failed: {failed}"
                )
        except asyncio.CancelledError:
            break
        except Exception as e:
            logger.error(f"[autodel] Worker loop error: {e}")

        try:
            await asyncio.sleep(POLL_INTERVAL)
        except asyncio.CancelledError:
            break

    _worker_running = False


# ═══════════════════════════════════════════════════════════
#  INTERACTIVE PROMPTS (TIMER & LINK EXPIRY)
# ═══════════════════════════════════════════════════════════

@Client.on_message(filters.text & ~filters.bot, group=-5)
async def _prompt_input_listener(_, message: Message) -> None:
    if not message.from_user:
        return
    key = (message.chat.id, message.from_user.id)
    fut = _pending_inputs.pop(key, None)
    if fut and not fut.done():
        fut.set_result(message)


async def _wait_for_input(uid: int, chat_id: int, timeout: int = 60) -> Optional[Message]:
    loop = asyncio.get_running_loop()
    key = (chat_id, uid)
    old = _pending_inputs.pop(key, None)
    if old and not old.done():
        old.cancel()
    fut: asyncio.Future[Message] = loop.create_future()
    _pending_inputs[key] = fut
    try:
        return await asyncio.wait_for(fut, timeout=timeout)
    finally:
        if _pending_inputs.get(key) is fut:
            _pending_inputs.pop(key, None)


def _cancel_user_prompt(uid: int, chat_id: int) -> None:
    task = _active_prompts.pop(uid, None)
    if task and not task.done():
        task.cancel()
    fut = _pending_inputs.pop((chat_id, uid), None)
    if fut and not fut.done():
        fut.cancel()


async def _handle_duration_prompt(uid: int, panel_msg: Message, mode: str) -> None:
    _cancel_user_prompt(uid, panel_msg.chat.id)
    _active_prompts[uid] = asyncio.current_task()  # type: ignore[assignment]

    try:
        user_msg = await _wait_for_input(uid, panel_msg.chat.id, timeout=60)
        if not user_msg or not user_msg.text:
            return

        try:
            await user_msg.delete()
        except Exception:
            pass

        if user_msg.text.strip().lower() in ("/cancel", "cancel"):
            status, timer = await autodel_svc.get_settings()
            link_exp = await autodel_svc.get_link_expiry()
            await safe_edit(panel_msg, format_autodel_text(status, timer, link_exp), reply_markup=build_autodel_markup(status))
            return

        parsed = parse_timer(user_msg.text)
        status, timer = await autodel_svc.get_settings()

        if mode == "timer":
            if parsed is not None and MIN_TIMER_SECONDS <= parsed <= MAX_TIMER_SECONDS:
                await autodel_svc.set_timer(parsed)
                link_exp = await autodel_svc.get_link_expiry()
                if link_exp > parsed:
                    await autodel_svc.set_link_expiry(parsed)
                    link_exp = parsed
                await safe_edit(panel_msg, format_autodel_text(status, parsed, link_exp), reply_markup=build_autodel_markup(status))
            else:
                await safe_edit(
                    panel_msg,
                    "<b><blockquote>[ ✗ ] 𝗜𝗡𝗩𝗔𝗟𝗜𝗗 𝗧𝗜𝗠𝗘𝗥</blockquote></b>\n"
                    f"<blockquote>›› Send a duration between {MIN_TIMER_SECONDS}s and {convert_time(MAX_TIMER_SECONDS)}.\n"
                    "›› Examples: <code>300</code>, <code>60min</code>, <code>1h</code>, <code>1day</code></blockquote>",
                    reply_markup=build_cancel_markup(),
                )
        else:
            max_exp = timer if (status and timer > 0) else MAX_TIMER_SECONDS
            if parsed is not None and MIN_TIMER_SECONDS <= parsed <= max_exp:
                await autodel_svc.set_link_expiry(parsed)
                await safe_edit(panel_msg, format_autodel_text(status, timer, parsed), reply_markup=build_autodel_markup(status))
            elif parsed is not None and parsed > max_exp:
                await safe_edit(
                    panel_msg,
                    "<b><blockquote>[ ✗ ] 𝗜𝗡𝗩𝗔𝗟𝗜𝗗 𝗟𝗜𝗡𝗞 𝗘𝗫𝗣𝗜𝗥𝗬</blockquote></b>\n"
                    f"<blockquote>›› Link expiry cannot exceed the delete timer (<b>{convert_time(timer)}</b>).</blockquote>",
                    reply_markup=build_cancel_markup(),
                )
            else:
                await safe_edit(
                    panel_msg,
                    "<b><blockquote>[ ✗ ] 𝗜𝗡𝗩𝗔𝗟𝗜𝗗 𝗗𝗨𝗥𝗔𝗧𝗜𝗢𝗡</blockquote></b>\n"
                    f"<blockquote>›› Send a duration between {MIN_TIMER_SECONDS}s and {convert_time(max_exp)}.\n"
                    "›› Examples: <code>300</code>, <code>10min</code>, <code>1h</code>, <code>1day</code></blockquote>",
                    reply_markup=build_cancel_markup(),
                )

    except asyncio.TimeoutError:
        status, timer = await autodel_svc.get_settings()
        link_exp = await autodel_svc.get_link_expiry()
        await safe_edit(panel_msg, format_autodel_text(status, timer, link_exp), reply_markup=build_autodel_markup(status))
    except asyncio.CancelledError:
        pass
    except Exception as e:
        logger.error(f"[autodel] Prompt error ({mode}): {e}")
    finally:
        if _active_prompts.get(uid) is asyncio.current_task():
            _active_prompts.pop(uid, None)


# ═══════════════════════════════════════════════════════════
#  COMMAND & CALLBACK HANDLERS
# ═══════════════════════════════════════════════════════════

@Client.on_message(filters.command(["autodel", "autodelete"]) & filters.private & _admin_or_sudo_filter())
async def cmd_autodel(_, message: Message) -> None:
    if _on_cooldown(message.from_user.id, "autodel"):
        return

    try:
        status, timer = await autodel_svc.get_settings()
        link_exp = await autodel_svc.get_link_expiry()
        text = format_autodel_text(status, timer, link_exp)
        markup = build_autodel_markup(status)
        try:
            await message.reply_photo(
                photo=AUTODEL_PIC,
                caption=text,
                reply_markup=markup,
                parse_mode=ParseMode.HTML,
            )
        except Exception:
            await message.reply(
                text,
                reply_markup=markup,
                parse_mode=ParseMode.HTML,
                link_preview_options=LinkPreviewOptions(is_disabled=True),
            )
    except Exception as e:
        logger.error(f"[autodel] cmd_autodel error: {e}")
        await message.reply(f"<blockquote>✗ Error: <code>{html.escape(str(e)[:80])}</code></blockquote>", parse_mode=ParseMode.HTML)


@Client.on_callback_query(filters.regex(r"^autodel:(toggle|timer|linkexpiry|refresh|close|cancelprompt)(?::.*)?$"))
async def autodel_callback(_, q: CallbackQuery) -> None:
    if not await admin_svc.is_admin(q.from_user.id):
        return await q.answer("Admin access required.", show_alert=True)

    action = q.matches[0].group(1)
    uid = q.from_user.id

    try:
        if action == "close":
            _cancel_user_prompt(uid, q.message.chat.id)
            await safe_delete_message(q)
            return await q.answer()

        if action == "refresh":
            autodel_svc.invalidate()
            status, timer = await autodel_svc.get_settings()
            link_exp = await autodel_svc.get_link_expiry()
            await safe_edit(q.message, format_autodel_text(status, timer, link_exp), reply_markup=build_autodel_markup(status))
            return await q.answer("Refreshed.")

        if action == "toggle":
            new_status = await autodel_svc.toggle()
            _, timer = await autodel_svc.get_settings()
            link_exp = await autodel_svc.get_link_expiry()
            await safe_edit(q.message, format_autodel_text(new_status, timer, link_exp), reply_markup=build_autodel_markup(new_status))
            return await q.answer(f"Auto-delete {'Enabled' if new_status else 'Disabled'}! ✓")

        if action == "timer":
            _, timer = await autodel_svc.get_settings()
            prompt_text = (
                "<b><blockquote>✦ 𝗦𝗘𝗧 𝗗𝗘𝗟𝗘𝗧𝗘 𝗧𝗜𝗠𝗘𝗥</blockquote></b>\n"
                f"<blockquote>›› ᴄᴜʀʀᴇɴᴛ ᴛɪᴍᴇʀ : <b>{convert_time(timer)}</b>\n"
                "›› Send a duration (e.g. <code>300</code>, <code>60m</code>, <code>1h</code>, <code>1day</code>) within 1 minute.</blockquote>"
            )
            await safe_edit(q.message, prompt_text, reply_markup=build_cancel_markup())
            await q.answer()
            asyncio.create_task(_handle_duration_prompt(uid, q.message, "timer"))
            return

        if action == "linkexpiry":
            status, timer = await autodel_svc.get_settings()
            link_exp = await autodel_svc.get_link_expiry()
            max_note = f" (max ≤ {convert_time(timer)})" if (status and timer > 0) else ""
            prompt_text = (
                "<b><blockquote>✦ 𝗦𝗘𝗧 𝗟𝗜𝗡𝗞 𝗘𝗫𝗣𝗜𝗥𝗬</blockquote></b>\n"
                f"<blockquote>›› ᴄᴜʀʀᴇɴᴛ ʟɪɴᴋ ᴇxᴘɪʀʏ : <b>{convert_time(link_exp)}</b>\n"
                f"›› Send a valid duration{max_note} within 1 minute.</blockquote>"
            )
            await safe_edit(q.message, prompt_text, reply_markup=build_cancel_markup())
            await q.answer()
            asyncio.create_task(_handle_duration_prompt(uid, q.message, "linkexpiry"))
            return

        if action == "cancelprompt":
            _cancel_user_prompt(uid, q.message.chat.id)
            status, timer = await autodel_svc.get_settings()
            link_exp = await autodel_svc.get_link_expiry()
            await safe_edit(q.message, format_autodel_text(status, timer, link_exp), reply_markup=build_autodel_markup(status))
            return await q.answer("Cancelled.")
    except Exception as e:
        logger.error(f"[autodel] Callback error on {action}: {e}")
        await q.answer(f"Error: {str(e)[:40]}", show_alert=True)


# ═══════════════════════════════════════════════════════════
#  LIFECYCLE HOOKS
# ═══════════════════════════════════════════════════════════

async def on_load(client: Client) -> None:
    global _worker_task
    if _worker_task is None or _worker_task.done():
        _worker_task = asyncio.create_task(_autodel_worker(client))
        logger.info("[autodel] Worker spawned.")


async def on_unload() -> None:
    global _worker_task, _worker_running
    _worker_running = False
    if _worker_task:
        _worker_task.cancel()
        try:
            await _worker_task
        except asyncio.CancelledError:
            pass
        _worker_task = None
        logger.info("[autodel] Worker stopped.")


init = on_load
shutdown = on_unload

__all__ = ["autodel_svc", "convert_time", "parse_timer", "on_load", "on_unload", "init", "shutdown"]
