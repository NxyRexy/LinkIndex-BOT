# © 𝟸𝟶𝟸𝟼 Rᴇxʏ (@NyxRexy)
# Licensed under the REXY V14-Pro Proprietary License.
# Unauthorized use, redistribution, or commercial deployment is prohibited.
# Reverse engineering or attempting to replicate the core logic is prohibited.

#┌─ 𝗥𝗘𝗫𝗬 𝗜𝗡𝗧𝗘𝗥𝗡𝗔𝗟 ──────────────────────────────┐
#│  ʙᴀsᴇ ᴀʀᴄʜɪᴛᴇᴄᴛᴜʀᴇ • sᴄᴀʟᴇ ʀᴇᴀᴅʏ              │
#│  ᴘʀᴏᴅᴜᴄᴛɪᴏɴ ʀᴇғᴀᴄᴛᴏʀ ᴄᴏᴍᴘʟᴇᴛᴇ ʙʏ @NyxRexy     │
#└──────────────────────────────────────────┘

# ==================== BROADCAST PLATFORM ENGINE V10.2 — ENTERPRISE ====================
# Delivery Semantics: At-least-once delivery with contiguous watermark checkpointing
#                     and durable per-recipient delivery audit ledger.

from __future__ import annotations

import asyncio
import html
import logging
import random
import re as _re
import time
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum
from typing import Any, Callable, Optional

from pyrogram import Client, filters
from pyrogram.enums import ParseMode
from pyrogram.errors import FloodWait, RPCError, UserDeactivated, UserIsBlocked
from pyrogram.types import (
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    InputMediaPhoto,
    Message,
)

from config import Config
from helper.database import DARKXSIDE78

log = logging.getLogger("Broadcast")

# ═══════════════════════════════════════════════════════════════════════════════
#  CONFIG & LIMITS
# ═══════════════════════════════════════════════════════════════════════════════

WORKER_COUNT_INIT = 3
WORKER_COUNT_MIN  = 1
WORKER_COUNT_MAX  = 6

SEND_DELAY        = 0.12
JITTER_RANGE      = (0.03, 0.10)
SEND_DELAY_MAX    = SEND_DELAY * 6

GLOBAL_RPS_LIMIT  = 20.0

QUEUE_MAXSIZE     = WORKER_COUNT_MAX * 150
PRODUCER_BATCH    = 500
BATCH_SIZE        = 5_000
REST_SECONDS      = 300
KILL_THRESHOLD    = 600

ROLLING_WINDOW_SECS = 30.0
SPARKLINE_SAMPLES   = 5

CHECKPOINT_EVERY    = 200
CHECKPOINT_MAX_AGE  = 86400

# Scaling config
SCALE_CHECK_SECS    = 15.0
SCALE_COOLDOWN_SECS = 30.0
SCALE_UP_ERR_THRESH = 0.04
SCALE_DN_ERR_THRESH = 0.20

# FloodWait coordination
FW_PRESSURE_WINDOW  = 120
FW_PRESSURE_COUNT   = 3
FW_BASE_BACKOFF     = 1.0
FW_MAX_BACKOFF      = 60.0

# Circuit breaker
CB_SAMPLE_MIN       = 100
CB_ERR_THRESHOLD    = 0.60
CB_HOLD_SECS        = 60.0

UPDATE_INTERVAL_ULTRA = 1.0
UPDATE_INTERVAL_DASH  = 4.0

IMG_HEADER    = "https://kappa.lol/LbTgVW"
IMG_COMPLETED = "https://kappa.lol/OGgier"
IMG_CANCELLED = "https://kappa.lol/FPixVq"
IMG_DRYRUN    = "https://kappa.lol/7Qb58h"

_BASE_FILTER  = {"ban_status.is_banned": {"$ne": True}}
_SPARK_CHARS  = ["▁", "▃", "▅", "▇", "█"]

_global_kill_until: float = 0.0

# DB collections
users = DARKXSIDE78.col
_checkpoints = DARKXSIDE78.broadcast_checkpoints
_ledger = DARKXSIDE78.broadcast_ledger


def _sudo_filter():
    async def filter_func(_, __, m: Message):
        if not m.from_user:
            return False
        if m.from_user.id == Config.OWNER_ID:
            return True
        return await DARKXSIDE78.is_admin(m.from_user.id)
    return filters.create(filter_func)


# ═══════════════════════════════════════════════════════════════════════════════
#  | 1. CAMPAIGN LIFECYCLE & DELIVERY OUTCOME MODELS |
# ═══════════════════════════════════════════════════════════════════════════════

class CampaignStatus(str, Enum):
    CREATED      = "created"
    STARTING     = "starting"
    RUNNING      = "running"
    PAUSED       = "paused"
    THROTTLED    = "throttled"
    CANCELLING   = "cancelling"
    DRAINING     = "draining"
    COMPLETED    = "completed"
    FAILED       = "failed"
    INTERRUPTED  = "interrupted"


class DeliveryOutcome(str, Enum):
    SUCCESS      = "success"
    BLOCKED      = "blocked"
    DEACTIVATED  = "deactivated"
    RETRYABLE    = "retryable"
    PERMANENT    = "permanent_failure"
    THROTTLED    = "throttled"


@dataclass
class RetryPolicy:
    """Centralized retry policy for transient delivery failures."""
    max_attempts: int = 3
    base_delay: float = 1.0
    max_delay: float = 30.0
    exponential: bool = True
    jitter: bool = True

    def calculate_delay(self, attempt: int) -> float:
        if attempt <= 1:
            delay = self.base_delay
        else:
            delay = self.base_delay * (2 ** (attempt - 1)) if self.exponential else self.base_delay * attempt
        delay = min(delay, self.max_delay)
        if self.jitter:
            delay += random.uniform(0.1, 0.5)
        return delay


@dataclass
class BroadcastStats:
    """Encapsulates campaign metrics with accurate resume accounting."""
    total_targets: int
    already_completed: int = 0
    session_success: int = 0
    session_failed: int = 0
    session_blocked: int = 0
    session_deactivated: int = 0
    fw_total: int = 0
    target_workers: int = WORKER_COUNT_INIT
    phase: str = "Sᴇɴᴅɪɴɢ"
    drain_ok: bool = True
    _prev_workers: int = WORKER_COUNT_INIT

    @property
    def session_completed(self) -> int:
        return self.session_success + self.session_failed + self.session_blocked + self.session_deactivated

    @property
    def total_completed(self) -> int:
        return self.already_completed + self.session_completed

    @property
    def progress_pct(self) -> int:
        if self.total_targets <= 0:
            return 0
        pct = int((self.total_completed / self.total_targets) * 100)
        return min(100, max(0, pct))

    @property
    def error_rate(self) -> float:
        done = self.session_completed
        if done <= 0:
            return 0.0
        return (self.session_failed + self.session_blocked + self.session_deactivated) / done


class ProgressTracker:
    """
    Contiguous sequence watermark tracker.
    Guarantees that watermark_uid represents a contiguous prefix where all
    recipients have been definitively attempted and accounted for.
    Prevents out-of-order worker completions from creating false watermarks that
    resend messages on resume.
    """
    def __init__(self, initial_watermark_uid: int = 0) -> None:
        self._lock = asyncio.Lock()
        self._watermark_uid = initial_watermark_uid
        self._next_contiguous_seq = 1
        self._completed_seqs: set[int] = set()
        self._seq_to_uid: dict[int, int] = {}

    async def register(self, seq: int, uid: int) -> None:
        async with self._lock:
            self._seq_to_uid[seq] = uid

    async def mark_complete(self, seq: int, uid: int) -> int:
        """
        Marks sequence number as complete and advances contiguous watermark as far as possible.
        Returns the updated contiguous watermark UID.
        """
        async with self._lock:
            self._completed_seqs.add(seq)
            self._seq_to_uid[seq] = uid

            while self._next_contiguous_seq in self._completed_seqs:
                c_seq = self._next_contiguous_seq
                self._completed_seqs.remove(c_seq)
                self._watermark_uid = self._seq_to_uid.pop(c_seq, self._watermark_uid)
                self._next_contiguous_seq += 1

            return self._watermark_uid

    async def get_watermark(self) -> int:
        async with self._lock:
            return self._watermark_uid


async def _record_delivery_outcome(
    b_id: int,
    uid: int,
    outcome: DeliveryOutcome,
    msg_id: Optional[int] = None,
    error: Optional[str] = None,
) -> None:
    """Records durable per-recipient delivery outcome in delivery audit ledger."""
    if b_id <= 0:
        return
    try:
        await _ledger.update_one(
            {"b_id": b_id, "uid": uid},
            {"$set": {
                "b_id": b_id,
                "uid": uid,
                "outcome": outcome.value,
                "msg_id": msg_id,
                "error": error,
                "recorded_at": time.time(),
            }},
            upsert=True,
        )
    except Exception as e:
        log.debug(f"[LEDGER] Outcome record failed for {b_id}:{uid}: {e}")


# ═══════════════════════════════════════════════════════════════════════════════
#  | 2. TRAFFIC GOVERNOR, RATE LIMITER & EVENT-DRIVEN CIRCUIT BREAKER |
# ═══════════════════════════════════════════════════════════════════════════════

class GlobalRateLimiter:
    """
    Reservation-based scheduler for exact global throughput control.
    Guarantees outgoing request rate never exceeds self._rps under arbitrary worker concurrency.
    """
    def __init__(self, rps: float) -> None:
        self._rps = max(0.5, float(rps))
        self._next_slot = time.monotonic()
        self._lock = asyncio.Lock()

    async def acquire(self) -> None:
        async with self._lock:
            now = time.monotonic()
            slot = max(now, self._next_slot)
            self._next_slot = slot + (1.0 / self._rps)
            wait_time = slot - now

        if wait_time > 0:
            await asyncio.sleep(wait_time)

    def set_rps(self, rps: float) -> None:
        self._rps = max(0.5, float(rps))


class FloodWaitCoordinator:
    """
    Task-aware, event-driven FloodWait coordinator.
    Workers suspend on an asyncio.Event with zero polling CPU waste.
    """
    def __init__(self) -> None:
        self._active_event = asyncio.Event()
        self._active_event.set()
        self._resume_until = 0.0
        self._lock = asyncio.Lock()
        self._consecutive = 0
        self._last_fw_ts = 0.0
        self._timer_task: Optional[asyncio.Task] = None

        # Telemetry
        self._last_value: int = 0
        self._last_ts: float = 0.0
        self._timestamps: deque[float] = deque()
        self.total_hits: int = 0

    async def handle(self, fw_secs: int) -> None:
        now = time.monotonic()

        async with self._lock:
            self.total_hits += 1
            self._last_value = fw_secs
            self._last_ts = now
            self._timestamps.append(now)

            if now - self._last_fw_ts < 60.0:
                self._consecutive += 1
            else:
                self._consecutive = 0
            self._last_fw_ts = now

            backoff_jitter = min(
                FW_BASE_BACKOFF * (2 ** self._consecutive),
                FW_MAX_BACKOFF,
            )
            required_until = now + fw_secs + backoff_jitter

            if required_until <= self._resume_until:
                return

            self._resume_until = required_until
            self._active_event.clear()

            if self._timer_task and not self._timer_task.done():
                self._timer_task.cancel()

            self._timer_task = asyncio.create_task(self._clear_after(required_until))

    async def _clear_after(self, until: float) -> None:
        try:
            delay = until - time.monotonic()
            if delay > 0:
                await asyncio.sleep(delay)
            async with self._lock:
                if time.monotonic() >= self._resume_until:
                    self._active_event.set()
                    log.info("[FW] Pause cleared — workers resuming")
        except asyncio.CancelledError:
            pass

    async def wait_if_paused(self) -> None:
        """Workers wait until FloodWait pause is lifted. Instant return if active."""
        await self._active_event.wait()

    def cancel_timer(self) -> None:
        if self._timer_task and not self._timer_task.done():
            self._timer_task.cancel()

    def pressure(self) -> int:
        now = time.monotonic()
        cutoff = now - FW_PRESSURE_WINDOW
        while self._timestamps and self._timestamps[0] < cutoff:
            self._timestamps.popleft()
        return len(self._timestamps)

    def under_pressure(self) -> bool:
        return self.pressure() >= FW_PRESSURE_COUNT

    def last_str(self) -> str:
        if self._last_value == 0:
            return ""
        age = int(time.monotonic() - self._last_ts)
        age_str = f"{age}s ᴀɢᴏ" if age < 60 else f"{age // 60}ᴍ ᴀɢᴏ"
        return f"Lᴀsᴛ Fᴡ: {self._last_value}s ({age_str})"


class RollingCircuitBreaker:
    """
    Zero-Drop Resilient Rolling-Window Circuit Breaker.
    When OPEN, workers suspend without dropping or skipping recipients.
    Only a designated probe worker tests the network during HALF_OPEN.
    Recipients are NEVER permanently skipped or dropped due to circuit trip.
    Fully event-driven: zero sleep loops or polling intervals.
    """
    CLOSED    = "closed"
    OPEN      = "open"
    HALF_OPEN = "half_open"

    def __init__(
        self,
        sample_size: int = CB_SAMPLE_MIN,
        threshold: float = CB_ERR_THRESHOLD,
        hold_secs: float = CB_HOLD_SECS,
    ) -> None:
        self._state = self.CLOSED
        self._tripped_at = 0.0
        self._testing = False
        self._sample_size = sample_size
        self._threshold = threshold
        self._hold_secs = hold_secs
        self._history: deque[bool] = deque(maxlen=sample_size)
        self._lock = asyncio.Lock()
        self._resume_event = asyncio.Event()
        self._resume_event.set()  # Set when CLOSED or when HALF_OPEN probe permit is available

    @property
    def is_open(self) -> bool:
        return self._state == self.OPEN

    @property
    def is_testing(self) -> bool:
        return self._state == self.HALF_OPEN and self._testing

    async def record_result(self, success: bool) -> None:
        async with self._lock:
            self._history.append(success)
            now = time.monotonic()

            if self._state == self.CLOSED:
                if len(self._history) >= self._sample_size:
                    errors = sum(1 for s in self._history if not s)
                    rate = errors / len(self._history)
                    if rate > self._threshold:
                        self._state = self.OPEN
                        self._tripped_at = now
                        self._resume_event.clear()
                        log.error(
                            f"[CB] OPEN — rolling error rate={rate:.2%} "
                            f"(samples={len(self._history)}, threshold={self._threshold:.0%}) — workers paused"
                        )
            elif self._state == self.HALF_OPEN:
                if self._testing:
                    if success:
                        self._state = self.CLOSED
                        self._testing = False
                        self._history.clear()
                        self._resume_event.set()
                        log.info("[CB] CLOSED — recovery confirmed via probe — workers resumed")
                    else:
                        self._state = self.OPEN
                        self._testing = False
                        self._tripped_at = now
                        self._resume_event.clear()
                        log.warning("[CB] OPEN — probe failed, hold timer reset — workers paused")

    async def check_recovery(self) -> None:
        async with self._lock:
            if self._state == self.OPEN:
                if time.monotonic() - self._tripped_at >= self._hold_secs:
                    self._state = self.HALF_OPEN
                    self._testing = False
                    self._resume_event.set()
                    log.info("[CB] HALF_OPEN — probe permit available")

    async def try_probe(self) -> bool:
        """Claims permission for a single probe send during HALF_OPEN."""
        async with self._lock:
            if self._state != self.HALF_OPEN or self._testing:
                return False
            self._testing = True
            self._resume_event.clear()
            log.info("[CB] HALF_OPEN — probe send claimed by worker")
            return True

    async def wait_until_ready(self) -> bool:
        """
        Workers wait here when breaker is OPEN.
        Fully event-driven: zero sleep polling.
        Returns True if this worker is designated probe; False for normal closed send.
        """
        while True:
            await self._resume_event.wait()
            async with self._lock:
                if self._state == self.CLOSED:
                    return False
                if self._state == self.HALF_OPEN and not self._testing:
                    self._testing = True
                    self._resume_event.clear()
                    log.info("[CB] HALF_OPEN — probe claimed by waiting worker")
                    return True

    def state_str(self) -> str:
        return {"closed": "🟢", "open": "🔴", "half_open": "🟡"}[self._state]


class ScalerGuard:
    def __init__(self, cooldown: float = SCALE_COOLDOWN_SECS) -> None:
        self._cooldown  = cooldown
        self._last_time = 0.0

    def can_scale(self) -> bool:
        return time.monotonic() - self._last_time >= self._cooldown

    def record(self) -> None:
        self._last_time = time.monotonic()

    def remaining(self) -> float:
        return max(0.0, self._cooldown - (time.monotonic() - self._last_time))


class RollingRate:
    def __init__(self, window: float = ROLLING_WINDOW_SECS) -> None:
        self._window = window
        self._events: deque[float] = deque()

    def record(self) -> None:
        self._events.append(time.monotonic())

    def rate(self) -> float:
        now = time.monotonic()
        cutoff = now - self._window
        while self._events and self._events[0] < cutoff:
            self._events.popleft()
        n = len(self._events)
        if n < 2:
            return 0.0
        span = now - self._events[0]
        return n / span if span > 0 else 0.0

    def rate_per_min(self) -> int:
        return int(self.rate() * 60)


class Sparkline:
    def __init__(self, samples: int = SPARKLINE_SAMPLES) -> None:
        self._samples = samples
        self._history: deque[int] = deque(maxlen=samples)

    def push(self, rpm: int) -> None:
        self._history.append(rpm)

    def spark(self) -> str:
        if not self._history:
            return "▁" * self._samples
        lo, hi = min(self._history), max(self._history)
        rng    = hi - lo or 1
        chars  = [_SPARK_CHARS[int((v - lo) / rng * 4)] for v in self._history]
        while len(chars) < self._samples:
            chars.insert(0, _SPARK_CHARS[0])
        return "".join(chars)


# ═══════════════════════════════════════════════════════════════════════════════
#  | 3. TRUE COMPARE-AND-SWAP OPTIMISTIC CHECKPOINT PERSISTENCE |
# ═══════════════════════════════════════════════════════════════════════════════

async def _checkpoint_save(
    b_id: int,
    watermark: int,
    completed: int,
    total: int,
    src_chat_id: int,
    src_msg_id: int,
    args_normalized: dict,
    status: str = "running",
    revision: int = 1,
    error_detail: Optional[str] = None,
) -> bool:
    """
    Saves job-scoped checkpoint to MongoDB with true Compare-And-Swap (CAS)
    and monotonic progress protection (watermark and completed count cannot regress).
    Returns True if save succeeded, False if rejected by optimistic concurrency conflict.
    """
    doc = {
        "_id": b_id,
        "watermark": watermark,
        "completed": completed,
        "total": total,
        "src_chat_id": src_chat_id,
        "src_msg_id": src_msg_id,
        "args": args_normalized,
        "status": status,
        "saved_at": time.time(),
        "revision": revision,
        "version": 10,
    }
    if error_detail:
        doc["error_detail"] = error_detail

    try:
        if revision > 1:
            expected_rev = revision - 1
            # Exact CAS on expected revision AND monotonic progress protection
            filter_q = {
                "_id": b_id,
                "revision": expected_rev,
                "watermark": {"$lte": watermark},
                "completed": {"$lte": completed},
            }
            res = await _checkpoints.replace_one(
                filter_q,
                doc,
                upsert=False,
            )
            if res.matched_count == 0:
                log.warning(
                    f"[CKPT] Optimistic concurrency conflict on job {b_id}: "
                    f"stale/regressive write rejected (expected rev={expected_rev}, incoming rev={revision})"
                )
                return False
        else:
            try:
                await _checkpoints.replace_one(
                    {"_id": b_id, "revision": {"$exists": False}},
                    doc,
                    upsert=True,
                )
            except Exception as e:
                log.warning(f"[CKPT] Initial save collision on job {b_id}: {e}")
                return False

        if status in ("running", "paused", "throttled"):
            await _checkpoints.replace_one(
                {"_id": "__active__"},
                {"_id": "__active__", "active_b_id": b_id, "updated_at": time.time()},
                upsert=True,
            )
        elif status in ("completed", "failed", "cancelled", "interrupted"):
            await _checkpoints.delete_one({"_id": "__active__", "active_b_id": b_id})

        log.debug(f"[CKPT] Saved job={b_id}: watermark={watermark} completed={completed}/{total} status={status} rev={revision}")
        return True
    except Exception as e:
        log.warning(f"[CKPT] Save failed for {b_id}: {e}")
        return False


async def _checkpoint_load(b_id: Optional[int] = None) -> Optional[dict]:
    """Loads checkpoint for specific job, active pointer, or latest unfinalized job."""
    try:
        if b_id is not None:
            return await _checkpoints.find_one({"_id": b_id})

        pointer = await _checkpoints.find_one({"_id": "__active__"})
        if pointer and "active_b_id" in pointer:
            doc = await _checkpoints.find_one({"_id": pointer["active_b_id"]})
            if doc and doc.get("status") in ("running", "paused", "interrupted", "failed"):
                return doc

        cursor = _checkpoints.find({"status": {"$in": ["running", "paused", "interrupted", "failed"]}}).sort("saved_at", -1).limit(1)
        docs = await cursor.to_list(length=1)
        return docs[0] if docs else None
    except Exception as e:
        log.warning(f"[CKPT] Load failed: {e}")
        return None


async def _checkpoint_finalize(b_id: int, status: str = "completed") -> None:
    """Finalizes campaign checkpoint in MongoDB."""
    try:
        await _checkpoints.update_one(
            {"_id": b_id},
            {"$set": {"status": status, "finalized_at": time.time()}},
        )
        await _checkpoints.delete_one({"_id": "__active__", "active_b_id": b_id})
        log.info(f"[CKPT] Finalized job {b_id} as {status}")
    except Exception as e:
        log.warning(f"[CKPT] Finalize failed for {b_id}: {e}")


def _checkpoint_validate(doc: dict) -> tuple[bool, str]:
    required = {"watermark", "completed", "total", "src_chat_id", "src_msg_id", "saved_at"}
    missing = required - set(doc.keys())
    # Backwards compatibility with version 8 keys
    if "completed" not in doc and "success" in doc:
        doc["completed"] = doc["success"]
        missing.discard("completed")

    if missing:
        return False, f"Missing fields: {missing}"

    age = time.time() - float(doc.get("saved_at", 0))
    if age > CHECKPOINT_MAX_AGE:
        return False, f"Checkpoint is {age / 3600:.1f}h old (max {CHECKPOINT_MAX_AGE / 3600:.0f}h)"

    if int(doc.get("completed", 0)) > int(doc.get("total", 1)):
        return False, "completed > total (corrupt checkpoint)"

    if int(doc.get("watermark", -1)) < 0:
        return False, "negative watermark"

    return True, "ok"


# ═══════════════════════════════════════════════════════════════════════════════
#  | 4. STRICT ARGUMENT PARSING |
# ═══════════════════════════════════════════════════════════════════════════════

@dataclass
class ParseResult:
    ok: bool
    args: dict
    error: Optional[str] = None


def _parse_autodel(value: str) -> Optional[int]:
    value = value.lower().strip()
    if value.isdigit():
        return int(value)
    total, matched = 0, False
    for amount, unit in _re.findall(r"(\d+)([hms])", value):
        matched = True
        n = int(amount)
        total += n * {"h": 3600, "m": 60, "s": 1}[unit]
    return total if matched else None


def _parse_limit(value: str) -> Optional[float]:
    value = value.strip()
    if value.endswith("%"):
        try:
            pct = float(value[:-1])
            return -pct if 0 < pct <= 100 else None
        except ValueError:
            return None
    try:
        v = int(value)
        return float(v) if v > 0 else None
    except ValueError:
        return None


def parse_broadcast_args(raw_parts: list[str]) -> ParseResult:
    """Strict argument parser with explicit validation."""
    result: dict = {
        "style": "ultra",
        "interval": None,
        "dry": False,
        "silent": False,
        "pin": False,
        "pin_loud": False,
        "autodel": None,
        "limit": None,
    }

    i = 0
    parts = list(raw_parts)
    while i < len(parts):
        tok = parts[i].lower()
        if tok in ("ultra", "dash"):
            result["style"] = tok
        elif tok == "interval":
            if i + 1 >= len(parts):
                return ParseResult(ok=False, args={}, error="`interval` requires a numeric value in seconds (e.g. `interval 2.5`).")
            try:
                v = float(parts[i + 1])
                if v < 0.5:
                    return ParseResult(ok=False, args={}, error="`interval` must be at least 0.5s.")
                result["interval"] = v
                i += 1
            except ValueError:
                return ParseResult(ok=False, args={}, error=f"Invalid interval value: `{html.escape(parts[i+1])}`.")
        elif tok == "dry":
            result["dry"] = True
        elif tok == "silent":
            result["silent"] = True
        elif tok == "pin_loud":
            if result["pin"] and not result["pin_loud"]:
                return ParseResult(ok=False, args={}, error="Cannot combine conflicting flags `pin` and `pin_loud`.")
            result["pin"] = result["pin_loud"] = True
        elif tok == "pin":
            if result["pin_loud"]:
                return ParseResult(ok=False, args={}, error="Cannot combine conflicting flags `pin` and `pin_loud`.")
            result["pin"] = True
        elif tok == "autodel":
            if i + 1 >= len(parts):
                return ParseResult(ok=False, args={}, error="`autodel` requires a duration (e.g. `autodel 1h` or `autodel 30m`).")
            parsed = _parse_autodel(parts[i + 1])
            if parsed is None or parsed <= 0:
                return ParseResult(ok=False, args={}, error=f"Invalid autodel duration: `{html.escape(parts[i+1])}`.")
            result["autodel"] = parsed
            i += 1
        else:
            parsed = _parse_limit(tok)
            if parsed is not None:
                result["limit"] = parsed
            else:
                return ParseResult(ok=False, args={}, error=f"Unrecognized broadcast argument: `{html.escape(tok)}`.")
        i += 1

    return ParseResult(ok=True, args=result)


def resolve_limit(args: dict, db_total: int) -> Optional[int]:
    lim = args.get("limit")
    if lim is None:
        return None
    if isinstance(lim, float) and lim < 0:
        return max(1, int(db_total * abs(lim) / 100))
    return int(lim)


def _mode_str(args: dict) -> str:
    parts = []
    if args.get("silent"):
        parts.append("Sɪʟᴇɴᴛ")
    if args.get("pin_loud"):
        parts.append("Pɪɴ(ʟᴏᴜᴅ)")
    elif args.get("pin"):
        parts.append("Pɪɴ")
    if args.get("autodel"):
        s = args["autodel"]
        if s >= 3600 and s % 3600 == 0:
            parts.append(f"Aᴜᴛᴏᴅᴇʟ({s // 3600}ʜ)")
        elif s >= 60 and s % 60 == 0:
            parts.append(f"Aᴜᴛᴏᴅᴇʟ({s // 60}ᴍ)")
        else:
            parts.append(f"Aᴜᴛᴏᴅᴇʟ({s}s)")
    if args.get("limit") is not None:
        lim = args["limit"]
        parts.append(f"Lɪᴍɪᴛ({abs(lim):.0f}%)" if (isinstance(lim, float) and lim < 0) else f"Lɪᴍɪᴛ({int(lim):,})")
    if args.get("interval") is not None:
        parts.append(f"Uɪ({args['interval']}s)")
    return " | ".join(parts) if parts else "Nᴏʀᴍᴀʟ"


def _format_args_for_display(args: dict) -> str:
    parts = []
    if args.get("style") and args["style"] != "ultra":
        parts.append(args["style"])
    if args.get("silent"):
        parts.append("silent")
    if args.get("pin_loud"):
        parts.append("pin_loud")
    elif args.get("pin"):
        parts.append("pin")
    if args.get("autodel"):
        parts.append(f"autodel {args['autodel']}s")
    if args.get("interval"):
        parts.append(f"interval {args['interval']}")
    return " ".join(parts)


def _adaptive_delay(stats: BroadcastStats) -> float:
    err = stats.error_rate
    if err < 0.05:
        return 0.0
    return min(SEND_DELAY * (1 + err * 2), SEND_DELAY_MAX)


def _wall_clock_eta(remaining: int, rps: float) -> str:
    if rps <= 0:
        return "Cᴀʟᴄᴜʟᴀᴛɪɴɢ..."
    return f"~{datetime.fromtimestamp(time.time() + remaining / rps).strftime('%H:%M')}"


async def _mark_user(uid: int, *, blocked: bool = False, deactivated: bool = False) -> None:
    if deactivated or blocked:
        try:
            await DARKXSIDE78.delete_user(uid)
        except Exception as e:
            log.warning(f"[DB] _mark_user({uid}): {e}")


# ═══════════════════════════════════════════════════════════════════════════════
#  | 5. SAFE COPY & PRODUCER WITH FAILURE ISOLATION |
# ═══════════════════════════════════════════════════════════════════════════════

async def safe_copy(
    app: Client,
    chat_id: int,
    from_chat: int,
    msg_id: int,
    rate_lim: GlobalRateLimiter,
    fw_coord: FloodWaitCoordinator,
    disable_notification: bool = False,
    reply_markup: Optional[InlineKeyboardMarkup] = None,
) -> object:
    global _global_kill_until

    await fw_coord.wait_if_paused()
    await rate_lim.acquire()

    try:
        return await app.copy_message(
            chat_id=chat_id,
            from_chat_id=from_chat,
            message_id=msg_id,
            disable_notification=disable_notification,
            reply_markup=reply_markup,
        )
    except FloodWait as fw:
        if fw.value > KILL_THRESHOLD:
            _global_kill_until = time.time() + 21600
            log.critical(f"[FW] {fw.value}s exceeds kill threshold → 6h global kill")
        raise
    except RPCError:
        raise


async def producer(
    queue: asyncio.Queue,
    progress_tracker: ProgressTracker,
    is_cancelled: Callable[[], bool],
    limit: Optional[int],
    done_event: asyncio.Event,
    failed_event: asyncio.Event,
    error_container: list[str],
    resume_from: int = 0,
    pause_event: Optional[asyncio.Event] = None,
) -> None:
    """
    Queries eligible recipients ordered by _id and tags them with sequence numbers.
    Explicitly flags producer failure if MongoDB or network raises an error,
    preventing incomplete query runs from being falsely reported as completed campaigns.
    """
    PROJECTION = {"_id": 1}
    queued = 0
    seq = 0
    last_id = resume_from

    async def _fetch(after_id: int, cap: int) -> list[dict]:
        filt = {**_BASE_FILTER, "_id": {"$gt": after_id}}
        return await users.find(filt, PROJECTION).sort("_id", 1).limit(cap).to_list(length=cap)

    try:
        while not is_cancelled():
            if pause_event is not None:
                await pause_event.wait()
            if is_cancelled():
                break

            remaining = (limit - queued) if limit is not None else PRODUCER_BATCH
            if remaining <= 0:
                break
            cap = min(PRODUCER_BATCH, remaining)
            batch = await _fetch(last_id, cap)
            if not batch:
                break

            for doc in batch:
                if is_cancelled() or (limit is not None and queued >= limit):
                    break
                seq += 1
                uid = int(doc["_id"])
                await progress_tracker.register(seq, uid)
                await queue.put((seq, uid))
                last_id = uid
                queued += 1

            if len(batch) < cap:
                break
    except asyncio.CancelledError:
        log.debug(f"[PRODUCER] Cancelled after {queued} users")
    except Exception as e:
        error_msg = f"Producer query error after {queued} users: {e}"
        log.error(f"[PRODUCER] {error_msg}", exc_info=True)
        error_container.append(error_msg)
        failed_event.set()
    finally:
        done_event.set()
        log.info(f"[PRODUCER] Done: queued={queued} last_id={last_id} failed={failed_event.is_set()}")


# ═══════════════════════════════════════════════════════════════════════════════
#  | 6. WORKER IMPLEMENTATION WITH RETRY ENGINE & ZERO-DROP CB |
# ═══════════════════════════════════════════════════════════════════════════════

async def worker(
    worker_id: int,
    app: Client,
    queue: asyncio.Queue,
    stats: BroadcastStats,
    rolling: RollingRate,
    fw_coord: FloodWaitCoordinator,
    rate_lim: GlobalRateLimiter,
    circuit_bkr: RollingCircuitBreaker,
    progress_tracker: ProgressTracker,
    is_cancelled: Callable[[], bool],
    producer_done: asyncio.Event,
    src_chat_id: int,
    src_msg_id: int,
    silent: bool,
    pin: bool,
    pin_loud: bool,
    autodel: Optional[int],
    worker_pool: Optional[WorkerPool] = None,
    pause_event: Optional[asyncio.Event] = None,
    reply_markup: Optional[InlineKeyboardMarkup] = None,
    retry_policy: Optional[RetryPolicy] = None,
    b_id: int = 0,
    job_ref: Optional[BroadcastJob] = None,
) -> None:
    """
    Identity-safe worker with centralized retry engine, zero-drop circuit breaker,
    and durable delivery ledger recording.
    """
    policy = retry_policy or RetryPolicy()
    MAX_FW_RETRIES = 2
    log.debug(f"[W{worker_id}] Started")

    try:
        while True:
            if is_cancelled():
                break

            # Worker pool retirement check
            if worker_pool and worker_pool.should_retire(worker_id):
                log.debug(f"[W{worker_id}] Retiring gracefully from pool")
                break

            # Pause event check
            if pause_event is not None:
                await pause_event.wait()
                if is_cancelled():
                    break

            try:
                item = await asyncio.wait_for(queue.get(), timeout=1.0)
            except asyncio.TimeoutError:
                if producer_done.is_set() and queue.empty():
                    break
                if worker_pool and worker_pool.should_retire(worker_id):
                    break
                continue
            except asyncio.CancelledError:
                break

            seq, user_id = item

            if is_cancelled():
                queue.task_done()
                continue

            # ── Fully Event-Driven Resilient Circuit Breaker (Zero Drop) ───────
            is_probe = await circuit_bkr.wait_until_ready()

            sent = None
            fw_retries = 0
            attempt = 0
            final_outcome = DeliveryOutcome.PERMANENT
            last_err_str: Optional[str] = None
            cb_recorded = False

            try:
                while attempt < policy.max_attempts and not is_cancelled():
                    attempt += 1

                    if pause_event is not None:
                        await pause_event.wait()

                    try:
                        sent = await safe_copy(
                            app, user_id, src_chat_id, src_msg_id,
                            rate_lim, fw_coord,
                            disable_notification=silent,
                            reply_markup=reply_markup,
                        )
                        stats.session_success += 1
                        rolling.record()
                        await circuit_bkr.record_result(True)
                        cb_recorded = True
                        await progress_tracker.mark_complete(seq, user_id)
                        final_outcome = DeliveryOutcome.SUCCESS
                        break

                    except FloodWait as fw:
                        fw_retries += 1
                        stats.fw_total += 1

                        if fw.value > KILL_THRESHOLD:
                            stats.session_failed += 1
                            await circuit_bkr.record_result(False)
                            cb_recorded = True
                            await progress_tracker.mark_complete(seq, user_id)
                            final_outcome = DeliveryOutcome.PERMANENT
                            last_err_str = f"FloodWait > KILL_THRESHOLD ({fw.value}s)"
                            break

                        if fw_retries > MAX_FW_RETRIES:
                            stats.session_failed += 1
                            await circuit_bkr.record_result(False)
                            cb_recorded = True
                            await progress_tracker.mark_complete(seq, user_id)
                            log.warning(f"[W{worker_id}] Max FW retries exceeded for uid={user_id}")
                            final_outcome = DeliveryOutcome.PERMANENT
                            last_err_str = f"Max FW retries ({MAX_FW_RETRIES}) exceeded"
                            break

                        await fw_coord.handle(fw.value)
                        await asyncio.sleep(fw.value)
                        attempt -= 1
                        continue

                    except UserDeactivated:
                        stats.session_deactivated += 1
                        await circuit_bkr.record_result(True)  # User deactivated is not server error
                        cb_recorded = True
                        await progress_tracker.mark_complete(seq, user_id)
                        asyncio.create_task(_mark_user(user_id, deactivated=True))
                        final_outcome = DeliveryOutcome.DEACTIVATED
                        last_err_str = "UserDeactivated"
                        break

                    except UserIsBlocked:
                        stats.session_blocked += 1
                        await circuit_bkr.record_result(True)  # Blocked status is not server error
                        cb_recorded = True
                        await progress_tracker.mark_complete(seq, user_id)
                        asyncio.create_task(_mark_user(user_id, blocked=True))
                        final_outcome = DeliveryOutcome.BLOCKED
                        last_err_str = "UserIsBlocked"
                        break

                    except RPCError as e:
                        err_name = type(e).__name__
                        last_err_str = f"RPCError: {err_name}"
                        if attempt < policy.max_attempts and "FLOOD" not in err_name.upper():
                            delay = policy.calculate_delay(attempt)
                            log.debug(f"[W{worker_id}] Transient RPCError {err_name} for uid={user_id}, retry {attempt}/{policy.max_attempts} in {delay:.1f}s")
                            await asyncio.sleep(delay)
                            continue

                        stats.session_failed += 1
                        await circuit_bkr.record_result(False)
                        cb_recorded = True
                        await progress_tracker.mark_complete(seq, user_id)
                        final_outcome = DeliveryOutcome.PERMANENT
                        log.debug(f"[W{worker_id}] Exhausted RPCError uid={user_id}: {err_name}")
                        break

                    except asyncio.CancelledError:
                        queue.task_done()
                        raise

                    except Exception as e:
                        last_err_str = f"Exception: {e}"
                        if attempt < policy.max_attempts:
                            delay = policy.calculate_delay(attempt)
                            log.debug(f"[W{worker_id}] Unexpected error uid={user_id}, retry {attempt}/{policy.max_attempts}: {e}")
                            await asyncio.sleep(delay)
                            continue

                        stats.session_failed += 1
                        await circuit_bkr.record_result(False)
                        cb_recorded = True
                        await progress_tracker.mark_complete(seq, user_id)
                        final_outcome = DeliveryOutcome.PERMANENT
                        log.warning(f"[W{worker_id}] Exhausted retries on error uid={user_id}: {e}")
                        break

            finally:
                # Exactly-once probe result guarantee: only record if not already recorded
                if is_probe and not cb_recorded:
                    await circuit_bkr.record_result(False)

            if sent is not None:
                if pin:
                    try:
                        await app.pin_chat_message(
                            user_id, sent.id,
                            disable_notification=not pin_loud,
                            both_sides=True,
                        )
                    except Exception:
                        pass

                if autodel and autodel > 0:
                    try:
                        await DARKXSIDE78.schedule_auto_delete(
                            chat_id=user_id,
                            message_ids=[sent.id],
                            delay=autodel,
                            client=app,
                        )
                    except Exception as ad_exc:
                        log.warning(f"[AUTODEL] Failed scheduling durable autodel for {user_id}: {ad_exc}")

                delay = _adaptive_delay(stats)
                await asyncio.sleep(delay + random.uniform(*JITTER_RANGE))

            # Durable delivery ledger recording with pending task tracking
            ledger_task = asyncio.create_task(_record_delivery_outcome(
                b_id=b_id,
                uid=user_id,
                outcome=final_outcome,
                msg_id=sent.id if sent else None,
                error=last_err_str,
            ))
            if job_ref is not None:
                job_ref.pending_ledger_tasks.add(ledger_task)
                ledger_task.add_done_callback(job_ref.pending_ledger_tasks.discard)

            queue.task_done()

    except asyncio.CancelledError:
        log.debug(f"[W{worker_id}] Cancelled")
    except Exception as e:
        log.error(f"[W{worker_id}] Fatal error: {e}", exc_info=True)
    finally:
        log.debug(f"[W{worker_id}] Exited")


# ═══════════════════════════════════════════════════════════════════════════════
#  | 7. WORKER POOL 2.0 (MONOTONIC IDENTITY & SAFE RECONCILIATION) |
# ═══════════════════════════════════════════════════════════════════════════════

class WorkerPool:
    """
    WorkerPool 2.0: Monotonic immutable identities and deterministic scaling.
    Prevents ID collision on worker crash or scale down, and cleanly retires workers.
    """
    def __init__(self, spawn_func: Callable[[int], asyncio.Task]) -> None:
        self._spawn = spawn_func
        self._tasks: dict[int, asyncio.Task] = {}
        self._retiring_workers: set[int] = set()
        self._next_wid: int = 1
        self._lock = asyncio.Lock()

    async def reconcile(self, desired_count: int) -> None:
        """
        Reconciles active worker count against desired target.
        Spawns new workers with monotonic IDs or marks active workers for graceful retirement.
        """
        async with self._lock:
            dead_wids = [wid for wid, t in self._tasks.items() if t.done()]
            for wid in dead_wids:
                del self._tasks[wid]
                self._retiring_workers.discard(wid)

            active_wids = [wid for wid in self._tasks if wid not in self._retiring_workers]
            current_active = len(active_wids)

            if desired_count > current_active:
                needed = desired_count - current_active
                for wid in list(self._retiring_workers):
                    if needed <= 0:
                        break
                    self._retiring_workers.remove(wid)
                    needed -= 1

                for _ in range(needed):
                    wid = self._next_wid
                    self._next_wid += 1
                    self._tasks[wid] = self._spawn(wid)

            elif desired_count < current_active:
                excess = current_active - desired_count
                for wid in reversed(active_wids):
                    if excess <= 0:
                        break
                    self._retiring_workers.add(wid)
                    excess -= 1

    def should_retire(self, worker_id: int) -> bool:
        return worker_id in self._retiring_workers

    def get_tasks(self) -> list[asyncio.Task]:
        return list(self._tasks.values())

    def are_all_done(self) -> bool:
        return all(t.done() for t in self._tasks.values())

    @property
    def active_count(self) -> int:
        return len([wid for wid, t in self._tasks.items() if not t.done() and wid not in self._retiring_workers])


async def scaling_loop(
    pool: WorkerPool,
    stats: BroadcastStats,
    fw_coord: FloodWaitCoordinator,
    rate_lim: GlobalRateLimiter,
    circuit_bkr: RollingCircuitBreaker,
    is_cancelled: Callable[[], bool],
    producer_done: asyncio.Event,
) -> None:
    guard = ScalerGuard(SCALE_COOLDOWN_SECS)

    while not (producer_done.is_set() and pool.are_all_done()):
        await asyncio.sleep(SCALE_CHECK_SECS)
        if is_cancelled():
            break

        await circuit_bkr.check_recovery()

        err_rate = stats.error_rate
        fw_pressure = fw_coord.under_pressure()
        current = stats.target_workers

        _e = min(err_rate, 1.0)
        _p = min(_e * (2.0 if fw_pressure else 1.0), 1.0)
        target_rps = max(GLOBAL_RPS_LIMIT * 0.2, GLOBAL_RPS_LIMIT * (1.0 - _p))
        rate_lim.set_rps(round(target_rps, 1))

        if not guard.can_scale():
            continue

        if (err_rate < SCALE_UP_ERR_THRESH
                and not fw_pressure
                and not circuit_bkr.is_open
                and current < WORKER_COUNT_MAX):
            stats.target_workers = current + 1
            await pool.reconcile(stats.target_workers)
            guard.record()
            log.info(f"[SCALER] UP → {stats.target_workers} (err={err_rate:.2%} fw={fw_pressure})")

        elif ((err_rate > SCALE_DN_ERR_THRESH or fw_pressure or circuit_bkr.is_open)
              and current > WORKER_COUNT_MIN):
            stats.target_workers = current - 1
            await pool.reconcile(stats.target_workers)
            guard.record()
            log.info(
                f"[SCALER] DOWN → {stats.target_workers} "
                f"(err={err_rate:.2%} fw={fw_pressure} cb={circuit_bkr.state_str()})"
            )


# ═══════════════════════════════════════════════════════════════════════════════
#  | 8. CHECKPOINT PERSISTENCE & SERIALIZATION (CAS OPTIMISTIC CONCURRENCY) |
# ═══════════════════════════════════════════════════════════════════════════════

async def _save_job_checkpoint_locked(
    job: Any,
    status: Optional[str] = None,
    error_detail: Optional[str] = None,
) -> bool:
    """
    Executes atomic Compare-And-Swap checkpoint save to MongoDB.
    ASSUMES job.checkpoint_lock is ALREADY held by caller to serialize state mutations.
    If database CAS write fails, revision is NOT advanced and local revision is reconciled.
    """
    tracker = getattr(job, "progress_tracker", None)
    if tracker and hasattr(tracker, "get_watermark"):
        wm_res = tracker.get_watermark()
        if asyncio.iscoroutine(wm_res) or hasattr(wm_res, "__await__"):
            watermark = await wm_res
        else:
            watermark = int(wm_res) if isinstance(wm_res, (int, float)) else 0
    else:
        watermark = 0
    next_rev = int(job.checkpoint_revision) + 1
    target_status = status or (job.status.value if hasattr(job.status, "value") else str(job.status))

    src_chat_id = getattr(job, "source_chat_id", None)
    if not isinstance(src_chat_id, int):
        try:
            src_chat_id = int(job.ui_msg.chat.id)
        except Exception:
            src_chat_id = 0

    src_msg_id = getattr(job, "source_msg_id", None)
    if not isinstance(src_msg_id, int):
        try:
            src_msg_id = int(job.ui_msg.reply_to_message.id)
        except Exception:
            src_msg_id = 0

    kwargs = {
        "b_id": job.id,
        "watermark": watermark,
        "completed": job.stats.total_completed,
        "total": job.stats.total_targets,
        "src_chat_id": src_chat_id,
        "src_msg_id": src_msg_id,
        "args_normalized": job.args,
        "status": target_status,
        "revision": next_rev,
    }
    if error_detail:
        kwargs["error_detail"] = error_detail

    ok = await _checkpoint_save(**kwargs)
    if ok:
        job.checkpoint_revision = next_rev
        return True
    else:
        log.warning(
            f"[CKPT] CAS rejection on job {job.id}: expected rev {job.checkpoint_revision}, "
            f"attempted rev {next_rev}. Reconciling revision from database..."
        )
        try:
            doc = await _checkpoints.find_one({"_id": job.id})
            if doc and "revision" in doc:
                db_rev = int(doc["revision"])
                if db_rev >= job.checkpoint_revision:
                    job.checkpoint_revision = db_rev
                    log.info(f"[CKPT] Reconciled job {job.id} revision to {job.checkpoint_revision}")
        except Exception as e:
            log.warning(f"[CKPT] Revision reconciliation failed for job {job.id}: {e}")
        return False


async def _save_job_checkpoint(
    job: Any,
    status: Optional[str] = None,
    error_detail: Optional[str] = None,
) -> bool:
    """
    Acquires job.checkpoint_lock and executes atomic CAS checkpoint persistence.
    Serializes state mutations, revision increments, and database CAS writes across
    all background loops and service control operations.
    """
    checkpoint_lock = getattr(job, "checkpoint_lock", None)
    if not hasattr(checkpoint_lock, "__aenter__"):
        checkpoint_lock = asyncio.Lock()
        try:
            job.checkpoint_lock = checkpoint_lock
        except Exception:
            pass

    async with checkpoint_lock:
        return await _save_job_checkpoint_locked(job, status=status, error_detail=error_detail)


async def _save_initial_checkpoint(job: Any) -> bool:
    """
    Persists revision 1 checkpoint to MongoDB before workers and background loops start.
    Guarantees that subsequent CAS operations at revision 2 find the revision 1 baseline.
    """
    checkpoint_lock = getattr(job, "checkpoint_lock", None)
    if not hasattr(checkpoint_lock, "__aenter__"):
        checkpoint_lock = asyncio.Lock()
        try:
            job.checkpoint_lock = checkpoint_lock
        except Exception:
            pass

    src_chat_id = getattr(job, "source_chat_id", None)
    if not isinstance(src_chat_id, int):
        try:
            src_chat_id = int(job.ui_msg.chat.id)
        except Exception:
            src_chat_id = 0

    src_msg_id = getattr(job, "source_msg_id", None)
    if not isinstance(src_msg_id, int):
        try:
            src_msg_id = int(job.ui_msg.reply_to_message.id)
        except Exception:
            src_msg_id = 0

    async with checkpoint_lock:
        ok = await _checkpoint_save(
            b_id=job.id,
            watermark=0,
            completed=0,
            total=job.stats.total_targets,
            src_chat_id=src_chat_id,
            src_msg_id=src_msg_id,
            args_normalized=job.args,
            status="running",
            revision=1,
        )
        if ok:
            job.checkpoint_revision = 1
            return True
        else:
            log.warning(f"[CKPT] Failed to save initial revision 1 checkpoint for campaign {job.id}")
            return False


async def checkpoint_loop(
    job: BroadcastJob,
    is_cancelled: Callable[[], bool],
    producer_done: asyncio.Event,
) -> None:
    last_saved = 0
    try:
        while True:
            await asyncio.sleep(5.0)
            if is_cancelled():
                break

            # Checkpoint cadence based on all finalized recipients (session_completed)
            if job.stats.session_completed - last_saved >= CHECKPOINT_EVERY:
                saved = await _save_job_checkpoint(job)
                if saved:
                    last_saved = job.stats.session_completed
                else:
                    log.warning(
                        f"[CKPT] Periodic checkpoint not saved for job {job.id} (conflict/failure). "
                        f"Will retry next interval without advancing last_saved progress marker."
                    )

            if producer_done.is_set() and job.stats.session_completed == last_saved:
                break

    except asyncio.CancelledError:
        pass
    finally:
        if job.stats.session_completed > last_saved:
            saved = await _save_job_checkpoint(job)
            if saved:
                last_saved = job.stats.session_completed


# ═══════════════════════════════════════════════════════════════════════════════
#  | 9. SERVICE LAYER & ATOMIC CAMPAIGN ORCHESTRATION |
# ═══════════════════════════════════════════════════════════════════════════════

@dataclass
class BroadcastJob:
    """Encapsulates full state, security, and orchestration of a single broadcast campaign."""
    id: int
    owner_id: int
    start_ts: float
    stats: BroadcastStats
    args: dict
    ui_msg: Message
    source_chat_id: int
    source_msg_id: int

    # Engine components
    queue: asyncio.Queue
    progress_tracker: ProgressTracker
    fw_coord: FloodWaitCoordinator
    rate_lim: GlobalRateLimiter
    circuit_bkr: RollingCircuitBreaker
    rolling: RollingRate
    sparkline: Sparkline
    worker_pool: WorkerPool = None

    # Concurrency, control plane & pending ledger writes
    status: CampaignStatus = CampaignStatus.RUNNING
    cancel_event: asyncio.Event = field(default_factory=asyncio.Event)
    pause_event: asyncio.Event = field(default_factory=lambda: asyncio.Event())
    shutdown_event: asyncio.Event = field(default_factory=asyncio.Event)
    producer_done: asyncio.Event = field(default_factory=asyncio.Event)
    producer_failed: asyncio.Event = field(default_factory=asyncio.Event)
    producer_errors: list[str] = field(default_factory=list)
    pending_ledger_tasks: set[asyncio.Task] = field(default_factory=set)
    checkpoint_revision: int = 1
    checkpoint_lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    mgmt_tasks: list[asyncio.Task] = field(default_factory=list)

    def __post_init__(self):
        self.pause_event.set()

    def is_cancelled(self) -> bool:
        return self.cancel_event.is_set()

    def is_shutdown(self) -> bool:
        return self.shutdown_event.is_set()

    def is_paused(self) -> bool:
        return not self.pause_event.is_set()

    def pause(self) -> None:
        self.pause_event.clear()
        self.status = CampaignStatus.PAUSED
        self.stats.phase = "Pᴀᴜsᴇᴅ"

    def resume(self) -> None:
        self.pause_event.set()
        self.status = CampaignStatus.RUNNING
        self.stats.phase = "Sᴇɴᴅɪɴɢ"

    async def save_checkpoint(
        self,
        status: Optional[str] = None,
        error_detail: Optional[str] = None,
    ) -> bool:
        """Atomically persist CAS checkpoint under checkpoint_lock."""
        return await _save_job_checkpoint(self, status=status, error_detail=error_detail)

    async def save_initial_checkpoint(self) -> bool:
        """Persist revision 1 initial checkpoint under checkpoint_lock."""
        return await _save_initial_checkpoint(self)

    def get_progress_pct(self) -> int:
        return self.stats.progress_pct

    def get_eta_str(self) -> str:
        rate = self.rolling.rate()
        if rate <= 0:
            return "Cᴀʟᴄᴜʟᴀᴛɪɴɢ..."
        remaining = self.stats.total_targets - self.stats.total_completed
        return _wall_clock_eta(max(0, remaining), rate)


class BroadcastService:
    """
    Production platform orchestrator for the broadcast subsystem.
    Enforces atomic single active broadcast globally, leak-proof reservation cleanup,
    secure control plane, durable pause state, zero-drop circuit breaks, and explicit failure isolation.
    """
    def __init__(self) -> None:
        self._jobs: dict[int, BroadcastJob] = {}
        self._active_b_id: Optional[int] = None
        self._lock = asyncio.Lock()

    def is_active(self, b_id: int) -> bool:
        return b_id in self._jobs

    def get_job(self, b_id: int) -> Optional[BroadcastJob]:
        return self._jobs.get(b_id)

    async def get_active_job(self) -> Optional[BroadcastJob]:
        async with self._lock:
            if self._active_b_id and self._active_b_id in self._jobs:
                return self._jobs[self._active_b_id]
            if self._jobs:
                return next(iter(self._jobs.values()))
            return None

    async def pause(self, b_id: int) -> bool:
        """Pauses active campaign and immediately persists durable paused state to MongoDB."""
        async with self._lock:
            job = self._jobs.get(b_id)
            if not job:
                return False

        checkpoint_lock = getattr(job, "checkpoint_lock", None)
        if not hasattr(checkpoint_lock, "__aenter__"):
            checkpoint_lock = asyncio.Lock()
            try:
                job.checkpoint_lock = checkpoint_lock
            except Exception:
                pass

        async with checkpoint_lock:
            if job.is_paused():
                return False
            job.pause()
            saved = await _save_job_checkpoint_locked(job, status="paused")
            if saved:
                log.info(f"[SERVICE] Campaign {b_id} durably paused (rev={job.checkpoint_revision})")
                return True
            else:
                log.warning(f"[SERVICE] Campaign {b_id} pause persistence failed; rolling back in-memory state")
                job.resume()
                return False

    async def resume(self, b_id: int) -> bool:
        """Resumes active paused campaign and immediately persists durable running state to MongoDB."""
        async with self._lock:
            job = self._jobs.get(b_id)
            if not job:
                return False

        checkpoint_lock = getattr(job, "checkpoint_lock", None)
        if not hasattr(checkpoint_lock, "__aenter__"):
            checkpoint_lock = asyncio.Lock()
            try:
                job.checkpoint_lock = checkpoint_lock
            except Exception:
                pass

        async with checkpoint_lock:
            if not job.is_paused():
                return False
            job.resume()
            saved = await _save_job_checkpoint_locked(job, status="running")
            if saved:
                log.info(f"[SERVICE] Campaign {b_id} durably resumed (rev={job.checkpoint_revision})")
                return True
            else:
                log.warning(f"[SERVICE] Campaign {b_id} resume persistence failed; rolling back in-memory state")
                job.pause()
                return False

    async def cancel(self, b_id: int) -> bool:
        async with self._lock:
            job = self._jobs.get(b_id)
            if not job:
                return False
            job.status = CampaignStatus.CANCELLING
            job.cancel_event.set()
            job.pause_event.set()  # Unpause so workers can drain/exit

        # Immediate durability for cancellation under checkpoint_lock
        try:
            await _save_job_checkpoint(job, status="cancelled")
        except Exception as e:
            log.warning(f"[SERVICE] Immediate cancel checkpoint save failed for {b_id}: {e}")
        return True

    async def shutdown_all(self) -> None:
        """Gracefully signals cancellation to active broadcast campaigns on bot shutdown and persists state."""
        async with self._lock:
            jobs = list(self._jobs.values())
        for job in jobs:
            job.status = CampaignStatus.INTERRUPTED
            if hasattr(job, "shutdown_event"):
                job.shutdown_event.set()
            job.cancel_event.set()
            job.pause_event.set()
            try:
                await _save_job_checkpoint(job, status="interrupted")
            except Exception as e:
                log.warning(f"[SERVICE] Shutdown checkpoint save failed for {job.id}: {e}")

    async def start(
        self,
        bot: Client,
        trigger_msg: Message,
        args: dict,
        total_targets: int,
        prod_limit: Optional[int],
        resume_from: int,
        already_completed: int,
        b_id: int,
        clamp_note: str,
        initial_revision: int = 1,
    ) -> None:
        reserved = False

        # 1. Strictly Atomic Campaign Reservation
        async with self._lock:
            if self._active_b_id is not None or self._jobs:
                active_id = self._active_b_id or next(iter(self._jobs.keys()))
                await trigger_msg.reply(
                    f"<b><blockquote>Bʀᴏᴀᴅᴄᴀsᴛ Aʟʀᴇᴀᴅʏ Aᴄᴛɪᴠᴇ</blockquote></b>\n"
                    f"<blockquote>A broadcast campaign (ID: <code>{active_id}</code>) is currently running.\n"
                    f"Please wait for it to complete or cancel it before launching a new one.</blockquote>",
                    parse_mode=ParseMode.HTML,
                )
                return
            self._active_b_id = b_id
            reserved = True

        owner_id = trigger_msg.from_user.id if trigger_msg.from_user else Config.OWNER_ID
        is_resume = resume_from > 0
        remaining_targets = total_targets - already_completed
        src_chat_id = trigger_msg.chat.id
        src_msg_id = trigger_msg.reply_to_message.id if trigger_msg.reply_to_message else 0

        job: Optional[BroadcastJob] = None
        # Outer try/finally protects reservation from ANY startup failure or cancellation
        try:
            # 2. UI Setup
            ui_msg = await trigger_msg.reply_photo(
                IMG_HEADER,
                caption=(
                    f"<b><blockquote>{'Rᴇsᴜᴍɪɴɢ' if is_resume else 'Fᴏᴜɴᴅ'} {total_targets:,} ᴜsᴇʀs</blockquote></b>\n"
                    f"<blockquote>Sᴇɴᴅɪɴɢ ᴛᴏ: {remaining_targets:,}{clamp_note}"
                    + (f"\nAʟʀᴇᴀᴅʏ sᴇɴᴛ: {already_completed:,} | Rᴇsᴜᴍɪɴɢ ᴀᴛ ᴜɪᴅ > {resume_from}" if is_resume else "")
                    + f"\nBᴀᴛᴄʜᴇs ᴏғ {BATCH_SIZE:,}...</blockquote>"
                ),
                parse_mode=ParseMode.HTML,
                reply_markup=InlineKeyboardMarkup([
                    [
                        InlineKeyboardButton("Pᴀᴜsᴇ", callback_data=f"pause_bcast:{b_id}"),
                        InlineKeyboardButton("Cᴀɴᴄᴇʟ", callback_data=f"cancel_bcast:{b_id}"),
                        InlineKeyboardButton("Cʟᴏsᴇ",  callback_data="close_bcast"),
                    ]
                ]),
            )

            # 3. Stats & Models
            stats = BroadcastStats(
                total_targets=total_targets,
                already_completed=already_completed,
                target_workers=WORKER_COUNT_INIT,
                phase="Sᴇɴᴅɪɴɢ",
            )

            progress_tracker = ProgressTracker(initial_watermark_uid=resume_from)
            queue = asyncio.Queue(maxsize=QUEUE_MAXSIZE)
            fw_coord = FloodWaitCoordinator()
            rate_lim = GlobalRateLimiter(GLOBAL_RPS_LIMIT)
            circuit_bkr = RollingCircuitBreaker()
            rolling = RollingRate()
            sparkline = Sparkline()

            job = BroadcastJob(
                id=b_id,
                owner_id=owner_id,
                start_ts=time.perf_counter(),
                stats=stats,
                args=args,
                ui_msg=ui_msg,
                source_chat_id=src_chat_id,
                source_msg_id=src_msg_id,
                queue=queue,
                progress_tracker=progress_tracker,
                fw_coord=fw_coord,
                rate_lim=rate_lim,
                circuit_bkr=circuit_bkr,
                rolling=rolling,
                sparkline=sparkline,
                status=CampaignStatus.RUNNING,
                checkpoint_revision=initial_revision,
            )

            # Fresh campaign starts at revision 1: persist revision 1 before workers/mgmt loops start
            is_resume = (resume_from > 0 or already_completed > 0 or initial_revision > 1)
            if not is_resume:
                if not await _save_initial_checkpoint(job):
                    raise RuntimeError(f"Unable to persist initial revision 1 checkpoint for campaign {job.id}")

            # 4. WorkerPool 2.0 & Tasks Launch
            def _is_job_cancelled() -> bool:
                return job.is_cancelled()

            def _spawn_worker(wid: int) -> asyncio.Task:
                return asyncio.create_task(worker(
                    worker_id=wid,
                    app=bot,
                    queue=job.queue,
                    stats=job.stats,
                    rolling=job.rolling,
                    fw_coord=job.fw_coord,
                    rate_lim=job.rate_lim,
                    circuit_bkr=job.circuit_bkr,
                    progress_tracker=job.progress_tracker,
                    is_cancelled=_is_job_cancelled,
                    producer_done=job.producer_done,
                    src_chat_id=job.source_chat_id,
                    src_msg_id=job.source_msg_id,
                    silent=args.get("silent", False),
                    pin=args.get("pin", False),
                    pin_loud=args.get("pin_loud", False),
                    autodel=args.get("autodel"),
                    worker_pool=pool,
                    pause_event=job.pause_event,
                    reply_markup=trigger_msg.reply_to_message.reply_markup if trigger_msg.reply_to_message else None,
                    b_id=b_id,
                    job_ref=job,
                ))

            pool = WorkerPool(_spawn_worker)
            job.worker_pool = pool
            await pool.reconcile(WORKER_COUNT_INIT)

            job.mgmt_tasks = [
                asyncio.create_task(producer(
                    job.queue,
                    job.progress_tracker,
                    _is_job_cancelled,
                    prod_limit,
                    job.producer_done,
                    job.producer_failed,
                    job.producer_errors,
                    resume_from,
                    job.pause_event,
                )),
                asyncio.create_task(checkpoint_loop(
                    job,
                    _is_job_cancelled,
                    job.producer_done,
                )),
                asyncio.create_task(scaling_loop(
                    pool,
                    job.stats,
                    job.fw_coord,
                    job.rate_lim,
                    job.circuit_bkr,
                    _is_job_cancelled,
                    job.producer_done,
                )),
            ]

            async with self._lock:
                self._jobs[b_id] = job

            # 5. Monitor & Supervise
            await self._monitor(job)

        except Exception as e:
            log.error(f"[SERVICE] Campaign {b_id} startup/runtime failure: {e}", exc_info=True)
            if job is not None:
                job.producer_errors.append(str(e))
        finally:
            if job is not None:
                try:
                    await self._cleanup(job)
                except Exception as ce:
                    log.error(f"[SERVICE] Cleanup error on job {b_id}: {ce}", exc_info=True)
            if reserved:
                async with self._lock:
                    self._jobs.pop(b_id, None)
                    if self._active_b_id == b_id:
                        self._active_b_id = None
                        log.info(f"[SERVICE] Cleaned up aborted campaign reservation {b_id}")

    async def _monitor(self, job: BroadcastJob) -> None:
        last_update = time.perf_counter()
        last_spark  = time.perf_counter()
        batch_baseline = job.stats.session_success
        batch_count = 0

        update_interval = (
            job.args["interval"] if job.args.get("interval") is not None
            else (UPDATE_INTERVAL_ULTRA if job.args.get("style") == "ultra" else UPDATE_INTERVAL_DASH)
        )

        while not (job.producer_done.is_set() and job.worker_pool.are_all_done()):
            if job.is_cancelled():
                break

            now = time.perf_counter()
            done = job.stats.total_completed

            # Batch Rest Logic (skipped if paused or cancelled)
            if not job.is_paused() and not job.is_cancelled() and (job.stats.session_success - batch_baseline >= BATCH_SIZE):
                batch_count += 1
                batch_baseline = job.stats.session_success
                await self._handle_rest(job, batch_count)
                if not job.is_paused():
                    job.stats.phase = "Sᴇɴᴅɪɴɢ"

            # Telemetry update
            if now - last_spark >= update_interval:
                job.sparkline.push(job.rolling.rate_per_min())
                last_spark = now
                self._update_phase(job)

            # UI Update
            if now - last_update >= update_interval:
                await self._update_ui(job, done, batch_count)
                last_update = now

            await asyncio.sleep(0.5)

    async def _handle_rest(self, job: BroadcastJob, batch_count: int) -> None:
        rest_start = time.perf_counter()
        while not job.is_cancelled() and not job.is_paused():
            elapsed = time.perf_counter() - rest_start
            left = max(0, REST_SECONDS - int(elapsed))
            rm, rs = divmod(left, 60)
            job.stats.phase = f"Rᴇsᴛɪɴɢ ({rm}ᴍ {rs}s)"
            try:
                await job.ui_msg.edit_caption(
                    f"<b><blockquote>Bᴀᴛᴄʜ {batch_count} — {job.stats.phase}</blockquote></b>\n"
                    f"<blockquote>Rᴇsᴜᴍɪɴɢ ᴀᴛ {datetime.fromtimestamp(rest_start + REST_SECONDS).strftime('%H:%M')}</blockquote>",
                    parse_mode=ParseMode.HTML,
                )
            except Exception:
                pass
            if elapsed >= REST_SECONDS:
                break
            await asyncio.sleep(min(30.0, left or 1))

    def _update_phase(self, job: BroadcastJob) -> None:
        if job.is_paused():
            job.stats.phase = "Pᴀᴜsᴇᴅ"
            return
        cur_w = job.stats.target_workers
        prev_w = job.stats._prev_workers
        job.stats.phase = (
            f"Sᴄᴀʟɪɴɢ ᴜᴘ → {cur_w}"  if cur_w > prev_w else
            f"Sᴄᴀʟɪɴɢ ᴅᴏᴡɴ → {cur_w}" if cur_w < prev_w else
            "Fᴡ Pʀᴇssᴜʀᴇ"              if job.fw_coord.under_pressure() else
            f"CB {job.circuit_bkr.state_str()}" if job.circuit_bkr.is_open else
            "Sᴇɴᴅɪɴɢ"
        )
        job.stats._prev_workers = cur_w

    async def _update_ui(self, job: BroadcastJob, done: int, batch_count: int) -> None:
        percent = job.get_progress_pct()
        rpm = job.rolling.rate_per_min()
        eta = job.get_eta_str() if not job.is_paused() else "Pᴀᴜsᴇᴅ"
        bar = "●" * int(percent / 5) + "○" * (20 - int(percent / 5))
        spark = job.sparkline.spark()
        cur_delay = _adaptive_delay(job.stats)
        throttle = f" Dᴇʟᴀʏ×{cur_delay/SEND_DELAY:.1f}" if cur_delay > SEND_DELAY else ""
        mode_str = _mode_str(job.args)

        pause_btn = InlineKeyboardButton("▶ Rᴇsᴜᴍᴇ", callback_data=f"resume_bcast:{job.id}") if job.is_paused() else InlineKeyboardButton("⏸ Pᴀᴜsᴇ", callback_data=f"pause_bcast:{job.id}")
        markup = InlineKeyboardMarkup([
            [
                pause_btn,
                InlineKeyboardButton("Cᴀɴᴄᴇʟ", callback_data=f"cancel_bcast:{job.id}"),
                InlineKeyboardButton("Cʟᴏsᴇ",  callback_data="close_bcast"),
            ]
        ])

        caption = (
            f"<b><blockquote>{job.stats.phase}{throttle} — {mode_str}</blockquote></b>\n"
            f"<blockquote>[{bar}] {percent}%  Bᴀᴛᴄʜ {batch_count}</blockquote>\n"
            f"<blockquote>{spark} {rpm:,}/ᴍɪɴ | {eta} | W:{job.stats.target_workers} | CB:{job.circuit_bkr.state_str()}</blockquote>\n"
            f"<blockquote>Sᴜᴄᴄᴇss: {job.stats.total_completed:,} | Fᴀɪʟᴇᴅ: {job.stats.session_failed:,}</blockquote>\n"
            f"<blockquote>Dᴇᴀᴄᴛ: {job.stats.session_deactivated:,} | Bʟᴏᴄᴋᴇᴅ: {job.stats.session_blocked:,}</blockquote>"
            + (f"\n<blockquote>{job.fw_coord.last_str()}</blockquote>" if job.fw_coord.last_str() else "")
        )
        try:
            await job.ui_msg.edit_caption(caption, parse_mode=ParseMode.HTML, reply_markup=markup)
        except Exception:
            pass

    async def _cleanup(self, job: BroadcastJob) -> None:
        """Disciplined shutdown, failure isolation, and drain sequence."""
        # 1. Stop management tasks (producer, scaler, checkpoint)
        for t in job.mgmt_tasks:
            if not t.done():
                t.cancel()
        await asyncio.gather(*job.mgmt_tasks, return_exceptions=True)

        # 2. If cancelled or producer failed, drain remaining unstarted queue items
        if job.is_cancelled() or job.producer_failed.is_set():
            while not job.queue.empty():
                try:
                    job.queue.get_nowait()
                    job.queue.task_done()
                except (asyncio.QueueEmpty, ValueError):
                    break

        # 3. Wait for workers to finish currently-owned item with bounded timeout
        worker_tasks = job.worker_pool.get_tasks() if job.worker_pool else []
        try:
            await asyncio.wait_for(asyncio.gather(*worker_tasks, return_exceptions=True), timeout=15.0)
        except asyncio.TimeoutError:
            job.stats.drain_ok = False
            log.warning(f"[SERVICE] Workers drain timeout on job {job.id} — cancelling workers")
            for t in worker_tasks:
                if not t.done():
                    t.cancel()
            await asyncio.gather(*worker_tasks, return_exceptions=True)

        # 4. Clean up FloodWait timer
        job.fw_coord.cancel_timer()

        # 5. Await any in-flight delivery ledger writes before finalization
        if job.pending_ledger_tasks:
            await asyncio.gather(*list(job.pending_ledger_tasks), return_exceptions=True)

        # 6. Determine Truthful Final Campaign Status (PRODUCER_FAILED & SHUTDOWN Isolation)
        if job.producer_failed.is_set():
            final_status = CampaignStatus.FAILED
            status_str = "failed"
            error_note = f"\n<blockquote>⚠ Pʀᴏᴅᴜᴄᴇʀ ғᴀɪʟᴇᴅ: {job.producer_errors[-1] if job.producer_errors else 'Database query interrupted'}</blockquote>"
        elif getattr(job, "shutdown_event", None) and job.shutdown_event.is_set():
            final_status = CampaignStatus.INTERRUPTED
            status_str = "interrupted"
            error_note = "\n<blockquote>⚠ Bʀᴏᴀᴅᴄᴀsᴛ ɪɴᴛᴇʀʀᴜᴘᴛᴇᴅ ʙʏ sʏsᴛᴇᴍ sʜᴜᴛᴅᴏᴡɴ.</blockquote>"
        elif job.is_cancelled():
            final_status = CampaignStatus.CANCELLING
            status_str = "cancelled"
            error_note = ""
        else:
            final_status = CampaignStatus.COMPLETED
            status_str = "completed"
            error_note = ""

        # 7. Save final contiguous safe checkpoint with optimistic revision
        saved = await _save_job_checkpoint(
            job,
            status=status_str,
            error_detail=job.producer_errors[-1] if job.producer_errors else None,
        )
        if not saved:
            log.warning(f"[CLEANUP] Final checkpoint save rejected for job {job.id}")

        if final_status == CampaignStatus.COMPLETED:
            await _checkpoint_finalize(job.id, status="completed")

        # 8. Final UI update
        percent = job.get_progress_pct()
        bar = "●" * int(percent / 5) + "○" * (20 - int(percent / 5))

        if final_status == CampaignStatus.FAILED:
            img = IMG_CANCELLED
            title = "Bʀᴏᴀᴅᴄᴀsᴛ Fᴀɪʟᴇᴅ"
        elif final_status == CampaignStatus.INTERRUPTED:
            img = IMG_CANCELLED
            title = "Bʀᴏᴀᴅᴄᴀsᴛ Iɴᴛᴇʀʀᴜᴘᴛᴇᴅ"
        elif final_status == CampaignStatus.CANCELLING:
            img = IMG_CANCELLED
            title = "Bʀᴏᴀᴅᴄᴀsᴛ Cᴀɴᴄᴇʟʟᴇᴅ"
        else:
            img = IMG_COMPLETED
            title = "Bʀᴏᴀᴅᴄᴀsᴛ Cᴏᴍᴘʟᴇᴛᴇᴅ"

        elapsed = time.perf_counter() - job.start_ts
        avg_rate = job.stats.session_completed / elapsed if elapsed > 0 else 0
        drain_warn = "\n<blockquote>⚠ Qᴜᴇᴜᴇ ᴅʀᴀɪɴ ᴛɪᴍᴇᴅ ᴏᴜᴛ — ᴘᴀʀᴛɪᴀʟ ᴅᴇʟɪᴠᴇʀʏ.</blockquote>" if not job.stats.drain_ok else ""

        try:
            await job.ui_msg.edit_media(
                InputMediaPhoto(img, caption=(
                    f"<b><blockquote>{title}</blockquote></b>\n"
                    f"<blockquote>[{bar}] {percent}%</blockquote>\n"
                    f"<blockquote>Sᴜᴄᴄᴇss: {job.stats.total_completed:,} | Fᴀɪʟᴇᴅ: {job.stats.session_failed:,}</blockquote>\n"
                    f"<blockquote>Dᴇᴀᴄᴛ: {job.stats.session_deactivated:,} | Bʟᴏᴄᴋᴇᴅ: {job.stats.session_blocked:,}</blockquote>\n"
                    f"<blockquote>Dᴜʀᴀᴛɪᴏɴ: {int(elapsed // 60)}ᴍ {int(elapsed % 60)}s"
                    f" | Aᴠɢ: {int(avg_rate * 60):,}/ᴍɪɴ | Pᴇᴀᴋ W: {len(worker_tasks)}</blockquote>"
                    + drain_warn
                    + error_note
                )),
                reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("Cʟᴏsᴇ", callback_data="close_bcast")]]),
            )
        except Exception:
            pass

        async with self._lock:
            self._jobs.pop(job.id, None)
            if self._active_b_id == job.id:
                self._active_b_id = None

        log.info(f"[SERVICE] Job {job.id} finalized ({final_status.value}). Completed: {job.stats.total_completed}/{job.stats.total_targets}")


# Global Service Instance
broadcast_svc = BroadcastService()


# ═══════════════════════════════════════════════════════════════════════════════
#  | 10. COMMAND HANDLERS & CALLBACK DISPATCH |
# ═══════════════════════════════════════════════════════════════════════════════

@Client.on_message(filters.command("broadcast") & _sudo_filter())
async def broadcast_command(bot_app: Client, m: Message) -> None:
    global _global_kill_until
    DARKXSIDE78.client = bot_app

    # 1. Global kill check
    if time.time() < _global_kill_until:
        rem_h = int((_global_kill_until - time.time()) / 3600)
        rem_m = int((_global_kill_until - time.time()) % 3600 / 60)
        return await m.reply(
            f"<b><blockquote>Gʟᴏʙᴀʟ Kɪʟʟ Aᴄᴛɪᴠᴇ</blockquote></b>\n"
            f"<blockquote>Rᴇsᴜᴍᴇ ɪɴ ~{rem_h}ʜ {rem_m}ᴍ</blockquote>",
            parse_mode=ParseMode.HTML,
        )

    raw_parts = m.text.split()[1:]

    # ── /broadcast pause ────────────────────────────────────────────────────
    if raw_parts and raw_parts[0].lower() == "pause":
        active_job = await broadcast_svc.get_active_job()
        if not active_job:
            return await m.reply("<b><blockquote>Nᴏ ᴀᴄᴛɪᴠᴇ ʙʀᴏᴀᴅᴄᴀsᴛ ᴛᴏ ᴘᴀᴜsᴇ.</blockquote></b>", parse_mode=ParseMode.HTML)
        paused = await broadcast_svc.pause(active_job.id)
        if paused:
            return await m.reply(f"<b><blockquote>Bʀᴏᴀᴅᴄᴀsᴛ {active_job.id} Dᴜʀᴀʙʟʏ Pᴀᴜsᴇᴅ.</blockquote></b>", parse_mode=ParseMode.HTML)
        return await m.reply(f"<b><blockquote>Fᴀɪʟᴇᴅ ᴛᴏ ᴘᴀᴜsᴇ ʙʀᴏᴀᴅᴄᴀsᴛ {active_job.id} (ᴀʟʀᴇᴀᴅʏ ᴘᴀᴜsᴇᴅ ᴏʀ DB ᴇʀʀᴏʀ).</blockquote></b>", parse_mode=ParseMode.HTML)

    # ── /broadcast cancel ───────────────────────────────────────────────────
    if raw_parts and raw_parts[0].lower() == "cancel":
        active_job = await broadcast_svc.get_active_job()
        if not active_job:
            return await m.reply("<b><blockquote>Nᴏ ᴀᴄᴛɪᴠᴇ ʙʀᴏᴀᴅᴄᴀsᴛ ᴛᴏ ᴄᴀɴᴄᴇʟ.</blockquote></b>", parse_mode=ParseMode.HTML)
        await broadcast_svc.cancel(active_job.id)
        return await m.reply(f"<b><blockquote>Bʀᴏᴀᴅᴄᴀsᴛ {active_job.id} Cᴀɴᴄᴇʟʟɪɴɢ...</blockquote></b>", parse_mode=ParseMode.HTML)

    # ── /broadcast status ───────────────────────────────────────────────────
    if raw_parts and raw_parts[0].lower() == "status":
        active_job = await broadcast_svc.get_active_job()
        if not active_job:
            ckpt = await _checkpoint_load()
            if ckpt:
                return await m.reply(
                    f"<b><blockquote>Lᴀsᴛ Cʜᴇᴄᴋᴘᴏɪɴᴛ</blockquote></b>\n"
                    f"<blockquote>ID: <code>{ckpt.get('_id')}</code>\n"
                    f"Sᴛᴀᴛᴜs: {ckpt.get('status')}\n"
                    f"Pʀᴏɢʀᴇss: {ckpt.get('completed', 0):,} / {ckpt.get('total', 0):,}\n"
                    f"Wᴀᴛᴇʀᴍᴀʀᴋ: {ckpt.get('watermark')}</blockquote>",
                    parse_mode=ParseMode.HTML,
                )
            return await m.reply("<b><blockquote>Nᴏ ᴀᴄᴛɪᴠᴇ ᴏʀ sᴀᴠᴇᴅ ʙʀᴏᴀᴅᴄᴀsᴛ.</blockquote></b>", parse_mode=ParseMode.HTML)

        return await m.reply(
            f"<b><blockquote>Aᴄᴛɪᴠᴇ Bʀᴏᴀᴅᴄᴀsᴛ {active_job.id}</blockquote></b>\n"
            f"<blockquote>Sᴛᴀᴛᴜs: {active_job.status.value}\n"
            f"Pʜᴀsᴇ: {active_job.stats.phase}\n"
            f"Pʀᴏɢʀᴇss: {active_job.stats.total_completed:,} / {active_job.stats.total_targets:,} ({active_job.get_progress_pct()}%)\n"
            f"Wᴏʀᴋᴇʀs: {active_job.stats.target_workers} | CB: {active_job.circuit_bkr.state_str()}</blockquote>",
            parse_mode=ParseMode.HTML,
        )

    # ── /broadcast resume [job_id] ──────────────────────────────────────────
    if raw_parts and raw_parts[0].lower() == "resume":
        # Check if currently active in-memory job is paused
        active_job = await broadcast_svc.get_active_job()
        if active_job and active_job.is_paused():
            resumed = await broadcast_svc.resume(active_job.id)
            if resumed:
                return await m.reply(f"<b><blockquote>Bʀᴏᴀᴅᴄᴀsᴛ {active_job.id} Dᴜʀᴀʙʟʏ Rᴇsᴜᴍᴇᴅ.</blockquote></b>", parse_mode=ParseMode.HTML)
            return await m.reply(f"<b><blockquote>Fᴀɪʟᴇᴅ ᴛᴏ ʀᴇsᴜᴍᴇ ʙʀᴏᴀᴅᴄᴀsᴛ {active_job.id} (DB ᴇʀʀᴏʀ/ᴄᴏɴғʟɪᴄᴛ).</blockquote></b>", parse_mode=ParseMode.HTML)

        if not m.reply_to_message:
            return await m.reply(
                "<b><blockquote>Rᴇᴘʟʏ ᴛᴏ ᴛʜᴇ ᴏʀɪɢɪɴᴀʟ ᴍᴇssᴀɢᴇ.</blockquote></b>",
                parse_mode=ParseMode.HTML,
            )

        target_b_id = int(raw_parts[1]) if len(raw_parts) > 1 and raw_parts[1].isdigit() else None
        ckpt = await _checkpoint_load(target_b_id)
        if not ckpt:
            return await m.reply(
                "<b><blockquote>Nᴏ Cʜᴇᴄᴋᴘᴏɪɴᴛ</blockquote></b>\n"
                "<blockquote>Nᴏ ɪɴᴛᴇʀʀᴜᴘᴛᴇᴅ ʙʀᴏᴀᴅᴄᴀsᴛ ғᴏᴜɴᴅ.</blockquote>",
                parse_mode=ParseMode.HTML,
            )

        ok, reason = _checkpoint_validate(ckpt)
        if not ok:
            return await m.reply(
                f"<b><blockquote>Iɴᴠᴀʟɪᴅ Cʜᴇᴄᴋᴘᴏɪɴᴛ</blockquote></b>\n"
                f"<blockquote>{reason}\nUsᴇ /broadcast ɴᴏʀᴍᴀʟʟʏ ᴛᴏ sᴛᴀʀᴛ ғʀᴇsʜ.</blockquote>",
                parse_mode=ParseMode.HTML,
            )

        # Source Message Integrity Binding Check
        expected_chat = ckpt.get("src_chat_id")
        expected_msg = ckpt.get("src_msg_id")
        replied_msg_id = m.reply_to_message.id if m.reply_to_message else 0

        if m.chat.id != expected_chat or replied_msg_id != expected_msg:
            return await m.reply(
                f"<b><blockquote>Cᴀᴍᴘᴀɪɢɴ Sᴏᴜʀᴄᴇ Mɪsᴍᴀᴛᴄʜ</blockquote></b>\n"
                f"<blockquote>Tʜɪs ᴄʜᴇᴄᴋᴘᴏɪɴᴛ ɪs ʙᴏᴜɴᴅ ᴛᴏ ᴍᴇssᴀɢᴇ ID <code>{expected_msg}</code> "
                f"ɪɴ ᴄʜᴀᴛ <code>{expected_chat}</code>.\n"
                f"Pʟᴇᴀsᴇ ʀᴇᴘʟʏ ᴛᴏ ᴛʜᴇ ᴏʀɪɢɪɴᴀʟ ʙʀᴏᴀᴅᴄᴀsᴛ ᴍᴇssᴀɢᴇ ᴛᴏ ʀᴇsᴜᴍᴇ.</blockquote>",
                parse_mode=ParseMode.HTML,
            )

        args = ckpt.get("args") or {}
        watermark = int(ckpt["watermark"])
        already_completed = int(ckpt.get("completed", ckpt.get("success", 0)))
        total_targets = int(ckpt["total"])
        remaining = max(0, total_targets - already_completed)
        
        # Maintain logical campaign ID continuity and monotonic CAS revision across resumes
        logical_b_id = int(ckpt["_id"])
        initial_revision = int(ckpt.get("revision", 1))

        age_m = int((time.time() - float(ckpt["saved_at"])) / 60)
        await m.reply(
            f"<b><blockquote>Rᴇsᴜᴍɪɴɢ Bʀᴏᴀᴅᴄᴀsᴛ</blockquote></b>\n"
            f"<blockquote>"
            f"Sᴀᴠᴇᴅ: {age_m}ᴍ ᴀɢᴏ\n"
            f"Aʟʀᴇᴀᴅʏ sᴇɴᴛ: {already_completed:,} / {total_targets:,}\n"
            f"Rᴇᴍᴀɪɴɪɴɢ: ~{remaining:,}\n"
            f"Wᴀᴛᴇʀᴍᴀʀᴋ: ᴜɪᴅ > {watermark} (sᴀғᴇ ᴄᴏɴᴛɪɢᴜᴏᴜs ᴄᴜʀsᴏʀ)"
            f"</blockquote>",
            parse_mode=ParseMode.HTML,
        )

        await broadcast_svc.start(
            bot=bot_app,
            trigger_msg=m,
            args=args,
            total_targets=total_targets,
            prod_limit=remaining if remaining < total_targets else None,
            resume_from=watermark,
            already_completed=already_completed,
            b_id=logical_b_id,
            clamp_note="",
            initial_revision=initial_revision,
        )
        return

    # ── Normal broadcast ────────────────────────────────────────────────────
    if not m.reply_to_message:
        return await m.reply(
            "<pre>❐ 𝗕𝗥𝗢𝗔𝗗𝗖𝗔𝗦𝗧 𝗣𝗟𝗔𝗧𝗙𝗢𝗥𝗠 𝗩𝟭𝟬.𝟮</pre>\n"
            "<blockquote>"
            "◍ ʀᴇᴘʟʏ ᴛᴏ ᴀ ᴍᴇssᴀɢᴇ ᴛᴏ ʙʀᴏᴀᴅᴄᴀsᴛ"
            "</blockquote>\n"
            "<pre>❐ 𝗨𝗦𝗔𝗚𝗘</pre>\n"
            "<blockquote>"
            "◍ sᴛʏʟᴇ   : <code>ultra</code> · <code>dash</code>\n"
            "◍ ᴍᴏᴅᴇs   : <code>dry</code> · <code>silent</code> · <code>pin</code> · <code>pin_loud</code>\n"
            "◍ ᴅᴇʟᴇᴛᴇ  : <code>autodel 1h</code> · <code>30m</code> · <code>60s</code>\n"
            "◍ ʟɪᴍɪᴛ   : <code>500</code> · <code>10%</code>\n"
            "◍ ᴄᴏɴᴛʀᴏʟ : <code>pause</code> · <code>resume</code> · <code>cancel</code> · <code>status</code>"
            "</blockquote>",
            parse_mode=ParseMode.HTML,
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("Cʟᴏsᴇ", callback_data="close_bcast")]]),
        )

    if not raw_parts or raw_parts[0].lower() not in ("ultra", "dash", "dry", "resume"):
        return await m.reply(
            "<pre>❐ 𝗕𝗥𝗢𝗔𝗗𝗖𝗔𝗦𝗧 𝗣𝗟𝗔𝗧𝗙𝗢𝗥𝗠 𝗩𝟭𝟬.𝟮</pre>\n"
            "<blockquote>"
            "◍ sᴘᴇᴄɪғʏ <b>ultra</b> ᴏʀ <b>dash</b> ᴀs ᴛʜᴇ ꜰɪʀsᴛ ᴀʀɢᴜᴍᴇɴᴛ"
            "</blockquote>\n"
            "<pre>❐ 𝗘𝗫𝗔𝗠𝗣𝗟𝗘𝗦</pre>\n"
            "<blockquote>"
            "◍ <code>/broadcast ultra</code>\n"
            "◍ <code>/broadcast dash</code>\n"
            "◍ <code>/broadcast ultra silent pin 500</code>\n"
            "◍ <code>/broadcast dash autodel 1h</code>\n"
            "◍ <code>/broadcast dry</code>\n"
            "◍ <code>/broadcast pause</code> | <code>resume</code>"
            "</blockquote>",
            parse_mode=ParseMode.HTML,
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("Cʟᴏsᴇ", callback_data="close_bcast")]]),
        )

    parse_res = parse_broadcast_args(raw_parts)
    if not parse_res.ok:
        return await m.reply(
            f"<b>[ ✗ ] Iɴᴠᴀʟɪᴅ Aʀɢᴜᴍᴇɴᴛs</b>\n"
            f"<blockquote>{parse_res.error}</blockquote>",
            parse_mode=ParseMode.HTML,
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("Cʟᴏsᴇ", callback_data="close_bcast")]]),
        )

    args = parse_res.args
    b_id = m.id

    try:
        db_total = await users.count_documents(_BASE_FILTER)
    except Exception as e:
        log.error(f"[BROADCAST] count_documents failed: {e}")
        return await m.reply(
            f"<b><blockquote>Cᴏᴜɴᴛ Fᴀɪʟᴇᴅ</blockquote></b>\n"
            f"<blockquote><code>{e}</code></blockquote>",
            parse_mode=ParseMode.HTML,
        )

    if db_total == 0:
        any_total = await users.estimated_document_count()
        return await m.reply(
            "<b><blockquote>Nᴏ Usᴇʀs</blockquote></b>\n"
            f"<blockquote>{'Dᴀᴛᴀʙᴀsᴇ ɪs ᴇᴍᴘᴛʏ.' if any_total == 0 else f'{any_total:,} ᴅᴏᴄs ᴇxɪsᴛ ʙᴜᴛ 0 ᴘᴀss ᴛʜᴇ ғɪʟᴛᴇʀ.'}"
            "</blockquote>",
            parse_mode=ParseMode.HTML,
        )

    limit = resolve_limit(args, db_total)
    limit_clamped = limit is not None and limit > db_total
    effective = db_total if (limit is None or limit_clamped) else limit
    prod_limit = None if limit is None else effective
    clamp_note = (
        f"\nNᴏᴛᴇ: Lɪᴍɪᴛ {limit:,} > ᴅʙ ({db_total:,}). Sᴇɴᴅɪɴɢ ᴛᴏ ᴀʟʟ."
    ) if limit_clamped else ""

    # Dry run preview with accurate rate & batch modeling
    if args.get("dry"):
        mid_jitter = (JITTER_RANGE[0] + JITTER_RANGE[1]) / 2
        throughput_per_s = WORKER_COUNT_INIT / (SEND_DELAY + mid_jitter)
        est_s = int(effective / throughput_per_s)
        est_batches = (effective + BATCH_SIZE - 1) // BATCH_SIZE
        total_est = est_s + max(0, est_batches - 1) * REST_SECONDS
        h, rem = divmod(total_est, 3600)
        m_, s = divmod(rem, 60)

        await m.reply_photo(
            IMG_DRYRUN,
            caption=(
                "<b><blockquote>Dʀʏ Rᴜɴ Rᴇsᴜʟᴛ</blockquote></b>\n"
                f"<blockquote>"
                f"Mᴏᴅᴇ: {_mode_str(args)}\n"
                f"Dʙ: {db_total:,} | Sᴇɴᴅɪɴɢ ᴛᴏ: {effective:,}{clamp_note}\n"
                f"Bᴀᴛᴄʜᴇs: {est_batches:,} × {BATCH_SIZE:,}\n"
                f"Wᴏʀᴋᴇʀs: {WORKER_COUNT_INIT}→{WORKER_COUNT_MAX} | Rᴘs ᴄᴀᴘ: {GLOBAL_RPS_LIMIT:.0f}\n"
                f"Bᴀsᴇ ʀᴀᴛᴇ: ~{int(throughput_per_s * 60):,}/ᴍɪɴ\n"
                f"Esᴛ. ᴅᴜʀᴀᴛɪᴏɴ: ~{h}ʜ {m_}ᴍ {s}s\n"
                f"Fɪɴɪsʜᴇs ᴀᴛ: {_wall_clock_eta(effective, throughput_per_s)}"
                f"</blockquote>"
            ),
            parse_mode=ParseMode.HTML,
            reply_markup=InlineKeyboardMarkup([[
                InlineKeyboardButton("Cʟᴏsᴇ", callback_data="close_bcast"),
            ]]),
        )
        return

    await broadcast_svc.start(
        bot=bot_app,
        trigger_msg=m,
        args=args,
        total_targets=effective,
        prod_limit=prod_limit,
        resume_from=0,
        already_completed=0,
        b_id=b_id,
        clamp_note=clamp_note,
    )


# ═══════════════════════════════════════════════════════════════════════════════
#  | 11. CALLBACK CONTROLS & AUTHORIZATION |
# ═══════════════════════════════════════════════════════════════════════════════

@Client.on_callback_query(filters.regex(r"^pause_bcast:(\d+)$"))
async def pause_bcast_cb(_, cb: CallbackQuery) -> None:
    b_id = int(cb.data.split(":")[1])
    job = broadcast_svc.get_job(b_id)
    if not job:
        await cb.answer("Nᴏᴛ ғᴏᴜɴᴅ ᴏʀ ᴀʟʀᴇᴀᴅʏ ᴅᴏɴᴇ.", show_alert=True)
        return

    user_id = cb.from_user.id if cb.from_user else 0
    is_auth = (
        user_id == Config.OWNER_ID
        or user_id == job.owner_id
        or await DARKXSIDE78.is_admin(user_id)
    )
    if not is_auth:
        await cb.answer("⛔ Yᴏᴜ ᴀʀᴇ ɴᴏᴛ ᴀᴜᴛʜᴏʀɪᴢᴇᴅ.", show_alert=True)
        return

    ok = await broadcast_svc.pause(b_id)
    if ok:
        await cb.answer("Pᴀᴜsᴇᴅ (Dᴜʀᴀʙʟᴇ).", show_alert=False)
    else:
        await cb.answer("⚠ Fᴀɪʟᴇᴅ ᴛᴏ ᴘᴀᴜsᴇ (Dᴀᴛᴀʙᴀsᴇ ᴇʀʀᴏʀ/ᴄᴏɴғʟɪᴄᴛ).", show_alert=True)


@Client.on_callback_query(filters.regex(r"^resume_bcast:(\d+)$"))
async def resume_bcast_cb(_, cb: CallbackQuery) -> None:
    b_id = int(cb.data.split(":")[1])
    job = broadcast_svc.get_job(b_id)
    if not job:
        await cb.answer("Nᴏᴛ ғᴏᴜɴᴅ ᴏʀ ᴀʟʀᴇᴀᴅʏ ᴅᴏɴᴇ.", show_alert=True)
        return

    user_id = cb.from_user.id if cb.from_user else 0
    is_auth = (
        user_id == Config.OWNER_ID
        or user_id == job.owner_id
        or await DARKXSIDE78.is_admin(user_id)
    )
    if not is_auth:
        await cb.answer("⛔ Yᴏᴜ ᴀʀᴇ ɴᴏᴛ ᴀᴜᴛʜᴏʀɪᴢᴇᴅ.", show_alert=True)
        return

    ok = await broadcast_svc.resume(b_id)
    if ok:
        await cb.answer("Rᴇsᴜᴍɪɴɢ...", show_alert=False)
    else:
        await cb.answer("⚠ Fᴀɪʟᴇᴅ ᴛᴏ ʀᴇsᴜᴍᴇ (Dᴀᴛᴀʙᴀsᴇ ᴇʀʀᴏʀ/ᴄᴏɴғʟɪᴄᴛ).", show_alert=True)


@Client.on_callback_query(filters.regex(r"^cancel_bcast:(\d+)$"))
async def cancel_bcast(_, cb: CallbackQuery) -> None:
    b_id = int(cb.data.split(":")[1])
    job = broadcast_svc.get_job(b_id)
    if not job:
        await cb.answer("Nᴏᴛ ғᴏᴜɴᴅ ᴏʀ ᴀʟʀᴇᴀᴅʏ ᴅᴏɴᴇ.", show_alert=True)
        return

    user_id = cb.from_user.id if cb.from_user else 0
    is_authorized = (
        user_id == Config.OWNER_ID
        or user_id == job.owner_id
        or await DARKXSIDE78.is_admin(user_id)
    )
    if not is_authorized:
        await cb.answer("⛔ Yᴏᴜ ᴀʀᴇ ɴᴏᴛ ᴀᴜᴛʜᴏʀɪᴢᴇᴅ ᴛᴏ ᴄᴀɴᴄᴇʟ ᴛʜɪs ʙʀᴏᴀᴅᴄᴀsᴛ.", show_alert=True)
        return

    await broadcast_svc.cancel(b_id)
    await cb.answer("Cᴀɴᴄᴇʟʟɪɴɢ...", show_alert=False)
    try:
        await cb.message.edit_caption(
            "<b><blockquote>Cᴀɴᴄᴇʟʟᴀᴛɪᴏɴ Rᴇǫᴜᴇsᴛᴇᴅ...</blockquote></b>",
            parse_mode=ParseMode.HTML,
        )
    except Exception:
        pass


@Client.on_callback_query(filters.regex(r"^close_bcast$"))
async def close_bcast(_, cb: CallbackQuery) -> None:
    user_id = cb.from_user.id if cb.from_user else 0
    trigger_owner_id = (
        cb.message.reply_to_message.from_user.id
        if cb.message and cb.message.reply_to_message and cb.message.reply_to_message.from_user
        else 0
    )
    is_authorized = (
        user_id == Config.OWNER_ID
        or user_id == trigger_owner_id
        or await DARKXSIDE78.is_admin(user_id)
    )
    if not is_authorized:
        await cb.answer("⛔ Yᴏᴜ ᴀʀᴇ ɴᴏᴛ ᴀᴜᴛʜᴏʀɪᴢᴇᴅ.", show_alert=True)
        return

    await cb.answer()
    try:
        await cb.message.delete()
    except Exception:
        pass


# ═══════════════════════════════════════════════════════════════════════════════
#  | 12. LIFECYCLE HOOKS |
# ═══════════════════════════════════════════════════════════════════════════════

async def on_unload() -> None:
    """Gracefully terminates active broadcast jobs on bot shutdown."""
    await broadcast_svc.shutdown_all()


shutdown = on_unload

__all__ = [
    "broadcast_svc",
    "broadcast_command",
    "cancel_bcast",
    "pause_bcast_cb",
    "resume_bcast_cb",
    "close_bcast",
    "on_unload",
    "shutdown",
    "CampaignStatus",
    "DeliveryOutcome",
    "RetryPolicy",
]

log.info(
    f"[✓] Broadcast Platform Engine V10.2 loaded — "
    f"ProgressTracker (Contiguous Safe Watermark), GlobalRateLimiter({GLOBAL_RPS_LIMIT}rps), "
    f"RollingCircuitBreaker (Zero-Drop Event-Driven), FloodWaitCoordinator, WorkerPool 2.0, "
    f"Producer Failure Isolation, True CAS Checkpoints, Source Integrity Binding, "
    f"Durable Pause State, Leak-Proof Reservation Guard, Delivery Audit Ledger"
)
