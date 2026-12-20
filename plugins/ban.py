import html
import logging
import time
from typing import Optional

from pyrogram import Client, filters
from pyrogram.enums import ButtonStyle, ParseMode
from pyrogram.types import (
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    LinkPreviewOptions,
    Message,
)

from config import Config
from database.database import SHADOWEDTOMB
from plugins.admin import (
    _admin_or_sudo_filter,
    _on_cooldown,
    admin_svc,
    safe_delete_message,
    safe_edit,
    safe_get_user,
)

logger = logging.getLogger(__name__)

BAN_LIST_PHOTO = "https://iili.io/nwf2Fu1.jpg"
ITEMS_PER_PAGE = 8
_CACHE_TTL_BANNED = 180.0
_CACHE_TTL_CLEAN = 60.0


def _close_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("ᴄʟᴏsᴇ", callback_data="ban:close", style=ButtonStyle.DANGER)]
    ])


class BanService:
    """MongoDB-backed ban service with lightweight in-memory TTL caching."""

    def __init__(self) -> None:
        self._cache: dict[int, tuple[bool, Optional[str], float]] = {}

    async def is_banned(self, user_id: int) -> tuple[bool, Optional[str]]:
        now = time.monotonic()
        entry = self._cache.get(user_id)
        if entry and now < entry[2]:
            return entry[0], entry[1]

        try:
            is_banned, reason = await SHADOWEDTOMB.is_user_banned(user_id)
            ttl = _CACHE_TTL_BANNED if is_banned else _CACHE_TTL_CLEAN
            self._cache[user_id] = (is_banned, reason, now + ttl)
            return is_banned, reason
        except Exception as e:
            logger.error(f"[ban] is_banned failed for {user_id}: {e}")
            return False, None

    async def ban_user(self, user_id: int, reason: str, actor_id: int) -> tuple[bool, str]:
        if user_id == Config.OWNER_ID:
            return False, "Cannot ban the bot owner."
        if user_id == actor_id:
            return False, "You cannot ban yourself."
        if await admin_svc.is_admin(user_id):
            return False, "Cannot ban an administrator."

        already, _ = await self.is_banned(user_id)
        try:
            await SHADOWEDTOMB.ban_user(user_id, reason)
            self._cache[user_id] = (True, reason, time.monotonic() + _CACHE_TTL_BANNED)
            logger.info(f"[ban] BAN uid={user_id} actor={actor_id} reason={reason}")
            return True, "updated" if already else "banned"
        except Exception as e:
            logger.error(f"[ban] ban_user failed for {user_id}: {e}")
            return False, f"Database error: {e}"

    async def unban_user(self, user_id: int, actor_id: int) -> tuple[bool, str]:
        banned, _ = await self.is_banned(user_id)
        if not banned:
            return False, f"User {user_id} is not banned."

        try:
            await SHADOWEDTOMB.unban_user(user_id)
            self._cache[user_id] = (False, None, time.monotonic() + _CACHE_TTL_CLEAN)
            logger.info(f"[ban] UNBAN uid={user_id} actor={actor_id}")
            return True, "unbanned"
        except Exception as e:
            logger.error(f"[ban] unban_user failed for {user_id}: {e}")
            return False, f"Database error: {e}"

    async def unban_all(self) -> int:
        try:
            count = await SHADOWEDTOMB.unban_all_users()
            self._cache.clear()
            return count
        except Exception as e:
            logger.error(f"[ban] unban_all failed: {e}")
            return 0

    async def get_total_banned(self) -> int:
        try:
            return await SHADOWEDTOMB.count_banned_users()
        except Exception:
            return 0

    async def get_banlist_page(self, page: int, page_size: int = ITEMS_PER_PAGE) -> tuple[list[dict], int]:
        total = await self.get_total_banned()
        if total == 0:
            return [], 0
        total_pages = max(1, (total + page_size - 1) // page_size)
        page = max(1, min(page, total_pages))
        try:
            docs = await SHADOWEDTOMB.get_banlist_page(page - 1, page_size)
            return docs, total
        except Exception as e:
            logger.error(f"[ban] get_banlist_page failed: {e}")
            return [], total


ban_svc = BanService()


@Client.on_message(group=-100)
async def _ban_message_barrier(_, message: Message):
    user = getattr(message, "from_user", None)
    if not user or user.id == Config.OWNER_ID:
        return
    banned, _ = await ban_svc.is_banned(user.id)
    if banned:
        message.stop_propagation()


@Client.on_callback_query(group=-100)
async def _ban_callback_barrier(_, cq: CallbackQuery):
    user = getattr(cq, "from_user", None)
    if not user or user.id == Config.OWNER_ID:
        return
    banned, _ = await ban_svc.is_banned(user.id)
    if banned:
        try:
            await cq.answer()
        except Exception:
            pass
        cq.stop_propagation()


async def _parse_ban_args(client: Client, message: Message) -> tuple[Optional[int], str]:
    default_reason = "Violation of terms"
    parts = (message.text or "").split(maxsplit=2)

    if message.reply_to_message and message.reply_to_message.from_user:
        uid = message.reply_to_message.from_user.id
        reason = " ".join(parts[1:]).strip() if len(parts) > 1 else default_reason
        return uid, reason or default_reason

    if len(parts) < 2:
        return None, default_reason

    target = parts[1].strip()
    reason = parts[2].strip() if len(parts) > 2 else default_reason

    if target.isdigit():
        return int(target), reason

    user = await safe_get_user(client, target.lstrip("@"))
    if user:
        return user.id, reason
    return None, reason


async def _render_banlist_page(client: Client, page: int) -> tuple[str, InlineKeyboardMarkup]:
    docs, total = await ban_svc.get_banlist_page(page, ITEMS_PER_PAGE)
    if total == 0:
        return "<blockquote>ⓘ No banned users found.</blockquote>", _close_kb()

    total_pages = max(1, (total + ITEMS_PER_PAGE - 1) // ITEMS_PER_PAGE)
    page = max(1, min(page, total_pages))

    lines = [f"✦ <b>𝗕𝗔𝗡𝗡𝗘𝗗 𝗨𝗦𝗘𝗥𝗦 — ({total})</b>\n"]
    for doc in docs:
        uid = doc["_id"]
        reason = html.escape(str(doc.get("ban_status", {}).get("ban_reason") or "Violation of terms"))
        user = await safe_get_user(client, uid)
        if user:
            name = html.escape(getattr(user, "first_name", "") or "No Name")
            uname = getattr(user, "username", None)
            link = f"<a href='https://t.me/{uname}'>{name}</a>" if uname else f"<a href='tg://openmessage?user_id={uid}'>{name}</a>"
        else:
            fallback = html.escape(doc.get("first_name") or doc.get("username") or str(uid))
            link = f"<a href='tg://openmessage?user_id={uid}'>{fallback}</a>"
        lines.append(
            f"<blockquote><b>ɴᴀᴍᴇ</b> : {link}\n"
            f"<b>ɪᴅ</b> : <code>{uid}</code>\n"
            f"<b>ʀᴇᴀsᴏɴ</b> : <i>{reason}</i></blockquote>"
        )

    buttons: list[list[InlineKeyboardButton]] = []
    if total_pages > 1:
        nav = []
        if page > 1:
            nav.append(InlineKeyboardButton("‹‹ ʙᴀᴄᴋ", callback_data=f"ban:page:{page - 1}"))
        nav.append(InlineKeyboardButton(f"{page}/{total_pages}", callback_data=f"ban:page:{page}"))
        if page < total_pages:
            nav.append(InlineKeyboardButton("ɴᴇxᴛ ››", callback_data=f"ban:page:{page + 1}"))
        buttons.append(nav)

    buttons.append([
        InlineKeyboardButton("ᴜɴʙᴀɴ ᴀʟʟ", callback_data="ban:unban_all_ask", style=ButtonStyle.DANGER),
        InlineKeyboardButton("ᴄʟᴏsᴇ", callback_data="ban:close", style=ButtonStyle.PRIMARY),
    ])
    return "\n".join(lines), InlineKeyboardMarkup(buttons)


@Client.on_message(filters.command("ban") & _admin_or_sudo_filter())
async def ban_cmd(client: Client, message: Message):
    if _on_cooldown(message.from_user.id, "ban"):
        return

    uid, reason = await _parse_ban_args(client, message)
    if not uid:
        return await message.reply(
            "<blockquote><b>ᴜsᴀɢᴇ</b> : <code>/ban &lt;user_id or @username&gt; [reason]</code></blockquote>",
            parse_mode=ParseMode.HTML,
        )

    ok, detail = await ban_svc.ban_user(uid, reason, actor_id=message.from_user.id)
    if not ok:
        return await message.reply(f"<blockquote>✗ {html.escape(detail)}</blockquote>", parse_mode=ParseMode.HTML)

    action = "Updated ban for" if detail == "updated" else "Banned"
    await message.reply(
        f"<blockquote>✓ {action} <code>{uid}</code>\n<b>ʀᴇᴀsᴏɴ</b> : <i>{html.escape(reason)}</i></blockquote>",
        parse_mode=ParseMode.HTML,
        reply_markup=_close_kb(),
    )


@Client.on_message(filters.command("unban") & _admin_or_sudo_filter())
async def unban_cmd(client: Client, message: Message):
    if _on_cooldown(message.from_user.id, "unban"):
        return

    uid, _ = await _parse_ban_args(client, message)
    if not uid:
        return await message.reply(
            "<blockquote><b>ᴜsᴀɢᴇ</b> : <code>/unban &lt;user_id or @username&gt;</code></blockquote>",
            parse_mode=ParseMode.HTML,
        )

    ok, detail = await ban_svc.unban_user(uid, actor_id=message.from_user.id)
    if not ok:
        return await message.reply(f"<blockquote>✗ {html.escape(detail)}</blockquote>", parse_mode=ParseMode.HTML)

    await message.reply(
        f"<blockquote>✓ Unbanned <code>{uid}</code>.</blockquote>",
        parse_mode=ParseMode.HTML,
        reply_markup=_close_kb(),
    )


@Client.on_message(filters.command(["banlist", "banned_users", "bans"]) & _admin_or_sudo_filter())
async def banlist_cmd(client: Client, message: Message):
    if _on_cooldown(message.from_user.id, "banlist"):
        return

    text, markup = await _render_banlist_page(client, 1)
    try:
        if BAN_LIST_PHOTO:
            return await message.reply_photo(
                photo=BAN_LIST_PHOTO,
                caption=text,
                reply_markup=markup,
                parse_mode=ParseMode.HTML,
            )
    except Exception:
        pass
    await message.reply(text, reply_markup=markup, parse_mode=ParseMode.HTML, link_preview_options=LinkPreviewOptions(is_disabled=True))


@Client.on_callback_query(filters.regex(r"^ban:page:(\d+)$"))
async def ban_page_cb(client: Client, cq: CallbackQuery):
    if not await admin_svc.is_admin(cq.from_user.id):
        return await cq.answer("Admin access required.", show_alert=True)

    page = int(cq.matches[0].group(1))
    text, markup = await _render_banlist_page(client, page)
    await safe_edit(cq.message, text, reply_markup=markup, parse_mode=ParseMode.HTML)
    await cq.answer()


@Client.on_callback_query(filters.regex(r"^ban:unban_all_ask$"))
async def ban_unban_all_ask_cb(_, cq: CallbackQuery):
    if cq.from_user.id != Config.OWNER_ID:
        return await cq.answer("Owner only.", show_alert=True)

    markup = InlineKeyboardMarkup([
        [
            InlineKeyboardButton("ʏᴇs, ᴜɴʙᴀɴ ᴀʟʟ", callback_data="ban:unban_all_yes", style=ButtonStyle.DANGER),
            InlineKeyboardButton("ᴄᴀɴᴄᴇʟ", callback_data="ban:page:1", style=ButtonStyle.PRIMARY),
        ]
    ])
    await safe_edit(
        cq.message,
        "<blockquote>⚠ Are you sure you want to unban <b>ALL</b> users?</blockquote>",
        reply_markup=markup,
        parse_mode=ParseMode.HTML,
    )
    await cq.answer()


@Client.on_callback_query(filters.regex(r"^ban:unban_all_yes$"))
async def ban_unban_all_yes_cb(_, cq: CallbackQuery):
    if cq.from_user.id != Config.OWNER_ID:
        return await cq.answer("Owner only.", show_alert=True)

    count = await ban_svc.unban_all()
    await safe_edit(
        cq.message,
        f"<blockquote>✓ Unbanned <b>{count}</b> user(s).</blockquote>",
        reply_markup=_close_kb(),
        parse_mode=ParseMode.HTML,
    )
    await cq.answer("Done.")


@Client.on_callback_query(filters.regex(r"^ban:close"))
async def ban_close_cb(_, cq: CallbackQuery):
    await safe_delete_message(cq)
    try:
        await cq.answer()
    except Exception:
        pass


async def init() -> None:
    logger.info("[ban] Ban plugin initialized.")


async def shutdown() -> None:
    logger.info("[ban] Ban plugin stopped.")


__all__ = ["ban_svc", "init", "shutdown"]
