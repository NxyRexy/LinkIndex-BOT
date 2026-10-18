# © 𝟸𝟶𝟸𝟼 Rᴇxʏ (@NyxRexy)
# Licensed under the REXY V14-Pro Proprietary License.
# Unauthorized use, redistribution, or commercial deployment is prohibited.
# Reverse engineering or attempting to replicate the core logic is prohibited.

#┌─ 𝗥𝗘𝗫𝗬 𝗜𝗡𝗧𝗘𝗥𝗡𝗔𝗟 ────────────────────────────────────────┐
#│  ʙᴀɴ ᴄᴏɴᴛʀᴏʟ ᴘʟᴀɴᴇ ᴠ𝟼 • ᴘʀᴏᴅᴜᴄᴛɪᴏɴ ᴄᴏʀᴇ                 │
#│  ᴀʀᴄʜɪᴛᴇᴄᴛᴜʀᴇ ʀᴇғᴀᴄᴛᴏʀ ʙʏ @NyxRexy                      │
#└────────────────────────────────────────────────────────┘

# ==================== REXY V14 PRO — BAN SYSTEM V6 ====================

from __future__ import annotations

import os
import re
import html
import time
import secrets
import asyncio
import logging
import collections
from dataclasses import dataclass, field
from typing import Optional, List, Dict, Tuple, Set, Union, Any, Callable
from functools import wraps

from pymongo.errors import PyMongoError, ServerSelectionTimeoutError, OperationFailure
from pyrogram import Client, filters
from pyrogram.enums import ChatAction, ParseMode, ButtonStyle
from pyrogram.errors import (
    FloodWait,
    MessageNotModified,
    MessageIdInvalid,
    MessageAuthorRequired,
    ChatWriteForbidden,
    UserIsBlocked,
    PeerIdInvalid,
)
from pyrogram.types import (
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
)

from config import Config
from helper.database import DARKXSIDE78
from plugins.admin import (
    admin_svc,
    _admin_or_sudo_filter,
    _sudo_filter,
    safe_get_user,
    _on_cooldown,
)

logger = logging.getLogger(__name__)

# ═══════════════════════════════════════════════════════════
#  | 1. DATA MODELS & OBSERVATIONAL METRICS |
# ═══════════════════════════════════════════════════════════

class BanMetrics:
    """Async-process observational metrics for the ban control plane."""
    def __init__(self) -> None:
        self.ban_checks: int = 0
        self.cache_hits: int = 0
        self.cache_misses: int = 0
        self.bans_issued: int = 0
        self.unbans_issued: int = 0
        self.flood_waits: int = 0
        self.api_failures: int = 0

    def snapshot(self) -> dict[str, Any]:
        total = self.cache_hits + self.cache_misses
        rate = (self.cache_hits / total * 100) if total > 0 else 0.0
        return {
            "ban_checks": self.ban_checks,
            "cache_hits": self.cache_hits,
            "cache_misses": self.cache_misses,
            "cache_hit_rate": rate,
            "bans_issued": self.bans_issued,
            "unbans_issued": self.unbans_issued,
            "flood_waits": self.flood_waits,
            "api_failures": self.api_failures,
        }

metrics = BanMetrics()

@dataclass(slots=True)
class BannedUserData:
    user_id: int
    is_banned: bool
    ban_reason: Optional[str] = None
    banned_on: Optional[str] = None
    first_name: Optional[str] = None
    username: Optional[str] = None


# ═══════════════════════════════════════════════════════════
#  | 2. GLOBAL STATE, CONSTANTS & CONCURRENCY CONTROLS |
# ═══════════════════════════════════════════════════════════

BAN_LIST_PHOTO: str = "https://i.ibb.co/WWb9ZSK8/photo-2026-09-05-17-45-32-7682108909422641156.jpg"
ITEMS_PER_PAGE: int = 8

_user_locks: dict[int, asyncio.Lock] = {}
_configuration_lock: asyncio.Lock = asyncio.Lock()
_config_generation: int = 0
_maintenance_task: Optional[asyncio.Task] = None


def _get_user_lock(uid: int) -> asyncio.Lock:
    """Acquires a dedicated lock per target user ID to prevent race conditions during mutations."""
    lock = _user_locks.get(uid)
    if lock is None:
        lock = asyncio.Lock()
        _user_locks[uid] = lock
    return lock


# ═══════════════════════════════════════════════════════════
#  | 3. RESILIENT TELEGRAM API & UI WRAPPERS |
# ═══════════════════════════════════════════════════════════

def retry_on_flood(max_attempts: int = 3, max_wait: float = 30.0):
    def decorator(func: Callable):
        @wraps(func)
        async def wrapper(*args, **kwargs):
            attempts = 0
            total_slept = 0.0
            while attempts < max_attempts:
                try:
                    return await func(*args, **kwargs)
                except FloodWait as e:
                    attempts += 1
                    sleep_time = float(e.value)
                    jitter = secrets.randbelow(100) / 100.0
                    wait_dur = sleep_time + jitter
                    total_slept += wait_dur
                    if total_slept > max_wait:
                        logger.error(f"[ban.flood] Max wait exceeded ({total_slept:.1f}s > {max_wait:.1f}s) on {func.__name__}")
                        raise
                    logger.warning(f"[ban.flood] FloodWait {sleep_time}s on {func.__name__} (attempt {attempts}), sleeping {wait_dur:.2f}s")
                    await asyncio.sleep(wait_dur)
                except Exception:
                    raise
            return await func(*args, **kwargs)
        return wrapper
    return decorator


async def safe_chat_action(client: Client, chat_id: int, action: ChatAction = ChatAction.TYPING) -> None:
    try:
        await client.send_chat_action(chat_id, action)
    except Exception:
        pass


@retry_on_flood(max_attempts=3, max_wait=30.0)
async def _do_edit(msg: Message, text: str, **kwargs):
    if msg.photo or msg.video or msg.document or msg.animation:
        return await msg.edit_caption(caption=text, **kwargs)
    try:
        return await msg.edit_text(text, **kwargs)
    except TypeError:
        kwargs.pop("disable_web_page_preview", None)
        return await msg.edit_text(text, **kwargs)


async def safe_edit(msg: Message, text: str, **kwargs) -> bool:
    """Edits a message with automatic FloodWait retries and selective fallback."""
    try:
        await _do_edit(msg, text, **kwargs)
        return True
    except MessageNotModified:
        return True
    except (MessageIdInvalid, MessageAuthorRequired) as e:
        logger.warning(f"[ban.ui] safe_edit target cannot be edited ({e}). Falling back to reply.")
        try:
            await msg.reply(text, **kwargs)
            return True
        except Exception as e2:
            logger.error(f"[ban.ui] safe_edit reply fallback failed: {e2}")
            return False
    except Exception as e:
        logger.error(f"[ban.ui] safe_edit error: {e}")
        return False


@retry_on_flood(max_attempts=3, max_wait=45.0)
async def safe_send_message(
    client: Client,
    chat_id: Union[int, str],
    text: str,
    reply_markup: Optional[InlineKeyboardMarkup] = None,
    parse_mode: ParseMode = ParseMode.HTML,
    disable_web_page_preview: bool = True,
    **kwargs,
) -> Optional[Message]:
    """Sends message with FloodWait protection and automatic peer resolution."""
    try:
        return await client.send_message(
            chat_id=chat_id,
            text=text,
            reply_markup=reply_markup,
            parse_mode=parse_mode,
            disable_web_page_preview=disable_web_page_preview,
            **kwargs,
        )
    except PeerIdInvalid:
        try:
            if isinstance(chat_id, int) or (isinstance(chat_id, str) and chat_id.startswith("-100")):
                await client.get_chat(chat_id)
                return await client.send_message(
                    chat_id=chat_id,
                    text=text,
                    reply_markup=reply_markup,
                    parse_mode=parse_mode,
                    disable_web_page_preview=disable_web_page_preview,
                    **kwargs,
                )
        except Exception as resolve_err:
            logger.error(f"[ban] Failed to resolve peer {chat_id}: {resolve_err}")
        return None
    except Exception as e:
        metrics.api_failures += 1
        logger.error(f"[ban] safe_send_message to {chat_id} failed: {e}")
        return None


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
    except Exception as e:
        logger.warning(f"[ban.ui] safe_reply_photo failed: {e}. Falling back to text.")
        return await safe_send_message(
            client,
            chat_id,
            caption,
            reply_markup=reply_markup,
            reply_to_message_id=reply_to_message_id,
            parse_mode=ParseMode.HTML,
            disable_web_page_preview=True,
        )


async def safe_delete_message(message: Union[Message, CallbackQuery]) -> bool:
    try:
        if isinstance(message, CallbackQuery) or hasattr(message, "message"):
            if getattr(message, "message", None):
                await message.message.delete()
        else:
            await message.delete()
        return True
    except Exception:
        return False


def close_btn() -> InlineKeyboardMarkup:
    """Builds standard close button matching admin and forcesub layout."""
    return InlineKeyboardMarkup([[InlineKeyboardButton("ᴄʟᴏsᴇ", callback_data="ban:close:root:none", style=ButtonStyle.DANGER)]])


async def respond_with_error(message: Message, error_msg: str) -> None:
    """Renders standardized error card matching forcesub error signature."""
    await safe_edit(
        message,
        f"<b>[ ✗ ] Eʀʀᴏʀ:</b> <code>{html.escape(str(error_msg))}</code>",
        reply_markup=close_btn(),
    )


def get_loading_text() -> str:
    return "<b><i>ᴘʀᴏᴄᴇssɪɴɢ…</i></b>"


# ═══════════════════════════════════════════════════════════
#  | 4. HIGH-PERFORMANCE IN-MEMORY BAN CACHE |
# ═══════════════════════════════════════════════════════════

class BanCache:
    """
    Bounded LRU In-Memory Cache for fast-path access control ban checks.
    Shields MongoDB from read amplification on high-frequency user interactions.
    """
    def __init__(self, max_entries: int = 10000, neg_ttl: float = 60.0, pos_ttl: float = 300.0) -> None:
        self._max_entries: int = max_entries
        self._neg_ttl: float = neg_ttl  # Negative cache (not banned): 60s
        self._pos_ttl: float = pos_ttl  # Positive cache (banned): 300s
        self._cache: collections.OrderedDict[int, tuple[bool, Optional[str], float]] = collections.OrderedDict()
        self._lock: asyncio.Lock = asyncio.Lock()

    async def get(self, user_id: int) -> Optional[tuple[bool, Optional[str]]]:
        now = time.monotonic()
        async with self._lock:
            entry = self._cache.get(user_id)
            if entry is None:
                return None
            is_banned, reason, expiry = entry
            if now >= expiry:
                self._cache.pop(user_id, None)
                return None
            self._cache.move_to_end(user_id)
            return is_banned, reason

    async def set(self, user_id: int, is_banned: bool, reason: Optional[str]) -> None:
        ttl = self._pos_ttl if is_banned else self._neg_ttl
        expiry = time.monotonic() + ttl
        async with self._lock:
            self._cache[user_id] = (is_banned, reason, expiry)
            self._cache.move_to_end(user_id)
            if len(self._cache) > self._max_entries:
                self._cache.popitem(last=False)

    async def invalidate(self, user_id: int) -> None:
        async with self._lock:
            self._cache.pop(user_id, None)

    async def clear(self) -> None:
        async with self._lock:
            self._cache.clear()

    async def cleanup(self) -> None:
        now = time.monotonic()
        async with self._lock:
            expired = [uid for uid, (_, _, expiry) in self._cache.items() if now >= expiry]
            for uid in expired:
                self._cache.pop(uid, None)

ban_cache = BanCache()


# ═══════════════════════════════════════════════════════════
#  | 5. HARDENED BAN SERVICE (CONTROL PLANE) |
# ═══════════════════════════════════════════════════════════

class BanService:
    """
    High-reliability Ban Service managing cache invalidation,
    atomic DB modifications, and user resolution.
    """
    def __init__(self) -> None:
        self._total_banned_cache: Optional[int] = None
        self._total_banned_ts: float = 0.0
        self._total_ttl: float = 30.0
        self._total_lock: asyncio.Lock = asyncio.Lock()

    async def is_banned(self, user_id: int) -> tuple[bool, Optional[str]]:
        """
        Fast-path ban verification.
        Consults BanCache before hitting MongoDB.
        """
        metrics.ban_checks += 1

        cached = await ban_cache.get(user_id)
        if cached is not None:
            metrics.cache_hits += 1
            return cached

        metrics.cache_misses += 1

        global _config_generation
        gen_start = _config_generation

        try:
            is_banned, reason = await DARKXSIDE78.is_user_banned(user_id)
            if _config_generation == gen_start:
                await ban_cache.set(user_id, is_banned, reason)
            return is_banned, reason
        except Exception as exc:
            logger.error(f"[ban.svc] is_banned DB error for {user_id}: {exc}")
            metrics.api_failures += 1
            return False, None

    async def ban_user(self, user_id: int, reason: str, actor_id: int) -> tuple[bool, str]:
        """
        Applies a ban to user_id after checking immunity constraints.
        Returns: (success: bool, status_detail: str)
        """
        global _config_generation

        # Strict Immunity Constraints
        if user_id == Config.OWNER_ID:
            return False, "Cannot ban the bot owner."
        if user_id == actor_id:
            return False, "You cannot ban yourself."

        async with _get_user_lock(user_id):
            async with _configuration_lock:
                # Re-verify admin immunity under locks immediately before mutation
                # to eliminate race conditions if target was promoted concurrently
                if await admin_svc.is_admin(user_id):
                    return False, "Cannot ban an administrator."

                is_already, _ = await self.is_banned(user_id)

                try:
                    await DARKXSIDE78.ban_user(user_id, reason)
                except Exception as exc:
                    logger.error(f"[ban.svc] ban_user DB failure for {user_id}: {exc}")
                    metrics.api_failures += 1
                    return False, f"Database error: {str(exc)[:100]}"

                _config_generation += 1
                self.invalidate_total_cache()
                await ban_cache.set(user_id, is_banned=True, reason=reason)
                metrics.bans_issued += 1
                logger.info(f"[ban.audit] action=BAN uid={user_id} actor={actor_id} reason={reason}")
                return True, "updated" if is_already else "banned"

    async def unban_user(self, user_id: int, actor_id: int) -> tuple[bool, str]:
        """
        Lifts ban sanctions from user_id.
        Returns: (success: bool, status_detail: str)
        """
        global _config_generation

        async with _get_user_lock(user_id):
            async with _configuration_lock:
                is_banned, _ = await self.is_banned(user_id)
                if not is_banned:
                    return False, f"User {user_id} has no active ban records."

                try:
                    await DARKXSIDE78.unban_user(user_id)
                except Exception as exc:
                    logger.error(f"[ban.svc] unban_user DB failure for {user_id}: {exc}")
                    metrics.api_failures += 1
                    return False, f"Database error: {str(exc)[:100]}"

                _config_generation += 1
                self.invalidate_total_cache()
                await ban_cache.set(user_id, is_banned=False, reason=None)
                metrics.unbans_issued += 1
                logger.info(f"[ban.audit] action=UNBAN uid={user_id} actor={actor_id}")
                return True, "unbanned"

    async def unban_all(self) -> int:
        """Atomically lifts sanctions for all banned users."""
        global _config_generation

        async with _configuration_lock:
            try:
                count = await DARKXSIDE78.unban_all_users()
            except Exception as exc:
                logger.error(f"[ban.svc] unban_all DB error: {exc}")
                metrics.api_failures += 1
                return 0

            _config_generation += 1
            self.invalidate_total_cache()
            await ban_cache.clear()
            logger.info(f"[ban.audit] action=UNBAN_ALL count={count}")
            return count

    def invalidate_total_cache(self) -> None:
        """Evicts cached total banned count."""
        self._total_banned_cache = None
        self._total_banned_ts = 0.0

    async def get_total_banned(self) -> int:
        """Fetches count of banned users with generation-safe 30s TTL cache."""
        now = time.monotonic()
        async with self._total_lock:
            if self._total_banned_cache is not None and (now - self._total_banned_ts < self._total_ttl):
                return self._total_banned_cache

            global _config_generation
            for attempt in range(2):
                gen = _config_generation
                try:
                    total = await DARKXSIDE78.count_banned_users()
                    if _config_generation == gen:
                        self._total_banned_cache = total
                        self._total_banned_ts = time.monotonic()
                        return total
                    # If generation changed concurrently during query, retry once for consistent count
                    if attempt == 1:
                        if self._total_banned_cache is not None:
                            return self._total_banned_cache
                        return total
                except Exception as e:
                    logger.error(f"[ban.svc] Failed to count banned users: {e}")
                    metrics.api_failures += 1
                    return self._total_banned_cache or 0

            return self._total_banned_cache if self._total_banned_cache is not None else 0

    async def get_banlist_page(self, page: int, page_size: int = ITEMS_PER_PAGE) -> tuple[list[dict], int]:
        """Retrieves paginated banned users documents and total count consistently."""
        global _config_generation

        for attempt in range(2):
            gen = _config_generation
            total = await self.get_total_banned()
            if total == 0:
                return [], 0

            total_pages = max(1, (total + page_size - 1) // page_size)
            page = min(max(1, page), total_pages)

            try:
                docs = await DARKXSIDE78.get_banlist_page(page - 1, page_size)
                # If generation didn't drift during fetch (or on final retry), return snapshot
                if _config_generation == gen or attempt == 1:
                    return docs, total
            except Exception as exc:
                logger.error(f"[ban.svc] get_banlist_page failure (page={page}): {exc}")
                metrics.api_failures += 1
                return [], total

        return [], 0

ban_svc = BanService()


# ═══════════════════════════════════════════════════════════
#  | 6. STATEFUL CALLBACK SESSION ENGINE (DUAL-NONCE) |
# ═══════════════════════════════════════════════════════════

@dataclass(slots=True)
class BanSession:
    session_id: str
    nonce: str
    owner_id: int
    chat_id: int
    page: int = 1
    action_data: dict[str, Any] = field(default_factory=dict)
    created_at: float = field(default_factory=time.monotonic)
    ttl: float = 300.0
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)

    def is_expired(self) -> bool:
        return (time.monotonic() - self.created_at) > self.ttl


class BanSessionEngine:
    """
    Manages stateful callback interaction sessions with 64-bit entropy nonces.
    Matches the exact security protocol and API of AdminCallbackSessionEngine.
    """
    def __init__(self, capacity: int = 500) -> None:
        self._capacity: int = capacity
        self._sessions: collections.OrderedDict[str, BanSession] = collections.OrderedDict()
        self._lock: asyncio.Lock = asyncio.Lock()

    async def create_session(
        self, owner_id: int, chat_id: int, page: int = 1, action_data: Optional[dict[str, Any]] = None, custom_ttl: float = 300.0
    ) -> BanSession:
        sid = secrets.token_hex(8)
        nonce = secrets.token_hex(8)
        session = BanSession(
            session_id=sid,
            nonce=nonce,
            owner_id=owner_id,
            chat_id=chat_id,
            page=page,
            action_data=action_data or {},
            ttl=custom_ttl,
        )
        async with self._lock:
            self._sessions[sid] = session
            self._sessions.move_to_end(sid)
            if len(self._sessions) > self._capacity:
                self._sessions.popitem(last=False)
        return session

    async def get_session(self, sid: str) -> Optional[BanSession]:
        async with self._lock:
            session = self._sessions.get(sid)
            if session and session.is_expired():
                self._sessions.pop(sid, None)
                return None
            return session

    def rotate_nonce_locked(self, session: BanSession) -> str:
        """Rotates nonce synchronously when session.lock is already held."""
        session.nonce = secrets.token_hex(8)
        return session.nonce

    async def refresh_nonce(self, session: BanSession) -> str:
        """Rotates nonce under session.lock."""
        async with session.lock:
            return self.rotate_nonce_locked(session)

    async def validate(
        self,
        cb: CallbackQuery,
        session_id: str,
        nonce: str,
        require_sudo: bool = False,
        consume_destructive: bool = False,
    ) -> Optional[BanSession]:
        """
        Validates session existence, expiration, caller authorization, and nonces.
        Guarantees authorization before nonce consumption to prevent DoS.
        """
        session = await self.get_session(session_id)
        if not session or session.is_expired():
            if session:
                await self.invalidate(session_id)
            await cb.answer("ⓘ Sᴇssɪᴏɴ ᴇxᴘɪʀᴇᴅ ᴏʀ ɪɴᴠᴀʟɪᴅ. Pʟᴇᴀsᴇ ʀᴜɴ ᴛʜᴇ ᴄᴏᴍᴍᴀɴᴅ ᴀɢᴀɪɴ.", show_alert=True)
            return None

        user_id = cb.from_user.id if cb.from_user else 0
        if session.owner_id != user_id and user_id != Config.OWNER_ID:
            await cb.answer("🚫 Yᴏᴜ ᴀʀᴇ ɴᴏᴛ ᴀᴜᴛʜᴏʀɪᴢᴇᴅ ᴛᴏ ɪɴᴛᴇʀᴀᴄᴛ ᴡɪᴛʜ ᴛʜɪs ᴘᴀɴᴇʟ.", show_alert=True)
            return None

        if require_sudo and user_id != Config.OWNER_ID and not await admin_svc.is_admin(user_id):
            await cb.answer("🚫 Aᴅᴍɪɴ ᴀᴜᴛʜᴏʀɪᴢᴀᴛɪᴏɴ ʀᴇǫᴜɪʀᴇᴅ.", show_alert=True)
            return None

        async with session.lock:
            if not secrets.compare_digest(session.nonce, nonce):
                await cb.answer("ⓘ Rᴇᴘʟᴀʏ ᴏʀ sᴛᴀʟᴇ ᴀᴄᴛɪᴏɴ ʀᴇᴊᴇᴄᴛᴇᴅ.", show_alert=True)
                return None

            if consume_destructive:
                session.nonce = secrets.token_hex(8)

        return session

    async def invalidate(self, sid: str) -> None:
        async with self._lock:
            self._sessions.pop(sid, None)

    async def cleanup(self) -> None:
        async with self._lock:
            expired = [sid for sid, s in self._sessions.items() if s.is_expired()]
            for sid in expired:
                self._sessions.pop(sid, None)

session_engine = BanSessionEngine()


# ═══════════════════════════════════════════════════════════
#  | 7. RATE LIMITING ENGINE & COOLDOWNS |
# ═══════════════════════════════════════════════════════════

class RateLimiter:
    def __init__(self, cooldown: float = 1.0) -> None:
        self.cooldown = cooldown
        self.last_actions: dict[str, float] = {}

    def is_cmd_limited(self, user_id: int, cmd: str) -> bool:
        key = f"{user_id}:{cmd}"
        now = time.monotonic()
        last = self.last_actions.get(key, 0.0)
        if now - last < self.cooldown:
            return True
        self.last_actions[key] = now
        return False

    def is_cb_limited(self, user_id: int, action: str, cooldown: float = 0.8) -> bool:
        key = f"{user_id}:cb:{action}"
        now = time.monotonic()
        last = self.last_actions.get(key, 0.0)
        if now - last < cooldown:
            return True
        self.last_actions[key] = now
        return False

    def cleanup(self) -> None:
        now = time.monotonic()
        expired = [k for k, v in self.last_actions.items() if now - v > 3600.0]
        for k in expired:
            self.last_actions.pop(k, None)

rate_limiter = RateLimiter(cooldown=1.0)


# ═══════════════════════════════════════════════════════════
#  | 8. UI BUILDERS & PAGINATION KEYBOARDS |
# ═══════════════════════════════════════════════════════════

def ban_page_keyboard(
    session: Optional[BanSession] = None, total_pages: int = 1
) -> InlineKeyboardMarkup:
    """Builds pagination buttons matching admin and forcesub exact layout."""
    if not session or total_pages <= 1:
        return close_btn()

    sid = session.session_id
    nonce = session.nonce
    page = session.page
    buttons: list[list[InlineKeyboardButton]] = []
    nav: list[InlineKeyboardButton] = []

    if page > 1:
        nav.append(InlineKeyboardButton("‹‹ Bᴀᴄᴋ", callback_data=f"ban:list:{sid}:{nonce}:prev:{page}"))
    nav.append(InlineKeyboardButton(f"{page}/{total_pages}", callback_data=f"ban:refresh:{sid}:{nonce}:{page}"))
    if page < total_pages:
        nav.append(InlineKeyboardButton("Nᴇxᴛ ››", callback_data=f"ban:list:{sid}:{nonce}:next:{page}"))

    buttons.append(nav)
    buttons.append([InlineKeyboardButton("ᴄʟᴏsᴇ", callback_data=f"ban:close:{sid}:{nonce}", style=ButtonStyle.DANGER)])
    return InlineKeyboardMarkup(buttons)


async def _build_banned_line(bot: Client, doc: dict) -> str:
    """Builds a banned user entry blockquote matching admin and forcesub design specifications."""
    uid = doc["_id"]
    ban_status = doc.get("ban_status", {})
    raw_reason = ban_status.get("ban_reason") or "Violation of terms"
    reason = html.escape(str(raw_reason))

    try:
        user = await safe_get_user(bot, uid)
        if user:
            first_name = html.escape(getattr(user, "first_name", "") or "Nᴏ Nᴀᴍᴇ")
            uname = getattr(user, "username", None)
            if uname:
                name_display = f"<a href='https://t.me/{uname}'>{first_name}</a>"
            else:
                name_display = f"<a href='tg://openmessage?user_id={uid}'>{first_name}</a>"
        else:
            first_name = html.escape(doc.get("first_name") or doc.get("username") or str(uid))
            uname = doc.get("username")
            if uname:
                name_display = f"<a href='https://t.me/{uname}'>{first_name}</a>"
            else:
                name_display = f"<a href='tg://openmessage?user_id={uid}'>{first_name}</a>"

        return (
            f"<blockquote><b>NAME</b> : {name_display}\n"
            f"( <b>ID</b> <code>{uid}</code> )\n"
            f"<b>REASON</b> : <i>{reason}</i></blockquote>\n"
        )
    except Exception as e:
        err_msg = html.escape(str(e)[:30])
        return (
            f"<blockquote><b>NAME</b> : <code>{uid}</code>\n"
            f"( <b>ID</b> <code>{uid}</code> ) — <i>{err_msg}</i>\n"
            f"<b>REASON</b> : <i>{reason}</i></blockquote>\n"
        )


# ═══════════════════════════════════════════════════════════
#  | 8.5 GLOBAL BAN BARRIER — FULL DEAD BEHAVIOUR (GROUP -100) |
# ═══════════════════════════════════════════════════════════

@Client.on_message(group=-100)
async def _global_ban_message_barrier(_: Client, message: Message) -> None:
    """
    Enforces absolute dead behaviour for banned users on all messages.
    Completely drops the message silently with zero replies, zero traces.
    """
    user = getattr(message, "from_user", None)
    if not user:
        return

    uid = user.id
    if uid == Config.OWNER_ID:
        return

    is_banned, _ = await ban_svc.is_banned(uid)
    if is_banned:
        message.stop_propagation()


@Client.on_callback_query(group=-100)
async def _global_ban_callback_barrier(_: Client, cq: CallbackQuery) -> None:
    """
    Enforces absolute dead behaviour for banned users on all button clicks.
    Stops event propagation silently and clears loading spinner without notice.
    """
    user = getattr(cq, "from_user", None)
    if not user:
        return

    uid = user.id
    if uid == Config.OWNER_ID:
        return

    is_banned, _ = await ban_svc.is_banned(uid)
    if is_banned:
        try:
            await cq.answer()
        except Exception:
            pass
        cq.stop_propagation()


@Client.on_edited_message(group=-100)
async def _global_ban_edited_message_barrier(_: Client, message: Message) -> None:
    """Enforces dead behaviour on edited messages from banned users."""
    user = getattr(message, "from_user", None)
    if not user:
        return

    uid = user.id
    if uid == Config.OWNER_ID:
        return

    is_banned, _ = await ban_svc.is_banned(uid)
    if is_banned:
        message.stop_propagation()


@Client.on_inline_query(group=-100)
async def _global_ban_inline_barrier(_: Client, iq) -> None:
    """Enforces dead behaviour on inline queries from banned users."""
    user = getattr(iq, "from_user", None)
    if not user:
        return

    uid = user.id
    if uid == Config.OWNER_ID:
        return

    is_banned, _ = await ban_svc.is_banned(uid)
    if is_banned:
        iq.stop_propagation()


@Client.on_chat_join_request(group=-100)
async def _global_ban_join_request_barrier(_: Client, req) -> None:
    """Enforces dead behaviour on channel/group join requests from banned users."""
    user = getattr(req, "from_user", None)
    if not user:
        return

    uid = user.id
    if uid == Config.OWNER_ID:
        return

    is_banned, _ = await ban_svc.is_banned(uid)
    if is_banned:
        req.stop_propagation()


@Client.on_chosen_inline_result(group=-100)
async def _global_ban_chosen_inline_barrier(_: Client, cir) -> None:
    """Enforces dead behaviour on chosen inline results from banned users."""
    user = getattr(cir, "from_user", None)
    if not user:
        return

    uid = user.id
    if uid == Config.OWNER_ID:
        return

    is_banned, _ = await ban_svc.is_banned(uid)
    if is_banned:
        cir.stop_propagation()


# ═══════════════════════════════════════════════════════════
#  | 9. COMMAND HANDLERS |
# ═══════════════════════════════════════════════════════════

@Client.on_message(filters.command(["ban"]) & _admin_or_sudo_filter())
async def cmd_ban(bot: Client, m: Message) -> None:
    if rate_limiter.is_cmd_limited(m.from_user.id, "ban"):
        return

    await safe_chat_action(bot, m.chat.id)
    temp = await m.reply("<b><i>ᴘʀᴏᴄᴇssɪɴɢ…</i></b>", parse_mode=ParseMode.HTML)

    try:
        raw_candidates: list[str] = []
        reason = "Violation of terms identified during audit."

        # Support reply
        if m.reply_to_message and m.reply_to_message.from_user:
            raw_candidates.append(str(m.reply_to_message.from_user.id))
            if len(m.command) > 1:
                reason = " ".join(m.command[1:]).strip()
        elif len(m.command) > 1:
            tokens = list(m.command[1:])
            idx = 0
            while idx < len(tokens):
                t = tokens[idx]
                if t.isdigit() or t.startswith("@"):
                    raw_candidates.append(t)
                    idx += 1
                else:
                    break
            if idx < len(tokens):
                reason = " ".join(tokens[idx:]).strip()

        if not raw_candidates:
            return await safe_edit(
                temp,
                "<b>✦ 𝗨𝗦𝗔𝗚𝗘 𝗜𝗡𝗙𝗢𝗥𝗠𝗔𝗧𝗜𝗢𝗡</b>\n\n"
                "◍ <b>Cᴏᴍᴍᴀɴᴅ :</b> <code>/ban &lt;id | @username&gt; [reason]</code>\n\n"
                "<blockquote>◍ <b>Exᴀᴍᴘʟᴇs :</b>\n"
                "›› <code>/ban 123456789 Spamming files</code>\n"
                "›› <code>/ban @username Terms violation</code>\n"
                "›› <code>/ban 123456789 987654321 Raid attack</code></blockquote>",
                reply_markup=close_btn(),
            )

        unique_tokens = list(dict.fromkeys(raw_candidates))
        banned: list[tuple[int, str]] = []
        already: list[int] = []
        invalid: list[str] = []
        total = len(unique_tokens)

        last_progress_update = time.monotonic()

        for idx, token in enumerate(unique_tokens, 1):
            now = time.monotonic()
            if (now - last_progress_update > 1.5) or (idx == total):
                last_progress_update = now
                await safe_edit(
                    temp,
                    f"<b><blockquote>✦ 𝗩𝗘𝗥𝗜𝗙𝗬𝗜𝗡𝗚 𝗨𝗦𝗘𝗥𝗦</blockquote></b>\n\n"
                    f"<blockquote>›› <b>Pʀᴏɢʀᴇss :</b> <code>{idx}/{total}</code>\n"
                    f"›› <b>Cʜᴇᴄᴋɪɴɢ :</b> <code>{html.escape(token)}</code></blockquote>",
                )

            clean_token = token.strip()
            uid: Optional[int] = None
            display: Optional[str] = None

            if clean_token.isdigit():
                uid = int(clean_token)
                user_obj = await safe_get_user(bot, uid)
                if user_obj:
                    fname = getattr(user_obj, "first_name", "") or ""
                    uname = getattr(user_obj, "username", "") or ""
                    display = f"<a href='https://t.me/{uname}'>{fname}</a>" if uname else (fname or str(uid))
                else:
                    display = f"<code>{uid}</code>"
            else:
                user_obj = await safe_get_user(bot, clean_token)
                if user_obj and getattr(user_obj, "id", None):
                    uid = int(user_obj.id)
                    fname = getattr(user_obj, "first_name", "") or ""
                    uname = getattr(user_obj, "username", "") or ""
                    display = f"<a href='https://t.me/{uname}'>{fname}</a>" if uname else (fname or str(uid))
                else:
                    # Fallback to MongoDB lookup by bare username
                    uname_clean = clean_token.lstrip("@")
                    try:
                        db_user = await DARKXSIDE78.get_user_by_username(uname_clean)
                        if db_user:
                            uid = int(db_user["_id"])
                            fname = db_user.get("first_name", "")
                            display = f"<a href='https://t.me/{uname_clean}'>{fname}</a>" if fname else f"@{uname_clean}"
                    except Exception as err:
                        logger.debug(f"[ban] username DB lookup error: {err}")

            if uid is None:
                invalid.append(f"{token} (resolution failed / invalid target)")
                continue

            if uid == Config.OWNER_ID:
                invalid.append(f"<code>{uid}</code> — cannot ban bot owner")
                continue

            if uid == m.from_user.id:
                invalid.append(f"<code>{uid}</code> — cannot ban yourself")
                continue

            if await admin_svc.is_admin(uid):
                invalid.append(f"<code>{uid}</code> — cannot ban an administrator")
                continue

            is_cur_banned, _ = await ban_svc.is_banned(uid)
            if is_cur_banned:
                already.append(uid)
                continue

            try:
                ok, status_detail = await ban_svc.ban_user(uid, reason, actor_id=m.from_user.id)
                if ok:
                    banned.append((uid, display or str(uid)))
                else:
                    invalid.append(f"<code>{uid}</code> ({status_detail})")
            except Exception as e:
                invalid.append(f"<code>{uid}</code> (error: {html.escape(str(e)[:40])})")

        lines: list[str] = [
            "<b><blockquote>✦ 𝗨𝗦𝗘𝗥 𝗕𝗔𝗡 𝗥𝗘𝗦𝗨𝗟𝗧</blockquote></b>\n"
        ]
        if banned:
            lines.append("<b>[ ✓ ] Usᴇʀs Bᴀɴɴᴇᴅ</b>\n" + "\n".join(f"<blockquote>›› <code>{uid}</code> — {display}\n↳ <i>{html.escape(reason)}</i></blockquote>" for uid, display in banned) + "\n")
        if already:
            lines.append("<b>[ ⓘ ] Aʟʀᴇᴀᴅʏ Bᴀɴɴᴇᴅ</b>\n" + "\n".join(f"<blockquote>›› <code>{x}</code></blockquote>" for x in already) + "\n")
        if invalid:
            lines.append("<b>[ ✗ ] Fᴀɪʟᴇᴅ / Iɴᴠᴀʟɪᴅ</b>\n" + "\n".join(f"<blockquote>›› {x}</blockquote>" for x in invalid))

        await safe_edit(temp, "".join(lines), reply_markup=close_btn())

    except Exception as e:
        logger.error(f"[ban] /ban fault: {e}", exc_info=True)
        await safe_edit(temp, f"<b>[ ✗ ] Eʀʀᴏʀ:</b> <code>{html.escape(str(e))}</code>", reply_markup=close_btn())


@Client.on_message(filters.command(["unban"]) & _admin_or_sudo_filter())
async def cmd_unban(bot: Client, m: Message) -> None:
    if rate_limiter.is_cmd_limited(m.from_user.id, "unban"):
        return

    await safe_chat_action(bot, m.chat.id)
    temp = await m.reply("<b><i>ᴘʀᴏᴄᴇssɪɴɢ…</i></b>", parse_mode=ParseMode.HTML)

    try:
        candidates = list(m.command[1:])
        if not candidates and m.reply_to_message and m.reply_to_message.from_user:
            candidates.append(str(m.reply_to_message.from_user.id))

        if not candidates:
            return await safe_edit(
                temp,
                "<b>✦ 𝗨𝗦𝗔𝗚𝗘 𝗜𝗡𝗙𝗢𝗥𝗠𝗔𝗧𝗜𝗢𝗡</b>\n\n"
                "◍ <b>Cᴏᴍᴍᴀɴᴅ :</b> <code>/unban &lt;id | @username | all&gt;</code>\n\n"
                "<blockquote>◍ <b>Exᴀᴍᴘʟᴇs :</b>\n"
                "›› <code>/unban 123456789</code>\n"
                "›› <code>/unban @username</code>\n"
                "›› <code>/unban all</code></blockquote>",
                reply_markup=close_btn(),
            )

        if candidates[0].lower() == "all":
            total_banned = await ban_svc.get_total_banned()
            if total_banned == 0:
                return await safe_edit(
                    temp,
                    "<b><blockquote>[ ⓘ ] Nᴏ Bᴀɴɴᴇᴅ Usᴇʀs</b></blockquote>\n"
                    "<blockquote>Nᴏ ʙᴀɴɴᴇᴅ ᴜsᴇʀs ᴀʀᴇ ᴄᴜʀʀᴇɴᴛʟʏ ᴄᴏɴғɪɢᴜʀᴇᴅ.</blockquote>",
                    reply_markup=close_btn(),
                )

            session = await session_engine.create_session(
                owner_id=m.from_user.id,
                chat_id=m.chat.id,
                action_data={"action": "unban_all"},
                custom_ttl=120.0,
            )

            confirm_markup = InlineKeyboardMarkup([
                [
                    InlineKeyboardButton("ⓘ Uɴʙᴀɴ Aʟʟ", callback_data=f"ban:unbanall_confirm:{session.session_id}:{session.nonce}"),
                    InlineKeyboardButton("Cᴀɴᴄᴇʟ", callback_data=f"ban:unbanall_cancel:{session.session_id}:{session.nonce}"),
                ]
            ])

            return await safe_edit(
                temp,
                "<b><blockquote>[ ⓘ ] 𝗖𝗢𝗡𝗙𝗜𝗥𝗠 𝗨𝗡𝗕𝗔𝗡 𝗔𝗟𝗟 𝗨𝗦𝗘𝗥𝗦</b></blockquote>\n\n"
                f"<blockquote>›› <b>Bᴀɴɴᴇᴅ Usᴇʀs :</b> <code>{total_banned}</code>\n"
                "›› <b>Wᴀʀɴɪɴɢ :</b> Tʜɪs ᴀᴄᴛɪᴏɴ ᴡɪʟʟ ᴜɴʙᴀɴ ᴀʟʟ ᴜsᴇʀs ғʀᴏᴍ ᴛʜᴇ ʙᴏᴛ.\n"
                "›› Aʀᴇ ʏᴏᴜ sᴜʀᴇ ʏᴏᴜ ᴡᴀɴᴛ ᴛᴏ ᴘʀᴏᴄᴇᴇᴅ?</blockquote>",
                reply_markup=confirm_markup,
            )

        unique_tokens = list(dict.fromkeys(candidates))
        unbanned: list[tuple[int, str]] = []
        notfound: list[int] = []
        invalid: list[str] = []

        for token in unique_tokens:
            clean_token = token.strip()
            uid: Optional[int] = None
            display: Optional[str] = None

            if clean_token.isdigit():
                uid = int(clean_token)
                user_obj = await safe_get_user(bot, uid)
                if user_obj:
                    fname = getattr(user_obj, "first_name", "") or ""
                    uname = getattr(user_obj, "username", "") or ""
                    display = f"<a href='https://t.me/{uname}'>{fname}</a>" if uname else (fname or str(uid))
                else:
                    display = f"<code>{uid}</code>"
            else:
                user_obj = await safe_get_user(bot, clean_token)
                if user_obj and getattr(user_obj, "id", None):
                    uid = int(user_obj.id)
                    fname = getattr(user_obj, "first_name", "") or ""
                    uname = getattr(user_obj, "username", "") or ""
                    display = f"<a href='https://t.me/{uname}'>{fname}</a>" if uname else (fname or str(uid))
                else:
                    uname_clean = clean_token.lstrip("@")
                    try:
                        db_user = await DARKXSIDE78.get_user_by_username(uname_clean)
                        if db_user:
                            uid = int(db_user["_id"])
                            fname = db_user.get("first_name", "")
                            display = f"<a href='https://t.me/{uname_clean}'>{fname}</a>" if fname else f"@{uname_clean}"
                    except Exception as err:
                        logger.debug(f"[ban] username DB lookup error: {err}")

            if uid is None:
                invalid.append(token)
                continue

            is_banned, _ = await ban_svc.is_banned(uid)
            if not is_banned:
                notfound.append(uid)
                continue

            ok, _ = await ban_svc.unban_user(uid, actor_id=m.from_user.id)
            if ok:
                unbanned.append((uid, display or str(uid)))
            else:
                notfound.append(uid)

        lines: list[str] = [
            "<b><blockquote>✦ 𝗨𝗦𝗘𝗥 𝗨𝗡𝗕𝗔𝗡 𝗥𝗘𝗦𝗨𝗟𝗧</blockquote></b>\n"
        ]
        if unbanned:
            lines.append("<b>[ ✓ ] Rᴇᴍᴏᴠᴇᴅ Sᴜᴄᴄᴇssғᴜʟʟʏ</b>\n" + "\n".join(f"<blockquote>›› <code>{uid}</code> — {display}</blockquote>" for uid, display in unbanned) + "\n")
        if notfound:
            lines.append("<b>[ ✗ ] Nᴏᴛ Fᴏᴜɴᴅ</b>\n" + "\n".join(f"<blockquote>›› <code>{x}</code> — not banned</blockquote>" for x in notfound) + "\n")
        if invalid:
            lines.append("<b>[ ✗ ] Iɴᴠᴀʟɪᴅ Iᴅs</b>\n" + "\n".join(f"<blockquote>›› {html.escape(x)}</blockquote>" for x in invalid))

        await safe_edit(temp, "".join(lines), reply_markup=close_btn())

    except Exception as e:
        logger.error(f"[ban] /unban fault: {e}", exc_info=True)
        await safe_edit(temp, f"<b>[ ✗ ] Eʀʀᴏʀ:</b> <code>{html.escape(str(e))}</code>", reply_markup=close_btn())


@Client.on_message(filters.command(["banlist", "banned_users", "bans"]) & _admin_or_sudo_filter())
async def cmd_banlist(bot: Client, m: Message) -> None:
    if rate_limiter.is_cmd_limited(m.from_user.id, "banlist"):
        return

    await safe_chat_action(bot, m.chat.id)
    temp = await m.reply("<b><i>ᴘʀᴏᴄᴇssɪɴɢ…</i></b>", parse_mode=ParseMode.HTML)

    try:
        total = await ban_svc.get_total_banned()
        if total == 0:
            return await safe_edit(
                temp,
                "<b><blockquote>[ ⓘ ] Nᴏ Bᴀɴɴᴇᴅ Usᴇʀs</blockquote></b>\n"
                "<blockquote>Nᴏ ᴜsᴇʀs ᴀʀᴇ ᴄᴜʀʀᴇɴᴛʟʏ ʙᴀɴɴᴇᴅ.</blockquote>\n\n"
                "<blockquote>Usᴇ <code>/ban</code> ᴛᴏ ʙᴀɴ ᴜsᴇʀs.</blockquote>",
                reply_markup=close_btn(),
            )

        total_pages = max(1, (total + ITEMS_PER_PAGE - 1) // ITEMS_PER_PAGE)
        session = await session_engine.create_session(
            owner_id=m.from_user.id,
            chat_id=m.chat.id,
            page=1,
            custom_ttl=600.0,
        )

        docs, _ = await ban_svc.get_banlist_page(1, ITEMS_PER_PAGE)
        lines_list: list[str] = list(
            await asyncio.gather(*(_build_banned_line(bot, doc) for doc in docs))
        )

        page_str = f" | <b>Pᴀɢᴇ ▹</b> <code>1/{total_pages}</code>" if total_pages > 1 else ""
        caption = (
            "<b><blockquote>✦ 𝗕𝗔𝗡𝗡𝗘𝗗 𝗨𝗦𝗘𝗥𝗦</blockquote></b>\n"
            f"<b><blockquote>›› Rᴇɢɪsᴛᴇʀᴇᴅ ▹ {total}{page_str}</blockquote></b>\n"
            "───────────────────\n"
            "≡ 𝗨𝗦𝗘𝗥𝗦 - \n"
            + "".join(lines_list)
        )

        reply_markup = ban_page_keyboard(session, total_pages)
        try:
            await safe_reply_photo(
                bot,
                m.chat.id,
                BAN_LIST_PHOTO,
                caption,
                reply_markup=reply_markup,
            )
            await safe_delete_message(temp)
        except Exception:
            await safe_edit(temp, caption, reply_markup=reply_markup)

    except Exception as e:
        logger.error(f"[ban] /banlist fault: {e}", exc_info=True)
        await safe_edit(temp, f"<b>[ ✗ ] Eʀʀᴏʀ:</b> <code>{html.escape(str(e))}</code>", reply_markup=close_btn())


# ═══════════════════════════════════════════════════════════
#  | 10. UNIFIED CALLBACK QUERY DISPATCHER |
# ═══════════════════════════════════════════════════════════

@Client.on_callback_query(filters.regex(r"^ban:(list|refresh|unbanall_confirm|unbanall_cancel|close):"))
async def ban_unified_callback_dispatcher(bot: Client, q: CallbackQuery) -> None:
    parts = q.data.split(":")
    if len(parts) < 4:
        return await q.answer("Malformed callback payload.", show_alert=True)

    action = parts[1]
    sid = parts[2]
    nonce = parts[3]
    extra = parts[4:] if len(parts) > 4 else []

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

    # 2. Rate-limit check per user per action
    if rate_limiter.is_cb_limited(q.from_user.id, action):
        return await q.answer("⧗ Fᴀsᴛ ᴀᴄᴛɪᴏɴ ᴛʜʀᴏᴛᴛʟᴇᴅ.", show_alert=False)

    # 3. Privileged actions require sudo
    privileged_actions = {"list", "refresh", "unbanall_confirm", "unbanall_cancel"}
    destructive_actions = {"unbanall_confirm", "unbanall_cancel"}
    require_sudo = action in privileged_actions
    consume_destructive = action in destructive_actions

    session = await session_engine.validate(
        q,
        sid,
        nonce,
        require_sudo=require_sudo,
        consume_destructive=consume_destructive,
    )
    if not session:
        return

    try:
        if action == "list":
            await _handle_cb_list(bot, q, session, extra)
        elif action == "refresh":
            await _handle_cb_refresh(bot, q, session, extra)
        elif action == "unbanall_confirm":
            await _handle_cb_unbanall_confirm(q, session)
        elif action == "unbanall_cancel":
            await _handle_cb_unbanall_cancel(q, session)
        elif action == "close":
            await session_engine.invalidate(session.session_id)
            await q.answer()
            try:
                await safe_delete_message(q)
            except Exception:
                pass
        else:
            await q.answer("Uɴᴋɴᴏᴡɴ ᴀᴄᴛɪᴏɴ.", show_alert=True)
    except Exception as e:
        logger.error(f"[ban.cb] Dispatcher exception on action {action}: {e}", exc_info=True)
        await q.answer(f"Action failed: {str(e)[:40]}", show_alert=True)


async def _handle_cb_list(bot: Client, q: CallbackQuery, session: BanSession, extra: list[str]) -> None:
    direction = extra[0] if extra else "next"
    page_str = extra[1] if len(extra) > 1 else "1"

    await q.answer()
    async with session.lock:
        total = await ban_svc.get_total_banned()
        per = ITEMS_PER_PAGE
        total_page = max(1, (total + per - 1) // per)

        try:
            curr_page = int(page_str)
        except (ValueError, TypeError):
            curr_page = 1

        new_page = max(1, curr_page - 1) if direction == "prev" else min(total_page, curr_page + 1)
        session.page = new_page

        docs, _ = await ban_svc.get_banlist_page(new_page, per)
        lines_list: list[str] = list(
            await asyncio.gather(*(_build_banned_line(bot, doc) for doc in docs))
        )

        page_str = f" | <b>Pᴀɢᴇ ▹</b> <code>{new_page}/{total_page}</code>" if total_page > 1 else ""
        caption = (
            "<b><blockquote>✦ 𝗕𝗔𝗡𝗡𝗘𝗗 𝗨𝗦𝗘𝗥𝗦</blockquote></b>\n"
            f"<b><blockquote>›› Rᴇɢɪsᴛᴇʀᴇᴅ ▹ {total}{page_str}</blockquote></b>\n"
            "───────────────────\n"
            "≡ 𝗨𝗦𝗘𝗥𝗦 - \n"
            + "".join(lines_list)
        )

        session_engine.rotate_nonce_locked(session)
        reply_markup = ban_page_keyboard(session, total_page)
        await safe_edit(q.message, caption, reply_markup=reply_markup)


async def _handle_cb_refresh(bot: Client, q: CallbackQuery, session: BanSession, extra: list[str]) -> None:
    page_str = extra[0] if extra else "1"
    await q.answer("↻ Rᴇғʀᴇsʜɪɴɢ...", show_alert=False)

    ban_svc.invalidate_total_cache()
    await ban_cache.cleanup()

    async with session.lock:
        total = await ban_svc.get_total_banned()
        per = ITEMS_PER_PAGE
        total_page = max(1, (total + per - 1) // per)

        try:
            req_page = int(page_str)
        except (ValueError, TypeError):
            req_page = 1

        page = min(max(1, req_page), total_page)
        session.page = page
        session_engine.rotate_nonce_locked(session)

        docs, _ = await ban_svc.get_banlist_page(page, per)
        lines_list: list[str] = list(
            await asyncio.gather(*(_build_banned_line(bot, doc) for doc in docs))
        )

        page_str = f" | <b>Pᴀɢᴇ ▹</b> <code>{page}/{total_page}</code>" if total_page > 1 else ""
        caption = (
            "<b><blockquote>✦ 𝗕𝗔𝗡𝗡𝗘𝗗 𝗨𝗦𝗘𝗥𝗦</blockquote></b>\n"
            f"<b><blockquote>›› Rᴇɢɪsᴛᴇʀᴇᴅ ▹ {total}{page_str}</blockquote></b>\n"
            "───────────────────\n"
            "≡ 𝗨𝗦𝗘𝗥𝗦 - \n"
            + "".join(lines_list)
        )

        reply_markup = ban_page_keyboard(session, total_page)
        await safe_edit(q.message, caption, reply_markup=reply_markup)


async def _handle_cb_unbanall_confirm(q: CallbackQuery, session: BanSession) -> None:
    await q.answer("⧗ ᴜɴʙᴀɴɴɪɴɢ ᴀʟʟ ᴜsᴇʀs…", show_alert=False)
    count = await ban_svc.unban_all()
    await session_engine.invalidate(session.session_id)
    logger.info(f"[ban.audit] admin={q.from_user.id} action=UNBAN_ALL count={count}")

    lines: list[str] = [
        "<b><blockquote>✦ 𝗨𝗦𝗘𝗥 𝗨𝗡𝗕𝗔𝗡 𝗥𝗘𝗦𝗨𝗟𝗧</blockquote></b>\n"
    ]
    lines.append("<b>[ ✓ ] Rᴇᴍᴏᴠᴇᴅ Sᴜᴄᴄᴇssғᴜʟʟʏ</b>\n" + f"<blockquote>›› <code>{count}</code> ᴜsᴇʀ(s)</blockquote>\n")
    await safe_edit(q.message, "".join(lines), reply_markup=close_btn())


async def _handle_cb_unbanall_cancel(q: CallbackQuery, session: BanSession) -> None:
    await session_engine.invalidate(session.session_id)
    await safe_edit(
        q.message,
        "<b><blockquote>[ ⓘ ] Cᴀɴᴄᴇʟʟᴇᴅ</blockquote></b>\n"
        "<blockquote>Wɪᴘᴇ ᴀʟʟ ʙᴀɴs ᴏᴘᴇʀᴀᴛɪᴏɴ ᴡᴀs ᴄᴀɴᴄᴇʟʟᴇᴅ.</blockquote>",
        reply_markup=close_btn(),
    )


# Backward-compatible no-op callback
@Client.on_callback_query(filters.regex(r"^noop_ban$"))
async def cb_noop(_: Client, cq: CallbackQuery) -> None:
    await cq.answer()


# Backward-compatible legacy pagination handler
@Client.on_callback_query(filters.regex(r"^banlist_p(\d+)$") & _admin_or_sudo_filter())
async def cb_legacy_banlist(bot: Client, cq: CallbackQuery) -> None:
    try:
        raw_page = int(cq.matches[0].group(1))
        page = raw_page + 1
        total = await ban_svc.get_total_banned()
        if total == 0:
            return await safe_edit(
                cq.message,
                "<b><blockquote>[ ⓘ ] Nᴏ Bᴀɴɴᴇᴅ Usᴇʀs</b></blockquote>\n"
                "<blockquote>Nᴏ ᴜsᴇʀs ᴀʀᴇ ᴄᴜʀʀᴇɴᴛʟʏ ʙᴀɴɴᴇᴅ.</blockquote>",
                reply_markup=close_btn(),
            )
        total_pages = max(1, (total + ITEMS_PER_PAGE - 1) // ITEMS_PER_PAGE)
        page = min(max(1, page), total_pages)
        docs, _ = await ban_svc.get_banlist_page(page, ITEMS_PER_PAGE)
        lines_list: list[str] = list(
            await asyncio.gather(*(_build_banned_line(bot, doc) for doc in docs))
        )

        page_str = f" | <b>Pᴀɢᴇ ▹</b> <code>{page}/{total_pages}</code>" if total_pages > 1 else ""
        caption = (
            "<b><blockquote>✦ 𝗕𝗔𝗡𝗡𝗘𝗗 𝗨𝗦𝗘𝗥𝗦</b></blockquote>\n"
            f"<b><blockquote>›› Rᴇɢɪsᴛᴇʀᴇᴅ ▹ {total}{page_str}</b></blockquote>\n"
            "───────────────────\n"
            "≡ 𝗕𝗔𝗡𝗡𝗘𝗗 𝗨𝗦𝗘𝗥𝗦 - \n"
            + "".join(lines_list)
        )

        session = await session_engine.create_session(
            owner_id=cq.from_user.id if cq.from_user else Config.OWNER_ID,
            chat_id=cq.message.chat.id if cq.message else 0,
            page=page,
        )
        markup = ban_page_keyboard(session, total_pages)
        await safe_edit(cq.message, caption, reply_markup=markup)
        await cq.answer()
    except Exception as e:
        logger.error(f"[ban] Legacy pagination error: {e}")
        await cq.answer("Error processing page request.", show_alert=True)


# ═══════════════════════════════════════════════════════════
#  | 11. LIFECYCLE MANAGEMENT & BACKGROUND TASKS |
# ═══════════════════════════════════════════════════════════

async def _maintenance_worker() -> None:
    """Periodic background cleanup loop."""
    logger.info("[ban] Maintenance worker active")
    while True:
        try:
            await asyncio.sleep(300.0)
            await ban_cache.cleanup()
            await session_engine.cleanup()
            rate_limiter.cleanup()
        except asyncio.CancelledError:
            break
        except Exception as e:
            logger.error(f"[ban] Maintenance cycle error: {e}")


async def init(*args, **kwargs) -> None:
    """Lifecycle startup hook."""
    global _maintenance_task
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        loop = asyncio.get_event_loop()

    if _maintenance_task is None or _maintenance_task.done():
        _maintenance_task = loop.create_task(_maintenance_worker())

    logger.info("[ban] Production-grade Ban Control Plane initialized.")


async def shutdown() -> None:
    """Graceful shutdown hook."""
    global _maintenance_task
    if _maintenance_task and not _maintenance_task.done():
        _maintenance_task.cancel()
        try:
            await _maintenance_task
        except asyncio.CancelledError:
            pass
    await ban_cache.clear()
    logger.info("[ban] Ban Control Plane shut down cleanly.")


# ═══════════════════════════════════════════════════════════
#  | 12. EXPORTS |
# ═══════════════════════════════════════════════════════════

__all__ = [
    "ban_svc",
    "BanService",
    "ban_cache",
    "BanCache",
    "session_engine",
    "BanSessionEngine",
    "BanSession",
    "metrics",
    "BanMetrics",
    "BannedUserData",
    "BAN_LIST_PHOTO",
    "respond_with_error",
    "safe_chat_action",
    "safe_edit",
    "safe_reply_photo",
    "safe_delete_message",
    "close_btn",
    "get_loading_text",
    "ban_page_keyboard",
    "_on_cooldown",
    "init",
    "shutdown",
]

logger.info("[✓] Ban Management Module V6 Refactored & Production Ready")
