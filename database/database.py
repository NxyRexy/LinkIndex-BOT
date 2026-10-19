"""
DATABASE LAYER MODERNIZATION
============================
High-concurrency, resilient, and observable MongoDB layer for LinkShare.

Section Order:
A. Module docstring, goals, and public API architecture.
B. Imports, type aliases, constants, and config validation.
C. Mongo client lifecycle and centralized collection registry.
D. Shared helpers: UTC clock, ID validation, structured logging.
E. Index definitions and idempotent ensure_indexes().
F. Schema-version metadata and audit helpers.
G. User profile and moderation repository.
H. Admin repository.
I. Channel and invite-link repository.
J. Force-subscription repository (Rexy).
K. Managed-post and auto-reply repository.
L. Post settings and connected-group repository (CGC).
M. Broadcast checkpoint & ledger repository.
N. Durable auto-delete queue and resilient worker lifecycle.
O. Diagnostics, shutdown, and backward-compatibility facades (SHADOWEDTOMB).
"""

from __future__ import annotations

# ==============================================================================
# B. IMPORTS, TYPE ALIASES, CONSTANTS & CONFIG VALIDATION
# ==============================================================================

import asyncio
import base64
import logging
import re
import time
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Set, Tuple, Union

import secrets
import motor.motor_asyncio
from pymongo import ReturnDocument
from pymongo.errors import DuplicateKeyError, PyMongoError

try:
    from pyrogram.errors import (
        FloodWait,
        MessageIdInvalid,
        MessageDeleteForbidden,
        MessageAuthorRequired,
        ChatWriteForbidden,
        UserIsBlocked,
        PeerIdInvalid,
        ChannelPrivate,
        ChatAdminRequired,
    )
    _TERMINAL_DELETE_ERRORS: tuple = (
        MessageIdInvalid,
        MessageDeleteForbidden,
        MessageAuthorRequired,
        ChatWriteForbidden,
        UserIsBlocked,
        PeerIdInvalid,
        ChannelPrivate,
        ChatAdminRequired,
    )
except ImportError:
    FloodWait = Exception  # type: ignore
    _TERMINAL_DELETE_ERRORS = ()

from config import DB_NAME, DB_URI

logger = logging.getLogger("database")

# Validation & sanity bounds
_MIN_TELEGRAM_ID = -100999999999999
_MAX_TELEGRAM_ID = 99999999999999
_DELETE_LEASE_DURATION = 60.0  # seconds before stuck processing lease is recovered
_MAX_DELETE_ATTEMPTS = 5       # maximum delivery attempts before dead-lettering
_ALLOWED_REPLY_MODES = frozenset({"pm", "cgc", "pm_cgc", "off"})
_ALLOWED_POST_UPDATE_KEYS = frozenset({
    "name",
    "name_lower",
    "auto_reply",
    "pic",
    "bot_file_ids",
    "text",
    "buttons",
    "alerts",
    "indexed",
    "index_title",
    "index_title_lower",
    "category",
    "category_lower",
    "updated_at",
})

# In-memory cache parameters (bounded, single-flight protected)
_CACHE_TTL = 60.0  # seconds

# ==============================================================================
# C. MONGO CLIENT LIFECYCLE & CENTRALIZED COLLECTION REGISTRY
# ==============================================================================

# Explicit collection name constants
COL_USERS = "users"
COL_ADMINS = "admins"
COL_CHANNELS = "channels"
COL_FSUB_CHANNELS = "fsub_channels"
COL_FSUB_META = "fsub_meta"
COL_FSUB_JOIN_REQUESTS = "fsub_join_requests"
COL_MANAGED_POSTS = "managed_posts"
COL_POST_SETTINGS = "post_settings"
COL_CGC_GROUPS = "cgc_groups"
COL_BROADCAST_CHECKPOINTS = "broadcast_checkpoints"
COL_BROADCAST_LEDGER = "broadcast_ledger"
COL_AUTO_DELETE = "auto_delete"
COL_SCHEMA_METADATA = "schema_metadata"
COL_CATEGORIES = "categories"
COL_POST_MEDIA = "post_media"

# Primary Client & Database Handles
dbclient = motor.motor_asyncio.AsyncIOMotorClient(
    DB_URI,
    maxPoolSize=100,
    minPoolSize=10,
    serverSelectionTimeoutMS=5000,
    connectTimeoutMS=5000,
    retryWrites=True,
    appname="LinkShareBot",
)
database = dbclient[DB_NAME]

# Centralized Collection Singletons
user_data = database[COL_USERS]
admins_collection = database[COL_ADMINS]
channels_collection = database[COL_CHANNELS]
fsub_channels_collection = database[COL_FSUB_CHANNELS]
fsub_meta = database[COL_FSUB_META]
fsub_join_requests = database[COL_FSUB_JOIN_REQUESTS]
managed_posts_collection = database[COL_MANAGED_POSTS]
post_settings_collection = database[COL_POST_SETTINGS]
cgc_groups_collection = database[COL_CGC_GROUPS]
broadcast_checkpoints = database[COL_BROADCAST_CHECKPOINTS]
broadcast_ledger = database[COL_BROADCAST_LEDGER]
auto_delete = database[COL_AUTO_DELETE]
schema_metadata = database[COL_SCHEMA_METADATA]
categories_collection = database[COL_CATEGORIES]
post_media_collection = database[COL_POST_MEDIA]

# ==============================================================================
# D. SHARED HELPERS: UTC CLOCK, ID VALIDATION, STRUCTURED LOGGING
# ==============================================================================

def utcnow() -> datetime:
    """Returns a timezone-aware UTC datetime."""
    return datetime.now(timezone.utc)


def validate_user_id(val: Any) -> Optional[int]:
    """Strictly validates a Telegram User ID. Rejects booleans and non-integers."""
    if isinstance(val, bool):
        return None
    try:
        uid = int(val)
        return uid if uid > 0 else None
    except (ValueError, TypeError):
        return None


def validate_chat_id(val: Any) -> Optional[int]:
    """Strictly validates a Telegram Chat/Channel/Group ID."""
    if isinstance(val, bool):
        return None
    try:
        cid = int(val)
        return cid if (_MIN_TELEGRAM_ID <= cid <= _MAX_TELEGRAM_ID and cid != 0) else None
    except (ValueError, TypeError):
        return None


def normalize_username(val: Optional[str]) -> str:
    """Strips leading @, whitespace, and lowercases for normalized O(1) equality queries."""
    if not val:
        return ""
    return val.strip().lstrip("@").lower()


# ==============================================================================
# E. INDEX DEFINITIONS & IDEMPOTENT ENSURE_INDEXES
# ==============================================================================

async def init_mongo_indexes() -> None:
    """
    Builds compound and single-field background indexes in MongoDB.
    Each index is created independently so a failure on one does not block others.
    """
    logger.info("[db.indexes] Initializing compound indexes across collections...")
    index_specs = [
        # 1. Managed Posts
        (managed_posts_collection, [("name_lower", 1), ("auto_reply", 1)], {"background": True}),
        (managed_posts_collection, [("indexed", 1), ("created_at", -1)], {"background": True}),
        # 2. CGC Groups
        (cgc_groups_collection, [("group_id", 1)], {"background": True}),
        # 3. Channels
        (channels_collection, [("channel_id", 1)], {"background": True}),
        (channels_collection, [("status", 1)], {"background": True}),
        # 4. Users & Bans
        (user_data, [("ban_status.is_banned", 1)], {"background": True}),
        (user_data, [("username_lower", 1)], {"background": True}),
        (user_data, [("username", 1)], {"background": True}),
        # 5. Force Subscription
        (fsub_join_requests, [("channel_id", 1), ("user_id", 1)], {"unique": True, "background": True}),
        (fsub_channels_collection, [("channel_id", 1)], {"unique": True, "background": True}),
        # 6. Durable Auto-Delete
        (auto_delete, [("status", 1), ("delete_at", 1)], {"background": True}),
        (auto_delete, [("delete_at", 1)], {"background": True}),
        (auto_delete, [("status", 1), ("claimed_at", 1)], {"background": True}),
        # 7. Categories
        (categories_collection, [("name", 1)], {"background": True}),
    ]

    success_count = 0
    for col, keys, kwargs in index_specs:
        try:
            await col.create_index(keys, **kwargs)
            success_count += 1
        except Exception as e:
            logger.warning(f"[db.indexes] Failed to create index on {col.name} {keys}: {e}")

    logger.info(f"[db.indexes] Index verification finished ({success_count}/{len(index_specs)} ready).")


# ==============================================================================
# F. SCHEMA-VERSION METADATA & INTEGRITY AUDIT HELPERS
# ==============================================================================

CURRENT_SCHEMA_VERSION = 2

async def get_schema_version() -> int:
    """Returns the persisted schema version."""
    try:
        doc = await schema_metadata.find_one({"_id": "schema_version"})
        return doc.get("version", 1) if doc else 1
    except Exception:
        return 1


async def set_schema_version(version: int) -> None:
    """Updates the persisted schema version."""
    await schema_metadata.update_one(
        {"_id": "schema_version"},
        {"$set": {"version": version, "updated_at": utcnow()}},
        upsert=True,
    )


# ==============================================================================
# G. USER PROFILE & MODERATION REPOSITORY
# ==============================================================================

async def add_user(user_id: int, first_name: str = "", username: str = "") -> bool:
    """Records or updates user profile with normalized username for O(1) indexed lookups."""
    uid = validate_user_id(user_id)
    if not uid:
        return False

    try:
        update_set: Dict[str, Any] = {"updated_at": utcnow()}
        if first_name:
            update_set["first_name"] = first_name
        if username:
            clean_uname = username.lstrip("@").strip()
            update_set["username"] = clean_uname
            update_set["username_lower"] = clean_uname.lower()

        await user_data.update_one(
            {"_id": uid},
            {
                "$set": update_set,
                "$setOnInsert": {"_id": uid, "created_at": utcnow()},
            },
            upsert=True,
        )
        return True
    except Exception as e:
        logger.error(f"[db.user] Error adding/updating user {uid}: {e}")
        return False


async def del_user(user_id: int) -> bool:
    """Deletes a user record."""
    uid = validate_user_id(user_id)
    if not uid:
        return False
    try:
        res = await user_data.delete_one({"_id": uid})
        return res.deleted_count > 0
    except Exception as e:
        logger.error(f"[db.user] Error deleting user {uid}: {e}")
        return False


async def is_user_banned(user_id: int) -> Tuple[bool, Optional[str]]:
    """Checks if a user is actively banned. Returns (is_banned, ban_reason)."""
    uid = validate_user_id(user_id)
    if not uid:
        return False, None
    try:
        user = await user_data.find_one({"_id": uid}, {"ban_status": 1})
        if not user:
            return False, None
        bs = user.get("ban_status", {})
        return bool(bs.get("is_banned", False)), bs.get("ban_reason")
    except Exception as e:
        logger.error(f"[db.ban] Error checking ban status for {uid}: {e}")
        return False, None


async def ban_user(user_id: int, reason: str = "Violation of terms") -> bool:
    """Bans a user with timestamp and reason."""
    uid = validate_user_id(user_id)
    if not uid:
        return False
    try:
        now_dt = utcnow()
        await user_data.update_one(
            {"_id": uid},
            {
                "$set": {
                    "ban_status": {
                        "is_banned": True,
                        "ban_reason": reason,
                        "banned_at": now_dt,
                        "banned_on": now_dt.strftime("%Y-%m-%d %H:%M:%S"),
                    },
                    "updated_at": now_dt,
                },
                "$setOnInsert": {"created_at": now_dt},
            },
            upsert=True,
        )
        return True
    except Exception as e:
        logger.error(f"[db.ban] Error banning user {uid}: {e}")
        return False


async def unban_user(user_id: int) -> bool:
    """Lifts sanctions from a user."""
    uid = validate_user_id(user_id)
    if not uid:
        return False
    try:
        await user_data.update_one(
            {"_id": uid},
            {
                "$set": {
                    "ban_status": {
                        "is_banned": False,
                        "ban_reason": None,
                        "banned_on": None,
                    },
                    "updated_at": utcnow(),
                }
            },
        )
        return True
    except Exception as e:
        logger.error(f"[db.ban] Error unbanning user {uid}: {e}")
        return False


async def unban_all_users() -> int:
    """Atomically lifts sanctions for all banned users."""
    try:
        res = await user_data.update_many(
            {"ban_status.is_banned": True},
            {
                "$set": {
                    "ban_status": {
                        "is_banned": False,
                        "ban_reason": None,
                        "banned_on": None,
                    },
                    "updated_at": utcnow(),
                }
            },
        )
        return res.modified_count
    except Exception as e:
        logger.error(f"[db.ban] Error unbanning all users: {e}")
        return 0


async def count_banned_users() -> int:
    """Counts total banned users."""
    try:
        return await user_data.count_documents({"ban_status.is_banned": True})
    except Exception as e:
        logger.error(f"[db.ban] Error counting banned users: {e}")
        return 0


async def get_banlist_page(page: int, page_size: int = 8) -> List[Dict]:
    """Retrieves paginated banned user records."""
    try:
        skip_count = max(0, page) * page_size
        cursor = user_data.find({"ban_status.is_banned": True}).skip(skip_count).limit(page_size)
        return await cursor.to_list(length=page_size)
    except Exception as e:
        logger.error(f"[db.ban] Error getting banlist page {page}: {e}")
        return []


async def get_user_by_username(username: str) -> Optional[Dict]:
    """Finds a user by username using normalized index first, falling back to regex."""
    clean = normalize_username(username)
    if not clean:
        return None
    try:
        # Fast path: O(1) indexed exact match on username_lower
        user = await user_data.find_one({"username_lower": clean})
        if user:
            return user
        # Fallback for legacy records lacking username_lower
        return await user_data.find_one({"username": {"$regex": f"^{re.escape(clean)}$", "$options": "i"}})
    except Exception as e:
        logger.error(f"[db.user] Error resolving user by username {username}: {e}")
        return None


async def total_users_count() -> int:
    """Counts total registered users in the database."""
    try:
        return await user_data.count_documents({})
    except Exception as e:
        logger.error(f"[db.user] Error counting total users: {e}")
        return 0


# ==============================================================================
# H. ADMIN REPOSITORY
# ==============================================================================

async def is_admin(user_id: int) -> bool:
    """Checks if a user is an authorized admin."""
    uid = validate_user_id(user_id)
    if not uid:
        return False
    try:
        return bool(await admins_collection.find_one({"_id": uid}))
    except Exception as e:
        logger.error(f"[db.admin] Error checking admin status for {uid}: {e}")
        return False


async def add_admin(uid: int, actor_id: int = 0, username: str = "", first_name: str = "") -> bool:
    """Adds or updates an admin."""
    admin_id = validate_user_id(uid)
    if not admin_id:
        return False
    try:
        doc = {
            "user_id": admin_id,
            "added_by": actor_id,
            "username": username or "",
            "first_name": first_name or "",
            "updated_at": utcnow(),
        }
        await admins_collection.update_one(
            {"_id": admin_id},
            {"$set": doc, "$setOnInsert": {"created_at": utcnow()}},
            upsert=True,
        )
        return True
    except Exception as e:
        logger.error(f"[db.admin] Error adding admin {admin_id}: {e}")
        return False


async def remove_admin(user_id: int) -> bool:
    """Removes an admin."""
    uid = validate_user_id(user_id)
    if not uid:
        return False
    try:
        res = await admins_collection.delete_one({"_id": uid})
        return res.deleted_count > 0
    except Exception as e:
        logger.error(f"[db.admin] Error removing admin {uid}: {e}")
        return False


async def remove_admins_batch(uids: List[int]) -> int:
    """Removes a list of admins in a single atomic batch."""
    valid_uids = [v for uid in uids if (v := validate_user_id(uid)) is not None]
    if not valid_uids:
        return 0
    try:
        res = await admins_collection.delete_many({"_id": {"$in": valid_uids}})
        return res.deleted_count
    except Exception as e:
        logger.error(f"[db.admin] Error batch removing admins: {e}")
        return 0


async def remove_all_admins() -> int:
    """Removes all admins."""
    try:
        res = await admins_collection.delete_many({})
        return res.deleted_count
    except Exception as e:
        logger.error(f"[db.admin] Error removing all admins: {e}")
        return 0


async def list_admins() -> List[int]:
    """Lists all admin IDs."""
    try:
        admins = await admins_collection.find({}, {"_id": 1}).to_list(None)
        return [admin["_id"] for admin in admins if "_id" in admin]
    except Exception as e:
        logger.error(f"[db.admin] Error listing admins: {e}")
        return []


# ==============================================================================
# I. CHANNEL & INVITE-LINK REPOSITORY
# ==============================================================================

async def save_channel(channel_id: int) -> bool:
    """Saves an active channel, strictly preserving creation_at on upserts."""
    cid = validate_chat_id(channel_id)
    if not cid:
        return False
    try:
        now_dt = utcnow()
        await channels_collection.update_one(
            {"channel_id": cid},
            {
                "$set": {
                    "channel_id": cid,
                    "status": "active",
                    "updated_at": now_dt,
                },
                "$setOnInsert": {
                    "invite_link_expiry": None,
                    "created_at": now_dt,
                },
            },
            upsert=True,
        )
        return True
    except Exception as e:
        logger.error(f"[db.channel] Error saving channel {cid}: {e}")
        return False


async def get_channels() -> List[int]:
    """Retrieves all active channel IDs."""
    try:
        channels = await channels_collection.find({"status": "active"}, {"channel_id": 1}).to_list(None)
        return [ch["channel_id"] for ch in channels if "channel_id" in ch]
    except Exception as e:
        logger.error(f"[db.channel] Error fetching channels: {e}")
        return []


async def delete_channel(channel_id: int) -> bool:
    """Deletes a channel record."""
    cid = validate_chat_id(channel_id)
    if not cid:
        return False
    try:
        res = await channels_collection.delete_one({"channel_id": cid})
        return res.deleted_count > 0
    except Exception as e:
        logger.error(f"[db.channel] Error deleting channel {cid}: {e}")
        return False


async def save_encoded_link(channel_id: int) -> Optional[str]:
    """Saves a base64 encoded invite token for a channel."""
    cid = validate_chat_id(channel_id)
    if not cid:
        return None
    try:
        encoded_link = base64.urlsafe_b64encode(str(cid).encode()).decode()
        await channels_collection.update_one(
            {"channel_id": cid},
            {
                "$set": {
                    "encoded_link": encoded_link,
                    "status": "active",
                    "updated_at": utcnow(),
                }
            },
            upsert=True,
        )
        return encoded_link
    except Exception as e:
        logger.error(f"[db.channel] Error saving encoded link for {cid}: {e}")
        return None


async def save_encoded_link2(channel_id: int, encoded_link: str) -> Optional[str]:
    """Saves a secondary encoded request link for a channel."""
    cid = validate_chat_id(channel_id)
    if not cid or not isinstance(encoded_link, str):
        return None
    try:
        await channels_collection.update_one(
            {"channel_id": cid},
            {
                "$set": {
                    "req_encoded_link": encoded_link,
                    "status": "active",
                    "updated_at": utcnow(),
                }
            },
            upsert=True,
        )
        return encoded_link
    except Exception as e:
        logger.error(f"[db.channel] Error saving secondary encoded link for {cid}: {e}")
        return None


async def save_invite_link(channel_id: int, invite_link: str, is_request: bool) -> bool:
    """Saves current invite link metadata."""
    cid = validate_chat_id(channel_id)
    if not cid or not isinstance(invite_link, str):
        return False
    try:
        await channels_collection.update_one(
            {"channel_id": cid},
            {
                "$set": {
                    "current_invite_link": invite_link,
                    "is_request_link": is_request,
                    "invite_link_created_at": utcnow(),
                    "status": "active",
                    "updated_at": utcnow(),
                }
            },
            upsert=True,
        )
        return True
    except Exception as e:
        logger.error(f"[db.channel] Error saving invite link for {cid}: {e}")
        return False


async def get_current_invite_link(channel_id: int) -> Optional[dict]:
    """Retrieves current invite link details."""
    cid = validate_chat_id(channel_id)
    if not cid:
        return None
    try:
        channel = await channels_collection.find_one({"channel_id": cid, "status": "active"})
        if channel and "current_invite_link" in channel:
            return {
                "invite_link": channel["current_invite_link"],
                "is_request": channel.get("is_request_link", False),
            }
        return None
    except Exception as e:
        logger.error(f"[db.channel] Error fetching invite link for {cid}: {e}")
        return None


async def get_link_creation_time(channel_id: int) -> Optional[datetime]:
    """Retrieves the creation timestamp of the current invite link."""
    cid = validate_chat_id(channel_id)
    if not cid:
        return None
    try:
        channel = await channels_collection.find_one({"channel_id": cid, "status": "active"})
        return channel.get("invite_link_created_at") if channel else None
    except Exception as e:
        logger.error(f"[db.channel] Error fetching link creation time for {cid}: {e}")
        return None


# ==============================================================================
# J. FORCE-SUBSCRIPTION REPOSITORY (Rexy Interface)
# ==============================================================================

class Rexy:
    """Production-grade Force Subscription database interface."""

    @staticmethod
    async def ensure_indexes() -> None:
        try:
            await fsub_join_requests.create_index([("channel_id", 1), ("user_id", 1)], unique=True, background=True)
        except Exception as e:
            logger.warning(f"[db.fsub] Failed to create join requests index: {e}")
        try:
            await fsub_channels_collection.create_index([("channel_id", 1)], unique=True, background=True)
        except Exception as e:
            logger.warning(f"[db.fsub] Failed to create fsub channels index: {e}")

    @staticmethod
    async def show_channels() -> List[int]:
        try:
            channels = await fsub_channels_collection.find({"status": "active"}, {"channel_id": 1}).to_list(None)
            return [ch["channel_id"] for ch in channels if "channel_id" in ch]
        except Exception as e:
            logger.error(f"[db.fsub] Error fetching channels: {e}")
            return []

    @staticmethod
    async def channel_exist(cid: int) -> bool:
        cid_valid = validate_chat_id(cid)
        if not cid_valid:
            return False
        ch = await fsub_channels_collection.find_one({"channel_id": cid_valid, "status": "active"})
        return bool(ch)

    @staticmethod
    async def add_channel(cid: int) -> bool:
        cid_valid = validate_chat_id(cid)
        if not cid_valid:
            return False
        try:
            await fsub_channels_collection.update_one(
                {"channel_id": cid_valid},
                {
                    "$set": {"status": "active", "updated_at": utcnow()},
                    "$setOnInsert": {
                        "channel_id": cid_valid,
                        "created_at": utcnow(),
                        "mode": "off",
                    },
                },
                upsert=True,
            )
            return True
        except Exception as e:
            logger.error(f"[db.fsub] Error adding channel {cid_valid}: {e}")
            return False

    @staticmethod
    async def rem_channel(cid: int) -> bool:
        cid_valid = validate_chat_id(cid)
        if not cid_valid:
            return False
        try:
            res = await fsub_channels_collection.delete_one({"channel_id": cid_valid})
            return res.deleted_count > 0
        except Exception as e:
            logger.error(f"[db.fsub] Error removing channel {cid_valid}: {e}")
            return False

    @staticmethod
    async def get_request_fsub() -> bool:
        try:
            doc = await fsub_meta.find_one({"_id": "request_fsub"})
            return bool(doc.get("enabled", False)) if doc else False
        except Exception:
            return False

    @staticmethod
    async def set_request_fsub(enabled: bool) -> None:
        try:
            await fsub_meta.update_one(
                {"_id": "request_fsub"},
                {"$set": {"enabled": bool(enabled), "updated_at": utcnow()}},
                upsert=True,
            )
        except Exception as e:
            logger.error(f"[db.fsub] Error setting request_fsub: {e}")

    @staticmethod
    async def get_channel_mode(cid: int) -> str:
        cid_valid = validate_chat_id(cid)
        if not cid_valid:
            return "off"
        try:
            doc = await fsub_channels_collection.find_one({"channel_id": cid_valid})
            return doc.get("mode", "off") if doc else "off"
        except Exception:
            return "off"

    @staticmethod
    async def set_channel_mode(cid: int, mode: str) -> None:
        cid_valid = validate_chat_id(cid)
        if not cid_valid:
            return
        try:
            await fsub_channels_collection.update_one(
                {"channel_id": cid_valid},
                {"$set": {"mode": mode, "updated_at": utcnow()}},
                upsert=True,
            )
        except Exception as e:
            logger.error(f"[db.fsub] Error setting channel mode {cid_valid}: {e}")

    @staticmethod
    async def req_user(cid: int, uid: int) -> None:
        cid_valid = validate_chat_id(cid)
        uid_valid = validate_user_id(uid)
        if not cid_valid or not uid_valid:
            return
        try:
            await fsub_join_requests.update_one(
                {"channel_id": cid_valid, "user_id": uid_valid},
                {"$set": {"created_at": utcnow()}},
                upsert=True,
            )
        except Exception as e:
            logger.error(f"[db.fsub] Error recording join request {cid_valid}:{uid_valid}: {e}")

    @staticmethod
    async def del_req_user(cid: int, uid: int) -> None:
        cid_valid = validate_chat_id(cid)
        uid_valid = validate_user_id(uid)
        if not cid_valid or not uid_valid:
            return
        try:
            await fsub_join_requests.delete_one({"channel_id": cid_valid, "user_id": uid_valid})
        except Exception:
            pass

    @staticmethod
    async def req_user_exist(cid: int, uid: int) -> bool:
        cid_valid = validate_chat_id(cid)
        uid_valid = validate_user_id(uid)
        if not cid_valid or not uid_valid:
            return False
        try:
            doc = await fsub_join_requests.find_one({"channel_id": cid_valid, "user_id": uid_valid})
            return bool(doc)
        except Exception:
            return False


# ==============================================================================
# K. MANAGED-POST & AUTO-REPLY REPOSITORY
# ==============================================================================

_auto_reply_cache: Optional[Tuple[Dict[str, dict], float]] = None
_indexed_posts_cache: Optional[Tuple[List[dict], float]] = None
_auto_reply_lock = asyncio.Lock()
_indexed_posts_lock = asyncio.Lock()


def invalidate_auto_reply_cache() -> None:
    global _auto_reply_cache
    _auto_reply_cache = None


def invalidate_indexed_posts_cache() -> None:
    global _indexed_posts_cache
    _indexed_posts_cache = None


async def create_or_get_managed_post(name: str) -> dict:
    """
    Creates or retrieves a managed post by name.
    Handles duplicate-key concurrency race safely.
    """
    name_clean = name.strip()
    name_lower = name_clean.lower()
    existing = await managed_posts_collection.find_one({"name_lower": name_lower})
    if existing:
        return existing

    post_id = str(uuid.uuid4())[:8]
    doc = {
        "_id": post_id,
        "name": name_clean,
        "name_lower": name_lower,
        "auto_reply": False,
        "pic": None,
        "text": None,
        "buttons": None,
        "alerts": [],
        "created_at": utcnow(),
        "updated_at": utcnow(),
    }
    try:
        await managed_posts_collection.insert_one(doc)
        invalidate_auto_reply_cache()
        return doc
    except DuplicateKeyError:
        # Race winner already created it concurrently
        found = await managed_posts_collection.find_one({"name_lower": name_lower})
        if found:
            return found
        return doc


async def get_managed_post(post_id: str) -> Optional[dict]:
    """Retrieves a single managed post by ID."""
    if not post_id or not isinstance(post_id, str):
        return None
    return await managed_posts_collection.find_one({"_id": post_id})


async def get_all_managed_posts() -> List[dict]:
    """Retrieves all managed posts ordered by creation date."""
    cursor = managed_posts_collection.find().sort("created_at", -1)
    return await cursor.to_list(length=None)


async def update_managed_post(post_id: str, updates: dict) -> bool:
    """Updates a managed post safely, copying and filtering permitted fields."""
    if not post_id or not updates:
        return False

    filtered_updates = {k: v for k, v in updates.items() if k in _ALLOWED_POST_UPDATE_KEYS}
    filtered_updates["updated_at"] = utcnow()

    res = await managed_posts_collection.update_one({"_id": post_id}, {"$set": filtered_updates})
    invalidate_auto_reply_cache()
    invalidate_indexed_posts_cache()
    return res.modified_count > 0 or res.matched_count > 0


async def delete_managed_post(post_id: str) -> bool:
    """Deletes a managed post and its persistent binary media."""
    if not post_id:
        return False
    res = await managed_posts_collection.delete_one({"_id": post_id})
    await delete_post_media(post_id)
    invalidate_auto_reply_cache()
    invalidate_indexed_posts_cache()
    return res.deleted_count > 0


async def save_post_media(post_id: str, data: bytes, mime_type: str = "image/jpeg") -> bool:
    """Stores binary image data in MongoDB so media persists across bot token changes."""
    if not post_id or not data:
        return False
    res = await post_media_collection.update_one(
        {"_id": post_id},
        {"$set": {"data": data, "mime_type": mime_type, "updated_at": utcnow()}},
        upsert=True
    )
    return bool(res)


async def get_post_media(post_id: str) -> Optional[bytes]:
    """Retrieves binary image data for a post."""
    if not post_id:
        return None
    doc = await post_media_collection.find_one({"_id": post_id})
    return doc.get("data") if doc else None


async def delete_post_media(post_id: str) -> bool:
    """Deletes binary media associated with a post."""
    if not post_id:
        return False
    res = await post_media_collection.delete_one({"_id": post_id})
    return res.deleted_count > 0


async def set_post_bot_file_id(post_id: str, bot_id: Union[int, str], file_id: str) -> None:
    """Associates a bot-specific file_id to a post for instant zero-bandwidth sends."""
    if not post_id or not bot_id or not file_id:
        return
    await managed_posts_collection.update_one(
        {"_id": post_id},
        {"$set": {f"bot_file_ids.{bot_id}": file_id, "updated_at": utcnow()}}
    )
    invalidate_auto_reply_cache()
    invalidate_indexed_posts_cache()


async def find_auto_reply_post(trigger_text: str) -> Optional[dict]:
    """High-speed in-memory auto-reply lookup with single-flight stampede guard."""
    global _auto_reply_cache
    if not trigger_text:
        return None
    trigger = trigger_text.strip().lower()

    now = time.time()
    if _auto_reply_cache and (now - _auto_reply_cache[1]) < _CACHE_TTL:
        return _auto_reply_cache[0].get(trigger)

    async with _auto_reply_lock:
        if _auto_reply_cache and (now - _auto_reply_cache[1]) < _CACHE_TTL:
            return _auto_reply_cache[0].get(trigger)

        try:
            cursor = managed_posts_collection.find({"auto_reply": True})
            docs = await cursor.to_list(length=None)
            lookup = {d["name_lower"]: d for d in docs if "name_lower" in d}
            _auto_reply_cache = (lookup, now)
            return lookup.get(trigger)
        except Exception as e:
            logger.error(f"[db.post] Error building auto reply cache: {e}")
            return await managed_posts_collection.find_one({"name_lower": trigger, "auto_reply": True})


async def set_post_index(post_id: str, is_indexed: bool, index_title: Optional[str] = None) -> bool:
    """Connects or disconnects a post from index."""
    updates = {
        "indexed": bool(is_indexed),
        "index_title": index_title if is_indexed else None,
        "index_title_lower": index_title.strip().lower() if is_indexed and index_title else None,
        "updated_at": utcnow(),
    }
    res = await managed_posts_collection.update_one({"_id": post_id}, {"$set": updates})
    invalidate_indexed_posts_cache()
    return res.modified_count > 0 or res.matched_count > 0


async def get_all_indexed_posts(category_id: Optional[str] = None) -> List[dict]:
    """Retrieves all indexed posts with cached single-flight protection, optionally filtered by category."""
    global _indexed_posts_cache
    now = time.time()
    posts = None
    if _indexed_posts_cache and (now - _indexed_posts_cache[1]) < _CACHE_TTL:
        posts = _indexed_posts_cache[0]

    if posts is None:
        async with _indexed_posts_lock:
            if _indexed_posts_cache and (now - _indexed_posts_cache[1]) < _CACHE_TTL:
                posts = _indexed_posts_cache[0]
            else:
                try:
                    cursor = managed_posts_collection.find({
                        "$or": [
                            {"indexed": True},
                            {"category": {"$exists": True, "$ne": None}},
                            {"category_id": {"$exists": True, "$ne": None}},
                        ]
                    }).sort("created_at", -1)
                    raw_posts = await cursor.to_list(length=None)
                    posts = []
                    for p in raw_posts:
                        if not p.get("index_title"):
                            p["index_title"] = p.get("name")
                            p["index_title_lower"] = (p.get("name") or "").lower()
                        p["indexed"] = True
                        posts.append(p)
                    _indexed_posts_cache = (posts, now)
                except Exception as e:
                    logger.error(f"[db.post] Error fetching indexed posts: {e}")
                    return []

    if category_id:
        target_cid = category_id.strip().lower()
        return [
            p for p in posts
            if (p.get("category_id") or "").lower() == target_cid or (p.get("category") or "").lower() == target_cid
        ]
    return posts


async def total_indexed_posts_count(category_id: Optional[str] = None) -> int:
    """Counts indexed posts instantly, optionally filtered by category."""
    posts = await get_all_indexed_posts(category_id)
    return len(posts)


# ==============================================================================
# CATEGORY REPOSITORY
# ==============================================================================

_categories_cache: Optional[Tuple[List[dict], float]] = None
_categories_lock = asyncio.Lock()


def invalidate_categories_cache() -> None:
    global _categories_cache
    _categories_cache = None


async def create_category(name: str) -> bool:
    """Creates a new category. Returns False if already exists or invalid."""
    clean_name = name.strip()
    if not clean_name:
        return False
    cid = clean_name.lower()
    doc = {
        "_id": cid,
        "name": clean_name,
        "created_at": utcnow(),
    }
    try:
        await categories_collection.insert_one(doc)
        invalidate_categories_cache()
        return True
    except DuplicateKeyError:
        return False
    except Exception as e:
        logger.error(f"[db.category] Error creating category {clean_name}: {e}")
        return False


async def get_all_categories() -> List[dict]:
    """Retrieves all categories sorted alphabetically."""
    global _categories_cache
    now = time.time()
    if _categories_cache and (now - _categories_cache[1]) < _CACHE_TTL:
        return _categories_cache[0]

    async with _categories_lock:
        if _categories_cache and (now - _categories_cache[1]) < _CACHE_TTL:
            return _categories_cache[0]
        try:
            cursor = categories_collection.find({}).sort("name", 1)
            cats = await cursor.to_list(length=None)
            _categories_cache = (cats, now)
            return cats
        except Exception as e:
            logger.error(f"[db.category] Error fetching categories: {e}")
            return []


async def get_category(name_or_id: str) -> Optional[dict]:
    """Finds category by name or ID (case-insensitive)."""
    if not name_or_id:
        return None
    cid = name_or_id.strip().lower()
    try:
        return await categories_collection.find_one({"_id": cid})
    except Exception as e:
        logger.error(f"[db.category] Error finding category {name_or_id}: {e}")
        return None


async def rename_category(old_name: str, new_name: str) -> Tuple[bool, int]:
    """
    Renames a category and updates all posts referencing it.
    Returns (success, updated_posts_count).
    """
    old_id = old_name.strip().lower()
    new_clean = new_name.strip()
    new_id = new_clean.lower()
    if not new_clean or old_id == new_id:
        return False, 0

    existing_old = await categories_collection.find_one({"_id": old_id})
    if not existing_old:
        return False, 0

    if await categories_collection.find_one({"_id": new_id}):
        return False, 0

    try:
        new_doc = {
            "_id": new_id,
            "name": new_clean,
            "created_at": existing_old.get("created_at", utcnow()),
            "updated_at": utcnow(),
        }
        await categories_collection.insert_one(new_doc)
        await categories_collection.delete_one({"_id": old_id})

        res = await managed_posts_collection.update_many(
            {"$or": [{"category_id": old_id}, {"category": existing_old.get("name", old_name)}]},
            {"$set": {"category": new_clean, "category_id": new_id, "updated_at": utcnow()}}
        )
        invalidate_categories_cache()
        invalidate_indexed_posts_cache()
        return True, res.modified_count
    except Exception as e:
        logger.error(f"[db.category] Error renaming category: {e}")
        return False, 0


async def delete_category(name: str) -> Tuple[bool, int]:
    """
    Deletes a category and unlinks all posts from it (and disconnects them from index).
    Returns (success, unlinked_posts_count).
    """
    cid = name.strip().lower()
    existing = await categories_collection.find_one({"_id": cid})
    if not existing:
        return False, 0

    try:
        await categories_collection.delete_one({"_id": cid})
        res = await managed_posts_collection.update_many(
            {"$or": [{"category_id": cid}, {"category": existing.get("name", name)}]},
            {"$set": {
                "category": None,
                "category_id": None,
                "indexed": False,
                "index_title": None,
                "index_title_lower": None,
                "updated_at": utcnow(),
            }}
        )
        invalidate_categories_cache()
        invalidate_indexed_posts_cache()
        return True, res.modified_count
    except Exception as e:
        logger.error(f"[db.category] Error deleting category: {e}")
        return False, 0


async def set_post_category(post_id: str, category_name: Optional[str]) -> bool:
    """Sets or clears category on a managed post. Assigning a category automatically indexes the post with default name."""
    if category_name:
        clean_name = category_name.strip()
        cid = clean_name.lower()
        cat = await get_category(cid)
        actual_name = cat["name"] if cat else clean_name
        
        existing = await managed_posts_collection.find_one({"_id": post_id})
        default_title = (existing.get("index_title") if existing else None) or (existing.get("name") if existing else clean_name)
        
        updates = {
            "category": actual_name,
            "category_id": cid,
            "indexed": True,
            "index_title": default_title,
            "index_title_lower": default_title.lower(),
            "updated_at": utcnow(),
        }
    else:
        updates = {
            "category": None,
            "category_id": None,
            "indexed": False,
            "index_title": None,
            "index_title_lower": None,
            "updated_at": utcnow(),
        }
    res = await managed_posts_collection.update_one({"_id": post_id}, {"$set": updates})
    invalidate_indexed_posts_cache()
    return res.modified_count > 0 or res.matched_count > 0


async def total_categories_count() -> int:
    """Counts total categories."""
    cats = await get_all_categories()
    return len(cats)


# ==============================================================================
# L. POST SETTINGS & CONNECTED-GROUP REPOSITORY (CGC)
# ==============================================================================

_post_reply_mode_cache: Optional[Tuple[str, float]] = None
_cgc_group_ids_cache: Optional[Tuple[Set[int], float]] = None


def invalidate_cgc_cache() -> None:
    global _cgc_group_ids_cache
    _cgc_group_ids_cache = None


def invalidate_reply_mode_cache() -> None:
    global _post_reply_mode_cache
    _post_reply_mode_cache = None


async def get_post_reply_mode() -> str:
    """Returns 'pm', 'cgc', 'pm_cgc', or 'off'."""
    global _post_reply_mode_cache
    now = time.time()
    if _post_reply_mode_cache and (now - _post_reply_mode_cache[1]) < _CACHE_TTL:
        return _post_reply_mode_cache[0]

    mode = "pm"
    try:
        doc = await post_settings_collection.find_one({"_id": "reply_mode"})
        if doc and "mode" in doc:
            mode = doc["mode"]
    except Exception as e:
        logger.error(f"[db.cgc] Error reading reply mode: {e}")

    _post_reply_mode_cache = (mode, now)
    return mode


async def set_post_reply_mode(mode: str) -> bool:
    """Sets reply mode to 'pm', 'cgc', 'pm_cgc', or 'off'."""
    global _post_reply_mode_cache
    if mode not in _ALLOWED_REPLY_MODES:
        mode = "pm"
    try:
        await post_settings_collection.update_one(
            {"_id": "reply_mode"},
            {"$set": {"mode": mode, "updated_at": utcnow()}},
            upsert=True,
        )
        _post_reply_mode_cache = (mode, time.time())
        return True
    except Exception as e:
        logger.error(f"[db.cgc] Error saving reply mode: {e}")
        return False


async def add_cgc_group(group_id: int, title: str) -> bool:
    """Adds or updates a connected group chat."""
    gid = validate_chat_id(group_id)
    if not gid:
        return False
    try:
        now_dt = utcnow()
        await cgc_groups_collection.update_one(
            {"_id": gid},
            {
                "$set": {
                    "group_id": gid,
                    "title": title or "",
                    "updated_at": now_dt,
                },
                "$setOnInsert": {"created_at": now_dt},
            },
            upsert=True,
        )
        invalidate_cgc_cache()
        return True
    except Exception as e:
        logger.error(f"[db.cgc] Error adding CGC group {gid}: {e}")
        return False


async def remove_cgc_group(group_id: Any) -> bool:
    """Removes a connected group chat and safely auto-reverts to 'pm' if empty."""
    gid = validate_chat_id(group_id)
    if not gid:
        return False
    try:
        res = await cgc_groups_collection.delete_one({"_id": gid})
        invalidate_cgc_cache()
        count = await cgc_groups_collection.count_documents({})
        if count == 0:
            current_mode = await get_post_reply_mode()
            if current_mode in ("cgc", "pm_cgc"):
                await set_post_reply_mode("pm")
        return res.deleted_count > 0
    except Exception as e:
        logger.error(f"[db.cgc] Error removing CGC group {gid}: {e}")
        return False


async def get_all_cgc_groups() -> List[dict]:
    """Retrieves all connected groups."""
    try:
        cursor = cgc_groups_collection.find().sort("created_at", -1)
        return await cursor.to_list(length=None)
    except Exception as e:
        logger.error(f"[db.cgc] Error fetching CGC groups: {e}")
        return []


async def is_cgc_group(group_id: int) -> bool:
    """O(1) in-memory verification if chat is in connected groups."""
    gid = validate_chat_id(group_id)
    if not gid:
        return False

    global _cgc_group_ids_cache
    now = time.time()
    if _cgc_group_ids_cache and (now - _cgc_group_ids_cache[1]) < _CACHE_TTL:
        return gid in _cgc_group_ids_cache[0]

    try:
        cursor = cgc_groups_collection.find({}, {"_id": 1})
        docs = await cursor.to_list(length=None)
        id_set = {d["_id"] for d in docs if "_id" in d and isinstance(d["_id"], int)}
        _cgc_group_ids_cache = (id_set, now)
        return gid in id_set
    except Exception:
        return False


async def total_cgc_groups_count() -> int:
    """Counts connected group chats."""
    try:
        return await cgc_groups_collection.count_documents({})
    except Exception:
        return 0


# ==============================================================================
# N. DURABLE AUTO-DELETE QUEUE & RESILIENT WORKER LIFECYCLE
# ==============================================================================

_auto_delete_worker_task: Optional[asyncio.Task] = None


async def schedule_auto_delete(
    chat_id: int,
    message_ids: List[int],
    delay: int,
    client: Optional[Any] = None,
) -> None:
    """
    Schedules durable auto-deletion of messages.
    Persisted queue is the single source of truth (no redundant sleep tasks).
    """
    cid = validate_chat_id(chat_id)
    if not cid or not message_ids:
        return

    now_ts = time.time()
    due_ts = now_ts + max(1, delay)

    try:
        await auto_delete.insert_one({
            "chat_id": cid,
            "message_ids": message_ids,
            "delete_at": due_ts,
            "status": "pending",
            "attempts": 0,
            "created_at": utcnow(),
        })
    except Exception as e:
        logger.error(f"[db.autodel] Error enqueueing auto-delete job: {e}")


async def get_auto_delete() -> bool:
    """Retrieves global auto-delete enabled status."""
    try:
        doc = await post_settings_collection.find_one({"_id": "auto_delete"})
        return bool(doc.get("enabled", False)) if doc else False
    except Exception as e:
        logger.error(f"[db.autodel] Error fetching auto_delete status: {e}")
        return False


async def set_auto_delete(enabled: bool) -> bool:
    """Persists global auto-delete status."""
    try:
        await post_settings_collection.update_one(
            {"_id": "auto_delete"},
            {"$set": {"enabled": bool(enabled), "updated_at": utcnow()}},
            upsert=True,
        )
        return bool(enabled)
    except Exception as e:
        logger.error(f"[db.autodel] Error setting auto_delete status: {e}")
        return False


async def get_del_timer() -> int:
    """Retrieves global auto-delete timer seconds."""
    try:
        doc = await post_settings_collection.find_one({"_id": "del_timer"})
        if doc and "timer" in doc:
            return int(doc["timer"])
        return 300
    except Exception as e:
        logger.error(f"[db.autodel] Error fetching del_timer: {e}")
        return 300


async def set_del_timer(timer_seconds: int) -> int:
    """Persists global auto-delete timer seconds."""
    try:
        sec = int(timer_seconds)
        await post_settings_collection.update_one(
            {"_id": "del_timer"},
            {"$set": {"timer": sec, "updated_at": utcnow()}},
            upsert=True,
        )
        return sec
    except Exception as e:
        logger.error(f"[db.autodel] Error setting del_timer: {e}")
        return 300


async def get_link_expiry() -> int:
    """Retrieves dynamic invite link expiration seconds."""
    try:
        doc = await post_settings_collection.find_one({"_id": "link_expiry"})
        if doc and "expiry" in doc:
            return int(doc["expiry"])
        return 600  # Default 10 minutes (600s)
    except Exception as e:
        logger.error(f"[db.autodel] Error fetching link_expiry: {e}")
        return 600


async def set_link_expiry(seconds: int) -> int:
    """Persists dynamic invite link expiration seconds."""
    try:
        sec = int(seconds)
        await post_settings_collection.update_one(
            {"_id": "link_expiry"},
            {"$set": {"expiry": sec, "updated_at": utcnow()}},
            upsert=True,
        )
        return sec
    except Exception as e:
        logger.error(f"[db.autodel] Error setting link_expiry: {e}")
        return 600


async def claim_due_deletions(limit: int = 50, lease_seconds: int = 600) -> List[Dict]:
    """Atomically claims due auto-delete jobs with fencing tokens and lease duration."""
    now = time.time()
    due_filter = {
        "delete_at": {"$lte": now},
        "$or": [
            {"status": "pending"},
            {"status": "processing", "lease_expires_at": {"$lt": now}},
            {"status": "processing", "claimed_at": {"$lt": now - _DELETE_LEASE_DURATION}},
        ],
    }
    claimed_jobs = []
    try:
        cursor = auto_delete.find(due_filter).limit(limit)
        docs = await cursor.to_list(length=limit)
        for doc in docs:
            job_id = doc["_id"]
            token = secrets.token_hex(16)
            updated = await auto_delete.find_one_and_update(
                {
                    "_id": job_id,
                    "$or": [
                        {"status": "pending"},
                        {"status": "processing", "lease_expires_at": {"$lt": now}},
                        {"status": "processing", "claimed_at": {"$lt": now - _DELETE_LEASE_DURATION}},
                    ],
                },
                {
                    "$set": {
                        "status": "processing",
                        "claim_token": token,
                        "claimed_at": now,
                        "lease_expires_at": now + lease_seconds,
                    }
                },
                return_document=ReturnDocument.AFTER,
            )
            if updated:
                claimed_jobs.append(updated)
    except Exception as e:
        logger.error(f"[db.autodel] Error claiming due deletions: {e}")
    return claimed_jobs


async def extend_deletion_lease(
    d_ids: List[Any], claim_token: Optional[str] = None, extend_seconds: int = 600
) -> bool:
    """Extends processing lease for active jobs."""
    if not d_ids:
        return True
    try:
        now = time.time()
        query: Dict[str, Any] = {"_id": {"$in": d_ids}}
        if claim_token is not None:
            query["claim_token"] = claim_token
        res = await auto_delete.update_many(
            query,
            {"$set": {"lease_expires_at": now + extend_seconds, "claimed_at": now}},
        )
        return res.matched_count == len(d_ids)
    except Exception as e:
        logger.error(f"[db.autodel] Error extending lease: {e}")
        return False


async def update_deletion_job_progress(
    doc_id: Any,
    handled_msg_ids: List[int],
    remaining_msg_ids: List[int],
    claim_token: Optional[str] = None,
    retry_delay_seconds: int = 60,
) -> bool:
    """Updates partial progress of a deletion job, pulling handled IDs and rescheduling remaining."""
    try:
        now = time.time()
        query: Dict[str, Any] = {"_id": doc_id}
        if claim_token is not None:
            query["claim_token"] = claim_token
        res = await auto_delete.update_one(
            query,
            {
                "$set": {
                    "message_ids": remaining_msg_ids,
                    "status": "pending",
                    "delete_at": now + retry_delay_seconds,
                    "claim_token": None,
                },
                "$inc": {"attempts": 1},
            },
        )
        return res.modified_count > 0
    except Exception as e:
        logger.error(f"[db.autodel] Error updating progress for job {doc_id}: {e}")
        return False


async def acknowledge_deletions(c_doc_ids: List[Any], claim_token: Optional[str] = None) -> bool:
    """Permanently removes completed auto-delete jobs."""
    if not c_doc_ids:
        return True
    try:
        query: Dict[str, Any] = {"_id": {"$in": c_doc_ids}}
        if claim_token is not None:
            query["claim_token"] = claim_token
        res = await auto_delete.delete_many(query)
        return res.deleted_count > 0
    except Exception as e:
        logger.error(f"[db.autodel] Error acknowledging deletions: {e}")
        return False


async def release_deletions(
    u_doc_ids: List[Any],
    claim_token: Optional[str] = None,
    retry_delay_seconds: int = 60,
) -> bool:
    """Releases unprocessed jobs back to pending with retry backoff."""
    if not u_doc_ids:
        return True
    try:
        now = time.time()
        query: Dict[str, Any] = {"_id": {"$in": u_doc_ids}}
        if claim_token is not None:
            query["claim_token"] = claim_token
        res = await auto_delete.update_many(
            query,
            {
                "$set": {
                    "status": "pending",
                    "claim_token": None,
                    "delete_at": now + retry_delay_seconds,
                },
                "$inc": {"attempts": 1},
            },
        )
        return res.modified_count > 0
    except Exception as e:
        logger.error(f"[db.autodel] Error releasing deletions: {e}")
        return False


# ==============================================================================
# O. BACKWARD-COMPATIBILITY FACADE (SHADOWEDTOMB) & SYSTEM DIAGNOSTICS
# ==============================================================================

class SHADOWEDTOMB:
    """
    Canonical Backward-Compatibility Facade.
    Preserves exact historical API surface for plugins and external callers.
    """
    col = user_data
    broadcast_checkpoints = broadcast_checkpoints
    broadcast_ledger = broadcast_ledger
    auto_delete = auto_delete
    client: Optional[Any] = None

    @staticmethod
    async def get_auto_delete() -> bool:
        return await get_auto_delete()

    @staticmethod
    async def set_auto_delete(enabled: bool) -> bool:
        return await set_auto_delete(enabled)

    @staticmethod
    async def get_del_timer() -> int:
        return await get_del_timer()

    @staticmethod
    async def set_del_timer(timer_seconds: int) -> int:
        return await set_del_timer(timer_seconds)

    @staticmethod
    async def get_link_expiry() -> int:
        return await get_link_expiry()

    @staticmethod
    async def set_link_expiry(seconds: int) -> int:
        return await set_link_expiry(seconds)

    @staticmethod
    async def claim_due_deletions(limit: int = 50, lease_seconds: int = 600) -> List[Dict]:
        return await claim_due_deletions(limit, lease_seconds)

    @staticmethod
    async def extend_deletion_lease(
        d_ids: List[Any], claim_token: Optional[str] = None, extend_seconds: int = 600
    ) -> bool:
        return await extend_deletion_lease(d_ids, claim_token, extend_seconds)

    @staticmethod
    async def update_deletion_job_progress(
        doc_id: Any,
        handled_msg_ids: List[int],
        remaining_msg_ids: List[int],
        claim_token: Optional[str] = None,
        retry_delay_seconds: int = 60,
    ) -> bool:
        return await update_deletion_job_progress(
            doc_id, handled_msg_ids, remaining_msg_ids, claim_token, retry_delay_seconds
        )

    @staticmethod
    async def acknowledge_deletions(c_doc_ids: List[Any], claim_token: Optional[str] = None) -> bool:
        return await acknowledge_deletions(c_doc_ids, claim_token)

    @staticmethod
    async def release_deletions(
        u_doc_ids: List[Any],
        claim_token: Optional[str] = None,
        retry_delay_seconds: int = 60,
    ) -> bool:
        return await release_deletions(u_doc_ids, claim_token, retry_delay_seconds)

    @staticmethod
    async def is_admin(user_id: int) -> bool:
        return await is_admin(user_id)

    @staticmethod
    async def delete_user(user_id: int) -> bool:
        return await del_user(user_id)

    @staticmethod
    async def schedule_auto_delete(
        chat_id: int,
        message_ids: List[int],
        delay: int,
        client: Optional[Any] = None,
    ) -> None:
        await schedule_auto_delete(chat_id, message_ids, delay, client)

    @staticmethod
    def start_worker(client: Any) -> None:
        """Starts the durable auto-delete queue processor idempotently."""
        global _auto_delete_worker_task
        SHADOWEDTOMB.client = client

        if _auto_delete_worker_task is not None and not _auto_delete_worker_task.done():
            return

        async def _worker() -> None:
            logger.info("[db.autodel] Durable Auto-Delete Worker started.")
            while True:
                try:
                    now = time.time()
                    lease_cutoff = now - _DELETE_LEASE_DURATION

                    # Recover crashed/expired leases AND fetch pending due jobs
                    expired_jobs = await auto_delete.find({
                        "delete_at": {"$lte": now},
                        "status": {"$in": ["pending", "processing"]},
                        "$or": [
                            {"status": "pending"},
                            {"claimed_at": {"$lt": lease_cutoff}},
                        ],
                    }).limit(100).to_list(length=100)

                    for job in expired_jobs:
                        job_id = job["_id"]
                        cid = job.get("chat_id")
                        mids = job.get("message_ids", [])
                        attempts = job.get("attempts", 0)

                        # Claim with atomic processing lease
                        claimed = await auto_delete.update_one(
                            {
                                "_id": job_id,
                                "$or": [
                                    {"status": "pending"},
                                    {"claimed_at": {"$lt": lease_cutoff}},
                                ],
                            },
                            {"$set": {"status": "processing", "claimed_at": now}},
                        )
                        if claimed.modified_count == 0:
                            continue

                        # Check Pyrogram client availability
                        cl = client or getattr(SHADOWEDTOMB, "client", None)
                        if not cl:
                            # Client not connected/ready yet: release lease back to pending for retry
                            await auto_delete.update_one(
                                {"_id": job_id},
                                {"$set": {"status": "pending"}},
                            )
                            continue

                        if not cid or not mids:
                            # Malformed job data: terminal delete
                            await auto_delete.delete_one({"_id": job_id})
                            continue

                        # Attempt message deletion
                        try:
                            await cl.delete_messages(chat_id=cid, message_ids=mids)
                            # Success: remove completed job from database
                            await auto_delete.delete_one({"_id": job_id})
                        except Exception as del_err:
                            err_str = str(del_err).upper()
                            is_terminal = (
                                isinstance(del_err, _TERMINAL_DELETE_ERRORS)
                                or any(term in err_str for term in (
                                    "MESSAGE_ID_INVALID",
                                    "MESSAGE_DELETE_FORBIDDEN",
                                    "MESSAGE_AUTHOR_REQUIRED",
                                    "CHAT_WRITE_FORBIDDEN",
                                    "USER_IS_BLOCKED",
                                    "PEER_ID_INVALID",
                                    "CHANNEL_PRIVATE",
                                    "CHAT_ADMIN_REQUIRED",
                                ))
                            )

                            if is_terminal:
                                logger.info(f"[db.autodel] Terminal deletion status for chat {cid}: {del_err}. Job cleared.")
                                await auto_delete.delete_one({"_id": job_id})
                            else:
                                new_attempts = attempts + 1
                                if new_attempts >= _MAX_DELETE_ATTEMPTS:
                                    logger.error(
                                        f"[db.autodel] Job {job_id} for chat {cid} failed after {new_attempts} attempts: {del_err}. "
                                        f"Moving to dead-letter (failed)."
                                    )
                                    await auto_delete.update_one(
                                        {"_id": job_id},
                                        {
                                            "$set": {
                                                "status": "failed",
                                                "attempts": new_attempts,
                                                "last_error": str(del_err)[:200],
                                                "failed_at": utcnow(),
                                            }
                                        },
                                    )
                                else:
                                    # Exponential backoff with FloodWait support
                                    backoff = min(300.0, 5.0 * (2 ** (new_attempts - 1)))
                                    if isinstance(del_err, FloodWait):
                                        backoff = max(backoff, float(getattr(del_err, "value", 10)) + 1.0)
                                    logger.warning(
                                        f"[db.autodel] Deletion transient failure for chat {cid} (attempt {new_attempts}/{_MAX_DELETE_ATTEMPTS}): "
                                        f"{del_err}. Retrying in {backoff:.1f}s."
                                    )
                                    await auto_delete.update_one(
                                        {"_id": job_id},
                                        {
                                            "$set": {
                                                "status": "pending",
                                                "delete_at": time.time() + backoff,
                                                "attempts": new_attempts,
                                                "last_error": str(del_err)[:200],
                                            }
                                        },
                                    )

                except asyncio.CancelledError:
                    break
                except Exception as loop_err:
                    logger.error(f"[db.autodel] Worker iteration error: {loop_err}")

                await asyncio.sleep(2)

        _auto_delete_worker_task = asyncio.create_task(_worker())

    @staticmethod
    async def get_admin_ids() -> List[int]:
        return await list_admins()

    @staticmethod
    async def add_admin(uid: int, actor_id: int = 0, username: str = "", first_name: str = "") -> bool:
        return await add_admin(uid, actor_id, username, first_name)

    @staticmethod
    async def remove_admin(uid: int) -> bool:
        return await remove_admin(uid)

    @staticmethod
    async def remove_admins_batch(uids: List[int]) -> int:
        return await remove_admins_batch(uids)

    @staticmethod
    async def remove_all_admins() -> int:
        return await remove_all_admins()

    @staticmethod
    async def is_user_banned(user_id: int) -> Tuple[bool, Optional[str]]:
        return await is_user_banned(user_id)

    @staticmethod
    async def ban_user(user_id: int, reason: str = "Violation of terms") -> bool:
        return await ban_user(user_id, reason)

    @staticmethod
    async def unban_user(user_id: int) -> bool:
        return await unban_user(user_id)

    @staticmethod
    async def unban_all_users() -> int:
        return await unban_all_users()

    @staticmethod
    async def count_banned_users() -> int:
        return await count_banned_users()

    @staticmethod
    async def get_banlist_page(page: int, page_size: int = 8) -> List[Dict]:
        return await get_banlist_page(page, page_size)

    @staticmethod
    async def get_user_by_username(username: str) -> Optional[Dict]:
        return await get_user_by_username(username)

    @staticmethod
    async def total_users_count() -> int:
        return await total_users_count()


async def startup_database() -> bool:
    """Initializes client connection, pings server, and ensures compound indexes."""
    try:
        await database.command("ping")
        await init_mongo_indexes()
        logger.info("[db.lifecycle] Database online and healthy.")
        return True
    except Exception as e:
        logger.error(f"[db.lifecycle] Database startup failure: {e}")
        return False


async def shutdown_database() -> None:
    """Gracefully cancels workers and closes DB connections."""
    global _auto_delete_worker_task
    if _auto_delete_worker_task and not _auto_delete_worker_task.done():
        _auto_delete_worker_task.cancel()
        try:
            await _auto_delete_worker_task
        except asyncio.CancelledError:
            pass
    dbclient.close()
    logger.info("[db.lifecycle] Database client shut down cleanly.")
