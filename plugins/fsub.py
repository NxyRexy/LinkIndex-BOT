# © 𝟸𝟶𝟸𝟼 Rᴇxʏ (@NyxRexy)
# Licensed under the REXY V14-Pro Proprietary License.
# Unauthorized use, redistribution, or commercial deployment is prohibited.
# Reverse engineering or attempting to replicate the core logic is prohibited.

#┌─ 𝗥𝗘𝗫𝗬 𝗜𝗡𝗧𝗘𝗥𝗡𝗔𝗟 ────────────────────────────────────────┐
#│  ғᴏʀᴄᴇ sᴜʙsᴄʀɪᴘᴛɪᴏɴ ᴄᴏɴᴛʀᴏʟ ᴘʟᴀɴᴇ ᴠ𝟼 • ᴘʀᴏᴅᴜᴄᴛɪᴏɴ ᴄᴏʀᴇ  │
#│  ᴀʀᴄʜɪᴛᴇᴄᴛᴜʀᴇ ʀᴇғᴀᴄᴛᴏʀ ʙʏ @NyxRexy                      │
#└────────────────────────────────────────────────────────┘

# ==================== REXY V14 PRO — FORCE SUBSCRIPTION V6 ====================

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

from pyrogram.enums import ChatAction, ChatMemberStatus, ChatType, ParseMode, ButtonStyle
from pyrogram.errors import FloodWait
from pyrogram.errors.exceptions.bad_request_400 import (
    ChatAdminRequired,
    ChannelPrivate,
    ChannelInvalid,
    InputUserDeactivated,
    PeerIdInvalid,
    UserIsBlocked,
    UserNotParticipant,
    MessageNotModified,
)
from pyrogram.types import (
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
    ChatMemberUpdated,
    ChatJoinRequest,
)

from config import OWNER_ID, FORCE_PIC
from database.database import (
    Rexy,
    SHADOWEDTOMB,
)

logger = logging.getLogger(__name__)

# ═══════════════════════════════════════════════════════════
#  | 1. CONFIGURATION & CONSTANTS |
# ═══════════════════════════════════════════════════════════

FSUB_LINK_EXPIRY: int = int(os.environ.get("FSUB_LINK_EXPIRY", "0"))
IMAGE_URL: str = FORCE_PIC

ON_TXT: str  = "Eɴᴀʙʟᴇᴅ"
OFF_TXT: str = "Dɪsᴀʙʟᴇᴅ"

RFSUB_CMD_TXT: str = (
    "<b><blockquote>✦ 𝗥𝗘𝗤𝗨𝗘𝗦𝗧 𝗙𝗦𝗨𝗕 𝗦𝗘𝗧𝗧𝗜𝗡𝗚𝗦</blockquote></b>\n"
    "<blockquote>›› <b>Rᴇǫᴜᴇsᴛ Fsᴜʙ Mᴏᴅᴇ :</b> {req_mode}</blockquote>\n"
    "────────────────────\n"
    "<blockquote>≡ ᴄʟɪᴄᴋ ʙᴇʟᴏᴡ ʙᴜᴛᴛᴏɴs ᴛᴏ ᴄʜᴀɴɢᴇ sᴇᴛᴛɪɴɢs</blockquote>"
)

FSUB_LIST_PHOTO: str = "https://iili.io/nwKyGfV.jpg"
REQFSUB_PHOTO: str   = "https://iili.io/nwKywba.jpg"
ITEMS_PER_PAGE: int  = 5

LOADING_ANIMATIONS: list[str] = [
    "<b><i>ᴘʀᴏᴄᴇssɪɴɢ…</i></b>",
    "<b><i>ʟᴏᴀᴅɪɴɢ…</i></b>",
    "<b><i>ᴡᴏʀᴋɪɴɢ…</i></b>",
    "<b><i>ғᴇᴛᴄʜɪɴɢ…</i></b>",
]

_CMD_COOLDOWN_SEC: float = 2.5
_CB_COOLDOWN_SEC: float  = 0.8
_RENDER_COOLDOWN_SEC: float = 1.5

MAX_DEDUPE_ENTRIES: int = 5000

# ═══════════════════════════════════════════════════════════
#  | 2. ENUMS & DATA MODELS |
# ═══════════════════════════════════════════════════════════

class FSubMode(str, Enum):
    OFF = "off"
    STANDARD = "standard"
    REQUEST = "request"


class ChannelState(str, Enum):
    HEALTHY = "healthy"
    PARTIAL = "partial"
    INACCESSIBLE = "inaccessible"
    UNKNOWN = "unknown"


class VerificationResult(str, Enum):
    SUBSCRIBED = "subscribed"
    NOT_SUBSCRIBED = "not_subscribed"
    REQUEST_PENDING = "request_pending"
    CHANNEL_INACCESSIBLE = "channel_inaccessible"
    BOT_NO_ACCESS = "bot_no_access"
    TEMPORARY_ERROR = "temporary_error"


class AccessOutcome(str, Enum):
    ALLOW = "allow"
    DENY = "deny"
    RETRY = "retry"


@dataclass(slots=True)
class RequirementPolicy:
    """Configurable policy engine governing membership evaluations."""
    allow_pending_request: bool = True      # In request mode, a pending join request grants access
    on_temporary_error: str = "retry"       # "retry", "deny", "allow"
    on_inaccessible_channel: str = "ignore" # "ignore" bypasses channels where bot is not admin or channel is inaccessible
    owner_bypass: bool = False              # Enforce true subscription checks for all users (including owner testing)
    max_error_retries: int = 1

fsub_policy = RequirementPolicy()


@dataclass(slots=True)
class VerificationDecision:
    outcome: AccessOutcome
    satisfied_channels: list[int] = field(default_factory=list)
    missing_channels: list[int] = field(default_factory=list)
    temporary_error_channels: list[int] = field(default_factory=list)
    reason: Optional[str] = None


@dataclass(slots=True)
class FSubCallbackSession:
    session_id: str
    owner_id: int
    chat_id: int
    nonce: str
    created_at: float
    expires_at: float
    previous_nonce: Optional[str] = None
    previous_nonce_expiry: float = 0.0
    page: int = 1
    channel_snapshot: list[int] = field(default_factory=list)
    action_data: dict[str, Any] = field(default_factory=dict)
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)

    def is_expired(self, now: Optional[float] = None) -> bool:
        return (now or time.monotonic()) > self.expires_at

    def rotate_nonce(self, ttl: float = 1800.0) -> str:
        new_nonce = secrets.token_hex(4)
        now = time.monotonic()
        self.previous_nonce = self.nonce
        self.previous_nonce_expiry = now + 15.0
        self.nonce = new_nonce
        self.expires_at = now + ttl
        return new_nonce


@dataclass(slots=True)
class InviteLinkCacheEntry:
    link: str
    expires_at: float
    request_mode: bool
    policy_version: int


@dataclass(slots=True)
class ChannelValidationResult:
    channel_id: int
    accessible: bool
    state: ChannelState = ChannelState.UNKNOWN
    type: Optional[ChatType] = None
    title: Optional[str] = None
    username: Optional[str] = None
    bot_status: Optional[ChatMemberStatus] = None
    can_invite: bool = False
    can_manage: bool = False
    error: Optional[str] = None


class FSubMetrics:
    """Async-process observational metrics with snapshot capabilities."""
    def __init__(self) -> None:
        self.subscription_checks: int = 0
        self.subscription_cache_hits: int = 0
        self.subscription_cache_misses: int = 0
        self.channel_fetches: int = 0
        self.chat_cache_hits: int = 0
        self.invite_cache_hits: int = 0
        self.invite_cache_misses: int = 0
        self.join_requests: int = 0
        self.approvals: int = 0
        self.fsub_denials: int = 0
        self.fsub_renders: int = 0
        self.flood_waits: int = 0
        self.api_failures: int = 0

    def snapshot(self) -> dict[str, Any]:
        sub_total = self.subscription_cache_hits + self.subscription_cache_misses
        sub_rate = (self.subscription_cache_hits / sub_total * 100) if sub_total > 0 else 0.0

        inv_total = self.invite_cache_hits + self.invite_cache_misses
        inv_rate = (self.invite_cache_hits / inv_total * 100) if inv_total > 0 else 0.0

        return {
            "subscription_checks": self.subscription_checks,
            "subscription_cache_hit_rate": sub_rate,
            "invite_cache_hit_rate": inv_rate,
            "chat_cache_hits": self.chat_cache_hits,
            "channel_fetches": self.channel_fetches,
            "fsub_denials": self.fsub_denials,
            "fsub_renders": self.fsub_renders,
            "join_requests": self.join_requests,
            "approvals": self.approvals,
            "flood_waits": self.flood_waits,
            "api_failures": self.api_failures,
        }

metrics = FSubMetrics()

# ═══════════════════════════════════════════════════════════
#  | 3. GLOBAL STATE & CONCURRENCY LIMITS |
# ═══════════════════════════════════════════════════════════

chat_lookup_sem  = asyncio.Semaphore(25)
membership_sem   = asyncio.Semaphore(30)
invite_sem       = asyncio.Semaphore(15)
admin_action_sem = asyncio.Semaphore(15)

# Global mutex for fast configuration writes (held ONLY during mutations, never across slow API loops)
configuration_lock = asyncio.Lock()

# Backward compatibility alias
FETCH_SEMAPHORE = chat_lookup_sem

# Maintenance task handle
_maintenance_task: Optional[asyncio.Task] = None

# ═══════════════════════════════════════════════════════════
#  | 4. AUTHORIZATION ENGINE |
# ═══════════════════════════════════════════════════════════

class AdminAuthEngine:
    """Manages cached sudo validation with zero-latency owner bypass and bounded LRU."""
    def __init__(self, ttl: float = 45.0, max_entries: int = 2000) -> None:
        self._ttl = ttl
        self._max_entries = max_entries
        self._cache: collections.OrderedDict[int, tuple[bool, float]] = collections.OrderedDict()

    async def is_authorized_admin(self, user_id: int) -> bool:
        if user_id == OWNER_ID:
            return True
        now = time.monotonic()
        cached = self._cache.get(user_id)
        if cached and (now - cached[1] < self._ttl):
            self._cache.move_to_end(user_id)
            return cached[0]

        try:
            is_admin = await SHADOWEDTOMB.is_admin(user_id)
        except Exception as e:
            logger.error(f"[fsub.auth] Admin lookup failed for {user_id}: {e}")
            return False

        self._cache[user_id] = (bool(is_admin), now)
        self._cache.move_to_end(user_id)
        if len(self._cache) > self._max_entries:
            self._cache.popitem(last=False)
        return bool(is_admin)

    def invalidate(self, user_id: Optional[int] = None) -> None:
        if user_id is not None:
            self._cache.pop(user_id, None)
        else:
            self._cache.clear()

    def cleanup(self) -> None:
        now = time.monotonic()
        expired = [k for k, v in self._cache.items() if now - v[1] > self._ttl]
        for k in expired:
            self._cache.pop(k, None)

auth_engine = AdminAuthEngine()

def is_sudo():
    """Pyrogram message filter for sudo/admin access."""
    async def filter_func(_, __, m: Message):
        if not m.from_user:
            return False
        return await auth_engine.is_authorized_admin(m.from_user.id)
    return filters.create(filter_func)

# ═══════════════════════════════════════════════════════════
#  | 5. RATE LIMITERS |
# ═══════════════════════════════════════════════════════════

class MultiScopeRateLimiter:
    """Bounded multi-scope rate limiter for commands, callbacks, and UI renders."""
    def __init__(self) -> None:
        self._cmd_last: dict[tuple[int, str], float] = {}
        self._cb_last: dict[tuple[int, str], float]  = {}
        self._render_last: dict[int, float]          = {}

    def is_cmd_limited(self, user_id: int, cmd: str, cooldown: float = _CMD_COOLDOWN_SEC) -> bool:
        now = time.monotonic()
        key = (user_id, cmd)
        last = self._cmd_last.get(key, 0.0)
        if now - last < cooldown:
            return True
        self._cmd_last[key] = now
        return False

    def is_cb_limited(self, user_id: int, action: str, cooldown: float = _CB_COOLDOWN_SEC) -> bool:
        now = time.monotonic()
        key = (user_id, action)
        last = self._cb_last.get(key, 0.0)
        if now - last < cooldown:
            return True
        self._cb_last[key] = now
        return False

    def is_render_limited(self, user_id: int, cooldown: float = _RENDER_COOLDOWN_SEC) -> bool:
        now = time.monotonic()
        last = self._render_last.get(user_id, 0.0)
        if now - last < cooldown:
            return True
        self._render_last[user_id] = now
        return False

    def cleanup(self) -> None:
        now = time.monotonic()
        for d, ttl in ((self._cmd_last, 300.0), (self._cb_last, 120.0), (self._render_last, 120.0)):
            expired = [k for k, v in d.items() if now - v > ttl]
            for k in expired:
                d.pop(k, None)

rate_limiter = MultiScopeRateLimiter()

def _on_cooldown(user_id: int, cmd: str) -> bool:
    return rate_limiter.is_cmd_limited(user_id, cmd)

# ═══════════════════════════════════════════════════════════
#  | 6. CHANNEL CACHE (STALE-WHILE-REVALIDATE + NEGATIVE) |
# ═══════════════════════════════════════════════════════════

class ChatDataCache:
    """
    High-performance ChatDataCache with Stale-While-Revalidate (SWR),
    negative caching for inaccessible channels, and tracked background tasks.
    """
    def __init__(self, fresh_ttl: float = 3600.0, stale_ttl: float = 7200.0, neg_ttl: float = 90.0) -> None:
        self._cache: dict[int, object]     = {}
        self._timestamps: dict[int, float] = {}
        self._negative_cache: dict[int, float] = {}
        self._generations: dict[int, int]  = collections.defaultdict(int)
        self._fresh_ttl = fresh_ttl
        self._stale_ttl = stale_ttl
        self._neg_ttl = neg_ttl
        self._lock = asyncio.Lock()
        self._refreshing: set[int] = set()
        self._refresh_tasks: set[asyncio.Task] = set()

    async def _fetch_direct(self, client: Client, chat_id: int) -> Optional[object]:
        async with chat_lookup_sem:
            try:
                metrics.channel_fetches += 1
                return await client.get_chat(chat_id)
            except (PeerIdInvalid, ChannelPrivate, ChatAdminRequired) as e:
                logger.warning(f"[fsub.cache] Chat {chat_id} inaccessible: {e}")
                async with self._lock:
                    self._negative_cache[chat_id] = time.monotonic()
                return None
            except Exception as e:
                logger.error(f"[fsub.cache] Fetch chat error for {chat_id}: {e}")
                return None

    def _trigger_background_refresh(self, client: Client, chat_id: int) -> None:
        if chat_id in self._refreshing:
            return
        self._refreshing.add(chat_id)
        gen = self._generations[chat_id]

        async def _refresh():
            try:
                data = await self._fetch_direct(client, chat_id)
                if data:
                    async with self._lock:
                        if self._generations[chat_id] == gen:
                            self._cache[chat_id] = data
                            self._timestamps[chat_id] = time.monotonic()
                            self._negative_cache.pop(chat_id, None)
                        else:
                            logger.debug(f"[fsub.cache] Discarded stale refresh for {chat_id} (generation mismatch)")
            finally:
                self._refreshing.discard(chat_id)

        task = asyncio.create_task(_refresh())
        self._refresh_tasks.add(task)
        task.add_done_callback(self._refresh_tasks.discard)

    async def get(self, chat_id: int, client: Client) -> Optional[object]:
        now = time.monotonic()
        async with self._lock:
            neg_ts = self._negative_cache.get(chat_id)
            if neg_ts and (now - neg_ts < self._neg_ttl):
                return None

            entry = self._cache.get(chat_id)
            ts = self._timestamps.get(chat_id, 0.0)

            # 1. Fresh -> return immediately
            if entry is not None and (now - ts < self._fresh_ttl):
                metrics.chat_cache_hits += 1
                return entry

            # 2. Stale -> return cached data & trigger background refresh
            if entry is not None and (now - ts < self._stale_ttl):
                metrics.chat_cache_hits += 1
                self._trigger_background_refresh(client, chat_id)
                return entry

        # 3. Missing -> synchronous fetch
        gen_before = self._generations[chat_id]
        data = await self._fetch_direct(client, chat_id)
        if data:
            async with self._lock:
                if self._generations[chat_id] == gen_before:
                    self._cache[chat_id] = data
                    self._timestamps[chat_id] = now
                    self._negative_cache.pop(chat_id, None)
                else:
                    logger.debug(f"[fsub.cache] Discarded sync fetch for {chat_id} due to concurrent invalidation")
        return data

    async def invalidate(self, chat_id: int) -> None:
        async with self._lock:
            self._generations[chat_id] += 1
            self._cache.pop(chat_id, None)
            self._timestamps.pop(chat_id, None)
            self._negative_cache.pop(chat_id, None)

    async def force_refresh(self, chat_id: int, client: Client) -> Optional[object]:
        """Authoritatively fetches fresh chat data from Telegram and populates the cache."""
        async with self._lock:
            self._generations[chat_id] += 1
            gen_start = self._generations[chat_id]

        data = await self._fetch_direct(client, chat_id)
        async with self._lock:
            if self._generations[chat_id] == gen_start:
                if data:
                    self._cache[chat_id] = data
                    self._timestamps[chat_id] = time.monotonic()
                    self._negative_cache.pop(chat_id, None)
                else:
                    self._cache.pop(chat_id, None)
                    self._timestamps.pop(chat_id, None)
            else:
                logger.debug(f"[fsub.cache] Discarded force_refresh for {chat_id} due to concurrent generation bump")
        return data

    async def cleanup(self) -> None:
        now = time.monotonic()
        async with self._lock:
            expired = [cid for cid, ts in self._timestamps.items() if now - ts > self._stale_ttl]
            for cid in expired:
                self._cache.pop(cid, None)
                self._timestamps.pop(cid, None)

            neg_expired = [cid for cid, ts in self._negative_cache.items() if now - ts > self._neg_ttl]
            for cid in neg_expired:
                self._negative_cache.pop(cid, None)

    async def shutdown(self) -> None:
        """Cancel and await all pending background refresh tasks."""
        if self._refresh_tasks:
            for t in list(self._refresh_tasks):
                t.cancel()
            await asyncio.gather(*self._refresh_tasks, return_exceptions=True)
            self._refresh_tasks.clear()

chat_cache = ChatDataCache()

# ═══════════════════════════════════════════════════════════
#  | 7. SUBSCRIPTION CACHE |
# ═══════════════════════════════════════════════════════════

class SubscriptionCache:
    """
    Short-lived TTL cache storing positive and negative membership states:
    (user_id, channel_id) -> (VerificationResult, expires_at, generation)
    with generation-safe in-flight task deduplication to prevent stale background tasks
    from overwriting newer verification or invalidation states.
    """
    def __init__(self, default_ttl: float = 25.0) -> None:
        self._default_ttl = default_ttl
        self._cache: dict[tuple[int, int], tuple[VerificationResult, float, int]] = {}
        self._generations: collections.defaultdict[tuple[int, int], int] = collections.defaultdict(int)
        self._in_flight: dict[tuple[int, int], asyncio.Task[VerificationResult]] = {}
        self._lock = asyncio.Lock()

    async def get(self, user_id: int, channel_id: int) -> Optional[VerificationResult]:
        now = time.monotonic()
        key = (user_id, channel_id)
        async with self._lock:
            entry = self._cache.get(key)
            if entry:
                res, exp, gen = entry
                if now < exp and gen == self._generations[key]:
                    metrics.subscription_cache_hits += 1
                    return res
                self._cache.pop(key, None)
        metrics.subscription_cache_misses += 1
        return None

    async def get_or_verify(
        self,
        user_id: int,
        channel_id: int,
        verify_coro_fn_maker: Callable[[int], Any],
        force: bool = False,
    ) -> VerificationResult:
        key = (user_id, channel_id)
        now = time.monotonic()
        async with self._lock:
            if not force:
                entry = self._cache.get(key)
                if entry and now < entry[1] and entry[2] == self._generations[key]:
                    metrics.subscription_cache_hits += 1
                    return entry[0]

                existing = self._in_flight.get(key)
                if existing and not existing.done():
                    task_to_await = existing
                else:
                    gen = self._generations[key]
                    task_to_await = asyncio.create_task(verify_coro_fn_maker(gen))
                    self._in_flight[key] = task_to_await
            else:
                # Force bypass: advance generation so any earlier in-flight task's write is rejected
                self._generations[key] += 1
                gen = self._generations[key]
                self._cache.pop(key, None)
                task_to_await = asyncio.create_task(verify_coro_fn_maker(gen))
                self._in_flight[key] = task_to_await

        if not force:
            metrics.subscription_cache_misses += 1

        try:
            return await task_to_await
        finally:
            async with self._lock:
                if self._in_flight.get(key) is task_to_await:
                    self._in_flight.pop(key, None)

    async def set(
        self,
        user_id: int,
        channel_id: int,
        result: VerificationResult,
        ttl: Optional[float] = None,
        generation: Optional[int] = None,
    ) -> bool:
        now = time.monotonic()
        key = (user_id, channel_id)
        async with self._lock:
            cur_gen = self._generations[key]
            if generation is not None and generation != cur_gen:
                logger.debug(f"[fsub.cache] Discarding stale subscription result for {key} (gen {generation} != cur {cur_gen})")
                return False
            effective_ttl = self._default_ttl if ttl is None else ttl
            if effective_ttl <= 0:
                self._cache.pop(key, None)
            else:
                self._cache[key] = (result, now + effective_ttl, cur_gen)
            return True

    async def invalidate(self, user_id: int, channel_id: Optional[int] = None) -> None:
        async with self._lock:
            if channel_id is not None:
                key = (user_id, channel_id)
                self._generations[key] += 1
                self._cache.pop(key, None)
                self._in_flight.pop(key, None)
            else:
                keys = {k for k in self._cache if k[0] == user_id} | \
                       {k for k in self._in_flight if k[0] == user_id} | \
                       {k for k in self._generations if k[0] == user_id}
                for k in keys:
                    self._generations[k] += 1
                    self._cache.pop(k, None)
                    self._in_flight.pop(k, None)

    async def invalidate_channel(self, channel_id: int) -> None:
        async with self._lock:
            keys = {k for k in self._cache if k[1] == channel_id} | \
                   {k for k in self._in_flight if k[1] == channel_id} | \
                   {k for k in self._generations if k[1] == channel_id}
            for k in keys:
                self._generations[k] += 1
                self._cache.pop(k, None)
                self._in_flight.pop(k, None)

    async def cleanup(self) -> None:
        now = time.monotonic()
        async with self._lock:
            expired = [k for k, (_, exp, _) in self._cache.items() if now >= exp]
            for k in expired:
                self._cache.pop(k, None)

    async def clear(self) -> None:
        async with self._lock:
            for k in list(self._cache.keys()):
                self._generations[k] += 1
            self._cache.clear()
            self._in_flight.clear()

sub_cache = SubscriptionCache()

# ═══════════════════════════════════════════════════════════
#  | 8. INVITE-LINK CACHE WITH IN-FLIGHT DEDUPLICATION |
# ═══════════════════════════════════════════════════════════

class InviteLinkCache:
    """
    Caches invite links per (chat_id, request_mode, FSUB_LINK_EXPIRY) and deduplicates
    concurrent link generation tasks so simultaneous commands don't spam Telegram.
    """
    def __init__(self) -> None:
        self._cache: dict[tuple[int, bool, int], InviteLinkCacheEntry] = {}
        self._in_flight: dict[tuple[int, bool, int], asyncio.Task[Optional[str]]] = {}
        self._lock = asyncio.Lock()

    async def get_or_create(
        self,
        client: Client,
        chat_id: int,
        chat_obj: Optional[object],
        request_mode: bool,
    ) -> Optional[str]:
        # Fast-path for public channels only when request mode is OFF
        if not request_mode and chat_obj and getattr(chat_obj, "username", None):
            return f"https://t.me/{chat_obj.username}"

        key = (chat_id, request_mode, FSUB_LINK_EXPIRY)
        now = time.monotonic()

        # Check existing fresh cached link
        async with self._lock:
            entry = self._cache.get(key)
            if entry and now < entry.expires_at:
                metrics.invite_cache_hits += 1
                return entry.link

            # Check if there is an in-flight creation task
            existing_task = self._in_flight.get(key)
            if existing_task and not existing_task.done():
                task_to_await = existing_task
            else:
                task_to_await = asyncio.create_task(
                    self._generate_link_task(client, chat_id, request_mode)
                )
                self._in_flight[key] = task_to_await

        metrics.invite_cache_misses += 1
        try:
            return await task_to_await
        finally:
            async with self._lock:
                if self._in_flight.get(key) is task_to_await:
                    self._in_flight.pop(key, None)

    async def _generate_link_task(self, client: Client, chat_id: int, request_mode: bool) -> Optional[str]:
        async with invite_sem:
            try:
                expire_dt: Optional[datetime] = None
                ttl_sec = 86400.0
                if FSUB_LINK_EXPIRY > 0:
                    effective_expiry = max(10, FSUB_LINK_EXPIRY)
                    expire_dt = datetime.now(timezone.utc) + timedelta(seconds=effective_expiry)
                    # Cache TTL must be strictly shorter than actual Telegram invite lifetime
                    ttl_sec = max(1.0, min(float(effective_expiry) * 0.75, float(effective_expiry) - 5.0))

                invite = await safe_create_invite_link(
                    client,
                    chat_id=chat_id,
                    creates_join_request=request_mode,
                    expire_date=expire_dt,
                )
                link = invite.invite_link
                if link:
                    entry = InviteLinkCacheEntry(
                        link=link,
                        expires_at=time.monotonic() + ttl_sec,
                        request_mode=request_mode,
                        policy_version=FSUB_LINK_EXPIRY,
                    )
                    async with self._lock:
                        self._cache[(chat_id, request_mode, FSUB_LINK_EXPIRY)] = entry
                return link
            except Exception as e:
                logger.warning(f"[fsub.invite] Failed to create invite for {chat_id} (req={request_mode}): {e}")
                return None

    async def invalidate(self, chat_id: Optional[int] = None) -> None:
        async with self._lock:
            if chat_id is not None:
                to_del = [k for k in self._cache if k[0] == chat_id]
                for k in to_del:
                    self._cache.pop(k, None)
            else:
                self._cache.clear()

    async def cleanup(self) -> None:
        now = time.monotonic()
        async with self._lock:
            expired = [k for k, v in self._cache.items() if now >= v.expires_at]
            for k in expired:
                self._cache.pop(k, None)

    async def shutdown(self) -> None:
        async with self._lock:
            tasks = [t for t in self._in_flight.values() if not t.done()]
            for task in tasks:
                task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

invite_cache = InviteLinkCache()

# ═══════════════════════════════════════════════════════════
#  | 9. RESILIENT TELEGRAM API WRAPPERS |
# ═══════════════════════════════════════════════════════════

def retry_on_flood(max_attempts: int = 5, max_wait: float = 120.0):
    """Decorator for bounded FloodWait retries with randomized jitter."""
    def decorator(func: Callable):
        @wraps(func)
        async def wrapper(*args, **kwargs):
            total_slept = 0.0
            attempts = 0
            while attempts < max_attempts:
                attempts += 1
                try:
                    return await func(*args, **kwargs)
                except FloodWait as e:
                    metrics.flood_waits += 1
                    sleep_time = float(e.value)
                    jitter = random.uniform(0.15, 0.65)
                    wait_dur = sleep_time + jitter
                    total_slept += wait_dur
                    if total_slept > max_wait:
                        logger.error(
                            f"[fsub.api] FloodWait exceeded ceiling ({total_slept:.1f}s > {max_wait}s) in {func.__name__}"
                        )
                        raise
                    logger.warning(
                        f"[fsub.api] FloodWait {e.value}s (attempt {attempts}/{max_attempts}) in {func.__name__}. Sleeping {wait_dur:.2f}s"
                    )
                    await asyncio.sleep(wait_dur)
                except Exception:
                    metrics.api_failures += 1
                    raise
            raise RuntimeError(f"[fsub.api] Max retry attempts ({max_attempts}) exceeded in {func.__name__}")
        return wrapper
    return decorator

@retry_on_flood()
async def safe_chat_action(client: Client, chat_id: int, action: ChatAction = ChatAction.TYPING) -> None:
    await client.send_chat_action(chat_id, action)

@retry_on_flood()
async def safe_reply_photo(client: Client, chat_id: int, photo: str, caption: str, markup=None):
    return await client.send_photo(
        chat_id, photo, caption=caption, reply_markup=markup, parse_mode=ParseMode.HTML
    )

@retry_on_flood()
async def safe_create_invite_link(client: Client, chat_id: int, **kwargs):
    return await client.create_chat_invite_link(chat_id, **kwargs)

@retry_on_flood()
async def safe_get_chat_member(client: Client, chat_id: int, user_id: Union[int, str]):
    async with membership_sem:
        try:
            return await client.get_chat_member(chat_id, user_id)
        except PeerIdInvalid:
            try:
                await client.get_chat(chat_id)
                return await client.get_chat_member(chat_id, user_id)
            except Exception:
                raise

@retry_on_flood()
async def safe_approve_join_request(client: Client, chat_id: int, user_id: int):
    return await client.approve_chat_join_request(chat_id, user_id)

async def safe_get_chat(client: Client, chat_id: int, use_cache: bool = True) -> Optional[object]:
    """Fetches chat metadata using ChatDataCache with generation and negative caching protection."""
    if use_cache:
        return await chat_cache.get(chat_id, client)
    return await chat_cache.force_refresh(chat_id, client)

async def safe_edit(msg: Message, text: str, **kwargs) -> bool:
    """Edits a message cleanly distinguishing MessageNotModified, FloodWait, photo/text messages, and deletions."""
    kwargs.setdefault("parse_mode", ParseMode.HTML)
    is_media = bool(
        getattr(msg, "photo", None)
        or getattr(msg, "video", None)
        or getattr(msg, "document", None)
        or getattr(msg, "animation", None)
    )
    edit_func = msg.edit_caption if is_media else msg.edit_text
    param_name = "caption" if is_media else "text"
    try:
        await edit_func(**{param_name: text}, **kwargs)
        return True
    except MessageNotModified:
        return True
    except FloodWait as e:
        metrics.flood_waits += 1
        wait_dur = min(float(e.value) + random.uniform(0.1, 0.4), 15.0)
        await asyncio.sleep(wait_dur)
        try:
            await edit_func(**{param_name: text}, **kwargs)
            return True
        except Exception:
            return False
    except Exception as e:
        err_str = str(e).lower()
        if "message to edit not found" in err_str or "message_id_invalid" in err_str:
            try:
                reply_kwargs = {k: v for k, v in kwargs.items() if k in ("parse_mode", "disable_web_page_preview", "reply_markup")}
                await msg.reply(text, **reply_kwargs)
                return True
            except Exception as e2:
                logger.error(f"[fsub.ui] safe_edit reply fallback failed: {e2}")
                return False
        logger.warning(f"[fsub.ui] safe_edit non-fatal error: {e}")
        return False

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
#  | 10. CALLBACK SESSION ENGINE WITH DUAL-NONCE TRANSITION |
# ═══════════════════════════════════════════════════════════

class CallbackSessionEngine:
    """
    Cryptographic callback session engine with dual-nonce transition window
    to eliminate stale-UI races while rendering new pages.
    """
    def __init__(self, ttl: float = 3600.0, max_sessions: int = 5000) -> None:
        self._ttl = ttl
        self._max_sessions = max_sessions
        self._sessions: dict[str, FSubCallbackSession] = {}
        self._lock = asyncio.Lock()

    async def get_session(self, session_id: str) -> Optional[FSubCallbackSession]:
        if not session_id:
            return None
        async with self._lock:
            return self._sessions.get(session_id)

    async def create_session(
        self,
        owner_id: int,
        chat_id: int,
        page: int = 1,
        channel_snapshot: Optional[list[int]] = None,
        action_data: Optional[dict[str, Any]] = None,
        custom_ttl: Optional[float] = None,
    ) -> FSubCallbackSession:
        sid = secrets.token_hex(6)
        nonce = secrets.token_hex(4)
        now = time.monotonic()
        expires = now + (custom_ttl or self._ttl)
        session = FSubCallbackSession(
            session_id=sid,
            owner_id=owner_id,
            chat_id=chat_id,
            nonce=nonce,
            previous_nonce=None,
            created_at=now,
            expires_at=expires,
            page=page,
            channel_snapshot=list(channel_snapshot or []),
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

    async def consume_destructive_nonce(self, session: FSubCallbackSession, nonce: str) -> bool:
        """Atomically validates and consumes a nonce for single-use destructive operations."""
        async with session.lock:
            if nonce != session.nonce:
                return False
            session.nonce = secrets.token_hex(4)
            session.previous_nonce = None
            session.previous_nonce_expiry = 0.0
            return True

    async def validate(
        self,
        query: CallbackQuery,
        session_id: str,
        nonce: str,
        require_sudo: bool = True,
        consume_destructive: bool = False,
    ) -> Optional[FSubCallbackSession]:
        user_id = query.from_user.id
        now = time.monotonic()

        async with self._lock:
            session = self._sessions.get(session_id)

        if not session or session.is_expired(now):
            await query.answer("ⓘ Sᴇssɪᴏɴ ᴇxᴘɪʀᴇᴅ ᴏʀ ɪɴᴠᴀʟɪᴅ. Pʟᴇᴀsᴇ ʀᴜɴ ᴛʜᴇ ᴄᴏᴍᴍᴀɴᴅ ᴀɢᴀɪɴ.", show_alert=True)
            return None

        async with session.lock:
            # For destructive actions, ONLY the exact current nonce is accepted (no grace window)
            valid_nonces = {session.nonce}
            if not consume_destructive and session.previous_nonce and now < session.previous_nonce_expiry:
                valid_nonces.add(session.previous_nonce)

            if nonce not in valid_nonces:
                await query.answer("ⓘ Rᴇᴘʟᴀʏ ᴏʀ sᴛᴀʟᴇ ʙᴜᴛᴛᴏɴ ᴅᴇᴛᴇᴄᴛᴇᴅ.", show_alert=True)
                return None

            if consume_destructive:
                # Atomically burn the nonce for destructive operations — prevents concurrent duplicate execution
                session.nonce = secrets.token_hex(4)
                session.previous_nonce = None
                session.previous_nonce_expiry = 0.0

        if session.owner_id != user_id and user_id != OWNER_ID:
            await query.answer("ⓘ Yᴏᴜ ᴀʀᴇ ɴᴏᴛ ᴀᴜᴛʜᴏʀɪᴢᴇᴅ ᴛᴏ ɪɴᴛᴇʀᴀᴄᴛ ᴡɪᴛʜ ᴛʜɪs ᴘᴀɴᴇʟ.", show_alert=True)
            return None

        if require_sudo:
            if not await auth_engine.is_authorized_admin(user_id):
                await query.answer("ⓘ Aᴅᴍɪɴ ᴀᴜᴛʜᴏʀɪᴢᴀᴛɪᴏɴ ʀᴇǫᴜɪʀᴇᴅ.", show_alert=True)
                return None

        return session

    async def refresh_nonce(self, session: FSubCallbackSession) -> str:
        """Rotates nonce while keeping previous_nonce valid for a bounded 15-second transition window."""
        if session.lock.locked():
            return session.rotate_nonce(self._ttl)
        async with session.lock:
            return session.rotate_nonce(self._ttl)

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
#  | 11. CHANNEL VALIDATION & PERMISSION INSPECTION |
# ═══════════════════════════════════════════════════════════

async def validate_channel_detailed(client: Client, cid: int) -> ChannelValidationResult:
    """Inspects chat accessibility, bot status, and granular permissions."""
    async with admin_action_sem:
        try:
            chat = await safe_get_chat(client, cid, use_cache=False)
            if not chat:
                return ChannelValidationResult(
                    channel_id=cid, accessible=False, state=ChannelState.INACCESSIBLE, error="Inaccessible or not found"
                )

            if chat.type not in (ChatType.CHANNEL, ChatType.SUPERGROUP):
                return ChannelValidationResult(
                    channel_id=cid,
                    accessible=False,
                    state=ChannelState.INACCESSIBLE,
                    type=chat.type,
                    error="Must be a Channel or Supergroup",
                )

            bot_member = await safe_get_chat_member(client, chat.id, "me")
            if not bot_member:
                return ChannelValidationResult(
                    channel_id=cid, accessible=False, state=ChannelState.INACCESSIBLE, error="Bot is not a member"
                )

            status = bot_member.status
            if status not in (ChatMemberStatus.ADMINISTRATOR, ChatMemberStatus.OWNER):
                return ChannelValidationResult(
                    channel_id=cid,
                    accessible=False,
                    state=ChannelState.INACCESSIBLE,
                    type=chat.type,
                    title=getattr(chat, "title", None),
                    username=getattr(chat, "username", None),
                    bot_status=status,
                    error="Bot lacks Administrator privileges",
                )

            privileges = getattr(bot_member, "privileges", None)
            can_invite = True
            can_manage = True
            if status == ChatMemberStatus.ADMINISTRATOR and privileges:
                can_invite = getattr(privileges, "can_invite_users", False)
                can_manage = getattr(privileges, "can_manage_chat", False)
            elif status == ChatMemberStatus.OWNER:
                can_invite = True
                can_manage = True
            else:
                can_invite = False
                can_manage = False

            # Distinguish HEALTHY vs PARTIAL
            is_private = not bool(getattr(chat, "username", None))
            if is_private and not can_invite:
                state = ChannelState.PARTIAL
                err_msg = "Bot lacks invite-creation rights on private channel"
            elif not can_manage:
                state = ChannelState.PARTIAL
                err_msg = "Bot lacks manage-chat rights"
            else:
                state = ChannelState.HEALTHY
                err_msg = None

            return ChannelValidationResult(
                channel_id=cid,
                accessible=True,
                state=state,
                type=chat.type,
                title=getattr(chat, "title", None),
                username=getattr(chat, "username", None),
                bot_status=status,
                can_invite=can_invite,
                can_manage=can_manage,
                error=err_msg,
            )

        except (ChatAdminRequired, ChannelPrivate, ChannelInvalid, PeerIdInvalid, ValueError) as e:
            return ChannelValidationResult(
                channel_id=cid, accessible=False, state=ChannelState.INACCESSIBLE, error=str(e)[:70] or type(e).__name__
            )
        except Exception as e:
            err_str = str(e).lower()
            if "channel_invalid" in err_str or "peer_id_invalid" in err_str or "channel_private" in err_str:
                return ChannelValidationResult(
                    channel_id=cid, accessible=False, state=ChannelState.INACCESSIBLE, error=str(e)[:70]
                )
            return ChannelValidationResult(
                channel_id=cid, accessible=False, state=ChannelState.UNKNOWN, error=str(e)[:70]
            )

# ═══════════════════════════════════════════════════════════
#  | 12. SUBSCRIPTION VERIFICATION & POLICY DECISION ENGINE |
# ═══════════════════════════════════════════════════════════

async def _do_verify_single_channel(
    client: Client, user_id: int, channel_id: int, generation: int
) -> VerificationResult:
    result: VerificationResult = VerificationResult.NOT_SUBSCRIBED
    try:
        member = await safe_get_chat_member(client, channel_id, user_id)
        if member and member.status in {
            ChatMemberStatus.OWNER,
            ChatMemberStatus.ADMINISTRATOR,
            ChatMemberStatus.MEMBER,
        }:
            result = VerificationResult.SUBSCRIBED
        else:
            result = VerificationResult.NOT_SUBSCRIBED
    except UserNotParticipant:
        chan_mode = await Rexy.get_channel_mode(channel_id)
        glob_mode = await fsub_svc.get_request_fsub()
        is_req_active = (chan_mode == "on") or glob_mode
        if is_req_active:
            is_pending = await Rexy.req_user_exist(channel_id, user_id)
            result = VerificationResult.REQUEST_PENDING if is_pending else VerificationResult.NOT_SUBSCRIBED
        else:
            result = VerificationResult.NOT_SUBSCRIBED
    except PeerIdInvalid:
        result = VerificationResult.CHANNEL_INACCESSIBLE
    except (ChannelPrivate, ChannelInvalid, ValueError):
        result = VerificationResult.CHANNEL_INACCESSIBLE
    except ChatAdminRequired:
        result = VerificationResult.BOT_NO_ACCESS
    except FloodWait:
        result = VerificationResult.TEMPORARY_ERROR
    except Exception as e:
        err_str = str(e).lower()
        if "user_not_participant" in err_str:
            result = VerificationResult.NOT_SUBSCRIBED
        elif "peer_id_invalid" in err_str:
            result = VerificationResult.CHANNEL_INACCESSIBLE
        elif "channel_invalid" in err_str or "channel_private" in err_str:
            result = VerificationResult.CHANNEL_INACCESSIBLE
        elif "chat_admin_required" in err_str or "admin" in err_str:
            result = VerificationResult.BOT_NO_ACCESS
        else:
            logger.warning(f"[fsub.verify] verify error for {user_id} in {channel_id}: {e}")
            result = VerificationResult.TEMPORARY_ERROR

    if result == VerificationResult.SUBSCRIBED:
        cache_ttl = 30.0  # Cache verified subscription for 30s for blazing fast gateway traversal
    elif result in (VerificationResult.TEMPORARY_ERROR, VerificationResult.REQUEST_PENDING):
        cache_ttl = 15.0
    else:
        cache_ttl = 0.0  # Never cache not_subscribed so immediate re-checks after joining are instant

    await sub_cache.set(user_id, channel_id, result, ttl=cache_ttl, generation=generation)
    return result

async def verify_single_channel(
    client: Client, user_id: int, channel_id: int, force: bool = False
) -> VerificationResult:
    """Evaluates membership for a single channel with generation-safe in-flight deduplication and classified error mapping."""
    return await sub_cache.get_or_verify(
        user_id,
        channel_id,
        lambda gen: _do_verify_single_channel(client, user_id, channel_id, gen),
        force=force,
    )

async def evaluate_user_access(
    client: Client,
    user_id: int,
    channels: list[int],
    policy: RequirementPolicy = fsub_policy,
) -> VerificationDecision:
    """
    Evaluates user subscription against explicit RequirementPolicy.
    Prevents transient Telegram errors from being treated as access denial.
    """
    if not channels:
        return VerificationDecision(
            outcome=AccessOutcome.ALLOW,
            satisfied_channels=[],
        )

    if policy.owner_bypass and user_id == OWNER_ID:
        return VerificationDecision(
            outcome=AccessOutcome.ALLOW,
            satisfied_channels=list(channels),
        )

    metrics.subscription_checks += 1

    # First bounded parallel check with exception safety
    raw_results = await run_in_batches(
        channels,
        lambda cid: verify_single_channel(client, user_id, cid),
        batch_size=8,
    )

    satisfied: list[int] = []
    missing: list[int]   = []
    temp_errs: list[int] = []

    for cid, res in zip(channels, raw_results):
        if isinstance(res, Exception):
            temp_errs.append(cid)
            continue

        if res == VerificationResult.SUBSCRIBED:
            satisfied.append(cid)
        elif res == VerificationResult.REQUEST_PENDING:
            if policy.allow_pending_request:
                satisfied.append(cid)
            else:
                missing.append(cid)
        elif res == VerificationResult.TEMPORARY_ERROR:
            temp_errs.append(cid)
        elif res in (VerificationResult.CHANNEL_INACCESSIBLE, VerificationResult.BOT_NO_ACCESS):
            satisfied.append(cid)
        else:
            missing.append(cid)

    # Bounded retry loop on temporary errors with true cache bypass and max_error_retries
    retries = 0
    while temp_errs and (retries < policy.max_error_retries) and (policy.on_temporary_error == "retry"):
        retries += 1
        await asyncio.sleep(0.5)
        for cid in temp_errs:
            await sub_cache.invalidate(user_id, cid)
        retry_results = await run_in_batches(
            temp_errs,
            lambda cid: verify_single_channel(client, user_id, cid, force=True),
            batch_size=8,
        )
        still_failing: list[int] = []

        for cid, res in zip(temp_errs, retry_results):
            if isinstance(res, Exception):
                still_failing.append(cid)
                continue
            if res == VerificationResult.SUBSCRIBED or (res == VerificationResult.REQUEST_PENDING and policy.allow_pending_request):
                satisfied.append(cid)
            elif res == VerificationResult.TEMPORARY_ERROR:
                still_failing.append(cid)
            elif res in (VerificationResult.CHANNEL_INACCESSIBLE, VerificationResult.BOT_NO_ACCESS):
                satisfied.append(cid)
            else:
                missing.append(cid)
        temp_errs = still_failing

    # Policy decision on remaining temporary errors
    if temp_errs:
        if policy.on_temporary_error == "allow":
            satisfied.extend(temp_errs)
        elif policy.on_temporary_error == "deny":
            missing.extend(temp_errs)
        else:
            return VerificationDecision(
                outcome=AccessOutcome.RETRY,
                satisfied_channels=satisfied,
                missing_channels=missing,
                temporary_error_channels=temp_errs,
                reason="Telegram API temporary failure. Please retry.",
            )

    if missing:
        metrics.fsub_denials += 1
        return VerificationDecision(
            outcome=AccessOutcome.DENY,
            satisfied_channels=satisfied,
            missing_channels=missing,
            temporary_error_channels=temp_errs,
        )

    return VerificationDecision(
        outcome=AccessOutcome.ALLOW,
        satisfied_channels=satisfied,
    )

# Backward compatible helper functions
async def is_supervised(client: Client, user_id: int, channel_id: int) -> bool:
    res = await verify_single_channel(client, user_id, channel_id)
    if res == VerificationResult.SUBSCRIBED:
        return True
    if res == VerificationResult.REQUEST_PENDING and fsub_policy.allow_pending_request:
        return True
    return False

is_sub = is_supervised

async def check_user_subscription(
    client: Client,
    user_id: int,
    channels: list[int],
) -> tuple[Optional[bool], list[int]]:
    decision = await evaluate_user_access(client, user_id, channels)
    if decision.outcome == AccessOutcome.RETRY:
        return None, decision.temporary_error_channels
    return (decision.outcome == AccessOutcome.ALLOW), decision.missing_channels

# ═══════════════════════════════════════════════════════════
#  | 13. FSUB SERVICE: AUTHORITATIVE CONFIGURATION OWNER |
# ═══════════════════════════════════════════════════════════

class FsubService:
    """
    Authoritative state owner for Force-Subscription.
    All mutations, synchronization, and diagnostic sweeps are owned here.
    """
    def __init__(self) -> None:
        self._channels_cache: Optional[list[int]] = None
        self._channels_ts: float = 0.0
        self._config_generation: int = 0
        self._ttl: float = 30.0
        self._lock = asyncio.Lock()
        self._unreconciled_channels: set[int] = set()
        self._global_mode_unreconciled: Optional[bool] = None

    async def list_channels(self) -> list[int]:
        now = time.monotonic()
        async with self._lock:
            if self._channels_cache is not None and (now - self._channels_ts < self._ttl):
                return list(self._channels_cache)
            gen_before = self._config_generation

        channels = await Rexy.show_channels()
        async with self._lock:
            if self._config_generation == gen_before:
                self._channels_cache = list(channels)
                self._channels_ts = now
        return list(channels)

    async def is_configured_channel(self, chat_id: int) -> bool:
        """Checks whether chat_id is a configured ForceSub channel using the in-memory cache."""
        channels = await self.list_channels()
        return chat_id in channels

    def invalidate(self) -> None:
        self._config_generation += 1
        self._channels_cache = None
        self._channels_ts = 0.0

    async def get_request_fsub(self) -> bool:
        return await Rexy.get_request_fsub()

    async def set_request_fsub(self, enabled: bool) -> None:
        async with configuration_lock:
            old_mode = await Rexy.get_request_fsub()
            channels = await self.list_channels()
            mode_str = "on" if enabled else "off"
            old_mode_str = "on" if old_mode else "off"

            await Rexy.set_request_fsub(enabled)
            updated_cids: list[int] = []
            try:
                for cid in channels:
                    await Rexy.set_channel_mode(cid, mode_str)
                    updated_cids.append(cid)
                    self._unreconciled_channels.discard(cid)

                # Defensive read-back verification of the global setting
                readback_mode = await Rexy.get_request_fsub()
                if readback_mode != enabled:
                    raise RuntimeError(
                        f"Global request mode read-back mismatch: expected {enabled}, got {readback_mode}"
                    )
                self._global_mode_unreconciled = None
            except Exception as e:
                logger.error(f"[fsub.svc] set_request_fsub failed, rolling back: {e}")
                for r_cid in updated_cids:
                    try:
                        await Rexy.set_channel_mode(r_cid, old_mode_str)
                    except Exception as rb_err:
                        logger.critical(f"[fsub.svc] Rollback failed for channel {r_cid}: {rb_err}")
                        self._unreconciled_channels.add(r_cid)
                try:
                    await Rexy.set_request_fsub(old_mode)
                    self._global_mode_unreconciled = None
                except Exception as glob_err:
                    logger.critical(f"[fsub.svc] Global mode rollback failed: {glob_err}")
                    self._global_mode_unreconciled = old_mode
                raise
            finally:
                await invite_cache.invalidate()
                self.invalidate()
            logger.info(f"[fsub.audit] action=SET_REQUEST_FSUB enabled={enabled} channels={len(channels)}")

    async def add_hold_request(self, chat_id: int, user_id: int) -> None:
        await Rexy.req_user(chat_id, user_id)
        await sub_cache.set(user_id, chat_id, VerificationResult.REQUEST_PENDING, ttl=30.0)

    async def remove_hold_request(self, chat_id: int, user_id: int) -> None:
        await Rexy.del_req_user(chat_id, user_id)
        await sub_cache.invalidate(user_id, chat_id)

    async def add_channel(self, cid: int) -> bool:
        async with configuration_lock:
            if await Rexy.channel_exist(cid):
                return False
            if hasattr(self, "_active_wipe_channels"):
                self._active_wipe_channels.discard(cid)
            await Rexy.add_channel(cid)
            try:
                glob_mode = await self.get_request_fsub()
                await Rexy.set_channel_mode(cid, "on" if glob_mode else "off")
                self._unreconciled_channels.discard(cid)
            except Exception as e:
                logger.error(f"[fsub.svc] Failed to set channel mode for {cid}, rolling back add: {e}")
                try:
                    await Rexy.rem_channel(cid)
                except Exception as rollback_error:
                    logger.critical(f"[fsub.svc] add_channel rollback failed for {cid}: {rollback_error}")
                    self._unreconciled_channels.add(cid)
                raise
            self.invalidate()
            await chat_cache.invalidate(cid)
            await invite_cache.invalidate(cid)
            return True

    async def remove_channel(self, cid: int) -> bool:
        async with configuration_lock:
            if not await Rexy.channel_exist(cid):
                return False
            await Rexy.rem_channel(cid)
            self._unreconciled_channels.discard(cid)
            self.invalidate()
            await chat_cache.invalidate(cid)
            await sub_cache.invalidate_channel(cid)
            await invite_cache.invalidate(cid)
            return True

    async def remove_all_channels(self, target_channels: Optional[list[int]] = None) -> tuple[list[int], list[int]]:
        """Wipes configured channels matching target snapshot with bounded concurrency and generation checks."""
        removed: list[int] = []
        failed: list[int] = []
        async with configuration_lock:
            gen_start = self._config_generation
            current_channels = await self.list_channels()
            to_remove = [
                cid for cid in (target_channels if target_channels is not None else current_channels)
                if cid in current_channels
            ]
            self._active_wipe_channels: set[int] = set(to_remove)
            self.invalidate()

        try:
            async def _rem_worker(cid: int) -> tuple[int, bool]:
                if self._config_generation != gen_start + 1 or cid not in getattr(self, "_active_wipe_channels", set()):
                    logger.warning(
                        f"[fsub.svc] Config mutation detected during wipe (gen {self._config_generation} != {gen_start + 1}). "
                        f"Skipping deletion of {cid} to avoid removing a re-added channel."
                    )
                    return cid, False

                try:
                    await Rexy.rem_channel(cid)
                    if self._config_generation != gen_start + 1:
                        return cid, False
                    return cid, True
                except Exception as e:
                    logger.error(f"[fsub.svc] Failed to remove channel {cid}: {e}")
                    return cid, False

            deletion_results = await run_in_batches(to_remove, _rem_worker, batch_size=8)
        finally:
            self._active_wipe_channels.clear()

        for res_cid, success in deletion_results:
            if success:
                removed.append(res_cid)
                self._unreconciled_channels.discard(res_cid)
            else:
                failed.append(res_cid)

        if target_channels is None and not failed:
            self._unreconciled_channels.clear()
            await chat_cache.cleanup()
            await sub_cache.clear()
            await invite_cache.invalidate()
        else:
            for cid in removed:
                await chat_cache.invalidate(cid)
                await sub_cache.invalidate_channel(cid)
                await invite_cache.invalidate(cid)
        return removed, failed

    async def sync(self, client: Client) -> dict[str, Any]:
        """Detects and repairs mode drift, checking config generation to prevent overwriting newer admin changes."""
        # 1. Snapshot state and generation
        async with configuration_lock:
            gen_start = self._config_generation
            channels = await self.list_channels()
            glob_mode = await self.get_request_fsub()
            target_str = "on" if glob_mode else "off"

        # 2. Network validation outside lock with bounded batching
        val_results: list[Any] = await run_in_batches(
            channels,
            lambda cid: validate_channel_detailed(client, cid),
            batch_size=8,
        )

        drift_fixed = 0
        inaccessible = []

        # 3. Commit repairs under lock only if config generation hasn't changed
        async with configuration_lock:
            if self._config_generation != gen_start:
                logger.warning("[fsub.sync] Config generation drifted during validation; aborting commit to protect newer changes.")
                return {
                    "total_channels": len(channels),
                    "target_mode": target_str,
                    "drift_repaired": 0,
                    "inaccessible_channels": [
                        getattr(v, "channel_id", cid)
                        for cid, v in zip(channels, val_results)
                        if isinstance(v, Exception) or not getattr(v, "accessible", False)
                    ],
                    "unreconciled_channels": list(self._unreconciled_channels),
                    "global_mode_unreconciled": self._global_mode_unreconciled,
                    "aborted": True,
                }

            # Reconcile global request mode if previous rollback failed
            if self._global_mode_unreconciled is not None:
                try:
                    await Rexy.set_request_fsub(self._global_mode_unreconciled)
                    target_str = "on" if self._global_mode_unreconciled else "off"
                    self._global_mode_unreconciled = None
                    logger.info(f"[fsub.sync] Reconciled global request mode to {target_str}")
                except Exception as g_err:
                    logger.critical(f"[fsub.sync] Failed to reconcile global request mode: {g_err}")

            for cid, val in zip(channels, val_results):
                cur_mode = await Rexy.get_channel_mode(cid)
                if cur_mode != target_str or cid in self._unreconciled_channels:
                    try:
                        await Rexy.set_channel_mode(cid, target_str)
                        drift_fixed += 1
                        self._unreconciled_channels.discard(cid)
                    except Exception as e:
                        logger.error(f"[fsub.sync] Failed to reconcile mode for {cid}: {e}")
                if isinstance(val, Exception) or not getattr(val, "accessible", False):
                    inaccessible.append(cid)

            self.invalidate()
            await invite_cache.invalidate()

        return {
            "total_channels": len(channels),
            "target_mode": target_str,
            "drift_repaired": drift_fixed,
            "inaccessible_channels": inaccessible,
            "unreconciled_channels": list(self._unreconciled_channels),
            "global_mode_unreconciled": self._global_mode_unreconciled,
        }

    async def health(self, client: Client) -> dict[str, Any]:
        """Performs bounded concurrent health check across all channels."""
        channels = await self.list_channels()
        req_mode = await self.get_request_fsub()

        val_results: list[Any] = await run_in_batches(
            channels,
            lambda cid: validate_channel_detailed(client, cid),
            batch_size=8,
        )

        healthy = sum(1 for r in val_results if getattr(r, "state", None) == ChannelState.HEALTHY)
        partial = sum(1 for r in val_results if getattr(r, "state", None) == ChannelState.PARTIAL)
        inaccessible = sum(
            1 for r in val_results
            if isinstance(r, Exception) or getattr(r, "state", None) == ChannelState.INACCESSIBLE
        )

        return {
            "channels_total": len(channels),
            "request_mode": req_mode,
            "healthy": healthy,
            "partial": partial,
            "inaccessible": inaccessible,
            "unreconciled_channels": list(self._unreconciled_channels),
            "global_mode_unreconciled": self._global_mode_unreconciled,
            "results": [r for r in val_results if not isinstance(r, Exception)],
            "metrics": metrics.snapshot(),
        }

    async def is_subscribed(self, client: Client, user_id: int) -> bool:
        channels = await self.list_channels()
        decision = await evaluate_user_access(client, user_id, channels)
        return decision.outcome == AccessOutcome.ALLOW

    async def check_access(self, client: Client, user_id: int) -> VerificationDecision:
        """Returns the full VerificationDecision directly to eliminate redundant evaluation calls."""
        channels = await self.list_channels()
        return await evaluate_user_access(client, user_id, channels)

    async def resume_unlocked_action(self, client: Client, message: Message, user: Any, action_data: dict) -> None:
        """Dispatches the appropriate resumed panel or payload once the user unlocks fsub."""
        payload = action_data.get("payload") if action_data else None
        cmd = action_data.get("command") if action_data else None
        chat_id = message.chat.id
        if payload:
            from plugins.start import process_start_payload
            await process_start_payload(client, chat_id, user, payload)
        elif cmd == "index":
            from plugins.index import send_index_panel
            await send_index_panel(client, chat_id)
        elif cmd == "search":
            from plugins.search import execute_search_and_reply, search_command
            query = action_data.get("query")
            if query:
                await execute_search_and_reply(client, message, query)
            else:
                await search_command(client, message)
        else:
            from plugins.start import send_start_panel
            await send_start_panel(client, chat_id, user)

    async def render_not_joined(
        self,
        client: Client,
        message: Message,
        specific_missing: Optional[list[int]] = None,
        user_id: Optional[int] = None,
        payload: Optional[str] = None,
        decision: Optional[VerificationDecision] = None,
        action_data: Optional[dict] = None,
    ) -> None:
        effective_user_id = user_id or (message.from_user.id if message.from_user else None)
        if not effective_user_id or rate_limiter.is_render_limited(effective_user_id):
            return

        metrics.fsub_renders += 1
        all_channels = await self.list_channels()
        if specific_missing is not None:
            channels = specific_missing
        elif decision is not None:
            channels = decision.missing_channels
        else:
            channels = all_channels
        req_mode = await self.get_request_fsub()

        action_dict = dict(action_data) if action_data else {}
        if payload:
            action_dict["payload"] = payload

        user_session = await session_engine.create_session(
            owner_id=effective_user_id,
            chat_id=message.chat.id,
            channel_snapshot=channels,
            action_data=action_dict,
            custom_ttl=600.0,
        )

        try:
            buttons = await build_fsub_buttons(client, channels, req_mode, user_session)
            channel_btns = [
                row for row in buttons
                if any(getattr(btn, "url", None) for btn in row)
            ]
            if not channel_btns:
                logger.info(f"[fsub.ui] No valid channel buttons could be generated for user {effective_user_id}; bypassing fsub.")
                await session_engine.invalidate(user_session.session_id)
                return await self.resume_unlocked_action(client, message, message.from_user, action_dict)

            await render_fsub_ui(
                client,
                message,
                buttons,
                total_channels=len(channel_btns),
                missing_count=len(channel_btns),
                user_id=effective_user_id,
            )
        except Exception:
            await session_engine.invalidate(user_session.session_id)
            raise

    async def validate_channel(self, client: Client, cid: int) -> Optional[str]:
        res = await validate_channel_detailed(client, cid)
        if not res.accessible:
            return f"{cid} ({res.error or 'inaccessible'})"
        return None

fsub_svc = FsubService()

# ═══════════════════════════════════════════════════════════
#  | 14. UI BUILDERS & CHANNEL PAGINATION |
# ═══════════════════════════════════════════════════════════

async def build_fsub_buttons(
    client: Client,
    channels: list[int],
    req_mode: bool,
    session: Optional[FSubCallbackSession] = None,
) -> list[list[InlineKeyboardButton]]:
    """Builds invite buttons concurrently while preserving strict channel ordering."""
    async def _resolve_channel_button(cid: int) -> Optional[InlineKeyboardButton]:
        chat = await safe_get_chat(client, cid)
        if not chat:
            return None
        title = getattr(chat, "title", f"Channel {cid}")
        link = await invite_cache.get_or_create(client, cid, chat, req_mode)
        if link:
            return InlineKeyboardButton(text=title, url=link)
        return None

    button_results = await run_in_batches(channels, _resolve_channel_button, batch_size=8)

    rows: list[list[InlineKeyboardButton]] = []
    for btn in button_results:
        if isinstance(btn, InlineKeyboardButton):
            rows.append([btn])

    if session:
        check_cb = f"fsub:check:{session.session_id}:{session.nonce}"
    else:
        check_cb = "fsub:check:direct:0"
    rows.append([InlineKeyboardButton("Cʜᴇᴄᴋ Aᴄᴄᴇss", callback_data=check_cb, style=ButtonStyle.PRIMARY)])

    return rows

async def render_fsub_ui(
    client: Client,
    message: Message,
    buttons: list[list[InlineKeyboardButton]],
    total_channels: int,
    missing_count: int,
    user_id: Optional[int] = None,
) -> None:
    """Renders the ultimate blocked screen in modern blockquote styling."""
    markup = InlineKeyboardMarkup(buttons)
    if message.from_user and (not user_id or message.from_user.id == user_id):
        user_mention = message.from_user.mention
    elif user_id:
        user_mention = f"<a href='tg://user?id={user_id}'>Usᴇʀ</a>"
    else:
        user_mention = "Usᴇʀ"

    joined_count = max(0, total_channels - missing_count)
    force_message = (
        f"<blockquote><b>◈ Hᴇʏ</b> {user_mention} × </blockquote>\n\n"
        f"›› <b>Sᴛᴀᴛᴜs</b> ▹ ✗ Nᴏᴛ Sᴜʙsᴄʀɪʙᴇᴅ\n"
        f"›› <b>Cʜᴀɴɴᴇʟs</b> ▹ {joined_count}/{total_channels}\n"
        f"›› <b>Rᴇᴍᴀɪɴɪɴɢ</b> ▹ {missing_count} Cʜᴀɴɴᴇʟ(s)\n\n"
        f"<b><blockquote>≡ ʟᴏᴏᴋs ʟɪᴋᴇ ʏᴏᴜ ʜᴀᴠᴇɴ'ᴛ sᴜʙsᴄʀɪʙᴇᴅ ʏᴇᴛ, ᴊᴏɪɴ ᴛʜᴇ ʀᴇǫᴜɪʀᴇᴅ ᴄʜᴀɴɴᴇʟ ʙᴇʟᴏᴡ ᴛᴏ ɢᴇᴛ ᴀᴄᴄᴇss ᴀɴᴅ ᴄʜᴇᴄᴋ ᴀɢᴀɪɴ.</b></blockquote>"
    )

    try:
        await safe_reply_photo(client, message.chat.id, IMAGE_URL, force_message, markup)
    except Exception as e:
        logger.warning(f"[fsub.ui] Photo render failed, falling back to text: {e}")
        try:
            await client.send_message(
                message.chat.id, force_message, reply_markup=markup, parse_mode=ParseMode.HTML
            )
        except Exception as e2:
            logger.error(f"[fsub.ui] Text render also failed: {e2}")

def close_btn() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([[InlineKeyboardButton("Cʟᴏsᴇ", callback_data="fsub:close:root:none", style=ButtonStyle.DANGER)]])

def fsub_admin_page_keyboard(
    session: Optional[FSubCallbackSession] = None, total_pages: int = 1
) -> InlineKeyboardMarkup:
    if not session or total_pages <= 1:
        return close_btn()

    sid = session.session_id
    nonce = session.nonce
    page = session.page

    buttons: list[list[InlineKeyboardButton]] = []
    nav: list[InlineKeyboardButton] = []

    if page > 1:
        nav.append(InlineKeyboardButton("‹‹ Bᴀᴄᴋ", callback_data=f"fsub:list:{sid}:{nonce}:prev:{page}"))
    nav.append(InlineKeyboardButton(f"{page}/{total_pages}", callback_data=f"fsub:refresh:{sid}:{nonce}:{page}"))
    if page < total_pages:
        nav.append(InlineKeyboardButton("Nᴇxᴛ ››", callback_data=f"fsub:list:{sid}:{nonce}:next:{page}"))

    buttons.append(nav)
    buttons.append([InlineKeyboardButton("Cʟᴏsᴇ", callback_data=f"fsub:close:{sid}:{nonce}", style=ButtonStyle.DANGER)])
    return InlineKeyboardMarkup(buttons)

async def _build_channel_line(bot: Client, cid: int) -> str:
    try:
        val = await validate_channel_detailed(bot, cid)
        title = html.escape(val.title or str(cid))
        
        # Resolve clickable link
        if val.username:
            link = f"https://t.me/{val.username}"
        else:
            chat_obj = await safe_get_chat(bot, cid)
            link = await invite_cache.get_or_create(bot, cid, chat_obj, request_mode=False)

        name_display = f"<a href='{link}'>{title}</a>" if link else title

        if val.state == ChannelState.INACCESSIBLE:
            err_msg = html.escape(val.error or 'Inaccessible')
            return (
                f"<blockquote><b>NAME</b> : {name_display}\n"
                f"( <b>ID</b> <code>{cid}</code> (🔴) ) — <i>{err_msg}</i></blockquote>\n"
            )
        if val.state == ChannelState.PARTIAL:
            err_msg = html.escape(val.error or 'Partial Rights')
            return (
                f"<blockquote><b>NAME</b> : {name_display}\n"
                f"( <b>ID</b> <code>{cid}</code> (🟡) ) — <i>{err_msg}</i></blockquote>\n"
            )

        return (
            f"<blockquote><b>NAME</b> : {name_display}\n"
            f"( <b>ID</b> <code>{cid}</code> (🟢) )</blockquote>\n"
        )
    except Exception as e:
        err_msg = html.escape(str(e)[:40])
        return (
            f"<blockquote><b>NAME</b> : <code>{cid}</code>\n"
            f"( <b>ID</b> <code>{cid}</code> (ⓘ) ) — <i>{err_msg}</i></blockquote>\n"
        )

# ═══════════════════════════════════════════════════════════
#  | 15. JOIN-REQUEST & CHAT-MEMBER EVENT LISTENERS |
# ═══════════════════════════════════════════════════════════

# Bounded LRU cache for deduplicating join requests
_join_req_dedupe: collections.OrderedDict[tuple[int, int], float] = collections.OrderedDict()

@Client.on_chat_member_updated()
async def handle_chat_members(client: Client, update: ChatMemberUpdated):
    """Invalidates subscription cache on member status changes (join, leave, ban)."""
    try:
        chat_id = update.chat.id
        if not await fsub_svc.is_configured_channel(chat_id):
            return

        # Prioritize affected member (subject) over actor who initiated the event
        target_user = None
        if update.new_chat_member and update.new_chat_member.user:
            target_user = update.new_chat_member.user
        elif update.old_chat_member and update.old_chat_member.user:
            target_user = update.old_chat_member.user
        elif update.from_user:
            target_user = update.from_user

        if not target_user:
            return
        user_id = target_user.id

        await sub_cache.invalidate(user_id, chat_id)

        new_status = update.new_chat_member.status if update.new_chat_member else None
        if new_status in (ChatMemberStatus.LEFT, ChatMemberStatus.BANNED):
            await fsub_svc.remove_hold_request(chat_id, user_id)
            logger.info(f"[fsub.event] User {user_id} left/banned from channel {chat_id}, cleared hold request")
        elif new_status in (ChatMemberStatus.MEMBER, ChatMemberStatus.ADMINISTRATOR, ChatMemberStatus.OWNER):
            await fsub_svc.remove_hold_request(chat_id, user_id)
            logger.info(f"[fsub.event] User {user_id} joined channel {chat_id}, cleared hold request")

    except Exception as e:
        logger.error(f"[fsub.event] Chat member update fault: {e}")

@Client.on_chat_join_request()
async def handle_join_request(client: Client, cjr: ChatJoinRequest) -> None:
    """Idempotent, bounded join-request handler supporting hold-mode and auto-approval."""
    chat_id = cjr.chat.id
    # Guard: only handle join requests for configured ForceSub channels using in-memory cache
    if not await fsub_svc.is_configured_channel(chat_id):
        return

    metrics.join_requests += 1
    user_id = cjr.from_user.id
    now = time.monotonic()

    # Bounded deduplication check
    dedupe_key = (chat_id, user_id)
    if dedupe_key in _join_req_dedupe and (now - _join_req_dedupe[dedupe_key] < 30.0):
        return

    _join_req_dedupe[dedupe_key] = now
    if len(_join_req_dedupe) > MAX_DEDUPE_ENTRIES:
        _join_req_dedupe.popitem(last=False)

    try:
        chan_mode = await Rexy.get_channel_mode(chat_id)
        if chan_mode:
            req_mode = (chan_mode == "on")
        else:
            req_mode = await fsub_svc.get_request_fsub()

        if req_mode:
            await fsub_svc.add_hold_request(chat_id, user_id)
            logger.info(f"[fsub.event] Hold request stored for user {user_id} in {chat_id}")
            return

        # Auto-approve if request mode is OFF
        approved_cleanly = False
        try:
            await safe_approve_join_request(client, chat_id, user_id)
            metrics.approvals += 1
            approved_cleanly = True
        except Exception as e:
            err_str = str(e).lower()
            if "already" in err_str or "hide_requester_missing" in err_str:
                logger.debug(f"[fsub.event] Join request {chat_id}/{user_id} already resolved.")
            else:
                raise

        await fsub_svc.remove_hold_request(chat_id, user_id)
        if approved_cleanly:
            await sub_cache.set(user_id, chat_id, VerificationResult.SUBSCRIBED, ttl=45.0)
            logger.info(f"[fsub.event] Auto-approved user {user_id} in {chat_id}")
        else:
            await sub_cache.invalidate(user_id, chat_id)
            logger.info(f"[fsub.event] Ambiguous join request resolution for {user_id} in {chat_id}; invalidated cache")

    except (ChatAdminRequired, UserIsBlocked, InputUserDeactivated) as e:
        _join_req_dedupe.pop(dedupe_key, None)
        logger.warning(f"[fsub.event] Join request constrained for {user_id} in {chat_id}: {e}")
    except Exception as e:
        _join_req_dedupe.pop(dedupe_key, None)
        logger.error(f"[fsub.event] Join request error for {chat_id}/{user_id}: {e}", exc_info=True)

# ═══════════════════════════════════════════════════════════
#  | 16. COMMAND HANDLERS |
# ═══════════════════════════════════════════════════════════

@Client.on_message(filters.command("addfsub") & is_sudo())
async def add_fsub_cmd(bot: Client, m: Message) -> None:
    if rate_limiter.is_cmd_limited(m.from_user.id, "addfsub"):
        return

    await safe_chat_action(bot, m.chat.id)
    temp = await m.reply("<b><i>ᴘʀᴏᴄᴇssɪɴɢ…</i></b>", parse_mode=ParseMode.HTML)

    try:
        if len(m.command) < 2:
            return await safe_edit(
                temp,
                "<b>✦ 𝗨𝗦𝗔𝗚𝗘 𝗜𝗡𝗙𝗢𝗥𝗠𝗔𝗧𝗜𝗢𝗡</b>\n\n"
                "◍ <b>Cᴏᴍᴍᴀɴᴅ :</b> <code>/addfsub -100xxxxxxxxxx</code>\n\n"
                "<blockquote>◍ <b>Exᴀᴍᴘʟᴇs :</b>\n"
                "›› <code>/addfsub -1001234567890</code>\n"
                "›› <code>/addfsub -1001234567890 -1009876543210</code></blockquote>",
                reply_markup=close_btn(),
            )

        raw_args = list(dict.fromkeys(m.command[1:]))
        added: list[int]       = []
        exists_list: list[int] = []
        invalid: list[str]     = []
        total = len(raw_args)

        last_progress_update = time.monotonic()

        for idx, r in enumerate(raw_args, 1):
            now = time.monotonic()
            if (now - last_progress_update > 1.5) or (idx == total):
                last_progress_update = now
                await safe_edit(
                    temp,
                    f"<b><blockquote>✦ 𝗩𝗘𝗥𝗜𝗙𝗬𝗜𝗡𝗚 𝗖𝗛𝗔𝗡𝗡𝗘𝗟𝗦</blockquote></b>\n\n"
                    f"<blockquote>›› <b>Pʀᴏɢʀᴇss :</b> <code>{idx}/{total}</code>\n"
                    f"›› <b>Cʜᴇᴄᴋɪɴɢ :</b> <code>{r}</code></blockquote>",
                )

            try:
                cid = int(r)
            except ValueError:
                invalid.append(f"{r} (not a valid numeric ID)")
                continue

            val_res = await validate_channel_detailed(bot, cid)
            if not val_res.accessible:
                invalid.append(f"{cid} ({val_res.error or 'Inaccessible'})")
                continue

            if val_res.bot_status not in (ChatMemberStatus.ADMINISTRATOR, ChatMemberStatus.OWNER):
                invalid.append(f"{cid} (Bot is not an administrator in this channel)")
                continue

            if not val_res.can_invite:
                invalid.append(f"{cid} (Bot lacks invite-creation rights in this channel)")
                continue

            try:
                ok = await fsub_svc.add_channel(cid)
                (added if ok else exists_list).append(cid)
            except Exception as e:
                invalid.append(f"{cid} (Error adding: {str(e)[:40]})")

        logger.info(
            f"[fsub.audit] admin={m.from_user.id} action=ADD_CHANNEL added={added} exists={exists_list} invalid={len(invalid)}"
        )

        lines: list[str] = [
            "<b><blockquote>✦ 𝗙𝗢𝗥𝗖𝗘-𝗦𝗨𝗕 𝗨𝗣𝗗𝗔𝗧𝗘 𝗥𝗘𝗦𝗨𝗟𝗧</blockquote></b>\n"
        ]
        if added:
            lines.append("<b>[ ✓ ] Cʜᴀɴɴᴇʟs Aᴅᴅᴇᴅ</b>\n" + "\n".join(f"<blockquote>›› <code>{x}</code></blockquote>" for x in added) + "\n")
        if exists_list:
            lines.append("<b>[ ⓘ ] Aʟʀᴇᴀᴅʏ Exɪsᴛs</b>\n" + "\n".join(f"<blockquote>›› <code>{x}</code></blockquote>" for x in exists_list) + "\n")
        if invalid:
            lines.append("<b>[ ✗ ] Fᴀɪʟᴇᴅ / Iɴᴠᴀʟɪᴅ</b>\n" + "\n".join(f"<blockquote>›› {html.escape(str(x))}</blockquote>" for x in invalid))

        await safe_edit(temp, "".join(lines), reply_markup=close_btn())

    except Exception as e:
        logger.error(f"[fsub] /addfsub fault: {e}", exc_info=True)
        await safe_edit(temp, f"<b>[ ✗ ] Eʀʀᴏʀ:</b> <code>{html.escape(str(e))}</code>", reply_markup=close_btn())

@Client.on_message(filters.command(["remfsub", "delfsub"]) & is_sudo())
async def rem_fsub_cmd(bot: Client, m: Message) -> None:
    if rate_limiter.is_cmd_limited(m.from_user.id, "remfsub"):
        return

    await safe_chat_action(bot, m.chat.id)
    temp = await m.reply("<b><i>ᴘʀᴏᴄᴇssɪɴɢ…</i></b>", parse_mode=ParseMode.HTML)

    try:
        if len(m.command) < 2:
            return await safe_edit(
                temp,
                "<b>✦ 𝗨𝗦𝗔𝗚𝗘 𝗜𝗡𝗙𝗢𝗥𝗠𝗔𝗧𝗜𝗢𝗡</b>\n\n"
                "◍ <b>Cᴏᴍᴍᴀɴᴅ :</b> <code>/remfsub &lt;id | all&gt;</code>\n\n"
                "<blockquote>◍ <b>Exᴀᴍᴘʟᴇs :</b>\n"
                "›› <code>/remfsub -1001234567890</code>\n"
                "›› <code>/remfsub all</code></blockquote>",
                reply_markup=close_btn(),
            )

        if m.command[1].lower() == "all":
            channels = await fsub_svc.list_channels()
            if not channels:
                return await safe_edit(
                    temp,
                    "<b><blockquote>[ ⓘ ] Nᴏ Cʜᴀɴɴᴇʟs</blockquote></b>\n"
                    "<blockquote>Nᴏ ғᴏʀᴄᴇ-sᴜʙ ᴄʜᴀɴɴᴇʟs ᴀʀᴇ ᴄᴜʀʀᴇɴᴛʟʏ ᴄᴏɴғɪɢᴜʀᴇᴅ.</blockquote>",
                    reply_markup=close_btn(),
                )

            session = await session_engine.create_session(
                owner_id=m.from_user.id,
                chat_id=m.chat.id,
                channel_snapshot=channels,
                action_data={"action": "wipe_all"},
                custom_ttl=120.0,
            )

            confirm_markup = InlineKeyboardMarkup([
                [
                    InlineKeyboardButton("ⓘ Rᴇᴍᴏᴠᴇ Aʟʟ", callback_data=f"fsub:remall_confirm:{session.session_id}:{session.nonce}"),
                    InlineKeyboardButton("Cᴀɴᴄᴇʟ", callback_data=f"fsub:remall_cancel:{session.session_id}:{session.nonce}"),
                ]
            ])

            return await safe_edit(
                temp,
                "<b><blockquote>[ ⓘ ] 𝗖𝗢𝗡𝗙𝗜𝗥𝗠 𝗪𝗜𝗣𝗘 𝗔𝗟𝗟 𝗙𝗢𝗥𝗖𝗘-𝗦𝗨𝗕</blockquote></b>\n\n"
                f"<blockquote>›› <b>Cᴏɴғɪɢᴜʀᴇᴅ Cʜᴀɴɴᴇʟs :</b> <code>{len(channels)}</code>\n"
                "›› <b>Wᴀʀɴɪɴɢ :</b> Tʜɪs ᴀᴄᴛɪᴏɴ ᴡɪʟʟ ʀᴇᴍᴏᴠᴇ ᴀʟʟ ᴄʜᴀɴɴᴇʟs ғʀᴏᴍ ғᴏʀᴄᴇ-sᴜʙsᴄʀɪʙᴇ.\n"
                "›› Aʀᴇ ʏᴏᴜ sᴜʀᴇ ʏᴏᴜ ᴡᴀɴᴛ ᴛᴏ ᴘʀᴏᴄᴇᴇᴅ?</blockquote>",
                reply_markup=confirm_markup,
            )

        raw_args = list(dict.fromkeys(m.command[1:]))
        removed: list[int]  = []
        notfound: list[int] = []
        invalid: list[str]  = []

        for r in raw_args:
            try:
                cid = int(r)
            except ValueError:
                invalid.append(r)
                continue

            ok = await fsub_svc.remove_channel(cid)
            (removed if ok else notfound).append(cid)

        logger.info(
            f"[fsub.audit] admin={m.from_user.id} action=REMOVE_CHANNEL removed={removed} notfound={notfound}"
        )

        lines: list[str] = [
            "<b><blockquote>✦ 𝗙𝗢𝗥𝗖𝗘-𝗦𝗨𝗕 𝗥𝗘𝗠𝗢𝗩𝗔𝗟 𝗥𝗘𝗦𝗨𝗟𝗧</blockquote></b>\n"
        ]
        if removed:
            lines.append("<b>[ ✓ ] Rᴇᴍᴏᴠᴇᴅ Sᴜᴄᴄᴇssғᴜʟʟʏ</b>\n" + "\n".join(f"<blockquote>›› <code>{x}</code></blockquote>" for x in removed) + "\n")
        if notfound:
            lines.append("<b>[ ✗ ] Nᴏᴛ Fᴏᴜɴᴅ</b>\n" + "\n".join(f"<blockquote>›› <code>{x}</code> — not registered</blockquote>" for x in notfound) + "\n")
        if invalid:
            lines.append("<b>[ ✗ ] Iɴᴠᴀʟɪᴅ Iᴅs</b>\n" + "\n".join(f"<blockquote>›› <code>{x}</code> — parsing failed</blockquote>" for x in invalid))

        await safe_edit(temp, "".join(lines), reply_markup=close_btn())

    except Exception as e:
        logger.error(f"[fsub] /remfsub fault: {e}", exc_info=True)
        await safe_edit(temp, f"<b>[ ✗ ] Eʀʀᴏʀ:</b> <code>{html.escape(str(e))}</code>", reply_markup=close_btn())

@Client.on_message(filters.command(["fsublist", "listfsub", "channels"]) & is_sudo())
async def list_fsub_cmd(bot: Client, m: Message) -> None:
    if rate_limiter.is_cmd_limited(m.from_user.id, "listfsub"):
        return

    temp = await m.reply("<b><i>ᴘʀᴏᴄᴇssɪɴɢ…</i></b>", parse_mode=ParseMode.HTML)

    try:
        channels = await fsub_svc.list_channels()
        if not channels:
            return await safe_edit(
                temp,
                "<b><blockquote>[ ⓘ ] Nᴏ Cʜᴀɴɴᴇʟs</blockquote></b>\n"
                "<blockquote>Nᴏ ғᴏʀᴄᴇ-sᴜʙ ᴄʜᴀɴɴᴇʟs ᴄᴏɴғɪɢᴜʀᴇᴅ.</blockquote>\n\n"
                "<blockquote>Usᴇ <code>/addfsub</code> ᴛᴏ ᴀᴅᴅ ᴄʜᴀɴɴᴇʟs.</blockquote>",
                reply_markup=close_btn(),
            )

        total_pages = max(1, (len(channels) + ITEMS_PER_PAGE - 1) // ITEMS_PER_PAGE)
        slice_ids = channels[:ITEMS_PER_PAGE]
        lines_list: list[str] = list(
            await asyncio.gather(*(_build_channel_line(bot, cid) for cid in slice_ids))
        )

        session = await session_engine.create_session(
            owner_id=m.from_user.id,
            chat_id=m.chat.id,
            page=1,
            channel_snapshot=channels,
            custom_ttl=600.0,
        )

        page_str = f" | <b>Pᴀɢᴇ ▹</b> <code>1/{total_pages}</code>" if total_pages > 1 else ""
        caption = (
            "<b><blockquote>✦ 𝗙𝗢𝗥𝗖𝗘-𝗦𝗨𝗕 𝗖𝗛𝗔𝗡𝗡𝗘𝗟𝗦</b></blockquote>\n"
            f"<b><blockquote>›› Rᴇɢɪsᴛᴇʀᴇᴅ ▹ {len(channels)}{page_str}</b></blockquote>\n"
            "───────────────────\n"
            "≡ 𝗖𝗛𝗔𝗡𝗡𝗘𝗟𝗦 - \n"
            + "".join(lines_list)
        )

        await safe_reply_photo(
            bot,
            m.chat.id,
            FSUB_LIST_PHOTO,
            caption,
            fsub_admin_page_keyboard(session, total_pages),
        )
        try:
            await temp.delete()
        except Exception:
            pass

    except Exception as e:
        logger.error(f"[fsub] /listfsub fault: {e}", exc_info=True)
        await safe_edit(temp, f"<b>[ ✗ ] Eʀʀᴏʀ:</b> <code>{html.escape(str(e))}</code>", reply_markup=close_btn())

@Client.on_message(filters.command("reqfsub") & is_sudo())
async def handle_reqFsub(client: Client, message: Message) -> None:
    if rate_limiter.is_cmd_limited(message.from_user.id, "reqfsub"):
        return

    await safe_chat_action(client, message.chat.id)
    try:
        enabled: bool = await fsub_svc.get_request_fsub()
        texting = ON_TXT if enabled else OFF_TXT

        session = await session_engine.create_session(
            owner_id=message.from_user.id,
            chat_id=message.chat.id,
            custom_ttl=600.0,
        )

        sid = session.session_id
        nonce = session.nonce

        buttons = InlineKeyboardMarkup([
            [
                InlineKeyboardButton(f"{'◍' if enabled else '○'} Oɴ", callback_data=f"fsub:req_on:{sid}:{nonce}"),
                InlineKeyboardButton(f"{'◍' if not enabled else '○'} Oғғ", callback_data=f"fsub:req_off:{sid}:{nonce}"),
            ],
            [
                InlineKeyboardButton("Cʟᴏsᴇ", callback_data=f"fsub:close:{sid}:{nonce}", style=ButtonStyle.DANGER),
            ]
        ])

        await safe_reply_photo(
            client,
            message.chat.id,
            REQFSUB_PHOTO,
            RFSUB_CMD_TXT.format(req_mode=texting),
            buttons,
        )

    except Exception as e:
        logger.error(f"[fsub] /reqfsub UI fault: {e}", exc_info=True)

# ═══════════════════════════════════════════════════════════
#  | 17. UNIFIED CALLBACK DISPATCHER & HANDLERS |
# ═══════════════════════════════════════════════════════════

@Client.on_callback_query(filters.regex(r"^fsub:([a-zA-Z0-9_]+)(?::([^:]+))?(?::([^:]+))?(.*)$"))
async def fsub_unified_callback_dispatcher(bot: Client, q: CallbackQuery) -> None:
    """
    Unified security boundary and dispatcher:
    decode -> rate-limit -> check bypass -> session lookup -> expiry -> nonce -> owner -> sudo -> dispatch
    """
    match = q.matches[0]
    action    = match.group(1)
    sid       = match.group(2) or ""
    nonce     = match.group(3) or ""
    extra_str = match.group(4) or ""
    extra     = [x for x in extra_str.split(":") if x]

    # 1. Root Close: verify authorization before deletion
    if action == "close" and (sid == "root" or not sid):
        is_admin = await auth_engine.is_authorized_admin(q.from_user.id)
        if not is_admin:
            msg = q.message
            is_owner = False
            if msg and msg.reply_to_message and msg.reply_to_message.from_user:
                is_owner = (q.from_user.id == msg.reply_to_message.from_user.id)
            if not is_owner:
                return await q.answer("ⓘ Yᴏᴜ ᴄᴀɴɴᴏᴛ ᴄʟᴏsᴇ ᴛʜɪs ᴘᴀɴᴇʟ.", show_alert=True)
        await q.answer()
        try:
            return await q.message.delete()
        except Exception:
            return

    # 2. Check Access (Stateless & Session-Resilient Flow)
    if action == "check":
        return await _handle_cb_user_check(bot, q, sid=sid, nonce=nonce)

    # 3. Rate-limit check per user per action for other actions
    if rate_limiter.is_cb_limited(q.from_user.id, action):
        return await q.answer("⧗ Fᴀsᴛ ᴀᴄᴛɪᴏɴ ᴛʜʀᴏᴛᴛʟᴇᴅ.", show_alert=False)

    # 4. Privileged actions require sudo
    privileged_actions = {"list", "refresh", "req_on", "req_off", "remall_confirm", "remall_cancel"}
    destructive_actions = {"req_on", "req_off", "remall_confirm", "remall_cancel"}
    require_sudo = action in privileged_actions
    consume_destructive = action in destructive_actions

    # 5. Session validation for admin actions (atomically burns nonce for destructive operations)
    session = await session_engine.validate(
        q, sid, nonce, require_sudo=require_sudo, consume_destructive=consume_destructive
    )
    if not session:
        return

    # 6. Route to specific action
    try:
        if action == "list":
            await _handle_cb_list(bot, q, session, extra)
        elif action == "refresh":
            await _handle_cb_refresh(bot, q, session, extra)
        elif action in ("req_on", "req_off"):
            await _handle_cb_req_toggle(q, session, action == "req_on")
        elif action == "remall_confirm":
            await _handle_cb_remall_confirm(q, session)
        elif action == "remall_cancel":
            await _handle_cb_remall_cancel(q, session)
        elif action == "close":
            await session_engine.invalidate(session.session_id)
            await q.answer()
            try:
                await q.message.delete()
            except Exception:
                pass
        else:
            await q.answer("Uɴᴋɴᴏᴡɴ ᴀᴄᴛɪᴏɴ.", show_alert=True)
    except Exception as e:
        logger.error(f"[fsub.cb] Action '{action}' dispatch fault: {e}", exc_info=True)

async def _handle_cb_list(bot: Client, q: CallbackQuery, session: FSubCallbackSession, extra: list[str]) -> None:
    if len(extra) < 2:
        return await q.answer()
    direction, page_str = extra[0], extra[1]
    await q.answer()

    async with session.lock:
        channels = session.channel_snapshot or await fsub_svc.list_channels()
        per = ITEMS_PER_PAGE
        total_page = max(1, (len(channels) + per - 1) // per)

        try:
            curr_page = int(page_str)
        except (ValueError, TypeError):
            curr_page = 1

        new_page = max(1, curr_page - 1) if direction == "prev" else min(total_page, curr_page + 1)
        session.page = new_page

        start = (new_page - 1) * per
        slice_ids = channels[start: start + per]

        lines_list: list[str] = list(
            await asyncio.gather(*(_build_channel_line(bot, cid) for cid in slice_ids))
        )

        page_str = f" | <b>Pᴀɢᴇ ▹</b> <code>{new_page}/{total_page}</code>" if total_page > 1 else ""
        caption = (
            "<b><blockquote>✦ 𝗙𝗢𝗥𝗖𝗘-𝗦𝗨𝗕 𝗖𝗛𝗔𝗡𝗡𝗘𝗟𝗦</b></blockquote>\n"
            f"<b><blockquote>›› Rᴇɢɪsᴛᴇʀᴇᴅ ▹ {len(channels)}{page_str}</b></blockquote>\n"
            "───────────────────\n"
            "≡ 𝗖𝗛𝗔𝗡𝗡𝗘𝗟𝗦 - \n"
            + "".join(lines_list)
        )

        # Rotate nonce atomically with transition window
        await session_engine.refresh_nonce(session)
        reply_markup = fsub_admin_page_keyboard(session, total_page)

        await safe_edit(
            q.message,
            caption,
            reply_markup=reply_markup,
        )

async def _handle_cb_refresh(bot: Client, q: CallbackQuery, session: FSubCallbackSession, extra: list[str]) -> None:
    page_str = extra[0] if extra else "1"
    await q.answer("↻ Rᴇғʀᴇsʜɪɴɢ...", show_alert=False)

    fsub_svc.invalidate()
    await chat_cache.cleanup()

    async with session.lock:
        channels = await fsub_svc.list_channels()
        session.channel_snapshot = channels
        per = ITEMS_PER_PAGE
        total_page = max(1, (len(channels) + per - 1) // per)

        try:
            req_page = int(page_str)
        except (ValueError, TypeError):
            req_page = 1

        page = min(max(1, req_page), total_page)
        session.page = page
        await session_engine.refresh_nonce(session)

        start = (page - 1) * per
        slice_ids = channels[start: start + per]

        lines_list: list[str] = list(
            await asyncio.gather(*(_build_channel_line(bot, cid) for cid in slice_ids))
        )

        page_str = f" | <b>Pᴀɢᴇ ▹</b> <code>{page}/{total_page}</code>" if total_page > 1 else ""
        caption = (
            "<b><blockquote>✦ 𝗙𝗢𝗥𝗖𝗘-𝗦𝗨𝗕 𝗖𝗛𝗔𝗡𝗡𝗘𝗟𝗦</b></blockquote>\n"
            f"<b><blockquote>›› Rᴇɢɪsᴛᴇʀᴇᴅ ▹ {len(channels)}{page_str}</b></blockquote>\n"
            "───────────────────\n"
            "≡ 𝗖𝗛𝗔𝗡𝗡𝗘𝗟𝗦 - \n"
            + "".join(lines_list)
        )

        reply_markup = fsub_admin_page_keyboard(session, total_page)
        await safe_edit(
            q.message,
            caption,
            reply_markup=reply_markup,
        )

async def _handle_cb_req_toggle(q: CallbackQuery, session: FSubCallbackSession, target_state: bool) -> None:
    await q.answer("⧗ ᴘʀᴏᴄᴇssɪɴɢ ʀᴇǫᴜᴇsᴛ ᴍᴏᴅᴇ…", show_alert=False)
    async with session.lock:
        await fsub_svc.set_request_fsub(target_state)
        new_nonce = await session_engine.refresh_nonce(session)
        sid = session.session_id
        texting = ON_TXT if target_state else OFF_TXT

        buttons = InlineKeyboardMarkup([
            [
                InlineKeyboardButton(f"{'◍' if target_state else '○'} Oɴ", callback_data=f"fsub:req_on:{sid}:{new_nonce}"),
                InlineKeyboardButton(f"{'◍' if not target_state else '○'} Oғғ", callback_data=f"fsub:req_off:{sid}:{new_nonce}"),
            ],
            [
                InlineKeyboardButton("Cʟᴏsᴇ", callback_data=f"fsub:close:{sid}:{new_nonce}", style=ButtonStyle.DANGER),
            ]
        ])

        await safe_edit(
            q.message,
            RFSUB_CMD_TXT.format(req_mode=texting),
            reply_markup=buttons,
        )
        logger.info(f"[fsub.audit] admin={q.from_user.id} action=TOGGLE_REQ_FSUB state={target_state}")

async def _handle_cb_remall_confirm(q: CallbackQuery, session: FSubCallbackSession) -> None:
    await q.answer("⧗ ᴡɪᴘɪɴɢ ᴀʟʟ ғᴏʀᴄᴇ-sᴜʙ ᴄʜᴀɴɴᴇʟs…", show_alert=False)
    target = session.channel_snapshot if session.channel_snapshot else None
    removed, failed = await fsub_svc.remove_all_channels(target_channels=target)
    await session_engine.invalidate(session.session_id)
    logger.info(
        f"[fsub.audit] admin={q.from_user.id} action=REMOVE_ALL_CHANNELS removed={len(removed)} failed={len(failed)}"
    )

    status_icon = "✓" if not failed else "ⓘ"
    result_title = "Sᴜᴄᴄᴇss" if not failed else "Pᴀʀᴛɪᴀʟ Sᴜᴄᴄᴇss"
    lines = [
        "<b><blockquote>✦ 𝗙𝗢𝗥𝗖𝗘-𝗦𝗨𝗕 𝗖𝗛𝗔𝗡𝗡𝗘𝗟𝗦 𝗪𝗜𝗣𝗘𝗗</blockquote></b>\n\n",
        f"<blockquote>›› <b>Rᴇsᴜʟᴛ ▹</b> [ {status_icon} ] {result_title}\n",
        f"›› <b>Tᴏᴛᴀʟ Rᴇᴍᴏᴠᴇᴅ ▹</b> <code>{len(removed)}</code> ᴄʜᴀɴɴᴇʟ(s)\n",
    ]
    if failed:
        lines.append(f"›› <b>Fᴀɪʟᴇᴅ ▹</b> <code>{len(failed)}</code> ᴄʜᴀɴɴᴇʟ(s)\n")
    lines.append("›› Aʟʟ ᴄᴏɴғɪɢᴜʀᴇᴅ ʀᴇǫᴜɪʀᴇᴍᴇɴᴛs ᴘʀᴏᴄᴇssᴇᴅ.</blockquote>")

    await safe_edit(q.message, "".join(lines), reply_markup=close_btn())

async def _handle_cb_remall_cancel(q: CallbackQuery, session: FSubCallbackSession) -> None:
    await session_engine.invalidate(session.session_id)
    await q.answer("Aᴄᴛɪᴏɴ ᴄᴀɴᴄᴇʟʟᴇᴅ.", show_alert=False)
    await safe_edit(
        q.message,
        "<b><blockquote>[ ⓘ ] Cᴀɴᴄᴇʟʟᴇᴅ</blockquote></b>\n"
        "<blockquote>Wɪᴘᴇ ᴀʟʟ ғᴏʀᴄᴇ-sᴜʙ ᴏᴘᴇʀᴀᴛɪᴏɴ ᴡᴀs ᴄᴀɴᴄᴇʟʟᴇᴅ.</blockquote>",
        reply_markup=close_btn(),
    )

async def _handle_cb_user_check(
    client: Client,
    q: CallbackQuery,
    sid: Optional[str] = None,
    nonce: Optional[str] = None,
) -> None:
    user_id = q.from_user.id

    # 1. User check rate-limit (1.0s)
    if rate_limiter.is_cb_limited(user_id, "check", cooldown=1.0):
        return await q.answer("⧗ Cʜᴇᴄᴋɪɴɢ... ᴘʟᴇᴀsᴇ ᴡᴀɪᴛ ᴀ ᴍᴏᴍᴇɴᴛ.", show_alert=False)

    # 2. Invalidate subscription cache for live evaluation
    await sub_cache.invalidate(user_id)
    channels = await fsub_svc.list_channels()
    session = await session_engine.get_session(sid) if sid else None

    # If no channels are active, unlock immediately
    if not channels:
        await q.answer("✓ Aᴄᴄᴇss Gʀᴀɴᴛᴇᴅ!", show_alert=False)
        try:
            await q.message.delete()
        except Exception:
            pass
        if bool(q.message and q.message.chat and q.message.chat.type == ChatType.PRIVATE):
            try:
                await fsub_svc.resume_unlocked_action(client, q.message, q.from_user, session.action_data if session else {})
            except Exception as e:
                logger.error(f"[fsub.cb] Failed to send unlocked panel: {e}")
        return

    # 3. Direct Telegram evaluation
    decision = await evaluate_user_access(client, user_id, channels)
    is_shared_chat = bool(q.message and q.message.chat and q.message.chat.type != ChatType.PRIVATE)

    # In a shared chat, require session owner to prevent hijacking/rewriting another user's panel
    if session:
        if session.owner_id != user_id:
            if is_shared_chat:
                return await q.answer("ⓘ Tʜɪs ᴀᴄᴄᴇss ᴄʜᴇᴄᴋ ɪs ғᴏʀ ᴀɴᴏᴛʜᴇʀ ᴜsᴇʀ.", show_alert=True)
            session = None
    elif is_shared_chat and sid != "direct":
        return await q.answer("ⓘ Sᴇssɪᴏɴ ᴇxᴘɪʀᴇᴅ. Pʟᴇᴀsᴇ sᴇɴᴅ ʏᴏᴜʀ ᴏᴡɴ ᴄᴏᴍᴍᴀɴᴅ ᴛᴏ ᴠᴇʀɪғʏ.", show_alert=True)

    # Access Granted: Delete blocked panel and deliver link or send /start panel
    if decision.outcome == AccessOutcome.ALLOW:
        action_dict = dict(session.action_data) if session else {}
        if session:
            await session_engine.invalidate(session.session_id)
        await q.answer("Aᴄᴄᴇss Gʀᴀɴᴛᴇᴅ !", show_alert=False)
        try:
            await q.message.delete()
        except Exception:
            pass
        if not is_shared_chat:
            try:
                await fsub_svc.resume_unlocked_action(client, q.message, q.from_user, action_dict)
            except Exception as e:
                logger.error(f"[fsub.cb] Failed to send unlocked panel: {e}")
        return

    # Temporary network glitch
    if decision.outcome == AccessOutcome.RETRY:
        return await q.answer("ⓘ Tᴇʟᴇɢʀᴀᴍ ɴᴇᴛᴡᴏʀᴋ ɢʟɪᴛᴄʜ. Pʟᴇᴀsᴇ ᴄʟɪᴄᴋ Cʜᴇᴄᴋ Aᴄᴄᴇss ᴀɢᴀɪɴ ɪɴ ᴀ ᴍᴏᴍᴇɴᴛ.", show_alert=True)

    # Missing channels: refresh panel & inform user
    missing = decision.missing_channels
    req_mode = await fsub_svc.get_request_fsub()
    action_data = dict(session.action_data) if session else {}

    if session and not session.is_expired():
        await session_engine.refresh_nonce(session)
        session.channel_snapshot = missing
    else:
        session = await session_engine.create_session(
            owner_id=user_id,
            chat_id=q.message.chat.id,
            channel_snapshot=missing,
            action_data=action_data,
            custom_ttl=3600.0,
        )

    buttons = await build_fsub_buttons(client, missing, req_mode, session)
    channel_btns = [
        row for row in buttons
        if any(getattr(btn, "url", None) for btn in row)
    ]
    if not channel_btns:
        action_dict = dict(session.action_data) if session else {}
        if session:
            await session_engine.invalidate(session.session_id)
        await q.answer("✓ Access granted!", show_alert=False)
        try:
            await q.message.delete()
        except Exception:
            pass
        return await fsub_svc.resume_unlocked_action(client, q.message, q.from_user, action_dict)

    markup = InlineKeyboardMarkup(buttons)

    caption = (
        f"<blockquote><b>◈ Hᴇʏ</b> {q.from_user.mention} × </blockquote>\n\n"
        f"›› <b>Sᴛᴀᴛᴜs</b> ▹ ✗ Nᴏᴛ Sᴜʙsᴄʀɪʙᴇᴅ\n"
        f"›› <b>Cʜᴀɴɴᴇʟs</b> ▹ 0/{len(channel_btns)}\n"
        f"›› <b>Rᴇᴍᴀɪɴɪɴɢ</b> ▹ {len(channel_btns)} Cʜᴀɴɴᴇʟ(s)\n\n"
        f"<b><blockquote>≡ ʟᴏᴏᴋs ʟɪᴋᴇ ʏᴏᴜ ʜᴀᴠᴇɴ'ᴛ sᴜʙsᴄʀɪʙᴇᴅ ʏᴇᴛ, ᴊᴏɪɴ ᴛʜᴇ ʀᴇǫᴜɪʀᴇᴅ ᴄʜᴀɴɴᴇʟ ʙᴇʟᴏᴡ ᴛᴏ ɢᴇᴛ ᴀᴄᴄᴇss ᴀɴᴅ ᴄʜᴇᴄᴋ ᴀɢᴀɪɴ.</b></blockquote>"
    )

    await q.answer(
        f"ⓘ Yᴏᴜ sᴛɪʟʟ ɴᴇᴇᴅ ᴛᴏ ᴊᴏɪɴ {len(channel_btns)} ᴄʜᴀɴɴᴇʟ(s)!",
        show_alert=True,
    )
    await safe_edit(q.message, caption, reply_markup=markup)

# Backward compatible close callback
@Client.on_callback_query(filters.regex(r"^fsub_close$"))
async def fsub_legacy_close_cb(_: Client, q: CallbackQuery) -> None:
    is_admin = await auth_engine.is_authorized_admin(q.from_user.id)
    if not is_admin:
        msg = q.message
        is_owner = False
        if msg and msg.reply_to_message and msg.reply_to_message.from_user:
            is_owner = (q.from_user.id == msg.reply_to_message.from_user.id)
        if not is_owner:
            return await q.answer("ⓘ Yᴏᴜ ᴄᴀɴɴᴏᴛ ᴄʟᴏsᴇ ᴛʜɪs ᴘᴀɴᴇʟ.", show_alert=True)
    await q.answer()
    try:
        await q.message.delete()
    except Exception as e:
        logger.warning(f"[fsub.cb] legacy close delete failed: {e}")

# ═══════════════════════════════════════════════════════════
#  | 18. BACKGROUND MAINTENANCE & LIFECYCLE |
# ═══════════════════════════════════════════════════════════

async def _fsub_maintenance_loop() -> None:
    """Unified maintenance loop running every 60 seconds."""
    logger.info("[fsub.maint] Unified Force-Sub maintenance worker initialized.")
    while True:
        try:
            await asyncio.sleep(60)

            rate_limiter.cleanup()
            auth_engine.cleanup()
            await chat_cache.cleanup()
            await sub_cache.cleanup()
            await invite_cache.cleanup()
            await session_engine.cleanup()

            now = time.monotonic()
            expired_dedupe = [k for k, v in _join_req_dedupe.items() if now - v > 60.0]
            for k in expired_dedupe:
                _join_req_dedupe.pop(k, None)

        except asyncio.CancelledError:
            logger.info("[fsub.maint] Maintenance worker gracefully cancelled.")
            break
        except Exception as e:
            logger.error(f"[fsub.maint] Maintenance loop exception: {e}", exc_info=True)

async def init(*args, **kwargs) -> None:
    """Initializes database indexes and background maintenance workers."""
    global _maintenance_task
    try:
        await Rexy.ensure_indexes()
    except Exception as e:
        logger.warning(f"[fsub.init] ensure_indexes failed: {e}")

    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        loop = asyncio.get_event_loop()
    if _maintenance_task is None or _maintenance_task.done():
        _maintenance_task = loop.create_task(_fsub_maintenance_loop())
        logger.info("[fsub.init] Background maintenance worker launched successfully.")

async def shutdown() -> None:
    """Graceful shutdown: stop maintenance worker first, then cancel and await background cache tasks."""
    global _maintenance_task
    if _maintenance_task and not _maintenance_task.done():
        _maintenance_task.cancel()
        try:
            await _maintenance_task
        except asyncio.CancelledError:
            pass
        _maintenance_task = None
        logger.info("[fsub.shutdown] Maintenance worker stopped.")

    await invite_cache.shutdown()
    await chat_cache.shutdown()

# ═══════════════════════════════════════════════════════════
#  | 19. MODULE EXPORTS |
# ═══════════════════════════════════════════════════════════

__all__ = [
    "chat_cache",
    "is_sub",
    "fsub_svc",
    "fsub_policy",
    "init",
    "shutdown",
    "VerificationResult",
    "VerificationDecision",
    "AccessOutcome",
    "RequirementPolicy",
    "FSubMode",
    "ChannelState",
]
