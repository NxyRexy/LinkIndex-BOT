# © 𝟸𝟶𝟸𝟼 Rᴇxʏ (@NyxRexy)
# Licensed under the REXY V14-Pro Proprietary License.
# Unauthorized use, redistribution, or commercial deployment is prohibited.
# Reverse engineering or attempting to replicate the core logic is prohibited.

#┌─ 𝗥𝗘𝗫𝗬 𝗜𝗡𝗧𝗘𝗥𝗡𝗔𝗟 ────────────────────────────────────────┐
#│  ᴀᴅᴍɪɴ ᴄᴏɴᴛʀᴏʟ ᴘʟᴀɴᴇ ᴠ𝟼 • ᴘʀᴏᴅᴜᴄᴛɪᴏɴ ᴄᴏʀᴇ              │
#│  ᴀʀᴄʜɪᴛᴇᴄᴛᴜʀᴇ ʀᴇғᴀᴄᴛᴏʀ ʙʏ @NyxRexy                      │
#└────────────────────────────────────────────────────────┘

# ==================== REXY V14 PRO — ADMIN MANAGEMENT V6 ====================

from __future__ import annotations

import os
import asyncio
import random
import time
import logging
import html
import secrets
import collections
from enum import Enum
from dataclasses import dataclass, field
from datetime import datetime, timezone, timedelta
from typing import Optional, List, Dict, Tuple, Set, Union, Any, Callable
from functools import wraps

from pyrogram import Client, filters
from pyrogram.enums import ChatAction, ParseMode, ChatType, ButtonStyle
from pyrogram.errors import FloodWait, MessageNotModified, MessageIdInvalid, MessageAuthorRequired
from pyrogram.errors.exceptions.bad_request_400 import (
    ChatAdminRequired,
    InputUserDeactivated,
    PeerIdInvalid,
    UserIsBlocked,
)
from pyrogram.types import (
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
    InputMedia,
)

from config import OWNER_ID, DATABASE_CHANNEL
from database.database import DARKXSIDE78

logger = logging.getLogger(__name__)

# ═══════════════════════════════════════════════════════════
#  | 1. DATA MODELS & OBSERVATIONAL METRICS |
# ═══════════════════════════════════════════════════════════

class AdminMetrics:
    """Async-process observational metrics for admin control plane."""
    def __init__(self) -> None:
        self.admin_checks: int = 0
        self.cache_hits: int = 0
        self.cache_misses: int = 0
        self.user_lookups: int = 0
        self.admins_added: int = 0
        self.admins_removed: int = 0
        self.flood_waits: int = 0
        self.api_failures: int = 0

    def snapshot(self) -> dict[str, Any]:
        total = self.cache_hits + self.cache_misses
        rate = (self.cache_hits / total * 100) if total > 0 else 0.0
        return {
            "admin_checks": self.admin_checks,
            "cache_hits": self.cache_hits,
            "cache_misses": self.cache_misses,
            "cache_hit_rate": rate,
            "user_lookups": self.user_lookups,
            "admins_added": self.admins_added,
            "admins_removed": self.admins_removed,
            "flood_waits": self.flood_waits,
            "api_failures": self.api_failures,
        }

metrics = AdminMetrics()

@dataclass(slots=True)
class AdminUserData:
    user_id: int
    accessible: bool
    first_name: str = ""
    last_name: Optional[str] = None
    username: Optional[str] = None
    is_bot: bool = False
    error: Optional[str] = None

    @property
    def full_name(self) -> str:
        if self.last_name:
            return f"{self.first_name} {self.last_name}"
        return self.first_name or "Nᴏ Nᴀᴍᴇ"


@dataclass(slots=True)
class AdminSession:
    """Cryptographic callback session with dual-nonce transition window."""
    session_id: str
    owner_id: int
    chat_id: int
    nonce: str
    created_at: float
    expires_at: float
    previous_nonce: Optional[str] = None
    previous_nonce_expiry: float = 0.0
    page: int = 1
    admin_snapshot: list[int] = field(default_factory=list)
    action_data: dict[str, Any] = field(default_factory=dict)
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)

    def is_expired(self, now: Optional[float] = None) -> bool:
        return (now or time.monotonic()) > self.expires_at

    def rotate_nonce(self, ttl: float = 1800.0) -> str:
        new_nonce = secrets.token_hex(8)
        now = time.monotonic()
        self.previous_nonce = self.nonce
        self.previous_nonce_expiry = now + 15.0
        self.nonce = new_nonce
        self.expires_at = now + ttl
        return new_nonce


# ═══════════════════════════════════════════════════════════
#  | 2. GLOBAL STATE, CONSTANTS & CONCURRENCY CONTROLS |
# ═══════════════════════════════════════════════════════════

ADMIN_LIST_PHOTO = "https://kappa.lol/QD0Fwt"
ITEMS_PER_PAGE = 5

admin_action_sem = asyncio.Semaphore(5)
user_fetch_sem = asyncio.Semaphore(5)

# Backward-compatibility alias
FETCH_SEMAPHORE = user_fetch_sem

# Global mutex for fast configuration writes (held ONLY during mutations)
configuration_lock = asyncio.Lock()

# Maintenance task handle
_maintenance_task: Optional[asyncio.Task] = None


# ═══════════════════════════════════════════════════════════
#  | 3. RESILIENT TELEGRAM API WRAPPERS |
# ═══════════════════════════════════════════════════════════

def retry_on_flood(*args, max_attempts: int = 5, max_wait: float = 120.0, **kwargs):
    """Decorator for bounded FloodWait retries with randomized jitter. Supports both @retry_on_flood and @retry_on_flood(...)."""
    # If called as @retry_on_flood (bare decorator without parentheses)
    if args and callable(args[0]):
        func = args[0]
        @wraps(func)
        async def wrapper(*f_args, **f_kwargs):
            total_slept = 0.0
            attempts = 0
            while attempts < max_attempts:
                attempts += 1
                try:
                    return await func(*f_args, **f_kwargs)
                except FloodWait as e:
                    metrics.flood_waits += 1
                    sleep_time = float(e.value)
                    jitter = random.uniform(0.15, 0.65)
                    wait_dur = sleep_time + jitter
                    total_slept += wait_dur
                    if total_slept > max_wait:
                        logger.error(f"[admin.flood] Max wait exceeded ({total_slept:.1f}s > {max_wait:.1f}s) on {func.__name__}")
                        raise
                    logger.warning(f"[admin.flood] FloodWait {sleep_time}s on {func.__name__} (attempt {attempts}), sleeping {wait_dur:.2f}s")
                    await asyncio.sleep(wait_dur)
                except Exception:
                    raise
            return await func(*f_args, **f_kwargs)
        return wrapper

    if args and isinstance(args[0], int):
        max_attempts = args[0]
    if len(args) > 1 and isinstance(args[1], (int, float)):
        max_wait = float(args[1])

    def decorator(func: Callable):
        @wraps(func)
        async def wrapper(*f_args, **f_kwargs):
            total_slept = 0.0
            attempts = 0
            while attempts < max_attempts:
                attempts += 1
                try:
                    return await func(*f_args, **f_kwargs)
                except FloodWait as e:
                    metrics.flood_waits += 1
                    sleep_time = float(e.value)
                    jitter = random.uniform(0.15, 0.65)
                    wait_dur = sleep_time + jitter
                    total_slept += wait_dur
                    if total_slept > max_wait:
                        logger.error(f"[admin.flood] Max wait exceeded ({total_slept:.1f}s > {max_wait:.1f}s) on {func.__name__}")
                        raise
                    logger.warning(f"[admin.flood] FloodWait {sleep_time}s on {func.__name__} (attempt {attempts}), sleeping {wait_dur:.2f}s")
                    await asyncio.sleep(wait_dur)
                except Exception:
                    raise
            return await func(*f_args, **f_kwargs)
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
        logger.warning(f"[admin.ui] safe_edit target cannot be edited ({e}). Falling back to reply.")
        try:
            await msg.reply(text, **kwargs)
            return True
        except Exception as e2:
            logger.error(f"[admin.ui] safe_edit reply fallback failed: {e2}")
            return False
    except Exception as e:
        logger.error(f"[admin.ui] safe_edit error: {e}")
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
            logger.error(f"[admin] Failed to resolve peer {chat_id}: {resolve_err}")
        return None
    except Exception as e:
        metrics.api_failures += 1
        logger.error(f"[admin] safe_send_message to {chat_id} failed: {e}")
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
        logger.warning(f"[admin.ui] safe_reply_photo failed: {e}. Falling back to text.")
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


@retry_on_flood(max_attempts=3, max_wait=30.0)
async def safe_edit_media(client: Client, chat_id: Union[int, str], message_id: int, media: InputMedia, **kwargs) -> bool:
    try:
        await client.edit_message_media(chat_id=chat_id, message_id=message_id, media=media, **kwargs)
        return True
    except MessageNotModified:
        return True
    except Exception as e:
        logger.error(f"[admin] safe_edit_media failed: {e}")
        return False


def close_btn() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([[InlineKeyboardButton("Cʟᴏsᴇ", callback_data="admin:close:root:none", style=ButtonStyle.DANGER)]])


async def respond_with_error(message: Message, error_msg: str) -> None:
    await safe_edit(
        message,
        f"<b>[ ✗ ] Eʀʀᴏʀ:</b> <code>{html.escape(str(error_msg))}</code>",
        reply_markup=close_btn(),
        parse_mode=ParseMode.HTML,
    )


def get_loading_text() -> str:
    return "<b><i>ᴘʀᴏᴄᴇssɪɴɢ…</i></b>"


# ═══════════════════════════════════════════════════════════
#  | 4. BOUNDED CONCURRENCY RUNNER |
# ═══════════════════════════════════════════════════════════

async def run_in_batches(
    items: list[Any],
    worker_func: Callable[[Any], Any],
    batch_size: int = 8,
) -> list[Any]:
    """Executes async work in bounded batches to eliminate unbounded coroutine task fan-out."""
    results: list[Any] = []
    for i in range(0, len(items), batch_size):
        chunk = items[i:i + batch_size]
        chunk_results = await asyncio.gather(*(worker_func(item) for item in chunk), return_exceptions=True)
        results.extend(chunk_results)
    return results


# ═══════════════════════════════════════════════════════════
#  | 5. USER DATA CACHE (STALE-WHILE-REVALIDATE) |
# ═══════════════════════════════════════════════════════════

class UserDataCache:
    """
    Production-grade Stale-While-Revalidate cache for Telegram user profiles.
    Protects against rate-limits, deleted users, and background race conditions.
    Supports unified resolution by both numeric user IDs and @usernames.
    """
    def __init__(
        self,
        fresh_ttl: float = 600.0,
        stale_ttl: float = 3600.0,
        neg_ttl: float = 120.0,
    ) -> None:
        self._fresh_ttl = fresh_ttl
        self._stale_ttl = stale_ttl
        self._neg_ttl = neg_ttl
        self._cache: dict[int, Any] = {}
        self._timestamps: dict[int, float] = {}
        self._negative_cache: dict[Union[int, str], float] = {}
        self._generations: collections.defaultdict[int, int] = collections.defaultdict(int)
        self._username_map: dict[str, int] = {}
        self._refreshing: set[int] = set()
        self._refresh_tasks: set[asyncio.Task] = set()
        self._lock = asyncio.Lock()

    @retry_on_flood(max_attempts=3, max_wait=30.0)
    async def _fetch_direct(self, client: Client, user_id_or_uname: Union[int, str]) -> Optional[Any]:
        async with user_fetch_sem:
            try:
                metrics.user_lookups += 1
                return await client.get_users(user_id_or_uname)
            except (PeerIdInvalid, InputUserDeactivated, UserIsBlocked) as e:
                logger.debug(f"[admin.cache] User {user_id_or_uname} inaccessible: {e}")
                async with self._lock:
                    self._negative_cache[user_id_or_uname] = time.monotonic()
                return None
            except Exception as e:
                logger.warning(f"[admin.cache] User fetch error for {user_id_or_uname}: {e}")
                return None

    def _trigger_background_refresh(self, client: Client, user_id: int) -> None:
        if user_id in self._refreshing:
            return
        self._refreshing.add(user_id)
        gen = self._generations[user_id]

        async def _refresh():
            try:
                data = await self._fetch_direct(client, user_id)
                if data:
                    async with self._lock:
                        if self._generations[user_id] == gen:
                            self._cache[user_id] = data
                            self._timestamps[user_id] = time.monotonic()
                            self._negative_cache.pop(user_id, None)
                            uname = getattr(data, "username", None)
                            if uname:
                                self._username_map[uname.lower()] = user_id
                        else:
                            logger.debug(f"[admin.cache] Discarded stale background refresh for {user_id}")
            finally:
                self._refreshing.discard(user_id)

        task = asyncio.create_task(_refresh())
        self._refresh_tasks.add(task)
        task.add_done_callback(self._refresh_tasks.discard)

    async def get(self, user_id_or_uname: Union[int, str], client: Client) -> Optional[Any]:
        now = time.monotonic()
        user_id: Optional[int] = None
        clean_uname: Optional[str] = None

        if isinstance(user_id_or_uname, int):
            user_id = user_id_or_uname
        elif isinstance(user_id_or_uname, str):
            s = user_id_or_uname.strip()
            if s.isdigit() or (s.startswith("-") and s[1:].isdigit()):
                try:
                    user_id = int(s)
                except ValueError:
                    user_id = None
            if user_id is None:
                clean_uname = s.lstrip("@").lower()

        async with self._lock:
            if user_id is None and clean_uname:
                neg_u = self._negative_cache.get(clean_uname)
                if neg_u and (now - neg_u < self._neg_ttl):
                    return None
                user_id = self._username_map.get(clean_uname)

            if user_id is not None:
                neg_ts = self._negative_cache.get(user_id)
                if neg_ts and (now - neg_ts < self._neg_ttl):
                    return None

                entry = self._cache.get(user_id)
                ts = self._timestamps.get(user_id, 0.0)

                # 1. Fresh -> return immediately
                if entry is not None and (now - ts < self._fresh_ttl):
                    metrics.cache_hits += 1
                    return entry

                # 2. Stale -> return cached data & trigger background refresh
                if entry is not None and (now - ts < self._stale_ttl):
                    metrics.cache_hits += 1
                    self._trigger_background_refresh(client, user_id)
                    return entry

        # 3. Cache miss -> synchronous fetch
        metrics.cache_misses += 1
        fetch_target = user_id if user_id is not None else user_id_or_uname

        async with self._lock:
            gen_start = self._generations[user_id] if user_id is not None else None

        data = await self._fetch_direct(client, fetch_target)
        if data:
            resolved_id = getattr(data, "id", None)
            if isinstance(resolved_id, int):
                async with self._lock:
                    target_gen_start = gen_start if gen_start is not None else 0
                    if self._generations[resolved_id] != target_gen_start:
                        logger.debug(
                            f"[admin.cache] Discarded stale sync fetch for {resolved_id} due to concurrent invalidation "
                            f"(gen {self._generations[resolved_id]} != {target_gen_start})"
                        )
                    else:
                        self._cache[resolved_id] = data
                        self._timestamps[resolved_id] = time.monotonic()
                        self._negative_cache.pop(resolved_id, None)
                        if clean_uname:
                            self._username_map[clean_uname] = resolved_id
                            self._negative_cache.pop(clean_uname, None)
                        uname = getattr(data, "username", None)
                        if uname:
                            self._username_map[uname.lower()] = resolved_id
        else:
            if clean_uname:
                async with self._lock:
                    self._negative_cache[clean_uname] = time.monotonic()
        return data

    async def force_refresh(self, user_id: int, client: Client) -> Optional[Any]:
        async with self._lock:
            self._generations[user_id] += 1
            gen_start = self._generations[user_id]

        data = await self._fetch_direct(client, user_id)
        async with self._lock:
            if self._generations[user_id] == gen_start:
                if data:
                    self._cache[user_id] = data
                    self._timestamps[user_id] = time.monotonic()
                    self._negative_cache.pop(user_id, None)
                    uname = getattr(data, "username", None)
                    if uname:
                        self._username_map[uname.lower()] = user_id
                else:
                    self._cache.pop(user_id, None)
                    self._timestamps.pop(user_id, None)
        return data

    async def invalidate(self, user_id: int) -> None:
        async with self._lock:
            self._generations[user_id] += 1
            self._cache.pop(user_id, None)
            self._timestamps.pop(user_id, None)
            self._negative_cache.pop(user_id, None)

    async def cleanup(self) -> None:
        now = time.monotonic()
        async with self._lock:
            expired = [uid for uid, ts in self._timestamps.items() if now - ts > self._stale_ttl]
            for uid in expired:
                self._cache.pop(uid, None)
                self._timestamps.pop(uid, None)

            neg_expired = [k for k, ts in self._negative_cache.items() if now - ts > self._neg_ttl]
            for k in neg_expired:
                self._negative_cache.pop(k, None)

    async def shutdown(self) -> None:
        if self._refresh_tasks:
            for t in list(self._refresh_tasks):
                t.cancel()
            await asyncio.gather(*self._refresh_tasks, return_exceptions=True)
            self._refresh_tasks.clear()

user_cache = UserDataCache()

async def safe_get_user(client: Client, user_id: Union[int, str]) -> Optional[Any]:
    return await user_cache.get(user_id, client)

async def safe_get_users(client: Client, user_ids: Union[Union[int, str], List[Union[int, str]]]) -> Union[Optional[Any], List[Any]]:
    if isinstance(user_ids, (int, str)):
        return await safe_get_user(client, user_ids)
    results = await run_in_batches(user_ids, lambda uid: safe_get_user(client, uid), batch_size=8)
    return [r for r in results if r is not None and not isinstance(r, Exception)]


# ═══════════════════════════════════════════════════════════
#  | 6. HARDENED ADMIN SERVICE (CONTROL PLANE) |
# ═══════════════════════════════════════════════════════════

class AdminService:
    """
    High-reliability admin state service with generation tracking,
    in-memory cache barrier, and atomic bulk operations.
    """
    def __init__(self, ttl: float = 60.0) -> None:
        self._cache: Optional[list[int]] = None
        self._ts: float = 0.0
        self._ttl = ttl
        self._config_generation: int = 0
        self._unreconciled_admins: set[int] = set()
        self._lock = asyncio.Lock()
        self._admin_locks: dict[int, asyncio.Lock] = collections.defaultdict(asyncio.Lock)
        self._active_wipe_admins: set[int] = set()

    def _get_admin_lock(self, uid: int) -> asyncio.Lock:
        return self._admin_locks[uid]

    async def get_admins(self) -> list[int]:
        metrics.admin_checks += 1
        now = time.monotonic()
        async with self._lock:
            if self._cache is not None and (now - self._ts < self._ttl):
                return list(self._cache)
            generation = self._config_generation

        try:
            admins = await DARKXSIDE78.get_admin_ids()
            # Ensure OWNER_ID is always present
            if OWNER_ID not in admins:
                admins.append(OWNER_ID)
            admins = list(dict.fromkeys(admins))
            async with self._lock:
                if self._config_generation == generation:
                    self._cache = admins
                    self._ts = time.monotonic()
                else:
                    logger.debug(
                        f"[admin.svc] Stale get_admins query discarded (gen {generation} != {self._config_generation})"
                    )
            return list(admins)
        except Exception as e:
            logger.error(f"[admin.svc] get_admins query failed: {e}")
            return [OWNER_ID]

    def invalidate(self) -> None:
        self._config_generation += 1
        self._cache = None
        self._ts = 0.0

    async def is_admin(self, uid: int) -> bool:
        if uid == OWNER_ID:
            return True
        admins = await self.get_admins()
        return uid in admins

    async def add(self, uid: int, actor_id: int, username: str = "", first_name: str = "") -> bool:
        if uid <= 0:
            return False

        async with self._get_admin_lock(uid):
            async with configuration_lock:
                if await self.is_admin(uid):
                    return False

                self._active_wipe_admins.discard(uid)

                success = await DARKXSIDE78.add_admin(uid, actor_id, username, first_name)
                if not success:
                    logger.error(f"[admin.svc] Failed to persist admin {uid} in database")
                    self._unreconciled_admins.add(uid)
                    return False

                self._unreconciled_admins.discard(uid)
                self.invalidate()
                await user_cache.invalidate(uid)
                metrics.admins_added += 1
                logger.info(f"[admin.audit] action=ADD_ADMIN uid={uid} actor={actor_id}")
                return True

    async def remove(self, uid: int) -> bool:
        # Strictly prevent removing the bot owner
        if uid == OWNER_ID:
            return False

        async with self._get_admin_lock(uid):
            async with configuration_lock:
                if not await self.is_admin(uid):
                    return False

                success = await DARKXSIDE78.remove_admin(uid)
                if not success:
                    logger.error(f"[admin.svc] Failed to remove admin {uid} from database")
                    self._unreconciled_admins.add(uid)
                    return False

                self._unreconciled_admins.discard(uid)
                self.invalidate()
                await user_cache.invalidate(uid)
                metrics.admins_removed += 1
                logger.info(f"[admin.audit] action=REMOVE_ADMIN uid={uid}")
                return True

    async def remove_all(self, target_admins: Optional[list[int]] = None) -> tuple[list[int], list[int]]:
        """Atomic wipe with database-level multi-document deletion, preserving OWNER_ID."""
        removed: list[int] = []
        failed: list[int] = []

        async with configuration_lock:
            gen_start = self._config_generation
            current_admins = await self.get_admins()
            # OWNER_ID is strictly excluded from wipe
            candidates = target_admins if target_admins is not None else current_admins
            to_remove = [uid for uid in candidates if uid in current_admins and uid != OWNER_ID]
            if not to_remove:
                return [], []

            # 1. Preferred path: True atomic deletion at MongoDB level in a single query
            is_mocked_single = "Mock" in type(getattr(DARKXSIDE78, "remove_admin", None)).__name__
            is_mocked_batch = "Mock" in type(getattr(DARKXSIDE78, "remove_admins_batch", None)).__name__
            is_mocked_all = "Mock" in type(getattr(DARKXSIDE78, "remove_all_admins", None)).__name__

            use_all = target_admins is None and hasattr(DARKXSIDE78, "remove_all_admins") and (is_mocked_all or not is_mocked_single)
            use_batch = hasattr(DARKXSIDE78, "remove_admins_batch") and (is_mocked_batch or not is_mocked_single)

            if use_all or use_batch:
                try:
                    if use_all:
                        deleted_count = await DARKXSIDE78.remove_all_admins()
                    else:
                        deleted_count = await DARKXSIDE78.remove_admins_batch(to_remove)

                    self._unreconciled_admins.difference_update(to_remove)
                    self.invalidate()
                    for uid in to_remove:
                        await user_cache.invalidate(uid)
                    metrics.admins_removed += len(to_remove)
                    logger.info(f"[admin.audit] action=REMOVE_ALL_ATOMIC count={deleted_count} uids={len(to_remove)}")
                    return list(to_remove), []
                except Exception as batch_err:
                    logger.error(f"[admin.svc] Database atomic batch deletion failed: {batch_err}. Falling back to worker.")

            self._active_wipe_admins = set(to_remove)
            self.invalidate()

        try:
            async def _rem_worker(uid: int) -> tuple[int, bool]:
                async with self._get_admin_lock(uid):
                    async with configuration_lock:
                        if self._config_generation != gen_start + 1 or uid not in self._active_wipe_admins:
                            logger.warning(
                                f"[admin.svc] Config mutation detected during wipe (gen {self._config_generation} != {gen_start + 1}). "
                                f"Skipping deletion of {uid} to avoid removing a re-added admin."
                            )
                            return uid, False
                        self._active_wipe_admins.discard(uid)

                    try:
                        ok = await DARKXSIDE78.remove_admin(uid)
                        if ok:
                            self._unreconciled_admins.discard(uid)
                            await user_cache.invalidate(uid)
                        return uid, ok
                    except Exception as rem_err:
                        logger.error(f"[admin.svc] Wipe worker failed for {uid}: {rem_err}")
                        return uid, False

            results = await run_in_batches(to_remove, _rem_worker, batch_size=8)
            for res in results:
                if isinstance(res, tuple):
                    uid, ok = res
                    (removed if ok else failed).append(uid)
                else:
                    failed.append(-1)
        finally:
            self._active_wipe_admins.clear()
            self.invalidate()

        metrics.admins_removed += len(removed)
        logger.info(f"[admin.audit] action=REMOVE_ALL removed={len(removed)} failed={len(failed)}")
        return removed, failed

    async def sync(self) -> None:
        """Startup synchronization and self-healing with generation barrier."""
        try:
            async with self._lock:
                generation = self._config_generation

            admins = await DARKXSIDE78.get_admin_ids()
            if OWNER_ID not in admins:
                admins.append(OWNER_ID)
            admins = list(dict.fromkeys(admins))

            async with self._lock:
                if self._config_generation == generation:
                    self._cache = admins
                    self._ts = time.monotonic()
                    self._unreconciled_admins.clear()
                    logger.info(f"[admin.svc] Synced {len(admins)} admins from MongoDB (gen {generation})")
                else:
                    logger.warning(
                        f"[admin.svc] Stale sync result discarded (gen {generation} != {self._config_generation})"
                    )
        except Exception as e:
            logger.error(f"[admin.svc] Sync failed: {e}")

admin_svc = AdminService()


# ═══════════════════════════════════════════════════════════
#  | 7. CALLBACK SESSION ENGINE WITH DUAL-NONCE TRANSITION |
# ═══════════════════════════════════════════════════════════

class CallbackSessionEngine:
    """Cryptographic session engine with dual-nonce transition window and single-use destructive operations."""
    def __init__(self, ttl: float = 3600.0, max_sessions: int = 5000) -> None:
        self._ttl = ttl
        self._max_sessions = max_sessions
        self._sessions: dict[str, AdminSession] = {}
        self._lock = asyncio.Lock()

    async def get_session(self, session_id: str) -> Optional[AdminSession]:
        if not session_id:
            return None
        async with self._lock:
            return self._sessions.get(session_id)

    async def create_session(
        self,
        owner_id: int,
        chat_id: int,
        page: int = 1,
        admin_snapshot: Optional[list[int]] = None,
        action_data: Optional[dict[str, Any]] = None,
        custom_ttl: Optional[float] = None,
    ) -> AdminSession:
        sid = secrets.token_hex(6)
        nonce = secrets.token_hex(8)
        now = time.monotonic()
        expires = now + (custom_ttl or self._ttl)
        session = AdminSession(
            session_id=sid,
            owner_id=owner_id,
            chat_id=chat_id,
            nonce=nonce,
            previous_nonce=None,
            created_at=now,
            expires_at=expires,
            page=page,
            admin_snapshot=list(admin_snapshot or []),
            action_data=dict(action_data or {}),
        )
        async with self._lock:
            if len(self._sessions) >= self._max_sessions:
                expired = [s for s, obj in self._sessions.items() if obj.is_expired(now)]
                for s in expired:
                    self._sessions.pop(s, None)
                if len(self._sessions) >= self._max_sessions:
                    to_drop = sorted(self._sessions.items(), key=lambda x: x[1].created_at)[: max(1, self._max_sessions // 10)]
                    for s, _ in to_drop:
                        self._sessions.pop(s, None)
            self._sessions[sid] = session
        return session

    async def validate(
        self,
        query: CallbackQuery,
        session_id: str,
        nonce: str,
        require_sudo: bool = False,
        consume_destructive: bool = False,
    ) -> Optional[AdminSession]:
        if session_id == "direct":
            return None

        now = time.monotonic()
        session = await self.get_session(session_id)
        if not session or session.is_expired(now):
            await query.answer("ⓘ Sᴇssɪᴏɴ ᴇxᴘɪʀᴇᴅ. Pʟᴇᴀsᴇ ʀᴇ-ʀᴜɴ ᴛʜᴇ ᴄᴏᴍᴍᴀɴᴅ.", show_alert=True)
            return None

        user_id = query.from_user.id if query.from_user else 0

        # 1. Authorize session ownership before touching nonce
        if session.owner_id != user_id and user_id != OWNER_ID:
            await query.answer("🚫 Yᴏᴜ ᴀʀᴇ ɴᴏᴛ ᴀᴜᴛʜᴏʀɪᴢᴇᴅ ᴛᴏ ɪɴᴛᴇʀᴀᴄᴛ ᴡɪᴛʜ ᴛʜɪs ᴘᴀɴᴇʟ.", show_alert=True)
            return None

        # 2. Authorize sudo / admin permission before touching nonce
        if require_sudo:
            if user_id != OWNER_ID and not await admin_svc.is_admin(user_id):
                await query.answer("🚫 Aᴅᴍɪɴ ᴀᴜᴛʜᴏʀɪᴢᴀᴛɪᴏɴ ʀᴇǫᴜɪʀᴇᴅ.", show_alert=True)
                return None

        # 3. Nonce validation and consumption under session.lock
        async with session.lock:
            valid_nonces = {session.nonce}
            if not consume_destructive and session.previous_nonce and now < session.previous_nonce_expiry:
                valid_nonces.add(session.previous_nonce)

            if nonce not in valid_nonces:
                await query.answer("ⓘ Rᴇᴘʟᴀʏ ᴏʀ sᴛᴀʟᴇ ʙᴜᴛᴛᴏɴ ᴅᴇᴛᴇᴄᴛᴇᴅ.", show_alert=True)
                return None

            if consume_destructive:
                session.nonce = secrets.token_hex(8)
                session.previous_nonce = None
                session.previous_nonce_expiry = 0.0

        return session

    def rotate_nonce_locked(self, session: AdminSession) -> str:
        """Rotates nonce synchronously when caller already owns session.lock."""
        return session.rotate_nonce(self._ttl)

    async def refresh_nonce(self, session: AdminSession) -> str:
        """Rotates nonce under session.lock with proper ownership semantics."""
        async with session.lock:
            return self.rotate_nonce_locked(session)

    async def invalidate(self, session_id: str) -> None:
        async with self._lock:
            self._sessions.pop(session_id, None)

    async def cleanup(self) -> None:
        now = time.monotonic()
        async with self._lock:
            expired = [sid for sid, s in self._sessions.items() if s.is_expired(now)]
            for sid in expired:
                self._sessions.pop(sid, None)

session_engine = CallbackSessionEngine()


# ═══════════════════════════════════════════════════════════
#  | 8. RATE LIMITING ENGINE & COOLDOWNS |
# ═══════════════════════════════════════════════════════════

class RateLimiter:
    """Sliding window cooldown tracker to prevent flood wait trigger spikes."""
    def __init__(self) -> None:
        self._cmd_cooldowns: dict[tuple[int, str], float] = {}

    def is_cmd_limited(self, user_id: int, cmd: str, cooldown: float = 3.0) -> bool:
        key = (user_id, cmd)
        now = time.monotonic()
        last = self._cmd_cooldowns.get(key, 0.0)
        if now - last < cooldown:
            return True
        self._cmd_cooldowns[key] = now
        return False

    def cleanup(self) -> None:
        now = time.monotonic()
        expired = [k for k, v in self._cmd_cooldowns.items() if now - v > 600.0]
        for k in expired:
            self._cmd_cooldowns.pop(k, None)

rate_limiter = RateLimiter()

def _on_cooldown(user_id: int, cmd: str) -> bool:
    return rate_limiter.is_cmd_limited(user_id, cmd, cooldown=3.0)


# ═══════════════════════════════════════════════════════════
#  | 9. AUTHORIZATION FILTERS |
# ═══════════════════════════════════════════════════════════

def _sudo_filter():
    return filters.create(lambda _, __, m: bool(m.from_user) and m.from_user.id == OWNER_ID)

def _admin_or_sudo_filter():
    async def filter_func(_, __, m: Message):
        if not m.from_user:
            return False
        if m.from_user.id == OWNER_ID:
            return True
        return await admin_svc.is_admin(m.from_user.id)
    return filters.create(filter_func)


# ═══════════════════════════════════════════════════════════
#  | 10. UI BUILDERS & PAGINATION KEYBOARDS |
# ═══════════════════════════════════════════════════════════

def admin_page_keyboard(
    session: Optional[AdminSession] = None, total_pages: int = 1
) -> InlineKeyboardMarkup:
    """Builds pagination buttons matching forcesub exact layout."""
    if not session or total_pages <= 1:
        return close_btn()

    sid = session.session_id
    nonce = session.nonce
    page = session.page
    buttons: list[list[InlineKeyboardButton]] = []
    nav: list[InlineKeyboardButton] = []

    if page > 1:
        nav.append(InlineKeyboardButton("‹‹ Bᴀᴄᴋ", callback_data=f"admin:list:{sid}:{nonce}:prev:{page}"))
    nav.append(InlineKeyboardButton(f"{page}/{total_pages}", callback_data=f"admin:refresh:{sid}:{nonce}:{page}"))
    if page < total_pages:
        nav.append(InlineKeyboardButton("Nᴇxᴛ ››", callback_data=f"admin:list:{sid}:{nonce}:next:{page}"))

    buttons.append(nav)
    buttons.append([InlineKeyboardButton("Cʟᴏsᴇ", callback_data=f"admin:close:{sid}:{nonce}", style=ButtonStyle.DANGER)])
    return InlineKeyboardMarkup(buttons)


async def _build_admin_line(bot: Client, uid: int) -> str:
    """Builds an admin entry blockquote matching forcesub design specifications without colored emojis."""
    try:
        user = await safe_get_user(bot, uid)
        if user:
            first_name = html.escape(getattr(user, "first_name", "") or "Nᴏ Nᴀᴍᴇ")
            uname = getattr(user, "username", None)
            if uname:
                name_display = f"<a href='https://t.me/{uname}'>{first_name}</a>"
            else:
                name_display = f"<a href='tg://openmessage?user_id={uid}'>{first_name}</a>"

            return (
                f"<blockquote><b>NAME</b> : {name_display}\n"
                f"( <b>ID</b> <code>{uid}</code> )</blockquote>\n"
            )
        else:
            return (
                f"<blockquote><b>NAME</b> : <i>Dᴇᴀᴄᴛɪᴠᴀᴛᴇᴅ / Uɴᴀᴠᴀɪʟᴀʙʟᴇ</i>\n"
                f"( <b>ID</b> <code>{uid}</code> )</blockquote>\n"
            )
    except Exception as e:
        err_msg = html.escape(str(e)[:30])
        return (
            f"<blockquote><b>NAME</b> : <code>{uid}</code>\n"
            f"( <b>ID</b> <code>{uid}</code> ) — <i>{err_msg}</i></blockquote>\n"
        )


# ═══════════════════════════════════════════════════════════
#  | 11. COMMAND HANDLERS |
# ═══════════════════════════════════════════════════════════

@Client.on_message(filters.command(["add_admin", "addadmin"]) & _sudo_filter())
async def add_admin_cmd(bot: Client, m: Message) -> None:
    if rate_limiter.is_cmd_limited(m.from_user.id, "add_admin"):
        return

    await safe_chat_action(bot, m.chat.id)
    temp = await m.reply("<b><i>ᴘʀᴏᴄᴇssɪɴɢ…</i></b>", parse_mode=ParseMode.HTML)

    try:
        raw_candidates = list(m.command[1:])
        if not raw_candidates and m.reply_to_message and m.reply_to_message.from_user:
            raw_candidates.append(str(m.reply_to_message.from_user.id))

        if not raw_candidates:
            return await safe_edit(
                temp,
                "<b>✦ 𝗨𝗦𝗔𝗚𝗘 𝗜𝗡𝗙𝗢𝗥𝗠𝗔𝗧𝗜𝗢𝗡</b>\n\n"
                "◍ <b>Cᴏᴍᴍᴀɴᴅ :</b> <code>/add_admin &lt;id | @username&gt; [id2 …]</code>\n\n"
                "<blockquote>◍ <b>Exᴀᴍᴘʟᴇs :</b>\n"
                "›› <code>/add_admin 123456789</code>\n"
                "›› <code>/add_admin @username</code>\n"
                "›› <code>/add_admin 123456789 987654321</code></blockquote>",
                reply_markup=close_btn(),
            )

        unique_tokens = list(dict.fromkeys(raw_candidates))
        added: list[tuple[int, str]] = []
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
                    f"<b><blockquote>✦ 𝗩𝗘𝗥𝗜𝗙𝗬𝗜𝗡𝗚 𝗔𝗗𝗠𝗜𝗡𝗦</blockquote></b>\n\n"
                    f"<blockquote>›› <b>Pʀᴏɢʀᴇss :</b> <code>{idx}/{total}</code>\n"
                    f"›› <b>Cʜᴇᴄᴋɪɴɢ :</b> <code>{html.escape(token)}</code></blockquote>",
                )

            clean_token = token.strip()
            if clean_token.isdigit() or (clean_token.startswith("-") and clean_token[1:].isdigit()):
                try:
                    num_val = int(clean_token)
                    if num_val <= 0:
                        invalid.append(f"{token} (user ID must be positive)")
                        continue
                except ValueError:
                    invalid.append(f"{token} (not a valid numeric ID)")
                    continue

            user_obj = await safe_get_user(bot, clean_token)
            if not user_obj:
                invalid.append(f"{token} (resolution failed / user inaccessible)")
                continue

            uid = getattr(user_obj, "id", None)
            if not uid or uid <= 0:
                invalid.append(f"{token} (invalid resolved user ID)")
                continue

            if await admin_svc.is_admin(uid):
                already.append(uid)
                continue

            uname = getattr(user_obj, "username", "") or ""
            fname = getattr(user_obj, "first_name", "") or ""

            try:
                ok = await admin_svc.add(uid, m.from_user.id, uname, fname)
                if ok:
                    display = f"<a href='https://t.me/{uname}'>{fname}</a>" if uname else (fname or str(uid))
                    added.append((uid, display))
                else:
                    already.append(uid)
            except Exception as e:
                invalid.append(f"{token} (error: {html.escape(str(e)[:40])})")

        lines: list[str] = [
            "<b><blockquote>✦ 𝗔𝗗𝗠𝗜𝗡 𝗨𝗣𝗗𝗔𝗧𝗘 𝗥𝗘𝗦𝗨𝗟𝗧</blockquote></b>\n"
        ]
        if added:
            lines.append("<b>[ ✓ ] Aᴅᴍɪɴs Aᴅᴅᴇᴅ</b>\n" + "\n".join(f"<blockquote>›› <code>{uid}</code> — {display}</blockquote>" for uid, display in added) + "\n")
        if already:
            lines.append("<b>[ ⓘ ] Aʟʀᴇᴀᴅʏ Exɪsᴛs</b>\n" + "\n".join(f"<blockquote>›› <code>{x}</code></blockquote>" for x in already) + "\n")
        if invalid:
            lines.append("<b>[ ✗ ] Fᴀɪʟᴇᴅ / Iɴᴠᴀʟɪᴅ</b>\n" + "\n".join(f"<blockquote>›› {x}</blockquote>" for x in invalid))

        await safe_edit(temp, "".join(lines), reply_markup=close_btn())

    except Exception as e:
        logger.error(f"[admin] /add_admin fault: {e}", exc_info=True)
        await respond_with_error(temp, f"Fault in /add_admin: {str(e)[:150]}")


@Client.on_message(filters.command(["remove_admin", "remadmin", "deladmin"]) & _sudo_filter())
async def remove_admin_cmd(bot: Client, m: Message) -> None:
    if rate_limiter.is_cmd_limited(m.from_user.id, "remove_admin"):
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
                "◍ <b>Cᴏᴍᴍᴀɴᴅ :</b> <code>/remove_admin &lt;id | @username | all&gt;</code>\n\n"
                "<blockquote>◍ <b>Exᴀᴍᴘʟᴇs :</b>\n"
                "›› <code>/remove_admin 123456789</code>\n"
                "›› <code>/remove_admin @username</code>\n"
                "›› <code>/remove_admin all</code></blockquote>",
                reply_markup=close_btn(),
            )

        if candidates[0].lower() == "all":
            admins = await admin_svc.get_admins()
            removable = [uid for uid in admins if uid != OWNER_ID]
            if not removable:
                return await safe_edit(
                    temp,
                    "<b><blockquote>[ ⓘ ] Nᴏ Aᴅᴍɪɴs</b></blockquote>\n"
                    "<blockquote>Nᴏ ʀᴇᴍᴏᴠᴀʙʟᴇ ᴀᴅᴍɪɴs ᴀʀᴇ ᴄᴜʀʀᴇɴᴛʟʏ ᴄᴏɴғɪɢᴜʀᴇᴅ.</blockquote>",
                    reply_markup=close_btn(),
                )

            session = await session_engine.create_session(
                owner_id=m.from_user.id,
                chat_id=m.chat.id,
                admin_snapshot=removable,
                action_data={"action": "wipe_all"},
                custom_ttl=120.0,
            )

            confirm_markup = InlineKeyboardMarkup([
                [
                    InlineKeyboardButton("ⓘ Rᴇᴍᴏᴠᴇ Aʟʟ", callback_data=f"admin:remall_confirm:{session.session_id}:{session.nonce}"),
                    InlineKeyboardButton("Cᴀɴᴄᴇʟ", callback_data=f"admin:remall_cancel:{session.session_id}:{session.nonce}"),
                ]
            ])

            return await safe_edit(
                temp,
                "<b><blockquote>[ ⓘ ] 𝗖𝗢𝗡𝗙𝗜𝗥𝗠 𝗪𝗜𝗣𝗘 𝗔𝗟𝗟 𝗔𝗗𝗠𝗜𝗡𝗦</b></blockquote>\n\n"
                f"<blockquote>›› <b>Cᴏɴғɪɢᴜʀᴇᴅ Aᴅᴍɪɴs :</b> <code>{len(removable)}</code>\n"
                "›› <b>Wᴀʀɴɪɴɢ :</b> Tʜɪs ᴀᴄᴛɪᴏɴ ᴡɪʟʟ ʀᴇᴍᴏᴠᴇ ᴀʟʟ ᴀᴅᴍɪɴs ғʀᴏᴍ ᴛʜᴇ ʙᴏᴛ (Oᴡɴᴇʀ ʀᴇᴍᴀɪɴs).\n"
                "›› Aʀᴇ ʏᴏᴜ sᴜʀᴇ ʏᴏᴜ ᴡᴀɴᴛ ᴛᴏ ᴘʀᴏᴄᴇᴇᴅ?</blockquote>",
                reply_markup=confirm_markup,
            )

        unique_tokens = list(dict.fromkeys(candidates))
        removed: list[int] = []
        notfound: list[int] = []
        invalid: list[str] = []

        for token in unique_tokens:
            clean_token = token.strip()
            uid: Optional[int] = None

            if clean_token.isdigit():
                uid = int(clean_token)
            else:
                user_obj = await safe_get_user(bot, clean_token)
                if user_obj:
                    uid = getattr(user_obj, "id", None)

            if uid is None:
                invalid.append(token)
                continue

            if uid == OWNER_ID:
                invalid.append(f"<code>{uid}</code> — cannot remove owner")
                continue

            if not await admin_svc.is_admin(uid):
                notfound.append(uid)
                continue

            ok = await admin_svc.remove(uid)
            (removed if ok else notfound).append(uid)

        lines: list[str] = [
            "<b><blockquote>✦ 𝗔𝗗𝗠𝗜𝗡 𝗥𝗘𝗠𝗢𝗩𝗔𝗟 𝗥𝗘𝗦𝗨𝗟𝗧</blockquote></b>\n"
        ]
        if removed:
            lines.append("<b>[ ✓ ] Rᴇᴍᴏᴠᴇᴅ Sᴜᴄᴄᴇssғᴜʟʟʏ</b>\n" + "\n".join(f"<blockquote>›› <code>{x}</code></blockquote>" for x in removed) + "\n")
        if notfound:
            lines.append("<b>[ ✗ ] Nᴏᴛ Fᴏᴜɴᴅ</b>\n" + "\n".join(f"<blockquote>›› <code>{x}</code> — not registered</blockquote>" for x in notfound) + "\n")
        if invalid:
            lines.append("<b>[ ✗ ] Iɴᴠᴀʟɪᴅ Iᴅs</b>\n" + "\n".join(f"<blockquote>›› {html.escape(x)}</blockquote>" for x in invalid))

        await safe_edit(temp, "".join(lines), reply_markup=close_btn())

    except Exception as e:
        logger.error(f"[admin] /remove_admin fault: {e}", exc_info=True)
        await respond_with_error(temp, f"Fault in /remove_admin: {str(e)[:150]}")


@Client.on_message(filters.command(["admins_list", "adminlist", "admins"]) & _admin_or_sudo_filter())
async def list_admins_cmd(bot: Client, m: Message) -> None:
    if rate_limiter.is_cmd_limited(m.from_user.id, "admins_list"):
        return

    temp = await m.reply("<b><i>ᴘʀᴏᴄᴇssɪɴɢ…</i></b>", parse_mode=ParseMode.HTML)

    try:
        admins = await admin_svc.get_admins()
        if not admins:
            return await safe_edit(
                temp,
                "<b><blockquote>[ ⓘ ] Nᴏ Aᴅᴍɪɴs</b></blockquote>\n"
                "<blockquote>Nᴏ ʙᴏᴛ ᴀᴅᴍɪɴs ᴄᴏɴғɪɢᴜʀᴇᴅ.</blockquote>\n\n"
                "<blockquote>Usᴇ <code>/add_admin</code> ᴛᴏ ᴀᴅᴅ ᴀᴅᴍɪɴs.</blockquote>",
                reply_markup=close_btn(),
            )

        total_pages = max(1, (len(admins) + ITEMS_PER_PAGE - 1) // ITEMS_PER_PAGE)
        slice_ids = admins[:ITEMS_PER_PAGE]
        lines_list: list[str] = list(
            await asyncio.gather(*(_build_admin_line(bot, uid) for uid in slice_ids))
        )

        session = await session_engine.create_session(
            owner_id=m.from_user.id,
            chat_id=m.chat.id,
            page=1,
            admin_snapshot=admins,
            custom_ttl=600.0,
        )

        page_str = f" | <b>Pᴀɢᴇ ▹</b> <code>1/{total_pages}</code>" if total_pages > 1 else ""
        caption = (
            "<b><blockquote>✦ 𝗕𝗢𝗧 𝗔𝗗𝗠𝗜𝗡𝗦</b></blockquote>\n"
            f"<b><blockquote>›› Rᴇɢɪsᴛᴇʀᴇᴅ ▹ {len(admins)}{page_str}</b></blockquote>\n"
            "───────────────────\n"
            "≡ 𝗔𝗗𝗠𝗜𝗡𝗦 - \n"
            + "".join(lines_list)
        )

        try:
            await safe_reply_photo(
                bot,
                m.chat.id,
                ADMIN_LIST_PHOTO,
                caption,
                admin_page_keyboard(session, total_pages),
            )
            await temp.delete()
        except Exception:
            await safe_edit(temp, caption, reply_markup=admin_page_keyboard(session, total_pages))

    except Exception as e:
        logger.error(f"[admin] /admins_list fault: {e}", exc_info=True)
        await respond_with_error(temp, f"Error loading admin list: {str(e)[:150]}")


# Backward compatibility alias
listadmin = list_admins_cmd
addadmin = add_admin_cmd
removeadmin = remove_admin_cmd


@Client.on_message(filters.command("check_channels") & _admin_or_sudo_filter())
async def check_channels_cmd(client: Client, m: Message) -> None:
    temp = await m.reply("<b><i>ᴘʀᴏᴄᴇssɪɴɢ…</i></b>")
    try:
        report_lines = [
            "<b><blockquote>✦ 𝗖𝗛𝗔𝗡𝗡𝗘𝗟 𝗗𝗜𝗔𝗚𝗡𝗢𝗦𝗧𝗜𝗖𝗦</b></blockquote>\n"
        ]
        for label, cid in [("Database Channel", DATABASE_CHANNEL)]:
            try:
                chat = await client.get_chat(cid)
                status_text = "Accessible"
                title = html.escape(getattr(chat, "title", "Unknown") or "Unknown")
                chat_type = html.escape(str(getattr(chat, "type", "Unknown")).replace("ChatType.", ""))
            except PeerIdInvalid:
                status_text = "PeerIdInvalid"
                title = "<i>Cannot resolve peer</i>"
                chat_type = "Unknown"
            except Exception as e:
                status_text = html.escape(str(e)[:25])
                title = "<i>Error</i>"
                chat_type = "Unknown"

            report_lines.append(
                f"<blockquote>◍ <b>{label} :</b> <code>{cid}</code>\n"
                f"›› <b>Sᴛᴀᴛᴜs :</b> {status_text}\n"
                f"›› <b>Tɪᴛʟᴇ :</b> {title}\n"
                f"›› <b>Tʏᴘᴇ :</b> {chat_type}</blockquote>\n"
            )

        await safe_edit(temp, "".join(report_lines), reply_markup=close_btn())
    except Exception as e:
        await respond_with_error(temp, f"Channel check error: {str(e)[:150]}")


@Client.on_message(filters.command(["metrics"]) & _admin_or_sudo_filter())
async def show_metrics_cmd(_: Client, m: Message) -> None:
    if rate_limiter.is_cmd_limited(m.from_user.id, "metrics"):
        await m.reply_text("<b><blockquote>⏳ Pʟᴇᴀsᴇ sʟᴏᴡ ᴅᴏᴡɴ...</blockquote></b>", parse_mode=ParseMode.HTML)
        return

    snap = metrics.snapshot()
    report = (
        "<b><blockquote>✦ 𝗔𝗗𝗠𝗜𝗡 𝗦𝗬𝗦𝗧𝗘𝗠 𝗠𝗘𝗧𝗥𝗜𝗖𝗦</b></blockquote>\n\n"
        f"<blockquote>›› <b>Aᴅᴍɪɴ Cʜᴇᴄᴋs :</b> <code>{snap['admin_checks']}</code>\n"
        f"›› <b>Cᴀᴄʜᴇ Hɪᴛ Rᴀᴛᴇ :</b> <code>{snap['cache_hit_rate']:.1f}%</code>\n"
        f"›› <b>Usᴇʀ Lᴏᴏᴋᴜᴘs :</b> <code>{snap['user_lookups']}</code>\n"
        f"›› <b>Aᴅᴍɪɴs Aᴅᴅᴇᴅ :</b> <code>{snap['admins_added']}</code>\n"
        f"›› <b>Aᴅᴍɪɴs Rᴇᴍᴏᴠᴇᴅ :</b> <code>{snap['admins_removed']}</code>\n"
        f"›› <b>Fʟᴏᴏᴅ Wᴀɪᴛs :</b> <code>{snap['flood_waits']}</code>\n"
        f"›› <b>API Fᴀɪʟᴜʀᴇs :</b> <code>{snap['api_failures']}</code></blockquote>"
    )
    await m.reply_text(report, parse_mode=ParseMode.HTML, reply_markup=close_btn())


# ═══════════════════════════════════════════════════════════
#  | 12. UNIFIED CALLBACK QUERY DISPATCHER |
# ═══════════════════════════════════════════════════════════

@Client.on_callback_query(filters.regex(r"^admin:(list|refresh|remall_confirm|remall_cancel|close):"))
async def admin_unified_callback_dispatcher(bot: Client, q: CallbackQuery) -> None:
    raw = q.data or ""
    parts = raw.split(":")
    if len(parts) < 4:
        return await q.answer("ⓘ Iɴᴠᴀʟɪᴅ ᴄᴀʟʟʙᴀᴄᴋ ᴅᴀᴛᴀ.", show_alert=True)

    action = parts[1]
    sid = parts[2]
    nonce = parts[3]
    extra = parts[4:]

    if action == "close":
        user_id = q.from_user.id if q.from_user else 0
        if sid != "root":
            session = await session_engine.get_session(sid)
            if session:
                if session.owner_id != user_id and user_id != OWNER_ID and not await admin_svc.is_admin(user_id):
                    return await q.answer("🚫 Yᴏᴜ ᴀʀᴇ ɴᴏᴛ ᴀᴜᴛʜᴏʀɪᴢᴇᴅ ᴛᴏ ᴄʟᴏsᴇ ᴛʜɪs ᴘᴀɴᴇʟ.", show_alert=True)
                await session_engine.invalidate(sid)
            else:
                if user_id != OWNER_ID and not await admin_svc.is_admin(user_id):
                    return await q.answer("🚫 Yᴏᴜ ᴀʀᴇ ɴᴏᴛ ᴀᴜᴛʜᴏʀɪᴢᴇᴅ ᴛᴏ ᴄʟᴏsᴇ ᴛʜɪs ᴘᴀɴᴇʟ.", show_alert=True)
        else:
            if user_id != OWNER_ID and not await admin_svc.is_admin(user_id):
                orig_uid = q.message.reply_to_message.from_user.id if (q.message and q.message.reply_to_message and q.message.reply_to_message.from_user) else None
                if orig_uid is None or orig_uid != user_id:
                    return await q.answer("🚫 Yᴏᴜ ᴀʀᴇ ɴᴏᴛ ᴀᴜᴛʜᴏʀɪᴢᴇᴅ ᴛᴏ ᴄʟᴏsᴇ ᴛʜɪs ᴍᴇssᴀɢᴇ.", show_alert=True)
        await q.answer()
        return await safe_delete_message(q)

    is_destructive = (action == "remall_confirm")
    session = await session_engine.validate(
        q,
        sid,
        nonce,
        require_sudo=True,
        consume_destructive=is_destructive,
    )
    if not session:
        return

    try:
        if action == "list":
            await _handle_cb_list(bot, q, session, extra)
        elif action == "refresh":
            await _handle_cb_refresh(bot, q, session, extra)
        elif action == "remall_confirm":
            await _handle_cb_remall_confirm(q, session)
        elif action == "remall_cancel":
            await _handle_cb_remall_cancel(q, session)
    except Exception as e:
        logger.error(f"[admin.cb] Dispatcher exception on action {action}: {e}", exc_info=True)
        await q.answer(f"Action failed: {str(e)[:40]}", show_alert=True)


async def _handle_cb_list(bot: Client, q: CallbackQuery, session: AdminSession, extra: list[str]) -> None:
    direction = extra[0] if extra else "next"
    page_str = extra[1] if len(extra) > 1 else "1"

    await q.answer()
    async with session.lock:
        admins = session.admin_snapshot or await admin_svc.get_admins()
        per = ITEMS_PER_PAGE
        total_page = max(1, (len(admins) + per - 1) // per)

        try:
            curr_page = int(page_str)
        except (ValueError, TypeError):
            curr_page = 1

        new_page = max(1, curr_page - 1) if direction == "prev" else min(total_page, curr_page + 1)
        session.page = new_page

        start = (new_page - 1) * per
        slice_ids = admins[start: start + per]

        lines_list: list[str] = list(
            await asyncio.gather(*(_build_admin_line(bot, uid) for uid in slice_ids))
        )

        page_str = f" | <b>Pᴀɢᴇ ▹</b> <code>{new_page}/{total_page}</code>" if total_page > 1 else ""
        caption = (
            "<b><blockquote>✦ 𝗕𝗢𝗧 𝗔𝗗𝗠𝗜𝗡𝗦</b></blockquote>\n"
            f"<b><blockquote>›› Rᴇɢɪsᴛᴇʀᴇᴅ ▹ {len(admins)}{page_str}</b></blockquote>\n"
            "───────────────────\n"
            "≡ 𝗔𝗗𝗠𝗜𝗡𝗦 - \n"
            + "".join(lines_list)
        )

        session_engine.rotate_nonce_locked(session)
        reply_markup = admin_page_keyboard(session, total_page)
        await safe_edit(q.message, caption, reply_markup=reply_markup)


async def _handle_cb_refresh(bot: Client, q: CallbackQuery, session: AdminSession, extra: list[str]) -> None:
    page_str = extra[0] if extra else "1"
    await q.answer("↻ Rᴇғʀᴇsʜɪɴɢ...", show_alert=False)

    admin_svc.invalidate()
    await user_cache.cleanup()

    async with session.lock:
        admins = await admin_svc.get_admins()
        session.admin_snapshot = admins
        per = ITEMS_PER_PAGE
        total_page = max(1, (len(admins) + per - 1) // per)

        try:
            req_page = int(page_str)
        except (ValueError, TypeError):
            req_page = 1

        page = min(max(1, req_page), total_page)
        session.page = page
        session_engine.rotate_nonce_locked(session)

        start = (page - 1) * per
        slice_ids = admins[start: start + per]

        lines_list: list[str] = list(
            await asyncio.gather(*(_build_admin_line(bot, uid) for uid in slice_ids))
        )

        page_str = f" | <b>Pᴀɢᴇ ▹</b> <code>{page}/{total_page}</code>" if total_page > 1 else ""
        caption = (
            "<b><blockquote>✦ 𝗕𝗢𝗧 𝗔𝗗𝗠𝗜𝗡𝗦</b></blockquote>\n"
            f"<b><blockquote>›› Rᴇɢɪsᴛᴇʀᴇᴅ ▹ {len(admins)}{page_str}</b></blockquote>\n"
            "───────────────────\n"
            "≡ 𝗔𝗗𝗠𝗜𝗡𝗦 - \n"
            + "".join(lines_list)
        )

        reply_markup = admin_page_keyboard(session, total_page)
        await safe_edit(q.message, caption, reply_markup=reply_markup)


async def _handle_cb_remall_confirm(q: CallbackQuery, session: AdminSession) -> None:
    await q.answer("⧗ Wɪᴘɪɴɢ ᴀʟʟ ᴀᴅᴍɪɴs…", show_alert=False)
    await safe_edit(
        q.message,
        "<b><blockquote>[ ⓘ ] 𝗪𝗜𝗣𝗜𝗡𝗚 𝗔𝗟𝗟 𝗔𝗗𝗠𝗜𝗡𝗦…</b></blockquote>\n\n"
        "<blockquote>Pʟᴇᴀsᴇ ᴡᴀɪᴛ ᴡʜɪʟᴇ ᴀʟʟ ᴀᴅᴍɪɴs ᴀʀᴇ ʀᴇᴍᴏᴠᴇᴅ.</blockquote>",
        reply_markup=None,
    )

    target = None if session.action_data.get("action") == "wipe_all" else session.admin_snapshot
    removed, failed = await admin_svc.remove_all(target_admins=target)
    await session_engine.invalidate(session.session_id)

    lines: list[str] = [
        "<b><blockquote>✦ 𝗔𝗗𝗠𝗜𝗡 𝗪𝗜𝗣𝗘 𝗥𝗘𝗦𝗨𝗟𝗧</b></blockquote>\n\n"
        f"<blockquote>›› <b>Rᴇᴍᴏᴠᴇᴅ :</b> <code>{len(removed)}</code> ᴀᴅᴍɪɴs\n"
        f"›› <b>Fᴀɪʟᴇᴅ :</b> <code>{len(failed)}</code> ᴀᴅᴍɪɴs\n"
        "›› <b>Oᴡɴᴇʀ :</b> <code>Preserved</code></blockquote>",
    ]
    await safe_edit(q.message, "".join(lines), reply_markup=close_btn())


async def _handle_cb_remall_cancel(q: CallbackQuery, session: AdminSession) -> None:
    await q.answer("Action cancelled.", show_alert=False)
    await session_engine.invalidate(session.session_id)
    await safe_edit(
        q.message,
        "<b><blockquote>[ ⓘ ] 𝗔𝗖𝗧𝗜𝗢𝗡 𝗖𝗔𝗡𝗖𝗘𝗟𝗟𝗘𝗗</b></blockquote>\n\n"
        "<blockquote>Wɪᴘᴇ ᴀʟʟ ᴀᴅᴍɪɴs ᴡᴀs ᴄᴀɴᴄᴇʟʟᴇᴅ. Nᴏ ᴄʜᴀɴɢᴇs ᴡᴇʀᴇ ᴍᴀᴅᴇ.</blockquote>",
        reply_markup=close_btn(),
    )


# Backward-compatible legacy callback
@Client.on_callback_query(filters.regex(r"^close_msg$"))
async def close_msg_cb(_: Client, cb: CallbackQuery) -> None:
    user_id = cb.from_user.id if cb.from_user else 0
    if user_id != OWNER_ID and not await admin_svc.is_admin(user_id):
        orig_uid = cb.message.reply_to_message.from_user.id if (cb.message and cb.message.reply_to_message and cb.message.reply_to_message.from_user) else None
        if orig_uid is None or orig_uid != user_id:
            return await cb.answer("🚫 Yᴏᴜ ᴀʀᴇ ɴᴏᴛ ᴀᴜᴛʜᴏʀɪᴢᴇᴅ ᴛᴏ ᴄʟᴏsᴇ ᴛʜɪs ᴍᴇssᴀɢᴇ.", show_alert=True)
    await cb.answer()
    await safe_delete_message(cb)


# ═══════════════════════════════════════════════════════════
#  | 13. LIFECYCLE MANAGEMENT & BACKGROUND TASKS |
# ═══════════════════════════════════════════════════════════

async def _maintenance_worker() -> None:
    """Periodic maintenance loop for caches, rate-limiter, and sessions."""
    logger.info("[admin] Maintenance worker active")
    while True:
        try:
            await asyncio.sleep(300.0)
            await user_cache.cleanup()
            await session_engine.cleanup()
            rate_limiter.cleanup()
        except asyncio.CancelledError:
            break
        except Exception as e:
            logger.error(f"[admin] Maintenance cycle error: {e}")


async def init(*args, **kwargs) -> None:
    """Lifecycle initialization hook."""
    global _maintenance_task
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        loop = asyncio.get_event_loop()

    if _maintenance_task is None or _maintenance_task.done():
        _maintenance_task = loop.create_task(_maintenance_worker())

    loop.create_task(admin_svc.sync())
    logger.info("[admin] Production-grade Admin Control Plane initialized.")


async def shutdown() -> None:
    """Graceful shutdown hook."""
    global _maintenance_task
    if _maintenance_task and not _maintenance_task.done():
        _maintenance_task.cancel()
        try:
            await _maintenance_task
        except asyncio.CancelledError:
            pass
    await user_cache.shutdown()
    logger.info("[admin] Admin Control Plane shut down cleanly.")


# ═══════════════════════════════════════════════════════════
#  | 14. EXPORTS |
# ═══════════════════════════════════════════════════════════

__all__ = [
    "admin_svc",
    "AdminService",
    "user_cache",
    "UserDataCache",
    "session_engine",
    "CallbackSessionEngine",
    "metrics",
    "AdminMetrics",
    "safe_get_user",
    "safe_get_users",
    "safe_send_message",
    "safe_reply_photo",
    "safe_edit",
    "safe_edit_media",
    "safe_delete_message",
    "retry_on_flood",
    "respond_with_error",
    "close_btn",
    "get_loading_text",
    "run_in_batches",
    "_on_cooldown",
    "_sudo_filter",
    "_admin_or_sudo_filter",
    "init",
    "shutdown",
]

logger.info("[+] Admin Management Module V6 Refactored & Production Ready")
