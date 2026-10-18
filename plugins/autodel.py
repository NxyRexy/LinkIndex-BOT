#┌─ 𝗥𝗘𝗫𝗬 𝗜𝗡𝗧𝗘𝗥𝗡𝗔𝗟 ──────────────────────────────┐
#│  ʙᴀsᴇ ᴀʀᴄʜɪᴛᴇᴄᴛᴜʀᴇ • sᴄᴀʟᴇ ʀᴇᴀᴅʏ              │
#│  ᴘʀᴏᴅᴜᴄᴛɪᴏɴ ʀᴇғᴀᴄᴛᴏʀ ᴄᴏᴍᴘʟᴇᴛᴇ ʙʏ @NyxRexy     │
#└──────────────────────────────────────────┘

# ==================== REXY V14 PRO — AUTO-DELETE MANAGEMENT CONTROL PLANE ====================

from __future__ import annotations

import asyncio
import collections
from collections import defaultdict
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import datetime, timedelta
import html
import logging
import re
import secrets
import time
from typing import Any, Callable, Optional, Tuple, Union

import pytz
from pymongo.errors import OperationFailure, PyMongoError, ServerSelectionTimeoutError
from pyrogram import Client, filters
from pyrogram.enums import ButtonStyle, ChatAction, ParseMode
from pyrogram.errors import (
    ChatWriteForbidden,
    FloodWait,
    MessageAuthorRequired,
    MessageIdInvalid,
    MessageNotModified,
    PeerIdInvalid,
    UserIsBlocked,
)
from pyrogram.types import (
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
)

from config import Config
from helper.database import SHADOWEDTOMB
from plugins.admin import (
    _admin_or_sudo_filter,
    _sudo_filter,
    admin_svc,
    close_btn as admin_close_btn,
    get_loading_text,
    safe_delete_message,
    safe_edit,
    safe_get_user,
)

logger = logging.getLogger(__name__)


# ═══════════════════════════════════════════════════════════
#  | 1. TYPED MODELS & DATA CLASSES |
# ═══════════════════════════════════════════════════════════

@dataclass(slots=True)
class AutodelSettings:
    enabled: bool
    timer_seconds: int

    @property
    def formatted_timer(self) -> str:
        return convert_time(self.timer_seconds)


@dataclass
class AutodelMetrics:
    jobs_processed: int = 0
    messages_deleted: int = 0
    failures: int = 0
    flood_waits: int = 0
    cache_hits: int = 0
    cache_misses: int = 0


metrics = AutodelMetrics()


# ═══════════════════════════════════════════════════════════
#  | 2. GLOBAL STATE, CONSTANTS & CONCURRENCY CONTROLS |
# ═══════════════════════════════════════════════════════════

_config_lock: asyncio.Lock = asyncio.Lock()
_config_generation: int = 0
_worker_task: Optional[asyncio.Task] = None
_worker_running: bool = False
_telegram_delete_sem: asyncio.Semaphore = asyncio.Semaphore(10)

_prompt_meta_lock: asyncio.Lock = asyncio.Lock()
_active_user_prompts: dict[int, asyncio.Task] = {}

AUTODEL_PIC: str = "https://iili.io/nwf9Hmu.jpg"
MIN_TIMER_SECONDS: int = 10
MAX_TIMER_SECONDS: int = 2592000  # 30 days


# ═══════════════════════════════════════════════════════════
#  | 3. RESILIENT TELEGRAM API & UI WRAPPERS |
# ═══════════════════════════════════════════════════════════

def retry_on_flood(max_attempts: int = 3, max_wait: float = 30.0):
    def decorator(func: Callable):
        async def wrapper(*args, **kwargs):
            attempts = 0
            total_slept = 0.0
            while attempts < max_attempts:
                try:
                    return await func(*args, **kwargs)
                except FloodWait as e:
                    attempts += 1
                    metrics.flood_waits += 1
                    sleep_time = float(e.value)
                    wait_dur = sleep_time + (secrets.randbelow(100) / 100.0)
                    total_slept += wait_dur
                    if total_slept > max_wait:
                        logger.warning(f"[autodel] FloodWait threshold {max_wait}s exceeded in {func.__name__}")
                        raise
                    await asyncio.sleep(wait_dur)
                except (MessageNotModified, MessageIdInvalid, ChatWriteForbidden, UserIsBlocked, PeerIdInvalid):
                    return None
                except Exception as exc:
                    logger.error(f"[autodel] API failure in {func.__name__}: {exc}")
                    raise
            return None
        return wrapper
    return decorator


@retry_on_flood(max_attempts=2, max_wait=10.0)
async def safe_chat_action(client: Client, chat_id: int, action: ChatAction = ChatAction.TYPING) -> None:
    try:
        res = client.send_chat_action(chat_id, action)
        if asyncio.iscoroutine(res) or hasattr(res, "__await__"):
            await res
    except FloodWait:
        raise
    except Exception:
        pass


@retry_on_flood(max_attempts=3, max_wait=30.0)
async def safe_reply_photo(
    client: Client,
    chat_id: int,
    photo: str,
    caption: str,
    reply_markup: Optional[InlineKeyboardMarkup] = None,
    reply_to_message_id: Optional[int] = None,
) -> Optional[Message]:
    try:
        return await client.send_photo(
            chat_id=chat_id,
            photo=photo,
            caption=caption,
            reply_markup=reply_markup,
            reply_to_message_id=reply_to_message_id,
            parse_mode=ParseMode.HTML,
        )
    except FloodWait:
        raise
    except Exception as e:
        logger.warning(f"[autodel] safe_reply_photo failed: {e}. Falling back to text.")
        try:
            return await client.send_message(
                chat_id=chat_id,
                text=caption,
                reply_markup=reply_markup,
                reply_to_message_id=reply_to_message_id,
                parse_mode=ParseMode.HTML,
                disable_web_page_preview=True,
            )
        except FloodWait:
            raise
        except Exception as e2:
            logger.error(f"[autodel] Fallback text message failed: {e2}")
            return None


def close_btn() -> InlineKeyboardMarkup:
    """Builds standard close button matching admin, ban, token, and premium controls."""
    return InlineKeyboardMarkup([[InlineKeyboardButton("Cʟᴏsᴇ", callback_data="autodel:close:root:none", style=ButtonStyle.DANGER)]])


async def respond_with_error(message: Message, error_msg: str) -> None:
    """Renders standardized error card matching system signatures."""
    await safe_edit(
        message,
        f"<b>[ ✗ ] Eʀʀᴏʀ:</b> <code>{html.escape(str(error_msg))}</code>",
        reply_markup=close_btn(),
    )


# ═══════════════════════════════════════════════════════════
#  | 4. TIME PARSING & FORMATTING UTILITIES |
# ═══════════════════════════════════════════════════════════

def convert_time(duration_seconds: int) -> str:
    """Formats seconds into readable human-friendly small-caps period string."""
    if duration_seconds <= 0:
        return "0 Sᴇᴄᴏɴᴅ"

    periods = [
        ('Yᴇᴀʀ', 60 * 60 * 24 * 365),
        ('Mᴏɴᴛʜ', 60 * 60 * 24 * 30),
        ('Dᴀʏ', 60 * 60 * 24),
        ('Hᴏᴜʀ', 60 * 60),
        ('Mɪɴᴜᴛᴇ', 60),
        ('Sᴇᴄᴏɴᴅ', 1),
    ]

    parts: list[str] = []
    rem = duration_seconds
    for period_name, period_seconds in periods:
        if rem >= period_seconds:
            num_periods = rem // period_seconds
            rem %= period_seconds
            parts.append(f"{num_periods} {period_name}{'s' if num_periods > 1 else ''}")

    if not parts:
        return "0 Sᴇᴄᴏɴᴅ"
    if len(parts) == 1:
        return parts[0]
    return ', '.join(parts[:-1]) + ' ᴀɴᴅ ' + parts[-1]


def parse_timer(text: str) -> Optional[int]:
    """
    Parses flexible timer inputs like:
    10, 10s, 10sec, 60min, 1h, 1day, 24h, 1month.
    Returns integer seconds or None.
    """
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
    elif unit in ("m", "min", "mins", "minute", "minutes"):
        return val * 60
    elif unit in ("h", "hr", "hrs", "hour", "hours"):
        return val * 3600
    elif unit in ("d", "day", "days"):
        return val * 86400
    elif unit in ("w", "wk", "wks", "week", "weeks"):
        return val * 604800
    elif unit in ("mo", "mon", "month", "months"):
        return val * 2592000
    elif unit in ("y", "yr", "year", "years"):
        return val * 31536000

    return None


# ═══════════════════════════════════════════════════════════
#  | 5. HARDENED SERVICE LAYER (CONTROL PLANE) |
# ═══════════════════════════════════════════════════════════

class AutoDeleteService:
    """
    Production-grade Auto-Delete Service managing settings,
    generation tracking, and serialized updates.
    """
    def __init__(self) -> None:
        self._cache_status: Optional[bool] = None
        self._cache_timer: Optional[int] = None
        self._cache_link_expiry: Optional[int] = None
        self._ts: float = 0.0
        self._ttl: float = 30.0
        self._lock: asyncio.Lock = asyncio.Lock()

    async def get_settings(self) -> Tuple[bool, int]:
        """
        Retrieves current auto-delete status and timer seconds.
        Uses generation-tracked cache with fallback to MongoDB.
        Guarantees stale DB reads cannot poison cache after concurrent mutations,
        and avoids recursive lock re-acquisition deadlocks.
        """
        while True:
            now = time.monotonic()
            async with self._lock:
                if self._cache_status is not None and self._cache_timer is not None and (now - self._ts < self._ttl):
                    metrics.cache_hits += 1
                    return self._cache_status, self._cache_timer

            metrics.cache_misses += 1

            # Snapshot generation BEFORE triggering DB read
            gen_before = _config_generation

            try:
                status, timer = await asyncio.gather(
                    SHADOWEDTOMB.get_auto_delete(),
                    SHADOWEDTOMB.get_del_timer(),
                )
            except Exception as exc:
                logger.error(f"[autodel.svc] get_settings error: {exc}")
                async with self._lock:
                    if self._cache_status is not None and self._cache_timer is not None:
                        return self._cache_status, self._cache_timer
                raise

            async with self._lock:
                # If a mutation occurred during the DB read, discard this stale snapshot
                if gen_before != _config_generation:
                    if self._cache_status is not None and self._cache_timer is not None:
                        return self._cache_status, self._cache_timer
                    # Loop iteratively to fetch fresh DB values from outside the lock
                    continue

                self._cache_status = status
                self._cache_timer = timer
                self._ts = time.monotonic()

            return status, timer

    async def get_link_expiry(self) -> int:
        """Retrieves dynamic invite link expiration seconds."""
        now = time.monotonic()
        async with self._lock:
            if self._cache_link_expiry is not None and (now - self._ts < self._ttl):
                return self._cache_link_expiry

        try:
            exp = await SHADOWEDTOMB.get_link_expiry()
        except Exception as exc:
            logger.error(f"[autodel.svc] get_link_expiry error: {exc}")
            exp = 600

        async with self._lock:
            self._cache_link_expiry = exp

        return exp

    def invalidate(self) -> None:
        self._cache_status = None
        self._cache_timer = None
        self._cache_link_expiry = None
        self._ts = 0.0

    async def set_enabled(self, enabled: bool) -> bool:
        """
        Atomically sets global auto-delete status under configuration lock
        and increments configuration generation.
        """
        global _config_generation

        async with _config_lock:
            await SHADOWEDTOMB.set_auto_delete(enabled)
            _config_generation += 1

            async with self._lock:
                self._cache_status = enabled
                self._ts = time.monotonic()

            logger.info(f"[autodel.audit] action=SET_ENABLED enabled={enabled} gen={_config_generation}")
            return enabled

    async def toggle(self) -> bool:
        """
        Atomically toggles global auto-delete status under configuration lock.
        Reads current status, inverts, persists to database, advances configuration
        generation, and updates cache atomically while holding _config_lock.
        Returns: new_status: bool
        """
        global _config_generation

        async with _config_lock:
            async with self._lock:
                status = self._cache_status

            if status is None:
                try:
                    status = await SHADOWEDTOMB.get_auto_delete()
                except Exception as exc:
                    logger.error(f"[autodel.svc] toggle read error: {exc}")
                    raise

            new_status = not status
            try:
                await SHADOWEDTOMB.set_auto_delete(new_status)
            except Exception as exc:
                logger.error(f"[autodel.svc] toggle write error: {exc}")
                raise

            _config_generation += 1

            async with self._lock:
                self._cache_status = new_status
                self._ts = time.monotonic()

            logger.info(f"[autodel.audit] action=TOGGLE new_status={new_status} gen={_config_generation}")
            return new_status

    async def set_timer(self, timer_seconds: int) -> None:
        """
        Atomically sets global auto-delete timer under configuration lock.
        """
        global _config_generation

        if timer_seconds < MIN_TIMER_SECONDS or timer_seconds > MAX_TIMER_SECONDS:
            raise ValueError(
                f"Timer out of range: must be between {MIN_TIMER_SECONDS}s and {convert_time(MAX_TIMER_SECONDS)}"
            )

        async with _config_lock:
            await SHADOWEDTOMB.set_del_timer(timer_seconds)
            _config_generation += 1

            async with self._lock:
                self._cache_timer = timer_seconds
                self._ts = time.monotonic()

            logger.info(f"[autodel.audit] action=SET_TIMER seconds={timer_seconds}")

    async def set_link_expiry(self, expiry_seconds: int) -> None:
        """
        Atomically sets dynamic invite link expiration under configuration lock.
        """
        global _config_generation

        if expiry_seconds < MIN_TIMER_SECONDS or expiry_seconds > MAX_TIMER_SECONDS:
            raise ValueError(
                f"Expiry out of range: must be between {MIN_TIMER_SECONDS}s and {convert_time(MAX_TIMER_SECONDS)}"
            )

        async with _config_lock:
            await SHADOWEDTOMB.set_link_expiry(expiry_seconds)
            _config_generation += 1

            async with self._lock:
                self._cache_link_expiry = expiry_seconds
                self._ts = time.monotonic()

            logger.info(f"[autodel.audit] action=SET_LINK_EXPIRY seconds={expiry_seconds}")


autodel_svc = AutoDeleteService()


# ═══════════════════════════════════════════════════════════
#  | 6. STATEFUL CALLBACK SESSION ENGINE (DUAL-NONCE) |
# ═══════════════════════════════════════════════════════════

@dataclass(slots=True)
class AutodelSession:
    session_id: str
    nonce: str
    owner_id: int
    chat_id: int
    created_at: float = field(default_factory=time.monotonic)
    ttl: float = 300.0
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)

    def is_expired(self) -> bool:
        return (time.monotonic() - self.created_at) > self.ttl


class AutodelSessionEngine:
    """
    Cryptographic session manager with 64-bit entropy nonces.
    Guarantees authorization before nonce consumption and prevents replay races.
    """
    def __init__(self, capacity: int = 500) -> None:
        self._capacity: int = capacity
        self._sessions: collections.OrderedDict[str, AutodelSession] = collections.OrderedDict()
        self._lock: asyncio.Lock = asyncio.Lock()

    async def create_session(self, owner_id: int, chat_id: int, custom_ttl: float = 300.0) -> AutodelSession:
        sid = secrets.token_hex(8)
        nonce = secrets.token_hex(8)
        session = AutodelSession(
            session_id=sid,
            nonce=nonce,
            owner_id=owner_id,
            chat_id=chat_id,
            ttl=custom_ttl,
        )
        async with self._lock:
            self._sessions[sid] = session
            self._sessions.move_to_end(sid)
            if len(self._sessions) > self._capacity:
                self._sessions.popitem(last=False)
        return session

    async def get_session(self, sid: str) -> Optional[AutodelSession]:
        async with self._lock:
            session = self._sessions.get(sid)
            if session and session.is_expired():
                self._sessions.pop(sid, None)
                return None
            return session

    @asynccontextmanager
    async def session_context(
        self,
        cb: CallbackQuery,
        session_id: str,
        nonce: str,
        require_admin: bool = True,
    ):
        """
        Validates session, caller, admin authorization, and nonces.
        Holds session.lock across the entire transaction and atomically rotates the nonce
        upon entry, completely eliminating concurrent callback replay races.
        """
        session = await self.get_session(session_id)
        if not session or session.is_expired():
            if session:
                await self.invalidate(session_id)
            await cb.answer("ⓘ Sᴇssɪᴏɴ ᴇxᴘɪʀᴇᴅ ᴏʀ ɪɴᴠᴀʟɪᴅ. Pʟᴇᴀsᴇ ʀᴜɴ ᴛʜᴇ ᴄᴏᴍᴍᴀɴᴅ ᴀɢᴀɪɴ.", show_alert=True)
            yield None
            return

        user_id = cb.from_user.id if cb.from_user else 0
        if session.owner_id != user_id and user_id != Config.OWNER_ID:
            await cb.answer("🚫 Yᴏᴜ ᴀʀᴇ ɴᴏᴛ ᴀᴜᴛʜᴏʀɪᴢᴇᴅ ᴛᴏ ɪɴᴛᴇʀᴀᴄᴛ ᴡɪᴛʜ ᴛʜɪs ᴘᴀɴᴇʟ.", show_alert=True)
            yield None
            return

        if require_admin and user_id != Config.OWNER_ID and not await admin_svc.is_admin(user_id):
            await cb.answer("🚫 Aᴅᴍɪɴ ᴀᴜᴛʜᴏʀɪᴢᴀᴛɪᴏɴ ʀᴇǫᴜɪʀᴇᴅ.", show_alert=True)
            yield None
            return

        async with session.lock:
            if not secrets.compare_digest(session.nonce, nonce):
                await cb.answer("ⓘ Rᴇᴘʟᴀʏ ᴏʀ sᴛᴀʟᴇ ᴀᴄᴛɪᴏɴ ʀᴇᴊᴇᴄᴛᴇᴅ.", show_alert=True)
                yield None
                return

            # Atomically burn and rotate nonce inside lock before processing
            session.nonce = secrets.token_hex(8)
            yield session

    async def invalidate(self, sid: str) -> None:
        async with self._lock:
            self._sessions.pop(sid, None)

    async def cleanup(self) -> None:
        async with self._lock:
            expired = [sid for sid, s in self._sessions.items() if s.is_expired()]
            for sid in expired:
                self._sessions.pop(sid, None)


session_engine = AutodelSessionEngine()


# ═══════════════════════════════════════════════════════════
#  | 7. UI BUILDERS & MARKUP GENERATORS |
# ═══════════════════════════════════════════════════════════

def build_autodel_markup(session: Optional[AutodelSession], enabled: bool) -> InlineKeyboardMarkup:
    """Builds interactive control panel markup with session tokens."""
    btn_text = 'Dɪsᴀʙʟᴇ' if enabled else 'Eɴᴀʙʟᴇ'
    toggle_style = ButtonStyle.PRIMARY if enabled else ButtonStyle.DANGER

    if session:
        sid = session.session_id
        nonce = session.nonce
        return InlineKeyboardMarkup([
            [
                InlineKeyboardButton(btn_text, callback_data=f"autodel:toggle:{sid}:{nonce}", style=toggle_style),
                InlineKeyboardButton('Sᴇᴛ Dᴇʟ Tɪᴍᴇʀ', callback_data=f"autodel:timer:{sid}:{nonce}"),
            ],
            [
                InlineKeyboardButton('Sᴇᴛ Lɪɴᴋ Exᴘɪʀʏ', callback_data=f"autodel:linkexpiry:{sid}:{nonce}"),
                InlineKeyboardButton('Rᴇғʀᴇsʜ', callback_data=f"autodel:refresh:{sid}:{nonce}"),
            ],
            [
                InlineKeyboardButton('Cʟᴏsᴇ', callback_data=f"autodel:close:{sid}:{nonce}", style=ButtonStyle.DANGER),
            ],
        ])

    return InlineKeyboardMarkup([
        [
            InlineKeyboardButton(btn_text, callback_data="autodel:close:root:none", style=toggle_style),
            InlineKeyboardButton('Sᴇᴛ Dᴇʟ Tɪᴍᴇʀ', callback_data="autodel:close:root:none"),
        ],
        [
            InlineKeyboardButton('Sᴇᴛ Lɪɴᴋ Exᴘɪʀʏ', callback_data="autodel:close:root:none"),
            InlineKeyboardButton('Cʟᴏsᴇ', callback_data="autodel:close:root:none", style=ButtonStyle.DANGER),
        ],
    ])


def build_prompt_cancel_markup(sid: str, nonce: str) -> InlineKeyboardMarkup:
    """Builds cancel button for in-panel prompts."""
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("Cᴀɴᴄᴇʟ", callback_data=f"autodel:cancelprompt:{sid}:{nonce}", style=ButtonStyle.DANGER)]
    ])


def format_autodel_text(enabled: bool, timer_sec: int, link_exp_sec: int = 600) -> str:
    """Renders the settings panel caption matching system aesthetic standard."""
    mode_text = "<b>Eɴᴀʙʟᴇᴅ ✓</b>" if enabled else "<b>Dɪsᴀʙʟᴇᴅ ✗</b>"
    timer_str = convert_time(timer_sec)
    link_exp_str = convert_time(link_exp_sec)
    return (
        f"<b><blockquote>✦ 𝗔𝗨𝗧𝗢 𝗗𝗘𝗟𝗘𝗧𝗘 𝗦𝗘𝗧𝗧𝗜𝗡𝗚𝗦</blockquote></b>\n"
        f"<blockquote>›› ᴀᴜᴛᴏ ᴅᴇʟᴇᴛᴇ ᴍᴏᴅᴇ : {mode_text}</blockquote>\n"
        f"<blockquote>›› ᴅᴇʟᴇᴛᴇ ᴛɪᴍᴇʀ : <b>{timer_str}</b></blockquote>\n"
        f"<blockquote>›› ʟɪɴᴋ ᴇxᴘɪʀʏ : <b>{link_exp_str}</b></blockquote>\n"
        f"────────────────────\n"
        f"<b><blockquote>≡ ᴄʟɪᴄᴋ ʙᴇʟᴏᴡ ʙᴜᴛᴛᴏɴs ᴛᴏ ᴄʜᴀɴɢᴇ sᴇᴛᴛɪɴɢs</blockquote></b>"
    )


# ═══════════════════════════════════════════════════════════
#  | 8. RESILIENT BATCH DELETION ENGINE (WORKER) |
# ═══════════════════════════════════════════════════════════

async def _delete_chunk_resilient(
    client: Client,
    chat_id: int,
    chunk: list[int],
    lease_lost_event: Optional[asyncio.Event] = None,
) -> tuple[set[int], set[int]]:
    """
    Deletes a chunk of message IDs with zero message loss.
    Returns: (handled_ids: set[int], failed_ids: set[int])
    Handled IDs were successfully deleted or confirmed permanently gone (MessageIdInvalid).
    Failed IDs encountered transient errors (e.g. network/server drop) and must be retried.
    Immediately halts execution if lease_lost_event is set.
    """
    if not chunk:
        return set(), set()

    if lease_lost_event is not None and lease_lost_event.is_set():
        return set(), set(chunk)

    try:
        async with _telegram_delete_sem:
            await client.delete_messages(chat_id, chunk)
        await asyncio.sleep(0.3)
        return set(chunk), set()

    except FloodWait as e:
        logger.warning(f"[autodel.worker] FloodWait in chat {chat_id}: sleeping {e.value}s")
        slept = 0.0
        while slept < e.value:
            if lease_lost_event is not None and lease_lost_event.is_set():
                logger.warning(f"[autodel.worker] Lease lost during FloodWait in chat {chat_id}; aborting.")
                return set(), set(chunk)
            step = min(1.0, float(e.value) - slept)
            await asyncio.sleep(step)
            slept += step

        if lease_lost_event is not None and lease_lost_event.is_set():
            return set(), set(chunk)

        # Retry full chunk once after flood wait
        try:
            async with _telegram_delete_sem:
                await client.delete_messages(chat_id, chunk)
            return set(chunk), set()
        except Exception:
            pass

    except Exception as exc:
        logger.debug(f"[autodel.worker] Batch delete error for chat {chat_id}: {exc}")

    # Fallback: Partition chunk into smaller slices of 10 to bypass invalid message IDs
    handled_ids: set[int] = set()
    failed_ids: set[int] = set()

    sub_slices = [chunk[i:i + 10] for i in range(0, len(chunk), 10)]
    for idx, sub in enumerate(sub_slices):
        if lease_lost_event is not None and lease_lost_event.is_set():
            logger.warning(f"[autodel.worker] Lease lost during slice processing in chat {chat_id}; aborting.")
            for remaining_sub in sub_slices[idx:]:
                failed_ids.update(remaining_sub)
            break

        try:
            async with _telegram_delete_sem:
                await client.delete_messages(chat_id, sub)
            handled_ids.update(sub)
            await asyncio.sleep(0.1)
        except Exception:
            # Fallback to individual deletions for this 10-message slice
            for midx, mid in enumerate(sub):
                if lease_lost_event is not None and lease_lost_event.is_set():
                    logger.warning(f"[autodel.worker] Lease lost during individual delete in chat {chat_id}; aborting.")
                    failed_ids.update(sub[midx:])
                    break
                try:
                    async with _telegram_delete_sem:
                        await client.delete_messages(chat_id, mid)
                    handled_ids.add(mid)
                except (MessageIdInvalid, MessageNotModified):
                    # Message is already deleted / invalid on Telegram; mark handled
                    handled_ids.add(mid)
                except Exception as exc:
                    # Transient failure (network/timeout/server error); must retry
                    logger.debug(f"[autodel.worker] Transient delete failure for msg {mid}: {exc}")
                    failed_ids.add(mid)

    return handled_ids, failed_ids


async def _process_chat(
    client: Client,
    chat_id: int,
    msg_ids: list[int],
    lease_lost_event: Optional[asyncio.Event] = None,
) -> tuple[set[int], set[int]]:
    """Processes a single chat's deletions in batches of 100, returning (all_handled, all_failed)."""
    # Deduplicate message IDs preserving order
    unique_ids = list(dict.fromkeys(msg_ids))

    all_handled: set[int] = set()
    all_failed: set[int] = set()

    # Process ALL unique_ids in safe batches of 100 without dropping any
    for i in range(0, len(unique_ids), 100):
        if lease_lost_event is not None and lease_lost_event.is_set():
            logger.warning(f"[autodel.worker] Lease lost detected in chat {chat_id}; aborting further deletions.")
            all_failed.update(unique_ids[i:])
            break

        chunk = unique_ids[i:i + 100]
        handled, failed = await _delete_chunk_resilient(
            client, chat_id, chunk, lease_lost_event=lease_lost_event
        )
        all_handled.update(handled)
        all_failed.update(failed)

    return all_handled, all_failed


@asynccontextmanager
async def _lease_heartbeat(
    target: Union[list[Any], dict[Optional[str], list[Any]]],
    claim_token: Optional[str] = None,
    interval: float = 120.0,
    extend_seconds: int = 600,
):
    """
    Periodically extends MongoDB lease for actively processing jobs.
    Guarantees that long-running deletions (e.g. large backlogs, FloodWaits)
    never lose their lease while the worker is actively processing.
    Supports either a list of doc_ids with a claim_token or a mapping of
    {claim_token: [doc_ids]} for per-document token scoping.
    If any lease is overtaken by another worker (fencing token mismatch),
    immediately signals lease_lost_event so ongoing deletions halt without delay,
    and raises RuntimeError upon exiting the context.
    """
    if isinstance(target, dict):
        docs_by_token: dict[Optional[str], list[Any]] = target
    else:
        docs_by_token = {claim_token: list(target)}

    total_docs = sum(len(v) for v in docs_by_token.values())
    stop_event = asyncio.Event()
    lease_lost_event = asyncio.Event()

    if total_docs == 0:
        yield lease_lost_event
        return

    async def heartbeat_loop():
        while not stop_event.is_set():
            try:
                await asyncio.wait_for(stop_event.wait(), timeout=interval)
                break
            except asyncio.TimeoutError:
                try:
                    for tok, d_ids in list(docs_by_token.items()):
                        success = await SHADOWEDTOMB.extend_deletion_lease(
                            d_ids, claim_token=tok, extend_seconds=extend_seconds
                        )
                        if not success:
                            logger.error(
                                f"[autodel.worker] Fencing token mismatch! Lease lost or overtaken for {len(d_ids)} jobs (token={tok})."
                            )
                            lease_lost_event.set()
                            return
                    logger.debug(f"[autodel.worker] Extended lease for {total_docs} jobs by {extend_seconds}s")
                except Exception as exc:
                    logger.error(
                        f"[autodel.worker] Database error during lease renewal: {exc}. "
                        "Aborting deletions under lease uncertainty to guarantee zero split-brain execution."
                    )
                    lease_lost_event.set()
                    return

    heartbeat_task = asyncio.create_task(heartbeat_loop())
    try:
        yield lease_lost_event
    finally:
        stop_event.set()
        heartbeat_task.cancel()
        try:
            await heartbeat_task
        except asyncio.CancelledError:
            pass

    if lease_lost_event.is_set():
        raise RuntimeError("Claim lease was overtaken by another worker or could not be renewed.")


async def _process_and_ack_chat(
    client: Client, chat_id: int, jobs: list[dict]
) -> tuple[int, int]:
    """
    Executes resilient Telegram deletions for a chat and updates MongoDB job progress:
    - Fully handled jobs are acknowledged (permanently removed from MongoDB).
    - Partially handled jobs have their handled IDs pulled, and remaining failed IDs are rescheduled.
    - Completely failed jobs are released with a retry delay.
    - Employs active heartbeat lease renewal with claim fencing token while processing.
    - Immediately halts destructive deletions upon lease loss.
    - Scopes all database mutations strictly per-document claim_token.
    - Guarantees idempotent error handling without double-releasing progressed jobs.
    Returns: (handled_count, failed_count)
    """
    all_msg_ids: list[int] = []
    doc_ids: list[Any] = []
    docs_by_token: dict[Optional[str], list[Any]] = defaultdict(list)
    doc_to_token: dict[Any, Optional[str]] = {}

    for job in jobs:
        doc_id = job.get("_id")
        if doc_id is not None:
            doc_ids.append(doc_id)
            tok = job.get("claim_token")
            docs_by_token[tok].append(doc_id)
            doc_to_token[doc_id] = tok
        all_msg_ids.extend(job.get("message_ids", []))

    progressed_docs: set[Any] = set()

    try:
        # Run deletion under active lease heartbeat with claim fencing token
        async with _lease_heartbeat(docs_by_token, interval=120.0, extend_seconds=600) as lease_lost_event:
            handled_ids, failed_ids = await _process_chat(
                client, chat_id, all_msg_ids, lease_lost_event=lease_lost_event
            )

        completed_by_token: dict[Optional[str], list[Any]] = defaultdict(list)
        for job in jobs:
            doc_id = job.get("_id")
            if doc_id is None:
                continue

            tok = doc_to_token.get(doc_id)
            job_msgs = set(job.get("message_ids", []))
            job_failed = job_msgs.intersection(failed_ids)
            job_handled = job_msgs - job_failed

            if not job_failed:
                completed_by_token[tok].append(doc_id)
            else:
                # Partial failure: pull handled IDs from Mongo and reschedule failed IDs using job's specific claim_token
                await SHADOWEDTOMB.update_deletion_job_progress(
                    doc_id=doc_id,
                    handled_msg_ids=list(job_handled),
                    remaining_msg_ids=list(job_failed),
                    claim_token=tok,
                    retry_delay_seconds=60,
                )
                progressed_docs.add(doc_id)

        # Acknowledge fully completed jobs grouped by their claim_token
        for tok, c_doc_ids in completed_by_token.items():
            await SHADOWEDTOMB.acknowledge_deletions(c_doc_ids, claim_token=tok)
            progressed_docs.update(c_doc_ids)

        return len(handled_ids), len(failed_ids)

    except Exception as exc:
        logger.error(f"[autodel.worker] Unhandled failure processing chat {chat_id}: {exc}")
        # Only release documents that were NOT already progressed or acknowledged
        unprocessed_docs = [d for d in doc_ids if d not in progressed_docs]
        if unprocessed_docs:
            unproc_by_token: dict[Optional[str], list[Any]] = defaultdict(list)
            for d in unprocessed_docs:
                unproc_by_token[doc_to_token.get(d)].append(d)
            for tok, u_doc_ids in unproc_by_token.items():
                try:
                    await SHADOWEDTOMB.release_deletions(
                        u_doc_ids, claim_token=tok, retry_delay_seconds=60
                    )
                except Exception as r_exc:
                    logger.error(f"[autodel.worker] Failed releasing unprocessed jobs for chat {chat_id}: {r_exc}")
        raise


async def _autodel_worker(client: Client) -> None:
    """
    Persistent background worker polling due deletions from MongoDB.
    Uses claim -> process -> acknowledge/progress-update model to guarantee zero job/message loss.
    """
    global _worker_running
    _worker_running = True
    logger.info("[autodel.worker] Persistent auto-delete worker running.")

    while _worker_running:
        try:
            # Claim up to 50 jobs with generous 600s lease
            due_jobs = await SHADOWEDTOMB.claim_due_deletions(limit=50, lease_seconds=600)
            if due_jobs:
                chat_jobs = defaultdict(list)
                for job in due_jobs:
                    chat_id = job.get("chat_id")
                    if chat_id:
                        chat_jobs[chat_id].append(job)

                tasks = [
                    _process_and_ack_chat(client, chat_id, jobs)
                    for chat_id, jobs in chat_jobs.items()
                ]

                results = await asyncio.gather(*tasks, return_exceptions=True)

                total_deleted = 0
                total_failed = 0

                for res in results:
                    if isinstance(res, tuple):
                        total_deleted += res[0]
                        total_failed += res[1]
                    elif isinstance(res, Exception):
                        logger.error(f"[autodel.worker] Chat deletion task failed: {res}")
                        total_failed += 1

                metrics.jobs_processed += len(due_jobs)
                metrics.messages_deleted += total_deleted
                metrics.failures += total_failed

                logger.info(
                    f"[autodel.worker] Processed {len(due_jobs)} jobs across {len(chat_jobs)} chats "
                    f"| Deleted: {total_deleted} | Failed: {total_failed}"
                )

        except asyncio.CancelledError:
            logger.info("[autodel.worker] Worker received cancellation. Shutting down gracefully.")
            break
        except Exception as e:
            logger.error(f"[autodel.worker] Unexpected error in worker loop: {e}", exc_info=True)

        try:
            await asyncio.sleep(10.0)
        except asyncio.CancelledError:
            break

    _worker_running = False


# ═══════════════════════════════════════════════════════════
#  | 9. INTERACTIVE PROMPT ENGINE |
# ═══════════════════════════════════════════════════════════

_pending_prompt_futures: dict[tuple[int, int], asyncio.Future[Message]] = {}


@Client.on_message(filters.text & ~filters.bot, group=-5)
async def _autodel_prompt_input_listener(client: Client, message: Message) -> None:
    """Captures interactive user replies to autodel configuration prompts."""
    uid = message.from_user.id if message.from_user else 0
    if not uid:
        return
    key = (message.chat.id, uid)
    fut = _pending_prompt_futures.get(key)
    if fut and not fut.done():
        fut.set_result(message)
        message.stop_propagation()


async def _wait_for_user_input(uid: int, chat_id: int, timeout: int = 60) -> Optional[Message]:
    """Awaits user's text message response without sending any separate prompt message."""
    key = (chat_id, uid)
    loop = asyncio.get_running_loop()

    prev_fut = _pending_prompt_futures.pop(key, None)
    if prev_fut and not prev_fut.done():
        prev_fut.cancel()

    fut = loop.create_future()
    _pending_prompt_futures[key] = fut

    try:
        return await asyncio.wait_for(fut, timeout=timeout)
    finally:
        _pending_prompt_futures.pop(key, None)


async def _handle_timer_prompt(client: Client, uid: int, panel_msg: Message, session: AutodelSession) -> None:
    """Handles timer configuration prompt with in-panel editing."""
    async with _prompt_meta_lock:
        existing_task = _active_user_prompts.get(uid)
        if existing_task and not existing_task.done():
            existing_task.cancel()
        _active_user_prompts[uid] = asyncio.current_task()

    try:
        user_msg = await _wait_for_user_input(uid, panel_msg.chat.id, timeout=60)
        if not user_msg or not user_msg.text:
            return

        # Cleanly delete user message to prevent chat spam
        try:
            await user_msg.delete()
        except Exception:
            pass

        if user_msg.text.strip().lower() in ("/cancel", "cancel"):
            status, timer = await autodel_svc.get_settings()
            link_expiry = await autodel_svc.get_link_expiry()
            await safe_edit(
                panel_msg,
                format_autodel_text(status, timer, link_expiry),
                reply_markup=build_autodel_markup(session, status),
            )
            return

        new_timer = parse_timer(user_msg.text)
        if new_timer is not None and MIN_TIMER_SECONDS <= new_timer <= MAX_TIMER_SECONDS:
            await autodel_svc.set_timer(new_timer)
            current_link_expiry = await autodel_svc.get_link_expiry()
            if current_link_expiry > new_timer:
                await autodel_svc.set_link_expiry(new_timer)
                link_expiry = new_timer
            else:
                link_expiry = current_link_expiry
            status, _ = await autodel_svc.get_settings()
            await safe_edit(
                panel_msg,
                format_autodel_text(status, new_timer, link_expiry),
                reply_markup=build_autodel_markup(session, status),
            )
        else:
            err_text = (
                f"<b><blockquote>[ ✗ ] 𝗜𝗡𝗩𝗔𝗟𝗜𝗗 𝗧𝗜𝗠𝗘𝗥</blockquote></b>\n"
                f"<blockquote>›› ᴘʟᴇᴀsᴇ sᴇɴᴅ ᴀ ᴠᴀʟɪᴅ ᴅᴜʀᴀᴛɪᴏɴ ʙᴇᴛᴡᴇᴇɴ {MIN_TIMER_SECONDS}s ᴀɴᴅ {convert_time(MAX_TIMER_SECONDS)}.</blockquote>\n"
                f"<blockquote>›› ᴇxᴀᴍᴘʟᴇs: <code>300</code>, <code>60min</code>, <code>1h</code>, <code>1day</code></blockquote>\n"
                f"────────────────────\n"
                f"<b><blockquote>≡ ᴄʟɪᴄᴋ ʙᴇʟᴏᴡ ᴛᴏ ʀᴇᴛᴜʀɴ ᴛᴏ sᴇᴛᴛɪɴɢs</blockquote></b>"
            )
            await safe_edit(
                panel_msg,
                err_text,
                reply_markup=build_prompt_cancel_markup(session.session_id, session.nonce),
            )

    except asyncio.TimeoutError:
        status, timer = await autodel_svc.get_settings()
        link_expiry = await autodel_svc.get_link_expiry()
        await safe_edit(
            panel_msg,
            format_autodel_text(status, timer, link_expiry),
            reply_markup=build_autodel_markup(session, status),
        )
    except asyncio.CancelledError:
        pass
    except Exception as exc:
        logger.error(f"[autodel] Prompt execution error: {exc}")
    finally:
        async with _prompt_meta_lock:
            if _active_user_prompts.get(uid) is asyncio.current_task():
                _active_user_prompts.pop(uid, None)


async def _handle_link_expiry_prompt(client: Client, uid: int, panel_msg: Message, session: AutodelSession) -> None:
    """Handles invite link expiry configuration prompt with in-panel editing."""
    async with _prompt_meta_lock:
        existing_task = _active_user_prompts.get(uid)
        if existing_task and not existing_task.done():
            existing_task.cancel()
        _active_user_prompts[uid] = asyncio.current_task()

    try:
        user_msg = await _wait_for_user_input(uid, panel_msg.chat.id, timeout=60)
        if not user_msg or not user_msg.text:
            return

        # Cleanly delete user message to prevent chat spam
        try:
            await user_msg.delete()
        except Exception:
            pass

        if user_msg.text.strip().lower() in ("/cancel", "cancel"):
            status, timer = await autodel_svc.get_settings()
            link_expiry = await autodel_svc.get_link_expiry()
            await safe_edit(
                panel_msg,
                format_autodel_text(status, timer, link_expiry),
                reply_markup=build_autodel_markup(session, status),
            )
            return

        status, timer = await autodel_svc.get_settings()
        new_expiry = parse_timer(user_msg.text)
        max_allowed_expiry = timer if (status and timer > 0) else MAX_TIMER_SECONDS

        if new_expiry is not None and MIN_TIMER_SECONDS <= new_expiry <= max_allowed_expiry:
            await autodel_svc.set_link_expiry(new_expiry)
            await safe_edit(
                panel_msg,
                format_autodel_text(status, timer, new_expiry),
                reply_markup=build_autodel_markup(session, status),
            )
        elif new_expiry is not None and new_expiry > max_allowed_expiry:
            err_text = (
                f"<b><blockquote>[ ✗ ] 𝗜𝗡𝗩𝗔𝗟𝗜𝗗 𝗟𝗜𝗡𝗞 𝗘𝗫𝗣𝗜𝗥𝗬</blockquote></b>\n"
                f"<blockquote>›› ʟɪɴᴋ ᴇxᴘɪʀʏ ᴄᴀɴɴᴏᴛ ᴇxᴄᴇᴇᴅ ᴛʜᴇ ᴅᴇʟᴇᴛᴇ ᴛɪᴍᴇʀ (<b>{convert_time(timer)}</b>).</blockquote>\n"
                f"<blockquote>›› ᴘʟᴇᴀsᴇ sᴇɴᴅ ᴀ ᴅᴜʀᴀᴛɪᴏɴ ≤ <b>{convert_time(timer)}</b>.</blockquote>\n"
                f"────────────────────\n"
                f"<b><blockquote>≡ ᴄʟɪᴄᴋ ʙᴇʟᴏᴡ ᴛᴏ ʀᴇᴛᴜʀɴ ᴛᴏ sᴇᴛᴛɪɴɢs</blockquote></b>"
            )
            await safe_edit(
                panel_msg,
                err_text,
                reply_markup=build_prompt_cancel_markup(session.session_id, session.nonce),
            )
        else:
            limit_str = convert_time(max_allowed_expiry)
            err_text = (
                f"<b><blockquote>[ ✗ ] 𝗜𝗡𝗩𝗔𝗟𝗜𝗗 𝗗𝗨𝗥𝗔𝗧𝗜𝗢𝗡</blockquote></b>\n"
                f"<blockquote>›› ᴘʟᴇᴀsᴇ sᴇɴᴅ ᴀ ᴠᴀʟɪᴅ ᴅᴜʀᴀᴛɪᴏɴ ʙᴇᴛᴡᴇᴇɴ {MIN_TIMER_SECONDS}s ᴀɴᴅ {limit_str}.</blockquote>\n"
                f"<blockquote>›› ᴇxᴀᴍᴘʟᴇs: <code>300</code>, <code>10min</code>, <code>1h</code>, <code>1day</code></blockquote>\n"
                f"────────────────────\n"
                f"<b><blockquote>≡ ᴄʟɪᴄᴋ ʙᴇʟᴏᴡ ᴛᴏ ʀᴇᴛᴜʀɴ ᴛᴏ sᴇᴛᴛɪɴɢs</blockquote></b>"
            )
            await safe_edit(
                panel_msg,
                err_text,
                reply_markup=build_prompt_cancel_markup(session.session_id, session.nonce),
            )

    except asyncio.TimeoutError:
        status, timer = await autodel_svc.get_settings()
        link_expiry = await autodel_svc.get_link_expiry()
        await safe_edit(
            panel_msg,
            format_autodel_text(status, timer, link_expiry),
            reply_markup=build_autodel_markup(session, status),
        )
    except asyncio.CancelledError:
        pass
    except Exception as exc:
        logger.error(f"[autodel] Link expiry prompt error: {exc}")
    finally:
        async with _prompt_meta_lock:
            if _active_user_prompts.get(uid) is asyncio.current_task():
                _active_user_prompts.pop(uid, None)


# ═══════════════════════════════════════════════════════════
#  | 10. COMMAND HANDLERS |
# ═══════════════════════════════════════════════════════════

@Client.on_message(filters.command(["autodel", "autodelete"]) & filters.private & _admin_or_sudo_filter())
async def cmd_autodel(client: Client, message: Message) -> None:
    user_id = message.from_user.id if message.from_user else 0

    await safe_chat_action(client, message.chat.id)

    try:
        status, timer = await autodel_svc.get_settings()
        link_expiry = await autodel_svc.get_link_expiry()
        session = await session_engine.create_session(
            owner_id=user_id,
            chat_id=message.chat.id,
        )

        await safe_reply_photo(
            client,
            message.chat.id,
            photo=AUTODEL_PIC,
            caption=format_autodel_text(status, timer, link_expiry),
            reply_markup=build_autodel_markup(session, status),
            reply_to_message_id=message.id,
        )

    except Exception as e:
        logger.error(f"[autodel] cmd_autodel error: {e}", exc_info=True)
        await respond_with_error(message, f"Failed initializing panel: {str(e)[:50]}")


# ═══════════════════════════════════════════════════════════
#  | 11. UNIFIED CALLBACK QUERY DISPATCHER |
# ═══════════════════════════════════════════════════════════

@Client.on_callback_query(filters.regex(r"^autodel:(toggle|timer|linkexpiry|refresh|close|cancelprompt):"))
async def autodel_unified_callback_dispatcher(bot: Client, q: CallbackQuery) -> None:
    parts = q.data.split(":")
    if len(parts) < 4:
        return await q.answer("Malformed callback payload.", show_alert=True)

    action = parts[1]
    sid = parts[2]
    nonce = parts[3]

    # 1. Root Close: verify authorization before deletion
    if action == "close" and (sid == "root" or not sid):
        user_id = q.from_user.id if q.from_user else 0
        is_admin = (user_id == Config.OWNER_ID) or await admin_svc.is_admin(user_id)
        if not is_admin:
            msg = q.message
            is_owner = False
            if msg and msg.reply_to_message and msg.reply_to_message.from_user:
                is_owner = (user_id == msg.reply_to_message.from_user.id)
            if not is_owner:
                return await q.answer("ⓘ Yᴏᴜ ᴄᴀɴɴᴏᴛ ᴄʟᴏsᴇ ᴛʜɪs ᴘᴀɴᴇʟ.", show_alert=True)
        await q.answer()
        return await safe_delete_message(q)

    # 2. Session Context with atomic nonce rotation
    async with session_engine.session_context(
        q,
        sid,
        nonce,
        require_admin=True,
    ) as session:
        if not session:
            return

        try:
            if action == "refresh":
                autodel_svc.invalidate()
                status, timer = await autodel_svc.get_settings()
                link_expiry = await autodel_svc.get_link_expiry()
                await safe_edit(
                    q.message,
                    format_autodel_text(status, timer, link_expiry),
                    reply_markup=build_autodel_markup(session, status),
                )
                await q.answer("⟳ Rᴇғʀᴇsʜᴇᴅ.", show_alert=False)

            elif action == "toggle":
                new_status = await autodel_svc.toggle()
                _, timer = await autodel_svc.get_settings()
                link_expiry = await autodel_svc.get_link_expiry()
                await safe_edit(
                    q.message,
                    format_autodel_text(new_status, timer, link_expiry),
                    reply_markup=build_autodel_markup(session, new_status),
                )
                await q.answer(f"Auto-delete {'Enabled' if new_status else 'Disabled'}! ✓")

            elif action == "timer":
                status, timer = await autodel_svc.get_settings()
                timer_str = convert_time(timer)
                prompt_text = (
                    "<b><blockquote>✦ 𝗦𝗘𝗧 𝗗𝗘𝗟𝗘𝗧𝗘 𝗧𝗜𝗠𝗘𝗥</blockquote></b>\n"
                    f"<blockquote>›› ᴄᴜʀʀᴇɴᴛ ᴛɪᴍᴇʀ : <b>{timer_str}</b></blockquote>\n"
                    "<blockquote>›› sᴇɴᴅ ᴀ ᴠᴀʟɪᴅ ᴅᴜʀᴀᴛɪᴏɴ (ᴇ.ɢ. <code>300</code>, <code>60m</code>, <code>1h</code>, <code>1day</code>) ɪɴ ᴄʜᴀᴛ ᴡɪᴛʜɪɴ 1 ᴍɪɴᴜᴛᴇ.</blockquote>\n"
                    "────────────────────\n"
                    "<b><blockquote>≡ ᴄʟɪᴄᴋ ʙᴇʟᴏᴡ ᴛᴏ ᴄᴀɴᴄᴇʟ</blockquote></b>"
                )
                await safe_edit(
                    q.message,
                    prompt_text,
                    reply_markup=build_prompt_cancel_markup(session.session_id, session.nonce),
                )
                await q.answer()
                uid = q.from_user.id
                asyncio.create_task(_handle_timer_prompt(bot, uid, q.message, session))

            elif action == "linkexpiry":
                status, timer = await autodel_svc.get_settings()
                link_expiry = await autodel_svc.get_link_expiry()
                expiry_str = convert_time(link_expiry)
                max_note = f" (ᴍᴀx ≤ {convert_time(timer)})" if (status and timer > 0) else ""
                prompt_text = (
                    "<b><blockquote>✦ 𝗦𝗘𝗧 𝗟𝗜𝗡𝗞 𝗘𝗫𝗣𝗜𝗥𝗬</blockquote></b>\n"
                    f"<blockquote>›› ᴄᴜʀʀᴇɴᴛ ʟɪɴᴋ ᴇxᴘɪʀʏ : <b>{expiry_str}</b></blockquote>\n"
                    f"<blockquote>›› sᴇɴᴅ ᴀ ᴠᴀʟɪᴅ ᴅᴜʀᴀᴛɪᴏɴ{max_note} ɪɴ ᴄʜᴀᴛ ᴡɪᴛʜɪɴ 1 ᴍɪɴᴜᴛᴇ.</blockquote>\n"
                    "────────────────────\n"
                    "<b><blockquote>≡ ᴄʟɪᴄᴋ ʙᴇʟᴏᴡ ᴛᴏ ᴄᴀɴᴄᴇʟ</blockquote></b>"
                )
                await safe_edit(
                    q.message,
                    prompt_text,
                    reply_markup=build_prompt_cancel_markup(session.session_id, session.nonce),
                )
                await q.answer()
                uid = q.from_user.id
                asyncio.create_task(_handle_link_expiry_prompt(bot, uid, q.message, session))

            elif action == "cancelprompt":
                async with _prompt_meta_lock:
                    existing_task = _active_user_prompts.pop(q.from_user.id, None)
                    if existing_task and not existing_task.done():
                        existing_task.cancel()
                key = (q.message.chat.id, q.from_user.id)
                fut = _pending_prompt_futures.pop(key, None)
                if fut and not fut.done():
                    fut.cancel()

                status, timer = await autodel_svc.get_settings()
                link_expiry = await autodel_svc.get_link_expiry()
                await safe_edit(
                    q.message,
                    format_autodel_text(status, timer, link_expiry),
                    reply_markup=build_autodel_markup(session, status),
                )
                await q.answer("Cᴀɴᴄᴇʟʟᴇᴅ. ✓", show_alert=False)

            elif action == "close":
                await session_engine.invalidate(session.session_id)
                await q.answer()
                await safe_delete_message(q)

            else:
                await q.answer("Uɴᴋɴᴏᴡɴ ᴀᴄᴛɪᴏɴ.", show_alert=True)

        except Exception as e:
            logger.error(f"[autodel.cb] Dispatcher exception on action {action}: {e}", exc_info=True)
            await q.answer(f"Action failed: {str(e)[:40]}", show_alert=True)


# ═══════════════════════════════════════════════════════════
#  | 12. LIFECYCLE HOOKS & PERSISTENCE ENGINE |
# ═══════════════════════════════════════════════════════════

async def on_load(client: Client) -> None:
    """Starts the persistent background worker on bot startup (loader hook)."""
    global _worker_task
    if _worker_task is None or _worker_task.done():
        _worker_task = asyncio.create_task(_autodel_worker(client))
        logger.info("[autodel] Persistent auto-delete worker spawned.")


async def on_unload() -> None:
    """Gracefully terminates background workers on bot shutdown (loader hook)."""
    global _worker_task, _worker_running
    _worker_running = False
    if _worker_task:
        _worker_task.cancel()
        try:
            await _worker_task
        except asyncio.CancelledError:
            pass
        _worker_task = None
        logger.info("[autodel] Persistent auto-delete worker stopped.")


# Aliases for dual startup convention
init = on_load
shutdown = on_unload

__all__ = ["autodel_svc", "on_load", "on_unload", "init", "shutdown"]
