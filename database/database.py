
import asyncio
import time
import motor.motor_asyncio
import base64
from config import DB_URI, DB_NAME
from datetime import datetime, timedelta
from typing import List, Optional, Any

dbclient = motor.motor_asyncio.AsyncIOMotorClient(DB_URI)
database = dbclient[DB_NAME]

# collections
user_data = database['users']
channels_collection = database['channels']
fsub_channels_collection = database['fsub_channels']

async def add_user(user_id: int) -> bool:
    """Add a user to the database if they don't exist."""
    if not isinstance(user_id, int) or user_id <= 0:
        print(f"Invalid user_id: {user_id}")
        return False
    
    try:
        existing_user = await user_data.find_one({'_id': user_id})
        if existing_user:
            return False
        
        await user_data.insert_one({'_id': user_id, 'created_at': datetime.now()})
        return True
    except Exception as e:
        print(f"Error adding user {user_id}: {e}")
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

async def get_original_link(channel_id: int) -> Optional[str]:
    """Get the original link stored for a channel (used by /genlink)."""
    if not isinstance(channel_id, int):
        return None
    try:
        channel = await channels_collection.find_one({"channel_id": channel_id, "status": "active"})
        return channel.get("original_link") if channel and "original_link" in channel else None
    except Exception as e:
        print(f"Error fetching original link for channel {channel_id}: {e}")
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
