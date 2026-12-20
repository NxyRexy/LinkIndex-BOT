import asyncio
import html
import logging
import time
from typing import Any, List, Optional, Union

from pyrogram import Client, filters
from pyrogram.enums import ButtonStyle, ParseMode
from pyrogram.errors import FloodWait, MessageNotModified
from pyrogram.types import (
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    LinkPreviewOptions,
    Message,
)

from config import OWNER_ID
from database.database import SHADOWEDTOMB

logger = logging.getLogger(__name__)

ADMIN_LIST_PHOTO = "https://iili.io/nwKt511.jpg"
ITEMS_PER_PAGE = 6

# Simple TTL caches
_cooldowns: dict[tuple[int, str], float] = {}
_user_cache: dict[int, tuple[Any, float]] = {}
_USER_CACHE_TTL = 600.0


def _on_cooldown(user_id: int, cmd: str, cooldown: float = 1.5) -> bool:
    now = time.monotonic()
    key = (user_id, cmd)
    if now - _cooldowns.get(key, 0.0) < cooldown:
        return True
    _cooldowns[key] = now
    return False


def close_btn() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("ᴄʟᴏsᴇ", callback_data="admin:close", style=ButtonStyle.DANGER)]
    ])


def get_loading_text() -> str:
    return "<b><i>ᴘʀᴏᴄᴇssɪɴɢ…</i></b>"


async def safe_edit(msg: Message, text: str, **kwargs) -> bool:
    try:
        if msg.photo or msg.video or msg.document or msg.animation:
            await msg.edit_caption(caption=text, **kwargs)
        else:
            await msg.edit_text(text, **kwargs)
        return True
    except MessageNotModified:
        return True
    except FloodWait as e:
        await asyncio.sleep(e.value + 0.5)
        try:
            if msg.photo or msg.video or msg.document or msg.animation:
                await msg.edit_caption(caption=text, **kwargs)
            else:
                await msg.edit_text(text, **kwargs)
            return True
        except Exception:
            return False
    except Exception as e:
        logger.error(f"[admin] safe_edit error: {e}")
        return False


async def safe_delete_message(target: Union[Message, CallbackQuery]) -> bool:
    try:
        msg = target.message if isinstance(target, CallbackQuery) else target
        if msg:
            await msg.delete()
        return True
    except Exception:
        return False


async def safe_get_user(client: Client, user_id: Union[int, str]) -> Optional[Any]:
    now = time.monotonic()
    if isinstance(user_id, int):
        cached = _user_cache.get(user_id)
        if cached and now - cached[1] < _USER_CACHE_TTL:
            return cached[0]
    try:
        user = await client.get_users(user_id)
        if user and getattr(user, "id", None):
            _user_cache[user.id] = (user, now)
        return user
    except FloodWait as e:
        await asyncio.sleep(e.value + 0.5)
        try:
            user = await client.get_users(user_id)
            if user and getattr(user, "id", None):
                _user_cache[user.id] = (user, now)
            return user
        except Exception:
            return None
    except Exception:
        return None


class AdminService:
    """MongoDB-backed admin service with lightweight in-memory TTL caching."""

    def __init__(self, ttl: float = 60.0) -> None:
        self._ttl = ttl
        self._cache: Optional[List[int]] = None
        self._ts: float = 0.0
        self._lock = asyncio.Lock()

    async def get_admins(self) -> List[int]:
        now = time.monotonic()
        async with self._lock:
            if self._cache is not None and (now - self._ts < self._ttl):
                return list(self._cache)
        try:
            admins = await SHADOWEDTOMB.get_admin_ids()
        except Exception as e:
            logger.error(f"[admin] get_admins failed: {e}")
            return [OWNER_ID]

        if OWNER_ID not in admins:
            admins.append(OWNER_ID)
        admins = list(dict.fromkeys(admins))

        async with self._lock:
            self._cache = admins
            self._ts = time.monotonic()
        return list(admins)

    def invalidate(self) -> None:
        self._cache = None
        self._ts = 0.0

    async def is_admin(self, uid: int) -> bool:
        if uid == OWNER_ID:
            return True
        return uid in await self.get_admins()

    async def add(self, uid: int, actor_id: int, username: str = "", first_name: str = "") -> bool:
        if uid <= 0 or await self.is_admin(uid):
            return False
        ok = bool(await SHADOWEDTOMB.add_admin(uid, actor_id, username, first_name))
        if ok:
            self.invalidate()
            _user_cache.pop(uid, None)
            logger.info(f"[admin] Added admin {uid} by {actor_id}")
        return ok

    async def remove(self, uid: int) -> bool:
        if uid == OWNER_ID or not await self.is_admin(uid):
            return False
        ok = bool(await SHADOWEDTOMB.remove_admin(uid))
        if ok:
            self.invalidate()
            _user_cache.pop(uid, None)
            logger.info(f"[admin] Removed admin {uid}")
        return ok

    async def remove_all(self) -> int:
        admins = [uid for uid in await self.get_admins() if uid != OWNER_ID]
        if not admins:
            return 0
        try:
            count = await SHADOWEDTOMB.remove_all_admins()
        except Exception:
            count = 0
            for uid in admins:
                if await SHADOWEDTOMB.remove_admin(uid):
                    count += 1
        self.invalidate()
        return count

    async def sync(self) -> None:
        self.invalidate()
        await self.get_admins()


admin_svc = AdminService()


def _sudo_filter():
    async def _check(_, __, m: Message) -> bool:
        return bool(m.from_user and m.from_user.id == OWNER_ID)

    return filters.create(_check)


def _admin_or_sudo_filter():
    async def _check(_, __, m: Message) -> bool:
        if not m.from_user:
            return False
        return await admin_svc.is_admin(m.from_user.id)

    return filters.create(_check)


async def _resolve_target_user(client: Client, message: Message) -> tuple[Optional[int], str, str]:
    if message.reply_to_message and message.reply_to_message.from_user:
        u = message.reply_to_message.from_user
        return u.id, u.username or "", u.first_name or ""

    parts = (message.text or "").split(maxsplit=1)
    if len(parts) < 2:
        return None, "", ""

    raw = parts[1].strip().split()[0]
    if raw.isdigit():
        uid = int(raw)
        user = await safe_get_user(client, uid)
        if user:
            return uid, getattr(user, "username", "") or "", getattr(user, "first_name", "") or ""
        return uid, "", ""

    user = await safe_get_user(client, raw.lstrip("@"))
    if user:
        return user.id, getattr(user, "username", "") or "", getattr(user, "first_name", "") or ""
    return None, "", ""


async def _render_admin_page(client: Client, admins: List[int], page: int) -> tuple[str, InlineKeyboardMarkup]:
    total = len(admins)
    total_pages = max(1, (total + ITEMS_PER_PAGE - 1) // ITEMS_PER_PAGE)
    page = max(1, min(page, total_pages))

    start = (page - 1) * ITEMS_PER_PAGE
    chunk = admins[start:start + ITEMS_PER_PAGE]

    lines = [f"✦ <b>𝗔𝗗𝗠𝗜𝗡 𝗟𝗜𝗦𝗧 — ({total})</b>\n"]
    for uid in chunk:
        role = "ᴏᴡɴᴇʀ" if uid == OWNER_ID else "ᴀᴅᴍɪɴ"
        user = await safe_get_user(client, uid)
        if user:
            name = html.escape(getattr(user, "first_name", "") or "No Name")
            uname = getattr(user, "username", None)
            link = f"<a href='https://t.me/{uname}'>{name}</a>" if uname else f"<a href='tg://openmessage?user_id={uid}'>{name}</a>"
            lines.append(f"<blockquote><b>ɴᴀᴍᴇ</b> : {link}\n<b>ɪᴅ</b> : <code>{uid}</code> | <b>ʀᴏʟᴇ</b> : <code>{role}</code></blockquote>")
        else:
            lines.append(f"<blockquote><b>ɪᴅ</b> : <code>{uid}</code> | <b>ʀᴏʟᴇ</b> : <code>{role}</code></blockquote>")

    buttons: list[list[InlineKeyboardButton]] = []
    if total_pages > 1:
        nav = []
        if page > 1:
            nav.append(InlineKeyboardButton("‹‹ ʙᴀᴄᴋ", callback_data=f"admin:page:{page - 1}"))
        nav.append(InlineKeyboardButton(f"{page}/{total_pages}", callback_data=f"admin:page:{page}"))
        if page < total_pages:
            nav.append(InlineKeyboardButton("ɴᴇxᴛ ››", callback_data=f"admin:page:{page + 1}"))
        buttons.append(nav)

    buttons.append([InlineKeyboardButton("ᴄʟᴏsᴇ", callback_data="admin:close", style=ButtonStyle.DANGER)])
    return "\n".join(lines), InlineKeyboardMarkup(buttons)


@Client.on_message(filters.command(["addadmin", "add_admin"]) & _sudo_filter())
async def add_admin_cmd(client: Client, message: Message):
    if _on_cooldown(message.from_user.id, "addadmin"):
        return

    uid, username, first_name = await _resolve_target_user(client, message)
    if not uid:
        return await message.reply(
            "<blockquote><b>ᴜsᴀɢᴇ</b> : <code>/addadmin &lt;user_id or @username&gt;</code>\n<i>Or reply to a user's message.</i></blockquote>",
            parse_mode=ParseMode.HTML,
        )

    if await admin_svc.is_admin(uid):
        return await message.reply(
            f"<blockquote>ⓘ User <code>{uid}</code> is already an admin.</blockquote>",
            parse_mode=ParseMode.HTML,
            reply_markup=close_btn(),
        )

    ok = await admin_svc.add(uid, message.from_user.id, username, first_name)
    if ok:
        await message.reply(
            f"<blockquote>✓ Added <code>{uid}</code> as an admin.</blockquote>",
            parse_mode=ParseMode.HTML,
            reply_markup=close_btn(),
        )
    else:
        await message.reply(
            f"<blockquote>✗ Failed to add <code>{uid}</code> as admin.</blockquote>",
            parse_mode=ParseMode.HTML,
            reply_markup=close_btn(),
        )


@Client.on_message(filters.command(["removeadmin", "remadmin", "deladmin", "remove_admin"]) & _sudo_filter())
async def remove_admin_cmd(client: Client, message: Message):
    if _on_cooldown(message.from_user.id, "removeadmin"):
        return

    uid, _, _ = await _resolve_target_user(client, message)
    if not uid:
        return await message.reply(
            "<blockquote><b>ᴜsᴀɢᴇ</b> : <code>/removeadmin &lt;user_id or @username&gt;</code>\n<i>Or reply to a user's message.</i></blockquote>",
            parse_mode=ParseMode.HTML,
        )

    if uid == OWNER_ID:
        return await message.reply("<blockquote>✗ Cannot remove the bot owner.</blockquote>", parse_mode=ParseMode.HTML)

    if not await admin_svc.is_admin(uid):
        return await message.reply(
            f"<blockquote>ⓘ User <code>{uid}</code> is not an admin.</blockquote>",
            parse_mode=ParseMode.HTML,
            reply_markup=close_btn(),
        )

    ok = await admin_svc.remove(uid)
    if ok:
        await message.reply(
            f"<blockquote>✓ Removed <code>{uid}</code> from admins.</blockquote>",
            parse_mode=ParseMode.HTML,
            reply_markup=close_btn(),
        )
    else:
        await message.reply(
            f"<blockquote>✗ Failed to remove <code>{uid}</code>.</blockquote>",
            parse_mode=ParseMode.HTML,
            reply_markup=close_btn(),
        )


@Client.on_message(filters.command(["adminlist", "admins", "admins_list"]) & _admin_or_sudo_filter())
async def admin_list_cmd(client: Client, message: Message):
    if _on_cooldown(message.from_user.id, "adminlist"):
        return

    admins = await admin_svc.get_admins()
    text, markup = await _render_admin_page(client, admins, 1)
    try:
        if ADMIN_LIST_PHOTO:
            return await message.reply_photo(
                photo=ADMIN_LIST_PHOTO,
                caption=text,
                reply_markup=markup,
                parse_mode=ParseMode.HTML,
            )
    except Exception:
        pass
    await message.reply(text, reply_markup=markup, parse_mode=ParseMode.HTML, link_preview_options=LinkPreviewOptions(is_disabled=True))


@Client.on_callback_query(filters.regex(r"^admin:page:(\d+)$"))
async def admin_page_cb(client: Client, cq: CallbackQuery):
    if not await admin_svc.is_admin(cq.from_user.id):
        return await cq.answer("Admin access required.", show_alert=True)

    page = int(cq.matches[0].group(1))
    admins = await admin_svc.get_admins()
    text, markup = await _render_admin_page(client, admins, page)
    await safe_edit(cq.message, text, reply_markup=markup, parse_mode=ParseMode.HTML)
    await cq.answer()


@Client.on_callback_query(filters.regex(r"^admin:close"))
async def admin_close_cb(_, cq: CallbackQuery):
    await safe_delete_message(cq)
    try:
        await cq.answer()
    except Exception:
        pass


__all__ = [
    "admin_svc",
    "_admin_or_sudo_filter",
    "_sudo_filter",
    "close_btn",
    "get_loading_text",
    "safe_delete_message",
    "safe_edit",
    "safe_get_user",
    "_on_cooldown",
]
