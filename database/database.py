
import asyncio
import time
import motor.motor_asyncio
import base64
from config import DB_URI, DB_NAME
from datetime import datetime, timedelta
from typing import List, Optional, Any, Tuple, Dict, Set

dbclient = motor.motor_asyncio.AsyncIOMotorClient(DB_URI)
database = dbclient[DB_NAME]

# collections
user_data = database['users']
channels_collection = database['channels']
fsub_channels_collection = database['fsub_channels']
managed_posts_collection = database['managed_posts']
post_settings_collection = database['post_settings']
cgc_groups_collection = database['cgc_groups']

async def add_user(user_id: int, first_name: str = "", username: str = "") -> bool:
    """Add a user to the database if they don't exist or update their details."""
    if not isinstance(user_id, int) or user_id <= 0:
        print(f"Invalid user_id: {user_id}")
        return False
    
    try:
        update_set: Dict[str, Any] = {}
        if first_name:
            update_set['first_name'] = first_name
        if username:
            update_set['username'] = username.lstrip('@')
        
        update_op: Dict[str, Any] = {
            '$setOnInsert': {'_id': user_id, 'created_at': datetime.now()}
        }
        if update_set:
            update_op['$set'] = update_set
            
        await user_data.update_one({'_id': user_id}, update_op, upsert=True)
        return True
    except Exception as e:
        print(f"Error adding/updating user {user_id}: {e}")
        return False

async def present_user(user_id: int) -> bool:
    """Check if a user exists in the database."""
    if not isinstance(user_id, int):
        return False
    return bool(await user_data.find_one({'_id': user_id}))

async def full_userbase() -> List[int]:
    """Get all user IDs from the database."""
    try:
        user_docs = user_data.find()
        return [doc['_id'] async for doc in user_docs]
    except Exception as e:
        print(f"Error fetching userbase: {e}")
        return []

async def total_users_count() -> int:
    """Get the total count of users instantly."""
    try:
        return await user_data.count_documents({})
    except Exception as e:
        print(f"Error counting users: {e}")
        return 0

async def del_user(user_id: int) -> bool:
    """Delete a user from the database."""
    try:
        result = await user_data.delete_one({'_id': user_id})
        return result.deleted_count > 0
    except Exception as e:
        print(f"Error deleting user {user_id}: {e}")
        return False

async def is_admin(user_id: int) -> bool:
    """Check if a user is an admin."""
    admins_collection = database['admins']
    try:
        user_id = int(user_id)  # Ensure always int
        return bool(await admins_collection.find_one({'_id': user_id}))
    except Exception as e:
        print(f"Error checking admin status for {user_id}: {e}")
        return False

async def add_admin(user_id: int) -> bool:
    """Add a user as admin."""
    admins_collection = database['admins']
    try:
        user_id = int(user_id)  # Ensure always int
        await admins_collection.update_one({'_id': user_id}, {'$set': {'_id': user_id}}, upsert=True)
        return True
    except Exception as e:
        print(f"Error adding admin {user_id}: {e}")
        return False

async def remove_admin(user_id: int) -> bool:
    """Remove a user from admins."""
    admins_collection = database['admins']
    try:
        result = await admins_collection.delete_one({'_id': user_id})
        return result.deleted_count > 0
    except Exception as e:
        print(f"Error removing admin {user_id}: {e}")
        return False

async def list_admins() -> list:
    """List all admin user IDs."""
    admins_collection = database['admins']
    try:
        admins = await admins_collection.find().to_list(None)
        return [admin['_id'] for admin in admins]
    except Exception as e:
        print(f"Error listing admins: {e}")
        return []

async def save_channel(channel_id: int) -> bool:
    """Save a channel to the database with invite link expiration."""
    if not isinstance(channel_id, int):
        print(f"Invalid channel_id: {channel_id}")
        return False
    
    try:
        await channels_collection.update_one(
            {"channel_id": channel_id},
            {
                "$set": {
                    "channel_id": channel_id,
                    "invite_link_expiry": None,
                    "created_at": datetime.now(),
                    "status": "active"
                }
            },
            upsert=True
        )
        return True
    except Exception as e:
        print(f"Error saving channel {channel_id}: {e}")
        return False

async def get_channels() -> List[int]:
    """Get all active channel IDs from the database."""
    try:
        channels = await channels_collection.find({"status": "active"}).to_list(None)
        valid_channels = []
        for channel in channels:
            if isinstance(channel, dict) and "channel_id" in channel:
                valid_channels.append(channel["channel_id"])
            else:
                print(f"Invalid channel document: {channel}")
        if not valid_channels:
            print(f"No valid channels found in database. Total documents checked: {len(channels)}")
        return valid_channels
    except Exception as e:
        print(f"Error fetching channels: {e}")
        return []

async def delete_channel(channel_id: int) -> bool:
    """Delete a channel from the database."""
    try:
        result = await channels_collection.delete_one({"channel_id": channel_id})
        return result.deleted_count > 0
    except Exception as e:
        print(f"Error deleting channel {channel_id}: {e}")
        return False

async def save_encoded_link(channel_id: int) -> Optional[str]:
    """Save an encoded link for a channel and return it."""
    if not isinstance(channel_id, int):
        print(f"Invalid channel_id: {channel_id}")
        return None
    
    try:
        encoded_link = base64.urlsafe_b64encode(str(channel_id).encode()).decode()
        await channels_collection.update_one(
            {"channel_id": channel_id},
            {
                "$set": {
                    "encoded_link": encoded_link,
                    "status": "active",
                    "updated_at": datetime.now()
                }
            },
            upsert=True
        )
        return encoded_link
    except Exception as e:
        print(f"Error saving encoded link for channel {channel_id}: {e}")
        return None

async def get_channel_by_encoded_link(encoded_link: str) -> Optional[int]:
    """Get a channel ID by its encoded link."""
    if not isinstance(encoded_link, str):
        return None
    
    try:
        channel = await channels_collection.find_one({"encoded_link": encoded_link, "status": "active"})
        return channel["channel_id"] if channel and "channel_id" in channel else None
    except Exception as e:
        print(f"Error fetching channel by encoded link {encoded_link}: {e}")
        return None

async def save_encoded_link2(channel_id: int, encoded_link: str) -> Optional[str]:
    """Save a secondary encoded link for a channel."""
    if not isinstance(channel_id, int) or not isinstance(encoded_link, str):
        print(f"Invalid input: channel_id={channel_id}, encoded_link={encoded_link}")
        return None
    
    try:
        await channels_collection.update_one(
            {"channel_id": channel_id},
            {
                "$set": {
                    "req_encoded_link": encoded_link,
                    "status": "active",
                    "updated_at": datetime.now()
                }
            },
            upsert=True
        )
        return encoded_link
    except Exception as e:
        print(f"Error saving secondary encoded link for channel {channel_id}: {e}")
        return None

async def get_channel_by_encoded_link2(encoded_link: str) -> Optional[int]:
    """Get a channel ID by its secondary encoded link."""
    if not isinstance(encoded_link, str):
        return None
    
    try:
        channel = await channels_collection.find_one({"req_encoded_link": encoded_link, "status": "active"})
        return channel["channel_id"] if channel and "channel_id" in channel else None
    except Exception as e:
        print(f"Error fetching channel by secondary encoded link {encoded_link}: {e}")
        return None

async def save_invite_link(channel_id: int, invite_link: str, is_request: bool) -> bool:
    """Save the current invite link for a channel and its type."""
    if not isinstance(channel_id, int) or not isinstance(invite_link, str):
        print(f"Invalid input: channel_id={channel_id}, invite_link={invite_link}")
        return False
    
    try:
        await channels_collection.update_one(
            {"channel_id": channel_id},
            {
                "$set": {
                    "current_invite_link": invite_link,
                    "is_request_link": is_request,
                    "invite_link_created_at": datetime.now(),
                    "status": "active"
                }
            },
            upsert=True
        )
        return True
    except Exception as e:
        print(f"Error saving invite link for channel {channel_id}: {e}")
        return False

async def get_current_invite_link(channel_id: int) -> Optional[dict]:
    """Get the current invite link and its type for a channel."""
    if not isinstance(channel_id, int):
        return None
    
    try:
        channel = await channels_collection.find_one({"channel_id": channel_id, "status": "active"})
        if channel and "current_invite_link" in channel:
            return {
                "invite_link": channel["current_invite_link"],
                "is_request": channel.get("is_request_link", False)
            }
        return None
    except Exception as e:
        print(f"Error fetching current invite link for channel {channel_id}: {e}")
        return None

async def get_link_creation_time(channel_id: int):
    """Get the creation time of the current invite link for a channel."""
    try:
        channel = await channels_collection.find_one({"channel_id": channel_id, "status": "active"})
        if channel and "invite_link_created_at" in channel:
            return channel["invite_link_created_at"]
        return None
    except Exception as e:
        print(f"Error fetching link creation time for channel {channel_id}: {e}")
        return None

# ─────────────────────────────────────────────────────────────
# ForceSub Database Layer & Rexy Interface
# ─────────────────────────────────────────────────────────────

fsub_meta = database["fsub_meta"]
fsub_join_requests = database["fsub_join_requests"]

class Rexy:
    @staticmethod
    async def ensure_indexes():
        try:
            await fsub_join_requests.create_index([("channel_id", 1), ("user_id", 1)], unique=True)
            await fsub_channels_collection.create_index("channel_id", unique=True)
        except Exception:
            pass

    @staticmethod
    async def show_channels() -> List[int]:
        try:
            channels = await fsub_channels_collection.find({"status": "active"}).to_list(None)
            return [ch["channel_id"] for ch in channels if "channel_id" in ch]
        except Exception as e:
            print(f"Error fetching FSub channels: {e}")
            return []

    @staticmethod
    async def channel_exist(cid: int) -> bool:
        ch = await fsub_channels_collection.find_one({"channel_id": cid, "status": "active"})
        return bool(ch)

    @staticmethod
    async def add_channel(cid: int) -> bool:
        try:
            existing = await fsub_channels_collection.find_one({'channel_id': cid})
            if existing:
                await fsub_channels_collection.update_one(
                    {'channel_id': cid},
                    {'$set': {'status': 'active', 'updated_at': datetime.now()}}
                )
                return True
            await fsub_channels_collection.insert_one({
                'channel_id': cid,
                'created_at': datetime.now(),
                'status': 'active',
                'mode': 'off'
            })
            return True
        except Exception as e:
            print(f"Error adding FSub channel {cid}: {e}")
            return False

    @staticmethod
    async def rem_channel(cid: int) -> bool:
        try:
            result = await fsub_channels_collection.delete_one({'channel_id': cid})
            return result.deleted_count > 0
        except Exception as e:
            print(f"Error removing FSub channel {cid}: {e}")
            return False

    @staticmethod
    async def get_request_fsub() -> bool:
        doc = await fsub_meta.find_one({"_id": "request_fsub"})
        return bool(doc.get("enabled", False)) if doc else False

    @staticmethod
    async def set_request_fsub(enabled: bool) -> None:
        await fsub_meta.update_one(
            {"_id": "request_fsub"},
            {"$set": {"enabled": bool(enabled)}},
            upsert=True
        )

    @staticmethod
    async def get_channel_mode(cid: int) -> str:
        doc = await fsub_channels_collection.find_one({"channel_id": cid})
        return doc.get("mode", "off") if doc else "off"

    @staticmethod
    async def set_channel_mode(cid: int, mode: str) -> None:
        await fsub_channels_collection.update_one(
            {"channel_id": cid},
            {"$set": {"mode": mode}},
            upsert=True
        )

    @staticmethod
    async def req_user(cid: int, uid: int) -> None:
        await fsub_join_requests.update_one(
            {"channel_id": cid, "user_id": uid},
            {"$set": {"created_at": datetime.now()}},
            upsert=True
        )

    @staticmethod
    async def del_req_user(cid: int, uid: int) -> None:
        await fsub_join_requests.delete_one({"channel_id": cid, "user_id": uid})

    @staticmethod
    async def req_user_exist(cid: int, uid: int) -> bool:
        doc = await fsub_join_requests.find_one({"channel_id": cid, "user_id": uid})
        return bool(doc)

# Backwards compatibility wrappers
async def add_fsub_channel(channel_id: int) -> bool:
    return await Rexy.add_channel(channel_id)

async def get_fsub_channels() -> List[int]:
    return await Rexy.show_channels()

async def remove_fsub_channel(channel_id: int) -> bool:
    return await Rexy.rem_channel(channel_id)

class DARKXSIDE78:
    col = user_data
    broadcast_checkpoints = database['broadcast_checkpoints']
    broadcast_ledger = database['broadcast_ledger']
    auto_delete = database['auto_delete']

    client: Optional[Any] = None

    @staticmethod
    async def is_admin(user_id: int) -> bool:
        return await is_admin(user_id)

    @staticmethod
    async def delete_user(user_id: int) -> bool:
        return await del_user(user_id)

    @staticmethod
    async def schedule_auto_delete(chat_id: int, message_ids: List[int], delay: int, client: Optional[Any] = None):
        """Schedule durable auto-delete for messages."""
        auto_del_col = database['auto_delete']
        delete_at = time.time() + delay
        try:
            await auto_del_col.insert_one({
                "chat_id": chat_id,
                "message_ids": message_ids,
                "delete_at": delete_at,
                "created_at": datetime.now()
            })
        except Exception as e:
            print(f"Error saving auto-delete record: {e}")

        async def _delete_later():
            try:
                await asyncio.sleep(delay)
                cl = client or getattr(DARKXSIDE78, "client", None)
                if not cl:
                    import sys
                    main_mod = sys.modules.get('__main__')
                    if main_mod and hasattr(main_mod, 'Bot'):
                        cl = getattr(main_mod.Bot, 'current', None)
                if cl:
                    await cl.delete_messages(chat_id=chat_id, message_ids=message_ids)
                else:
                    print(f"[AUTODEL] Could not delete {message_ids} in {chat_id}: no client instance available")
            except Exception as e:
                print(f"Error during auto-delete execution: {e}")
            finally:
                try:
                    await auto_del_col.delete_one({"chat_id": chat_id, "delete_at": delete_at})
                except Exception:
                    pass

        asyncio.create_task(_delete_later())

    @staticmethod
    def start_worker(client: Any):
        """Starts background worker to process durable auto-deletes across bot restarts."""
        DARKXSIDE78.client = client
        auto_del_col = database['auto_delete']

        async def _worker():
            while True:
                try:
                    now = time.time()
                    expired = await auto_del_col.find({"delete_at": {"$lte": now}}).to_list(100)
                    for doc in expired:
                        try:
                            await client.delete_messages(chat_id=doc["chat_id"], message_ids=doc["message_ids"])
                        except Exception:
                            pass
                        await auto_del_col.delete_one({"_id": doc["_id"]})
                except Exception:
                    pass
                await asyncio.sleep(3)

        asyncio.create_task(_worker())

    @staticmethod
    async def get_admin_ids() -> List[int]:
        return await list_admins()

    @staticmethod
    async def add_admin(uid: int, actor_id: int = 0, username: str = "", first_name: str = "") -> bool:
        admins_col = database['admins']
        try:
            uid = int(uid)
            doc = {
                '_id': uid,
                'user_id': uid,
                'added_by': actor_id,
                'username': username or "",
                'first_name': first_name or "",
                'created_at': datetime.now()
            }
            await admins_col.update_one({'_id': uid}, {'$set': doc}, upsert=True)
            return True
        except Exception as e:
            print(f"Error adding admin {uid}: {e}")
            return False

    @staticmethod
    async def remove_admin(uid: int) -> bool:
        return await remove_admin(uid)

    @staticmethod
    async def remove_admins_batch(uids: List[int]) -> int:
        admins_col = database['admins']
        try:
            res = await admins_col.delete_many({'_id': {'$in': [int(u) for u in uids]}})
            return res.deleted_count
        except Exception as e:
            print(f"Error batch removing admins: {e}")
            return 0

    @staticmethod
    async def remove_all_admins() -> int:
        admins_col = database['admins']
        try:
            res = await admins_col.delete_many({})
            return res.deleted_count
        except Exception as e:
            print(f"Error removing all admins: {e}")
            return 0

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


async def is_user_banned(user_id: int) -> Tuple[bool, Optional[str]]:
    """Check if a user is banned and return (is_banned, ban_reason)."""
    try:
        user = await user_data.find_one({"_id": int(user_id)}, {"ban_status": 1})
        if not user:
            return False, None
        bs = user.get("ban_status", {})
        return bool(bs.get("is_banned", False)), bs.get("ban_reason")
    except Exception as e:
        print(f"Error checking is_user_banned for {user_id}: {e}")
        return False, None


async def ban_user(user_id: int, reason: str = "Violation of terms") -> bool:
    """Ban a user with reason and timestamp."""
    try:
        uid = int(user_id)
        now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        await user_data.update_one(
            {"_id": uid},
            {
                "$set": {
                    "ban_status": {
                        "is_banned": True,
                        "ban_reason": reason,
                        "banned_on": now_str
                    }
                },
                "$setOnInsert": {
                    "created_at": datetime.now()
                }
            },
            upsert=True
        )
        return True
    except Exception as e:
        print(f"Error banning user {user_id}: {e}")
        return False


async def unban_user(user_id: int) -> bool:
    """Unban a user."""
    try:
        uid = int(user_id)
        await user_data.update_one(
            {"_id": uid},
            {
                "$set": {
                    "ban_status": {
                        "is_banned": False,
                        "ban_reason": None,
                        "banned_on": None
                    }
                }
            }
        )
        return True
    except Exception as e:
        print(f"Error unbanning user {user_id}: {e}")
        return False


async def unban_all_users() -> int:
    """Unban all banned users and return count of modified users."""
    try:
        res = await user_data.update_many(
            {"ban_status.is_banned": True},
            {
                "$set": {
                    "ban_status": {
                        "is_banned": False,
                        "ban_reason": None,
                        "banned_on": None
                    }
                }
            }
        )
        return res.modified_count
    except Exception as e:
        print(f"Error unbanning all users: {e}")
        return 0


async def count_banned_users() -> int:
    """Return the total count of banned users."""
    try:
        return await user_data.count_documents({"ban_status.is_banned": True})
    except Exception as e:
        print(f"Error counting banned users: {e}")
        return 0


async def get_banlist_page(page: int, page_size: int = 8) -> List[Dict]:
    """Return a paginated list of banned user documents."""
    try:
        skip_count = max(0, page) * page_size
        cursor = user_data.find({"ban_status.is_banned": True}).skip(skip_count).limit(page_size)
        return await cursor.to_list(length=page_size)
    except Exception as e:
        print(f"Error getting banlist page {page}: {e}")
        return []


async def get_user_by_username(username: str) -> Optional[Dict]:
    """Find a user by username (case-insensitive)."""
    try:
        clean = username.lstrip("@").strip()
        import re
        return await user_data.find_one({"username": {"$regex": f"^{re.escape(clean)}$", "$options": "i"}})
    except Exception as e:
        print(f"Error finding user by username {username}: {e}")
        return None




async def set_approval_off(channel_id: int, off: bool = True) -> bool:
    """Set approval_off flag for a channel."""
    if not isinstance(channel_id, int):
        print(f"Invalid channel_id: {channel_id}")
        return False
    try:
        await channels_collection.update_one(
            {"channel_id": channel_id},
            {"$set": {"approval_off": off}},
            upsert=True
        )
        return True
    except Exception as e:
        print(f"Error setting approval_off for channel {channel_id}: {e}")
        return False

async def is_approval_off(channel_id: int) -> bool:
    """Check if approval_off flag is set for a channel."""
    if not isinstance(channel_id, int):
        return False
    try:
        channel = await channels_collection.find_one({"channel_id": channel_id})
        return bool(channel and channel.get("approval_off", False))
    except Exception as e:
        print(f"Error checking approval_off for channel {channel_id}: {e}")
        return False

# ==================== MANAGED POSTS HELPERS & PRODUCTION CACHE ====================

# High-speed in-memory caches for 20+ req/s production throughput
_post_reply_mode_cache: Optional[Tuple[str, float]] = None
_cgc_group_ids_cache: Optional[Tuple[set[int], float]] = None
_indexed_posts_cache: Optional[Tuple[list[dict], float]] = None
_auto_reply_cache: Optional[Tuple[dict[str, dict], float]] = None
_CACHE_TTL = 60.0  # seconds


def invalidate_cgc_cache():
    global _cgc_group_ids_cache
    _cgc_group_ids_cache = None


def invalidate_reply_mode_cache():
    global _post_reply_mode_cache
    _post_reply_mode_cache = None


def invalidate_indexed_posts_cache():
    global _indexed_posts_cache
    _indexed_posts_cache = None


def invalidate_auto_reply_cache():
    global _auto_reply_cache
    _auto_reply_cache = None


async def init_mongo_indexes():
    """Builds compound background indexes in MongoDB for high concurrent performance."""
    try:
        await managed_posts_collection.create_index([("name_lower", 1), ("auto_reply", 1)])
        await managed_posts_collection.create_index([("indexed", 1)])
        await cgc_groups_collection.create_index([("group_id", 1)])
        await channels_collection.create_index([("channel_id", 1)])
        await user_data.create_index([("ban_status.is_banned", 1)])
        await user_data.create_index([("username", 1)])
    except Exception as e:
        print(f"MongoDB index setup notice: {e}")


async def create_or_get_managed_post(name: str) -> dict:
    name_clean = name.strip()
    name_lower = name_clean.lower()
    existing = await managed_posts_collection.find_one({"name_lower": name_lower})
    if existing:
        return existing
    import uuid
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
        "created_at": datetime.now(),
        "updated_at": datetime.now(),
    }
    await managed_posts_collection.insert_one(doc)
    invalidate_auto_reply_cache()
    return doc


async def get_managed_post(post_id: str) -> Optional[dict]:
    return await managed_posts_collection.find_one({"_id": post_id})


async def get_all_managed_posts() -> list[dict]:
    cursor = managed_posts_collection.find().sort("created_at", -1)
    return await cursor.to_list(length=None)


async def update_managed_post(post_id: str, updates: dict) -> bool:
    updates["updated_at"] = datetime.now()
    res = await managed_posts_collection.update_one({"_id": post_id}, {"$set": updates})
    invalidate_auto_reply_cache()
    invalidate_indexed_posts_cache()
    return res.modified_count > 0


async def delete_managed_post(post_id: str) -> bool:
    res = await managed_posts_collection.delete_one({"_id": post_id})
    invalidate_auto_reply_cache()
    invalidate_indexed_posts_cache()
    return res.deleted_count > 0


async def find_auto_reply_post(trigger_text: str) -> Optional[dict]:
    """Ultra-fast O(1) in-memory auto-reply lookup with self-healing background refresh."""
    global _auto_reply_cache
    if not trigger_text:
        return None
    trigger = trigger_text.strip().lower()

    now = time.time()
    if _auto_reply_cache and (now - _auto_reply_cache[1]) < _CACHE_TTL:
        return _auto_reply_cache[0].get(trigger)

    try:
        cursor = managed_posts_collection.find({"auto_reply": True})
        docs = await cursor.to_list(length=None)
        lookup = {d["name_lower"]: d for d in docs if "name_lower" in d}
        _auto_reply_cache = (lookup, now)
        return lookup.get(trigger)
    except Exception as e:
        print(f"Error finding auto reply post: {e}")
        return await managed_posts_collection.find_one({"name_lower": trigger, "auto_reply": True})


async def set_post_index(post_id: str, is_indexed: bool, index_title: Optional[str] = None) -> bool:
    """Connects or disconnects a post from the index with a default or custom name."""
    updates = {
        "indexed": is_indexed,
        "index_title": index_title if is_indexed else None,
        "index_title_lower": index_title.strip().lower() if is_indexed and index_title else None,
        "updated_at": datetime.now()
    }
    res = await managed_posts_collection.update_one({"_id": post_id}, {"$set": updates})
    invalidate_indexed_posts_cache()
    return res.modified_count > 0 or res.matched_count > 0


async def get_all_indexed_posts() -> list[dict]:
    """Retrieves all indexed posts with high-speed in-memory caching."""
    global _indexed_posts_cache
    now = time.time()
    if _indexed_posts_cache and (now - _indexed_posts_cache[1]) < _CACHE_TTL:
        return _indexed_posts_cache[0]

    try:
        cursor = managed_posts_collection.find({"indexed": True}).sort("created_at", -1)
        posts = await cursor.to_list(length=None)
        _indexed_posts_cache = (posts, now)
        return posts
    except Exception as e:
        print(f"Error retrieving indexed posts: {e}")
        return []


async def total_indexed_posts_count() -> int:
    """Counts total indexed posts instantly from cached list."""
    posts = await get_all_indexed_posts()
    return len(posts)


# ==================== CGC & REPLY MODE HELPERS ====================

async def get_post_reply_mode() -> str:
    """Returns 'pm', 'cgc', 'pm_cgc', or 'off'. Cached in-memory for 0ms lookup."""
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
        print(f"Error getting post reply mode: {e}")

    _post_reply_mode_cache = (mode, now)
    return mode


async def set_post_reply_mode(mode: str) -> bool:
    """Sets reply mode to 'pm', 'cgc', 'pm_cgc', or 'off'."""
    global _post_reply_mode_cache
    if mode not in ("pm", "cgc", "pm_cgc", "off"):
        mode = "pm"
    try:
        await post_settings_collection.update_one(
            {"_id": "reply_mode"},
            {"$set": {"mode": mode, "updated_at": datetime.now()}},
            upsert=True
        )
        _post_reply_mode_cache = (mode, time.time())
        return True
    except Exception as e:
        print(f"Error setting post reply mode: {e}")
        return False


async def add_cgc_group(group_id: int, title: str) -> bool:
    """Adds or updates a connected group chat (supports unlimited groups)."""
    try:
        group_id = int(group_id)
        await cgc_groups_collection.update_one(
            {"$or": [{"_id": group_id}, {"group_id": group_id}]},
            {
                "$set": {
                    "_id": group_id,
                    "group_id": group_id,
                    "title": title,
                    "updated_at": datetime.now()
                },
                "$setOnInsert": {
                    "created_at": datetime.now()
                }
            },
            upsert=True
        )
        invalidate_cgc_cache()
        return True
    except Exception as e:
        print(f"Error adding CGC group: {e}")
        return False


async def remove_cgc_group(group_id: Any) -> bool:
    """Removes a connected group chat. Auto-reverts to 'pm' if no groups left."""
    try:
        query_conditions = []
        try:
            int_gid = int(group_id)
            query_conditions.extend([{"group_id": int_gid}, {"_id": int_gid}])
        except (ValueError, TypeError):
            pass

        str_gid = str(group_id)
        query_conditions.extend([{"group_id": str_gid}, {"_id": str_gid}])
        try:
            from bson import ObjectId
            if ObjectId.is_valid(str_gid):
                query_conditions.append({"_id": ObjectId(str_gid)})
        except Exception:
            pass

        res = await cgc_groups_collection.delete_one({"$or": query_conditions})
        invalidate_cgc_cache()
        count = await cgc_groups_collection.count_documents({})
        if count == 0:
            current_mode = await get_post_reply_mode()
            if current_mode in ("cgc", "pm_cgc"):
                await set_post_reply_mode("pm")
        return res.deleted_count > 0
    except Exception as e:
        print(f"Error removing CGC group: {e}")
        return False


async def get_all_cgc_groups() -> list[dict]:
    """Retrieves all connected group chats."""
    try:
        cursor = cgc_groups_collection.find().sort("created_at", -1)
        return await cursor.to_list(length=None)
    except Exception as e:
        print(f"Error getting CGC groups: {e}")
        return []


async def is_cgc_group(group_id: int) -> bool:
    """Checks if a group is in the connected group chats using high-speed O(1) set lookup."""
    global _cgc_group_ids_cache
    now = time.time()
    if _cgc_group_ids_cache and (now - _cgc_group_ids_cache[1]) < _CACHE_TTL:
        return int(group_id) in _cgc_group_ids_cache[0]

    try:
        cursor = cgc_groups_collection.find({}, {"group_id": 1, "_id": 1})
        docs = await cursor.to_list(length=None)
        id_set: set[int] = set()
        for d in docs:
            if "group_id" in d and isinstance(d["group_id"], int):
                id_set.add(d["group_id"])
            if "_id" in d and isinstance(d["_id"], int):
                id_set.add(d["_id"])
        _cgc_group_ids_cache = (id_set, now)
        return int(group_id) in id_set
    except Exception:
        return False


async def total_cgc_groups_count() -> int:
    """Counts total connected group chats."""
    try:
        return await cgc_groups_collection.count_documents({})
    except Exception:
        return 0

