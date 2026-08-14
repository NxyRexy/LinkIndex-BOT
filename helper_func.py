import base64
import asyncio
import time
from collections import OrderedDict
from dataclasses import dataclass
from typing import Dict, Any, Callable, TypeVar, Coroutine, Tuple, Optional
from pyrogram import filters
from pyrogram.types import Message
import config
from config import OWNER_ID, LOGGER
from database.database import is_admin

logger = LOGGER(__name__)

# ----------------- CONSTANTS -----------------
BASE64_ENCODING = "utf-8"
ADMIN_CACHE_TTL = 300.0
MAX_FLOODWAIT = 15
DB_TIMEOUT_SEC = 3.0
MAX_CACHE_SIZE = 5000
DB_MAX_CONNECTIONS = getattr(config, "DB_MAX_CONNECTIONS", 50)

# ----------------- METRICS -----------------
@dataclass(slots=True)
class Metrics:
    admin_checks: int = 0
    cache_hits: int = 0
    cache_misses: int = 0
    db_latency_ms: float = 0.0
    db_requests_count: int = 0
    db_errors: int = 0
    timeouts: int = 0
    floodwaits: int = 0

    def reset(self):
        self.admin_checks = 0
        self.cache_hits = 0
        self.cache_misses = 0
        self.db_latency_ms = 0.0
        self.db_requests_count = 0
        self.db_errors = 0
        self.timeouts = 0
        self.floodwaits = 0

metrics = Metrics()

# ----------------- CACHE LAYER -----------------
@dataclass(slots=True)
class CacheEntry:
    value: bool
    expires: float

class AsyncTTLCache:
    def __init__(self, ttl: float, max_size: int = MAX_CACHE_SIZE):
        self._cache: OrderedDict[int, CacheEntry] = OrderedDict()
        self._inflight: Dict[int, asyncio.Future] = {}
        self.ttl = ttl
        self.max_size = max_size

    def get(self, key: int) -> Optional[bool]:
        entry = self._cache.get(key)
        if entry:
            if time.monotonic() < entry.expires:
                self._cache.move_to_end(key)
                return entry.value
            else:
                del self._cache[key]
        return None

    def set(self, key: int, value: bool) -> None:
        if key in self._cache:
            del self._cache[key]
        elif len(self._cache) >= self.max_size:
            # LRU eviction: remove the oldest item
            self._cache.popitem(last=False)
        self._cache[key] = CacheEntry(value=value, expires=time.monotonic() + self.ttl)

    async def get_or_fetch(self, key: int, fetch_coro_func: Callable[[], Coroutine[Any, Any, bool]]) -> bool:
        """Atomic check-and-set with single-flight request deduplication."""
        # 1. Check cache
        cached = self.get(key)
        if cached is not None:
            metrics.cache_hits += 1
            return cached

        metrics.cache_misses += 1

        # 2. Check inflight lock (single-flight)
        if key in self._inflight:
            return await self._inflight[key]

        # 3. Create inflight lock ATOMICALLY (no awaits before this)
        loop = asyncio.get_running_loop()
        fut = loop.create_future()
        self._inflight[key] = fut

        try:
            result = await fetch_coro_func()
            self.set(key, result)
            fut.set_result(result)
            return result
        except Exception as e:
            fut.set_exception(e)
            raise
        finally:
            del self._inflight[key]

    async def cleanup_loop(self):
        """Background task to proactively clean expired entries."""
        try:
            while True:
                await asyncio.sleep(60)
                now = time.monotonic()
                keys_to_delete = [k for k, v in self._cache.items() if now > v.expires]
                for k in keys_to_delete:
                    del self._cache[k]
        except asyncio.CancelledError:
            pass
        except Exception as e:
            logger.error(f"Cache cleanup task failed: {e}")

admin_cache = AsyncTTLCache(ttl=ADMIN_CACHE_TTL)
db_semaphore = asyncio.Semaphore(DB_MAX_CONNECTIONS)
_cleanup_task: Optional[asyncio.Task] = None

# ----------------- LIFECYCLE -----------------
def startup():
    global _cleanup_task
    if _cleanup_task is None:
        _cleanup_task = asyncio.create_task(admin_cache.cleanup_loop())
        logger.info("Helper background tasks started.")

def shutdown():
    global _cleanup_task
    if _cleanup_task is not None:
        _cleanup_task.cancel()
        _cleanup_task = None
        logger.info("Helper background tasks stopped.")

# ----------------- RESILIENCE WRAPPERS -----------------
T = TypeVar('T')

async def safe_call(coro: Coroutine[Any, Any, T], timeout: float = DB_TIMEOUT_SEC, default: T = None) -> T:
    try:
        return await asyncio.wait_for(coro, timeout=timeout)
    except asyncio.TimeoutError:
        metrics.timeouts += 1
        logger.warning(f"Timeout ({timeout}s) exceeded for db call")
        return default
    except Exception as e:
        metrics.db_errors += 1
        logger.exception(f"Exception during safe_call: {e}")
        return default

async def handle_floodwait(e):
    metrics.floodwaits += 1
    sleep_time = e.value + 1
    if sleep_time > MAX_FLOODWAIT:
        logger.warning(f"Large floodwait detected: {sleep_time}s")
    await asyncio.sleep(sleep_time)

# ----------------- DOMAIN LOGIC -----------------
async def _fetch_admin_status_db(user_id: int) -> bool:
    start_time = time.monotonic()
    
    async with db_semaphore:
        admin_status = await safe_call(is_admin(user_id), timeout=DB_TIMEOUT_SEC, default=False)
    
    latency = (time.monotonic() - start_time) * 1000
    
    # Cumulative Moving Average (CMA) for accurate latency
    metrics.db_requests_count += 1
    metrics.db_latency_ms = (metrics.db_latency_ms * (metrics.db_requests_count - 1) + latency) / metrics.db_requests_count
    
    return admin_status

async def check_admin(_, client, message: Message) -> bool:
    if not message.from_user:
        return False
        
    user_id = message.from_user.id
    if user_id == OWNER_ID:
        return True
        
    metrics.admin_checks += 1
    
    try:
        return await admin_cache.get_or_fetch(user_id, lambda: _fetch_admin_status_db(user_id))
    except Exception as e:
        logger.exception(f"Unexpected error in check_admin for {user_id}: {e}")
        return False

is_admin_filter = filters.create(check_admin)

async def check_owner_or_admin(_, client, message: Message) -> bool:
    if not message.from_user:
        return False
    
    user_id = message.from_user.id
    if user_id == OWNER_ID:
        return True
        
    return await check_admin(_, client, message)

is_owner_or_admin = filters.create(check_owner_or_admin)

# ----------------- UTILITIES -----------------
def encode(text: str) -> str:
    if not text:
        return ""
    try:
        string_bytes = text.encode(BASE64_ENCODING)
        base64_bytes = base64.urlsafe_b64encode(string_bytes)
        return (base64_bytes.decode(BASE64_ENCODING)).rstrip("=")
    except Exception:
        logger.exception("Encoding failed")
        raise

def decode(data: str) -> str:
    if not data:
        return ""
    try:
        data = data.rstrip("=")
        base64_bytes = (data + "=" * (-len(data) % 4)).encode(BASE64_ENCODING)
        string_bytes = base64.urlsafe_b64decode(base64_bytes)
        return string_bytes.decode(BASE64_ENCODING)
    except Exception:
        logger.exception("Decoding failed")
        raise

def get_readable_time(seconds: int) -> str:
    if seconds <= 0:
        return "0s"

    days, seconds = divmod(seconds, 86400)
    hours, seconds = divmod(seconds, 3600)
    minutes, seconds = divmod(seconds, 60)

    parts = []
    if days:
        parts.append(f"{days}d")
    if hours:
        parts.append(f"{hours}h")
    if minutes:
        parts.append(f"{minutes}m")
    if seconds:
        parts.append(f"{seconds}s")

    return ":".join(parts)

import html
from pyrogram.errors import UserNotParticipant
from pyrogram.enums import ChatMemberStatus

def escape_html(text: str) -> str:
    if not text:
        return ""
    return html.escape(str(text))

def create_safe_task(coro):
    """Run an asyncio task and log unhandled exceptions."""
    task = asyncio.create_task(coro)
    def handle_exception(task):
        try:
            task.result()
        except asyncio.CancelledError:
            pass
        except Exception as e:
            logger.error(f"Task exception was never retrieved: {e}", exc_info=True)
    task.add_done_callback(handle_exception)
    return task

async def is_sub(client, user_id: int, channel_id: int) -> bool:
    """Check if user is a member of the given channel."""
    try:
        member = await client.get_chat_member(channel_id, user_id)
        if member.status in [ChatMemberStatus.LEFT, ChatMemberStatus.BANNED]:
            return False
        return True
    except UserNotParticipant:
        return False
    except Exception as e:
        logger.error(f"Error checking sub for {user_id} in {channel_id}: {e}")
        return False
